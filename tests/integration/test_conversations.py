"""会话持久化与追问的离线 HTTP 验收。"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kg_crag.api.app import create_app
from kg_crag.api.query_stream import stream_query
from kg_crag.application.conversation_rewrite import ConversationRewriter
from kg_crag.application.conversation_store import ConversationStore
from kg_crag.application.services import ApplicationServiceError, build_default_application_service
from kg_crag.models import (
    ApplicationErrorCode,
    ComponentReadiness,
    QueryRequest,
    QueryResponse,
    TraceSummary,
)
from kg_crag.providers import MockLLMProvider
from kg_crag.settings import Settings
from kg_crag.workflow.progress import report_query_stage

BASE = "/v1/conversations"


class StubLive:
    def __init__(self) -> None:
        self.questions: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    def start_preload(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def trace(self, trace_id: str, *, max_events: int) -> TraceSummary:
        return TraceSummary(trace_id=trace_id, mode="live", events=[])

    def readiness(self) -> ComponentReadiness:
        return ComponentReadiness(
            component="live_query", status="ready", required=False, message="Offline fixture"
        )

    async def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse:
        assert request.conversation_id is None
        self.questions.append(request.question)
        report_query_stage("retrieving")
        if request.question == "失败":
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "fixture unavailable",
                status_code=503,
                retryable=True,
            )
        if request.question == "慢请求":
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        papers = [name for name in ("Voyager", "CAMEL", "AgentBench") if name in request.question]
        if request.question.replace(" ", "") == "AgentBench主要评估智能体的哪些能力\uff1f":
            papers = ["CAMEL", "AgentBench", "AgentBench"]
        if request.question == "AgentBench 的适用范围是什么\uff1f":
            papers = ["CAMEL"]
        return QueryResponse(
            mode="live",
            request_id=request_id,
            trace_id="stub-live",
            answer="Example answer [E1]" if papers else "Example answer",
            citations=[
                {
                    "citation_id": f"E{index}",
                    "evidence_id": f"evidence-{index}",
                    "source_channels": ["dense"],
                    "paper_id": f"paper-{name.lower()}",
                    "title": (
                        "AgentBench: Evaluating LLMs as Agents"
                        if name == "AgentBench"
                        else f"{name} paper"
                    ),
                    "page": 2,
                    "excerpt": f"E{index} benchmark excerpt" if name == "AgentBench" else None,
                }
                for index, name in enumerate(papers, start=1)
            ],
            stop_reason="accepted",
        )


def _app(
    path: Path, *, limits: Settings | None = None, rewriter: ConversationRewriter | None = None
) -> tuple[FastAPI, StubLive]:
    settings = limits or Settings(_env_file=None)
    stub = StubLive()
    service = build_default_application_service(settings, live_query=stub)
    return create_app(
        settings=settings,
        service=service,
        conversations=ConversationStore(path, settings),
        conversation_rewriter=rewriter,
    ), stub


def _create(client: TestClient) -> str:
    response = client.post(BASE)
    assert response.status_code == 201
    return str(response.json()["conversation_id"])


def test_search_and_rename_http(tmp_path: Path) -> None:
    app, _ = _app(tmp_path / "management.sqlite3")
    with TestClient(app) as client:
        conversation = _create(client)
        path = f"{BASE}/{conversation}"
        assert (
            client.patch(path, json={"title": "  Research Notes  "}).json()["title"]
            == "Research Notes"
        )
        assert (
            client.get(BASE, params={"q": "research"}).json()["items"][0]["conversation_id"]
            == conversation
        )
        assert client.get(BASE, params={"q": "absent"}).json()["items"] == []
        assert client.patch(path, json={"title": " "}).status_code == 422
        assert client.patch(path, json={"title": "x" * 81}).status_code == 422
        assert client.patch(f"{BASE}/{'f' * 32}", json={"title": "Missing"}).status_code == 404
        assert client.get(BASE, params={"q": "x" * 201}).status_code == 422


def _question(question: str, conversation_id: str | None = None) -> dict[str, str]:
    payload = {"mode": "live", "question": question}
    if conversation_id:
        payload["conversation_id"] = conversation_id
    return payload


def test_history_survives_restart_and_followups_use_only_their_own_citations(
    tmp_path: Path,
) -> None:
    path = tmp_path / "conversations.sqlite3"
    app, stub = _app(path)
    with TestClient(app) as client:
        voyager, camel, empty = (_create(client) for _ in range(3))
        assert client.post("/v1/queries", json=_question("介绍 Voyager", voyager)).is_success
        assert client.post("/v1/queries", json=_question("介绍 CAMEL", camel)).is_success
        question = "它的局限是什么?"
        bound = client.post("/v1/queries", json=_question(question, voyager)).json()
        other = client.post("/v1/queries", json=_question(question, camel)).json()
        assert stub.questions[-2:] == [
            "《Voyager》本身的局限是什么?",
            "《CAMEL paper》本身的局限是什么?",
        ]
        assert other["trace_id"] != bound["trace_id"]
        trace = client.get(f"/v1/traces/{bound['trace_id']}").json()
        assert trace["events"][0]["details"] == {"context_mode": "resolved", "history_turns": 1}
        clarifying = client.post("/v1/queries", json=_question(question, empty)).json()
        assert clarifying["stop_reason"] == "clarification_needed"
        assert len(stub.questions) == 4

    resumed, resumed_stub = _app(path)
    with TestClient(resumed) as client:
        conversations = client.get(BASE).json()["items"]
        assert {item["title"] for item in conversations} >= {"介绍 Voyager", "介绍 CAMEL"}
        stored = client.get(f"{BASE}/{voyager}").json()["turns"]
        assert [item["question"] for item in stored] == ["介绍 Voyager", question]
        assert stored[1]["result"]["citations"][0]["page"] == 2
        assert resumed_stub.questions == []
        assert client.delete(f"{BASE}/{voyager}").status_code == 204
        assert client.get(f"{BASE}/{voyager}").status_code == 404
        assert client.get(f"/v1/traces/{bound['trace_id']}").status_code == 404
        assert client.get(f"{BASE}/{camel}").is_success


@pytest.mark.parametrize("separator", [" ", ""])
def test_benchmark_followups_keep_user_topic_despite_other_citations(
    tmp_path: Path, separator: str
) -> None:
    app, stub = _app(tmp_path / "history.sqlite3")
    with TestClient(app) as client:
        owner = _create(client)
        original = f"AgentBench{separator}主要评估智能体的哪些能力\uff1f"
        followup = "它还存在哪些局限\uff1f"
        first = client.post("/v1/queries", json=_question(original, owner)).json()
        assert [citation["paper_id"] for citation in first["citations"]] == [
            "paper-camel",
            "paper-agentbench",
            "paper-agentbench",
        ]
        assert client.post("/v1/queries", json=_question(followup, owner)).is_success
        next_question = _question("它适用于哪些任务\uff1f", owner)
        assert client.post("/v1/queries", json=next_question).is_success
        assert stub.questions == [
            original,
            "《AgentBench: Evaluating LLMs as Agents》本身还存在哪些局限\uff1f",
            "《AgentBench: Evaluating LLMs as Agents》适用于哪些任务\uff1f",
        ]
        stored = client.get(f"{BASE}/{owner}").json()["turns"]
        assert stored[1]["question"] == followup
        assert stored[0]["result"]["citations"][2]["excerpt"] == "E3 benchmark excerpt"
        ambiguous_question = _question("该模型还有哪些不足\uff1f", owner)
        unclear = client.post("/v1/queries", json=ambiguous_question).json()
        assert unclear["stop_reason"] == "clarification_needed"
        assert len(stub.questions) == 3
        assert client.post(
            "/v1/queries", json=_question("AgentBench 的适用范围是什么\uff1f", owner)
        ).is_success
        assert client.post("/v1/queries", json=_question(followup, owner)).is_success
        assert stub.questions[-1] == "《AgentBench》本身还存在哪些局限\uff1f"


def test_followup_stops_inheriting_when_the_anchor_exits_context_window(tmp_path: Path) -> None:
    app, stub = _app(tmp_path / "history.sqlite3")
    with TestClient(app) as client:
        owner = _create(client)
        initial = _question("介绍 AgentBench", owner)
        followup = _question("它还有哪些局限?", owner)
        assert client.post("/v1/queries", json=initial).is_success
        for _ in range(3):
            assert client.post("/v1/queries", json=followup).json()["stop_reason"] == "accepted"
        result = client.post("/v1/queries", json=followup).json()
        assert result["stop_reason"] == "clarification_needed"
        assert len(stub.questions) == 4


def test_model_rewrite_uses_only_own_user_clues_and_preserves_original(tmp_path: Path) -> None:
    model = MockLLMProvider('{"kind":"resolved","question":"AgentBench 基准本身有哪些局限?"}')
    app, stub = _app(
        tmp_path / "model.sqlite3", rewriter=ConversationRewriter(model, "rewrite v1", 1)
    )
    with TestClient(app) as client:
        owner, other = _create(client), _create(client)
        assert client.post("/v1/queries", json=_question("介绍 Voyager", other)).is_success
        assert client.post("/v1/queries", json=_question("介绍 AgentBench", owner)).is_success
        question = "范围方面呢?"
        response = client.post("/v1/queries", json=_question(question, owner)).json()
        assert stub.questions[-1] == "AgentBench 基准本身有哪些局限?"
        assert len(model.calls) == 1
        context = json.loads(str(model.calls[0]["prompt"]))
        assert context["question"] == question
        assert context["recent_user_questions"] == ["介绍 AgentBench"]
        assert context["earlier_user_clues"] == []
        assert context["recent_dialogue"][0]["question"] == "介绍 AgentBench"
        assert context["recent_dialogue"][0]["answer"] == "Example answer [E1]"
        assert "Voyager" not in json.dumps(context)
        assert response["budget"]["model_calls"] == 1
        assert client.get(f"{BASE}/{owner}").json()["turns"][-1]["question"] == question
        model.response = '{"kind":"standalone"}'
        assert client.post("/v1/queries", json=_question("请介绍 CAMEL", owner)).is_success
        assert stub.questions[-1] == "请介绍 CAMEL"
        model.response = '{"kind":"clarification"}'
        response = client.post("/v1/queries", json=_question("那个呢?", owner)).json()
        assert response["stop_reason"] == "clarification_needed"
        assert stub.questions[-1] == "请介绍 CAMEL"
        model.response = "invalid JSON"
        assert client.post("/v1/queries", json=_question("它还有哪些局限?", owner)).is_success
        assert stub.questions[-1] == "《CAMEL paper》本身还有哪些局限?"


def test_stream_returns_verified_text_once_and_keeps_history(tmp_path: Path) -> None:
    app, _ = _app(tmp_path / "stream.sqlite3")
    with TestClient(app) as client:
        owner = _create(client)
        response = client.post("/v1/queries/stream", json=_question("介绍 Voyager", owner))
        assert response.headers["content-type"].startswith("application/x-ndjson")
        events = [json.loads(line) for line in response.text.splitlines()]
        assert [(event["type"], event.get("stage")) for event in events[:2]] == [
            ("stage", "preparing"),
            ("stage", "retrieving"),
        ]
        assert events[-1]["type"] == "result"
        assert not any(event["type"] in {"draft", "delta"} for event in events)
        assert events[-1]["result"]["answer"]
        turns = client.get(f"{BASE}/{owner}").json()["turns"]
        assert len(turns) == 1
        assert turns[0]["result"] == events[-1]["result"]
        failure = client.post("/v1/queries/stream", json=_question("失败", owner))
        terminal = json.loads(failure.text.splitlines()[-1])
        assert terminal == {"type": "error", "code": "dependency_unavailable", "retryable": True}


@pytest.mark.asyncio
async def test_closing_stream_cancels_running_producer() -> None:
    cancelled = asyncio.Event()

    async def work() -> QueryResponse:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError

    active: dict[str, set[asyncio.Task[QueryResponse]]] = {}
    events = stream_query(work, active, "one")
    assert json.loads(await anext(events))["stage"] == "preparing"
    assert "one" in active
    await events.aclose()
    assert cancelled.is_set()
    assert not active


def test_model_receives_bounded_older_topic_clues(tmp_path: Path) -> None:
    model = MockLLMProvider('{"kind":"standalone"}')
    rewriter = ConversationRewriter(model, "rewrite", 1)
    app, stub = _app(tmp_path / "long.sqlite3", rewriter=rewriter)
    with TestClient(app) as client:
        owner = _create(client)
        for question in ["介绍 AgentBench", "介绍 CAMEL", "问题一", "问题二", "问题三"]:
            assert client.post("/v1/queries", json=_question(question, owner)).is_success
        model.response = '{"kind":"resolved","question":"AgentBench 有哪些局限?"}'
        followup = "回到先前的 AgentBench，它有什么局限?"
        assert client.post("/v1/queries", json=_question(followup, owner)).is_success
        prompt = json.loads(str(model.calls[-1]["prompt"]))
        assert prompt["recent_user_questions"] == ["问题三", "问题二", "问题一"]
        assert prompt["earlier_user_clues"] == ["介绍 AgentBench", "介绍 CAMEL"]
        assert stub.questions[-1] == "AgentBench 有哪些局限?"


@pytest.mark.asyncio
async def test_model_rewriter_times_out_and_propagates_cancellation() -> None:
    called = asyncio.Event()

    class SlowProvider:
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0.0
        ) -> str:
            called.set()
            await asyncio.Event().wait()
            raise AssertionError("provider should have been cancelled")

    short_rewriter = ConversationRewriter(SlowProvider(), "rewrite", 0.02)
    attempt = await short_rewriter.rewrite("为什么?", ["题目"])
    assert attempt.decision is None
    assert attempt.estimated
    called.clear()
    task = asyncio.create_task(
        ConversationRewriter(SlowProvider(), "rewrite", 10).rewrite("为什么?", ["题目"])
    )
    await asyncio.wait_for(called.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_clarification_failures_legacy_and_limits(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, conversation_max_sessions=1, conversation_max_turns=4)
    app, stub = _app(tmp_path / "history.sqlite3", limits=settings)
    with TestClient(app) as client:
        assert client.get(BASE, headers={"Origin": "https://other.example"}).status_code == 403
        owner = _create(client)
        assert client.post(BASE).status_code == 409
        assert client.post("/v1/queries", json=_question("旧客户端问题")).is_success
        assert client.get(f"{BASE}/{owner}").json()["turns"] == []
        assert (
            client.post(
                "/v1/queries", json={"mode": "replay", "question": "回放", "conversation_id": owner}
            ).status_code
            == 422
        )
        assert client.post("/v1/queries", json=_question("未知会话", "b" * 32)).status_code == 404
        assert client.post("/v1/queries", json=_question("比较 Voyager 与 CAMEL", owner)).is_success
        assert client.post("/v1/queries", json=_question("失败", owner)).status_code == 503
        unclear = client.post("/v1/queries", json=_question("它的局限呢", owner)).json()
        assert unclear["stop_reason"] == "clarification_needed"
        assert client.post("/v1/queries", json=_question("介绍 CAMEL", owner)).is_success
        assert client.post("/v1/queries", json=_question("无法增加", owner)).status_code == 409
        assert stub.questions == ["旧客户端问题", "比较 Voyager 与 CAMEL", "失败", "介绍 CAMEL"]
        turns = client.get(f"{BASE}/{owner}").json()["turns"]
        assert [turn["status"] for turn in turns] == [
            "completed",
            "failed",
            "clarification",
            "completed",
        ]
        assert turns[1]["error_code"] == "dependency_unavailable"
        assert "fixture unavailable" not in str(turns)


@pytest.mark.asyncio
async def test_pending_query_exclusivity_and_deleted_session_is_not_restored(
    tmp_path: Path,
) -> None:
    app, stub = _app(tmp_path / "history.sqlite3")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        owner = (await client.post(BASE)).json()["conversation_id"]
        pending = asyncio.create_task(client.post("/v1/queries", json=_question("慢请求", owner)))
        await asyncio.wait_for(stub.started.wait(), timeout=3)
        blocked = await client.post("/v1/queries", json=_question("下一轮", owner))
        assert blocked.status_code == 409
        assert (await client.delete(f"{BASE}/{owner}")).status_code == 204
        await asyncio.wait_for(stub.cancelled.wait(), timeout=3)
        assert (await pending).status_code == 499
        assert stub.questions == ["慢请求"]
        assert (await client.get(BASE)).json()["items"] == []


def test_timeout_releases_conversation_for_next_request(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, api_request_timeout_seconds=0.05)
    app, _stub = _app(tmp_path / "history.sqlite3", limits=settings)
    with TestClient(app) as client:
        owner = _create(client)
        response = client.post("/v1/queries", json=_question("慢请求", owner))
        assert response.status_code == 504
        saved = client.get(f"{BASE}/{owner}").json()["turns"][0]
        assert saved["status"] == "failed" and saved["error_code"] == "timeout"
        assert client.post("/v1/queries", json=_question("介绍 Voyager", owner)).is_success

"""研究链路预算、结构响应与来源缓存的离线回归，不发送外部请求。"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from kg_crag.answering.budget import can_reserve_answer, over_budget_dimensions
from kg_crag.answering.config import GroundedAnswerConfig
from kg_crag.answering.prompt import load_structured_prompt
from kg_crag.application.live import LiveQueryRuntime
from kg_crag.application.research import ResearchAssistant
from kg_crag.application.services import GroundedAnswerQueryAdapter
from kg_crag.correction.config import CorrectiveWorkflowConfig
from kg_crag.correction.executor import ActionExecutor
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.errors import KGCRAGError
from kg_crag.models import (
    AnswerBudgetLedger,
    AnswerBudgetLimit,
    AnswerBudgetUsage,
    Evidence,
    EvidenceSourceType,
    QueryRequest,
    RuntimeIdentitySummary,
)
from kg_crag.models.research import ResearchConfig, SemanticAssessmentConfig
from kg_crag.providers import MockLLMProvider, OpenAICompatibleLLMProvider
from kg_crag.providers.usage import observe_provider_usage
from kg_crag.retrieval.planning import QueryPlanner, QueryPlanningConfig
from kg_crag.workflow.nodes.answer import AnswerWorkflowDependencies
from kg_crag.workflow.nodes.corrective import WorkflowDependencies


def test_declared_budget_accepts_more_than_legacy_12k() -> None:
    ledger = AnswerBudgetLedger(
        limit=AnswerBudgetLimit(
            input_tokens=160000,
            output_tokens=16000,
            context_chars=128000,
        )
    )
    requested = AnswerBudgetUsage(
        answer_calls=1, input_tokens=15000, output_tokens=2000, context_chars=12000
    )
    assert over_budget_dimensions(ledger, requested) == []
    assert can_reserve_answer(ledger, requested)


class Completions:
    def __init__(self, *, fail_assessment: bool = False) -> None:
        self.calls: list[dict[str, object]] = []
        self.fail_assessment = fail_assessment

    async def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        assert kwargs["response_format"] == {"type": "json_object"}
        assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
        assert "reasoning_effort" not in kwargs
        messages = kwargs["messages"]
        assert isinstance(messages, list)
        text = messages[-1]["content"]
        payload = json.loads(text) if text.startswith("{") else None
        if payload and "requirements" in payload:
            raw = (
                "invalid JSON"
                if self.fail_assessment
                else json.dumps(
                    {
                        "sufficient_facet_ids": [f["facet_id"] for f in payload["requirements"]],
                        "supports": [
                            {
                                "facet_id": f["facet_id"],
                                "evidence_id": payload["evidence"][0]["evidence_id"],
                                "strength": 0.95,
                                "reason": "Direct source",
                                "subject_match": "direct",
                            }
                            for f in payload["requirements"]
                        ],
                    }
                )
            )
        elif payload and "feedback" in payload:
            raw = json.dumps(
                {"dense": "GAIA overview", "sparse": "GAIA overview", "web": "GAIA overview"}
            )
        elif payload and "sources" in payload:
            raw = json.dumps({"source_ids": [e["evidence_id"] for e in payload["sources"]]})
        else:
            facet = re.search(r"facet-[a-f0-9]{16}", text)
            assert facet
            raw = json.dumps(
                {
                    "claims": [
                        {
                            "text": "GAIA evaluates general assistants.",
                            "claim_type": "fact",
                            "citation_ids": ["E1"],
                            "facet_ids": [facet[0]],
                        }
                    ],
                    "confidence": 0.9,
                }
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason="stop")],
            usage=SimpleNamespace(
                prompt_tokens=max(1, len(str(messages)) // 4), completion_tokens=len(raw) // 4
            ),
        )


def runtime(
    tmp_path: Path, *, fail_assessment: bool = False
) -> tuple[LiveQueryRuntime, Completions]:
    rpc = Completions(fail_assessment=fail_assessment)
    provider = OpenAICompatibleLLMProvider(
        "deepseek-flash",
        api_key=None,
        client=SimpleNamespace(chat=SimpleNamespace(completions=rpc)),
        max_output_tokens=2000,
        reasoning_effort="low",
        structured_output=True,
    )
    config = CorrectiveWorkflowConfig(facets={"allow_llm": True, "always_llm": True})
    executor = ActionExecutor({}, max_candidates=20, bounds=config.actions)
    source = Evidence(
        evidence_id="e1",
        source_id="c1",
        paper_id="p1",
        source_type=EvidenceSourceType.CHUNK,
        content="GAIA evaluates general assistants. It contains reasoning and tool tasks. " * 30,
    )

    class Hybrid:
        async def retrieve(self, question: str, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(evidence=[source], stages=[])

    value = LiveQueryRuntime(
        hybrid=Hybrid(),  # type: ignore[arg-type]
        correction_config=config,
        correction_dependencies=WorkflowDependencies(
            config=config,
            executor=executor,
            query_planner=QueryPlanner(
                provider.configured(purpose="planning"), QueryPlanningConfig(), "JSON planner"
            ),
            semantic_assessor=SemanticEvidenceAssessor(
                provider.configured(purpose="assessment"),
                SemanticAssessmentConfig(),
                "JSON support",
            ),
        ),
        answer_dependencies=AnswerWorkflowDependencies(
            config=GroundedAnswerConfig(enabled=True, critic={"enabled": False}),
            llm=provider.configured(purpose="answer"),
            answer_prompt=load_structured_prompt(
                Path("prompts/grounded-answer-v6.txt"),
                placeholders={"question", "facets", "evidence_context", "constraints"},
            ),
            correction_config=config,
            action_executor=executor,
        ),
        identity=RuntimeIdentitySummary(
            corpus_snapshot="a" * 64, dense_version="b" * 64, sparse_version="c" * 64
        ),
        embedding=SimpleNamespace(),  # type: ignore[arg-type]
        reranker=None,
        research_assistant=ResearchAssistant(
            provider, ResearchConfig(), "JSON source IDs", [], tmp_path
        ),
    )
    return value, rpc


@pytest.mark.parametrize(
    "question",
    [
        "介绍GAIA",
        "GAIA: a benchmark for General AI Assistants 这篇文章主要讲了什么",
        "GAIA 这篇文章有什么局限",
    ],
)
async def test_standard_overview_uses_bounded_control_calls_and_actual_usage(
    tmp_path: Path, question: str
) -> None:
    value, rpc = runtime(tmp_path)
    result = await GroundedAnswerQueryAdapter(value.run).query(
        QueryRequest(question=question, mode="live"), request_id="test"
    )
    assert result.stop_reason == "accepted"
    assert len(rpc.calls) == result.budget.model_calls == 3
    assert result.budget.token_usage_source.value == "actual"
    assert result.budget.input_tokens + result.budget.output_tokens < 10000
    assert not result.actions
    assert value.correction_config.research.model_selection is False


async def test_assessment_structure_failure_does_not_trigger_more_retrieval(tmp_path: Path) -> None:
    value, rpc = runtime(tmp_path, fail_assessment=True)
    result = await GroundedAnswerQueryAdapter(value.run).query(
        QueryRequest(question="介绍GAIA", mode="live"), request_id="test"
    )
    assert result.stop_reason == "execution_failed"
    assert len(rpc.calls) == result.budget.model_calls == 2
    assert result.actions == []


async def test_depth_configuration_is_scoped_and_deep_selection_is_id_only(tmp_path: Path) -> None:
    value, rpc = runtime(tmp_path)
    await value.run(QueryRequest(question="GAIA", mode="live", research_depth="deep"))
    deep_calls = len(rpc.calls)
    assert any('"source_ids"' in str(call) for call in rpc.calls)
    await value.run(QueryRequest(question="GAIA", mode="live", research_depth="quick"))
    assert len(rpc.calls) - deep_calls == 3
    assert value.correction_dependencies.config.budget.retrieval_rounds == 2
    assert value.research_assistant and not value.research_assistant.config.model_selection


async def test_truncated_json_keeps_real_usage_without_private_reasoning() -> None:
    class Truncated:
        async def create(self, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="length",
                        message=SimpleNamespace(
                            content='{"unfinished":', reasoning_content="PRIVATE"
                        ),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=123, completion_tokens=2000),
            )

    provider = OpenAICompatibleLLMProvider(
        "deepseek-flash",
        api_key=None,
        structured_output=True,
        client=SimpleNamespace(chat=SimpleNamespace(completions=Truncated())),
    )
    with observe_provider_usage() as events, pytest.raises(KGCRAGError) as captured:
        await provider.generate_with_usage("JSON")
    assert events[0].input_tokens == 123 and events[0].output_tokens == 2000
    assert not events[0].estimated and events[0].finish_reason == "length"
    assert "PRIVATE" not in str(captured.value.detail)


def test_pdf_table_cache_reuses_pages_and_invalidates_file_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kg_crag.application.research as module

    path = tmp_path / "table.pdf"
    path.write_bytes(b"fake-version-one")
    calls: list[int] = []
    monkeypatch.setattr(module, "read_page_tables", lambda _path, page: calls.append(page) or [])
    service = ResearchAssistant(
        MockLLMProvider("{}"), ResearchConfig(table_cache_pages=1), "", [], tmp_path
    )
    service._page_tables(path, 1)
    service._page_tables(path, 1)
    assert calls == [1]
    service._page_tables(path, 2)
    assert len(service._table_cache) == 1
    path.write_bytes(b"different-file-version")
    service._page_tables(path, 2)
    assert calls == [1, 2, 2]

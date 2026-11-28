import asyncio
import json
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import NoReturn

import pytest

from kg_crag.answering.context import render_answer_claims
from kg_crag.answering.streaming import answer_draft
from kg_crag.api.query_stream import stream_query
from kg_crag.models import GroundedClaim, QueryResponse
from kg_crag.providers import OpenAICompatibleLLMProvider
from kg_crag.workflow.progress import report_answer_draft


async def test_background_retry_does_not_reset_or_replay_drafts() -> None:
    from kg_crag.providers import MockLLMProvider
    from kg_crag.workflow.nodes.answer import _generate_with_usage
    from kg_crag.workflow.progress import observe_answer_drafts

    class Provider(MockLLMProvider):
        async def generate_stream(
            self,
            prompt: str,
            *,
            on_text: Callable[[str], None],
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> NoReturn:
            raise AssertionError("background retry must not stream")

    events = []
    with observe_answer_drafts(events.append):
        result = await _generate_with_usage(Provider("repaired"), "prompt", stream=False)
    assert result.content == "repaired" and events == []


def test_partial_json_only_exposes_answer_text() -> None:
    raw = json.dumps(
        {
            "reasoning": "PRIVATE",
            "claims": [
                {"text": 'First line with "quoted" words and 中文。', "citation_ids": ["E1"]},
                {"text": "Second line 😀."},
            ],
        },
        ensure_ascii=True,
    )
    drafts = [answer_draft(raw[:i]) for i in range(len(raw) + 1)]
    assert any("First line" in draft for draft in drafts[:-1])
    assert drafts[-1] == 'First line with "quoted" words and 中文。 [E1]\n\nSecond line 😀.'
    assert not any("PRIVATE" in draft or "citation_ids" in draft for draft in drafts)
    for draft in drafts:
        json.dumps(draft, ensure_ascii=False).encode("utf-8")


def test_streamed_claims_keep_final_paragraphs_and_show_citations_before_completion() -> None:
    claims = [
        GroundedClaim(
            claim_id="claim-" + str(i) * 16,
            text=text,
            claim_type="fact",
            citation_ids=[f"E{i}"],
            facet_ids=["facet-one"],
        )
        for i, text in [(1, "First statement."), (2, "Second statement.")]
    ]
    payload = {
        "claims": [
            {"facet_ids": claim.facet_ids, "citation_ids": claim.citation_ids, "text": claim.text}
            for claim in claims
        ]
    }
    raw = json.dumps(payload)
    drafts = [answer_draft(raw[:i]) for i in range(len(raw))]
    assert any("[E1]" in draft and "Second" not in draft for draft in drafts)
    assert answer_draft(raw) == render_answer_claims(claims)
    assert "\n\n" not in answer_draft(raw)
    assert "E2" not in answer_draft(raw, {"E1": "paper-a"})


async def test_provider_streams_content_and_reads_actual_usage() -> None:
    class Stream:
        closed = False

        async def __aiter__(self) -> AsyncIterator[SimpleNamespace]:
            yield SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content=None, reasoning_content="PRIVATE"),
                        finish_reason=None,
                    )
                ]
            )
            for text in ("one", "two"):
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content=text), finish_reason=None)
                    ]
                )
            yield SimpleNamespace(
                choices=[], usage=SimpleNamespace(prompt_tokens=20, completion_tokens=4)
            )

        async def close(self) -> None:
            self.closed = True

    stream = Stream()

    class Completions:
        async def create(self, **kwargs: object) -> Stream:
            assert kwargs["stream"] is True
            return stream

    provider = OpenAICompatibleLLMProvider(
        "model",
        api_key=None,
        client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    chunks: list[str] = []
    result = await provider.generate_stream("question", on_text=chunks.append)
    assert chunks == ["one", "two"]
    assert result.content == "onetwo" and result.streamed
    assert result.input_tokens == 20 and result.output_tokens == 4
    assert stream.closed


async def test_draft_arrives_before_query_finishes() -> None:
    release = asyncio.Event()

    async def run() -> QueryResponse:
        report_answer_draft("Partial answer")
        await release.wait()
        return QueryResponse(
            mode="live",
            request_id="request",
            trace_id="trace",
            answer="Verified final",
            stop_reason="accepted",
        )

    events = stream_query(run, {}, None)
    assert json.loads(await anext(events))["type"] == "stage"
    draft = json.loads(await asyncio.wait_for(anext(events), 1))
    assert draft == {"type": "draft", "text": "Partial answer"}
    release.set()
    remaining = [json.loads(event) async for event in events]
    assert remaining[-1]["result"]["answer"] == "Verified final"
    assert not any(event["type"] == "delta" for event in remaining)


async def test_cancelling_provider_closes_its_stream() -> None:
    started, closed = asyncio.Event(), asyncio.Event()

    class Stream:
        async def __aiter__(self) -> AsyncIterator[None]:
            started.set()
            await asyncio.Event().wait()
            yield None

        async def close(self) -> None:
            closed.set()

    class Completions:
        async def create(self, **kwargs: object) -> Stream:
            return Stream()

    provider = OpenAICompatibleLLMProvider(
        "model",
        api_key=None,
        client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    task = asyncio.create_task(provider.generate_stream("question", on_text=lambda text: None))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()

"""模型返回的局部格式错误不扩大成整批故障，不访问在线模型。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from tests.unit.test_graph_construction import setup
from tests.unit.test_knowledge_store import source

from kg_crag.knowledge.campaign import CampaignPaused
from kg_crag.knowledge.construction_plan import ConstructionOptions
from kg_crag.knowledge.models import parse_claim_response
from kg_crag.providers.base import LLMGeneration


def compact_payload() -> dict[str, object]:
    _, response = source()
    claim = response.claims[0]
    return {
        "entities": [
            {"id": "a", **claim.subject.model_dump()},
            {"id": "b", **claim.object.model_dump()},
        ],
        "claims": [
            {
                "s": "a",
                "o": "b",
                "r": claim.relation,
                "q": claim.quote,
                "c": claim.qualifiers,
                "p": claim.confidence,
            }
        ],
    }


@pytest.mark.parametrize("compact", [False, True])
def test_independent_bad_candidates_do_not_discard_valid_fact(compact: bool) -> None:
    _, expected = source()
    payload = compact_payload() if compact else expected.model_dump(mode="json")
    valid = payload["claims"][0]
    payload["claims"] += [
        None,
        {},
        {**valid, "r" if compact else "relation": "INVENTED_RELATION"},
        {**valid, "c" if compact else "qualifiers": {"value": [100]}},
        {**valid, "q" if compact else "quote": "short"},
    ]
    assert parse_claim_response(payload) == expected


def test_conflicting_compact_entity_ids_are_not_resolved_by_order() -> None:
    payload = compact_payload()
    payload["entities"] += [{"id": "a", "name": "Other method", "kind": "Method"}]
    with pytest.raises(ValueError, match="no valid candidates"):
        parse_claim_response(payload)
    # 与冲突ID无关的事实仍可继续；完全一致的实体重复不会变成冲突。
    payload["entities"] += [
        {"id": "c", "name": "Alpha", "kind": "Method"},
        {"id": "c", "name": "Alpha", "kind": "Method"},
    ]
    payload["claims"] += [{**payload["claims"][0], "s": "c"}]
    assert parse_claim_response(payload) == source()[1]


@pytest.mark.parametrize("payload", [{}, {"claims": None}, {"claims": [{}]}, {"claims": [None]}])
def test_invalid_nonempty_or_missing_claims_never_become_empty_cache(payload: dict) -> None:
    with pytest.raises(ValueError):
        parse_claim_response(payload)


def test_explicit_empty_and_candidate_limits_are_preserved() -> None:
    assert not parse_claim_response({"claims": []}).claims
    assert not parse_claim_response({"entities": [], "claims": []}).claims
    with pytest.raises(ValueError):
        parse_claim_response({"claims": source()[1].model_dump()["claims"] * 25})
    with pytest.raises(ValueError):
        parse_claim_response({"entities": [{}] * 513, "claims": []})


async def test_mixed_review_response_recovers_locally_without_repayment(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    store = construction.runner.store
    raw = {
        "decisions": [
            {
                "claim_id": "c1",
                "supported": True,
                "identifiable": True,
                "types_correct": True,
                "direction_correct": True,
            },
            {"claim_id": [], "supported": True},
            {"claim_id": "c2", "supported": "true"},
        ]
    }
    store.add_task(identifier, "review-old", "review", "p")
    call = store.reserve(identifier, "review-old", "review", 2000)
    store.settle(call, 200, 100)
    store.finish_task(
        identifier, "review-old", result={"response": json.dumps(raw)}, error="format"
    )
    result = await construction.runner.request(identifier, "review-old", "review", "p", {})
    assert len(result["decisions"]) == 1 and result["format_rejected"] == 2
    assert provider.calls == 0 and store.status(identifier)["accounted_tokens"] == 300


def test_review_and_normalization_require_structured_identifiers(tmp_path: Path) -> None:
    construction, _, _ = setup(tmp_path)
    parser = construction.runner._parse_response
    valid = {"source": "e1", "target": "e2", "same": False, "basis": "Different methods"}
    result = parser("resolve", json.dumps({"merges": [valid, None, {**valid, "target": []}]}))
    assert result["merges"] == [valid] and result["format_rejected"] == 2
    for phase, body in [
        ("review", {"decisions": [{"claim_id": "c1", "supported": True}]}),
        ("review", {"decisions": [{"claim_id": [], "supported": True}]}),
        ("resolve", {"merges": [{"source": "e1", "target": [], "same": True}]}),
        ("profile", {"overview": "Alpha", "claim_ids": None}),
    ]:
        with pytest.raises(ValueError):
            parser(phase, json.dumps(body))
    assert parser("review", '{"decisions":[]}')["decisions"] == []
    assert parser("resolve", '{"merges":[]}')["merges"] == []


async def test_format_retry_is_bounded_charged_and_does_not_cache_failure(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))

    class SequenceProvider:
        def __init__(self) -> None:
            self.prompts: list[str] = []
            self.always_bad = False

        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            self.prompts.append(prompt)
            raw = (
                {"claims": [{}]} if self.always_bad or len(self.prompts) == 1 else compact_payload()
            )
            return LLMGeneration(content=json.dumps(raw), input_tokens=200, output_tokens=100)

    provider = SequenceProvider()
    runner = construction.runner
    runner.provider = provider
    result = await runner.request(identifier, "retry", "extract", "p", {})
    assert len(result["claims"]) == 1 and len(provider.prompts) == 2
    assert provider.prompts[1].count("FORMAT CORRECTION:") == 1
    assert runner.store.status(identifier)["accounted_tokens"] == 600
    provider.always_bad = True
    before = len(provider.prompts)
    with pytest.raises(CampaignPaused, match="retry limit"):
        await runner.request(identifier, "all-bad", "extract", "p", {})
    assert len(provider.prompts) - before == runner.config.max_attempts
    assert runner.store.task(identifier, "all-bad")["status"] == "failed"
    assert runner.store.status(identifier)["accounted_tokens"] == 1200
    assert not runner.store.claims({"p": "v"})


async def test_reselecting_paper_reuses_verified_windows_without_duplicate_facts(
    tmp_path: Path,
) -> None:
    construction, papers, provider = setup(tmp_path)
    for number in range(2):
        identifier = construction.create(construction.plan(papers, ConstructionOptions()))
        construction.prepare_sample(identifier, "")
        await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
        draft = construction.get(identifier)
        draft.update(approved=True, phase="building")
        construction.save(identifier, draft)
        await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=False)
        assert construction.detail(identifier)["phase"] == "completed"
        assert len(construction.runner.store.claims({"p": "v"})) == 1
        assert provider.calls == 3 + number


async def test_mixed_model_output_reaches_approval_without_extra_calls(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)

    class MixedProvider:
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            result = await provider.generate_with_usage(prompt, temperature=temperature)
            body = json.loads(result.content)
            if "Extract source-grounded" in prompt:
                body["claims"] += [{"relation": "UNKNOWN"}, None]
            elif "Review each candidate" in prompt:
                body["decisions"] += [{"claim_id": [], "supported": True}]
            return replace(result, content=json.dumps(body))

    construction.runner.provider = MixedProvider()
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    detail = construction.detail(identifier)
    assert detail["phase"] == "review" and detail["samples"][0]["claims"]
    assert provider.calls == 3 and detail["budget"]["accounted_tokens"] == 900
    with construction.runner.store.connect() as db:
        rows = db.execute(
            "SELECT phase,result FROM tasks WHERE campaign=?", (identifier,)
        ).fetchall()
    rejected = {row[0]: json.loads(row[1]).get("format_rejected", 0) for row in rows}
    assert rejected["extract"] == 2 and rejected["review"] == 1
    assert not construction.runner.store.claims({"p": "v"})


async def test_failed_normalization_preserves_old_paper_and_resumes(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    store = construction.runner.store
    for number in range(2):
        options = ConstructionOptions(focus="" if number == 0 else "Focus on model usage")
        identifier = construction.create(construction.plan(papers, options))
        construction.prepare_sample(identifier, "")
        await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
        draft = construction.get(identifier)
        draft.update(approved=True, phase="building")
        construction.save(identifier, draft)
        if number:
            before = store.claims({"p": "v"})
            revision = store.revision()

            class BrokenNormalization:
                async def generate_with_usage(
                    self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
                ) -> LLMGeneration:
                    result = await provider.generate_with_usage(prompt, temperature=temperature)
                    return replace(result, content='{"merges":[null]}')

            construction.runner.provider = BrokenNormalization()
        await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=False)
        if number == 0:
            # 加入有原库身份的近名模型，触发下一次正式构建的归一阶段。
            with store.connect() as db:
                db.execute("INSERT INTO entities VALUES('near-beta','Model','Beta 2','[]')")
        else:
            assert construction.detail(identifier)["phase"] == "completed_with_errors"
            assert store.claims({"p": "v"}) == before and store.revision() == revision
            assert construction.detail(identifier)["budget"]["reserved_tokens"] == 0
            construction.runner.provider = provider
            calls = provider.calls
            await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=False)
            assert construction.detail(identifier)["phase"] == "completed"
            assert provider.calls == calls + 1
            assert store.claims({"p": "v"})[0].recipe != before[0].recipe


async def test_deferred_normalization_keeps_source_quotes_and_waits_for_publication(
    tmp_path: Path,
) -> None:
    from kg_crag.knowledge.models import materialize

    construction, papers, _ = setup(tmp_path)
    store = construction.runner.store
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    window, response = source()
    claims, _ = materialize(window, response, model="mock", recipe="q", min_confidence=0.75)
    with store.connect() as db:
        db.execute("INSERT INTO entities VALUES('other-model','Model','GPT-4','[]')")

    class AliasProvider:
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            payload = json.loads(prompt.split("SOURCE JSON:\n")[1])
            pair = payload["pairs"][0]
            assert pair["source_quotes"] and pair["left"]["name"] == "GPT-4"
            return LLMGeneration(
                content=json.dumps(
                    {
                        "merges": [
                            {
                                "source": pair["source"],
                                "target": pair["target"],
                                "same": True,
                                "basis": "Matching source-grounded identity",
                            }
                        ]
                    }
                ),
                input_tokens=200,
                output_tokens=100,
            )

    construction.runner.provider = AliasProvider()
    merges = await construction.runner.resolve(identifier, "paper", claims, apply=False)
    assert len(merges) == 1
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM merges").fetchone()[0] == 0
    store.publish("paper", "v1", "Alpha", {}, [window], claims)
    for left, right, basis, task in merges:
        store.merge_entities(left, right, basis, campaign=identifier, task=task)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM merges").fetchone()[0] == 1


async def test_extra_pass_candidates_are_reviewed_in_resumable_batches(tmp_path: Path) -> None:
    from kg_crag.knowledge.models import materialize

    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions(extra_passes=1)))
    window, response = source()
    claims, _ = materialize(window, response, model="mock", recipe="q", min_confidence=0.75)
    size = construction.runner.config.max_facts_per_window
    candidates = [claims[0].model_copy(update={"claim_id": f"fact-{i}"}) for i in range(size + 1)]
    reviewed = await construction._review(identifier, window, candidates, "q")
    assert len(reviewed) == size + 1 and all(c.verified for c in reviewed)
    assert provider.calls == 2
    assert await construction._review(identifier, window, candidates, "q") == reviewed
    assert provider.calls == 2


async def test_old_incomplete_done_review_can_be_retried_without_inventing_flags(
    tmp_path: Path,
) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    runner = construction.runner
    runner.store.add_task(identifier, "old-done", "review", "p")
    call = runner.store.reserve(identifier, "old-done", "review", 2000)
    runner.store.settle(call, 200, 100)
    runner.store.finish_task(
        identifier,
        "old-done",
        result={
            "decisions": [{"claim_id": "c1", "supported": True}],
        },
    )
    runner.retry_failed = True
    result = await runner.request(
        identifier,
        "old-done",
        "review",
        "p",
        {
            "claims": [{"claim_id": "c1", **source()[1].claims[0].model_dump()}],
        },
    )
    assert all(
        result["decisions"][0][key] is True
        for key in [
            "supported",
            "identifiable",
            "types_correct",
            "direction_correct",
        ]
    )
    assert provider.calls == 1 and runner.store.status(identifier)["accounted_tokens"] == 600

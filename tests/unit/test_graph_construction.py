"""可预审图谱构建使用临时数据库与可控模型，不消费真实API。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_knowledge_campaign import prepare

from kg_crag.knowledge.builds import BuildConfig, UserGraphBuilder
from kg_crag.knowledge.construction import GraphConstruction
from kg_crag.knowledge.construction_plan import ConstructionOptions
from kg_crag.knowledge.quality import GraphContract, reviewed_claims
from kg_crag.providers.base import LLMGeneration

CONTRACT = {
    "entities": [
        {"kind": "Paper", "description": "The source research work and its described setup"},
        {"kind": "Method", "description": "A source-defined scientific method"},
        {"kind": "Model", "description": "A concrete computational model"},
    ],
    "relations": [
        {
            "relation": "USES_MODEL",
            "description": "A method explicitly uses a model",
            "sources": ["Paper", "Method"],
            "targets": ["Model"],
        }
    ],
}


class ReviewedProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.reject = False
        self.bad_schema = False
        self.on_call: Any = None

    async def generate_with_usage(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> LLMGeneration:
        self.calls += 1
        payload = json.loads(prompt.split("SOURCE JSON:\n")[1])
        if "Propose a compact" in prompt:
            result = json.loads(json.dumps(CONTRACT))
            if self.bad_schema:
                result["relations"][0]["targets"] = ["Method"]
        elif "Extract source-grounded" in prompt:
            result = {
                "claims": [
                    {
                        "subject": {"name": "Alpha", "kind": "Method"},
                        "relation": "USES_MODEL",
                        "object": {"name": "Beta", "kind": "Model"},
                        "quote": "Alpha uses Beta to retrieve scientific documents.",
                        "qualifiers": {},
                        "confidence": 0.99,
                    }
                ]
            }
        elif "Review each candidate" in prompt:
            result = {
                "decisions": [
                    {
                        "claim_id": c["claim_id"],
                        "supported": not self.reject,
                        "identifiable": True,
                        "types_correct": True,
                        "direction_correct": True,
                    }
                    for c in payload["claims"]
                ]
            }
        else:
            result = {"merges": []}
        if self.on_call:
            self.on_call()
        return LLMGeneration(content=json.dumps(result), input_tokens=200, output_tokens=100)


def setup(tmp_path: Path) -> tuple[GraphConstruction, Any, ReviewedProvider]:
    runner, _manifest, papers, _provider = prepare(tmp_path)
    provider = ReviewedProvider()
    runner.provider = provider
    return (
        GraphConstruction(UserGraphBuilder(runner, BuildConfig(sample_windows=2))),
        papers,
        provider,
    )


def test_schema_roles_and_source_window_plan_are_general(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    plan = construction.plan(papers, ConstructionOptions(windows_per_paper=1))
    assert plan["windows"] == 1 and provider.calls == 0
    assert plan["estimate"]["low"] < plan["estimate"]["high"] < 2000000
    assert plan["hard_limit"] == 2000000
    with pytest.raises(ValueError):
        construction.plan(papers, ConstructionOptions(paper_ids=["not-indexed"]))
    with pytest.raises(ValueError):
        construction.plan(papers, ConstructionOptions(paper_limits={"unknown": 2}))
    with pytest.raises(ValueError):
        ConstructionOptions(sections=[])
    invalid = json.loads(json.dumps(CONTRACT))
    invalid["relations"][0]["targets"] = ["Method"]
    with pytest.raises(ValueError):
        GraphContract.model_validate(invalid)
    changed = construction.plan(papers, ConstructionOptions(focus="Focus on evaluation"))
    assert changed["preview_id"] != plan["preview_id"]


async def test_sample_is_not_published_and_approved_sample_is_reused(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    detail = construction.detail(identifier)
    assert detail["phase"] == "review" and detail["samples"][0]["claims"]
    assert not construction.runner.store.claims({"p": "v"}) and provider.calls == 3
    with pytest.raises(ValueError):
        # 未通过人工确认，不应发布试抽取。
        construction.prepare_sample("missing", "")
    draft = construction.get(identifier)
    draft.update(approved=True, phase="building")
    construction.save(identifier, draft)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=False)
    assert construction.detail(identifier)["phase"] == "completed"
    assert len(construction.runner.store.claims({"p": "v"})) == 1 and provider.calls == 3
    assert construction.runner.store.status(identifier)["accounted_tokens"] == 900
    with construction.runner.store.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM metadata_edges WHERE relation='AUTHORED_BY'"
        ).fetchone()
    with pytest.raises(ValueError):
        construction.prepare_sample(identifier, "change rules after approval")


async def test_feedback_and_failed_reviews_never_reuse_old_approval(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    before = construction.detail(identifier)["budget"]["accounted_tokens"]
    provider.reject = True
    construction.prepare_sample(identifier, "Require more specific entities")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    detail = construction.detail(identifier)
    assert detail["revision"] == 2 and detail["phase"] == "review" and not detail["can_approve"]
    assert not detail["approved"] and not detail["samples"][0]["claims"]
    assert detail["budget"]["accounted_tokens"] > before
    assert not construction.runner.store.claims({"p": "v"})


async def test_stop_resume_source_change_and_reset_keep_costs(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    provider.on_call = lambda: construction.runner.store.stop(identifier)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert construction.detail(identifier)["phase"] == "paused" and provider.calls == 1
    provider.on_call = None
    construction.runner.store.stop(identifier, False)
    construction.prepare_sample(identifier, None)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert provider.calls == 3 and construction.detail(identifier)["phase"] == "review"
    with pytest.raises(ValueError):
        construction._windows(identifier, papers, lambda: {})
    usage = construction.runner.store.status(identifier)["accounted_tokens"]
    construction.runner.store.lease("knowledge-build", identifier, 60)
    with pytest.raises(ValueError):
        construction.runner.store.reset_graph()
    construction.runner.store.release("knowledge-build", identifier)
    construction.runner.store.reset_graph()
    assert construction.repo.public(identifier)["state"] == "reset"
    with pytest.raises(ValueError):
        construction.detail(identifier)
    with pytest.raises(ValueError):
        construction.runner.store.assert_campaign_current(identifier)
    assert construction.runner.store.status(identifier)["accounted_tokens"] == usage


async def test_budget_and_invalid_schema_pause_without_publishing(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.runner.store.reserve(identifier, "spent", "extract", 1999900)
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert provider.calls == 0 and "上限" in construction.detail(identifier)["error"]
    second = construction.create(construction.plan(papers, ConstructionOptions()))
    provider.bad_schema = True
    construction.prepare_sample(second, "")
    await construction.execute(second, papers, lambda: {"p": "v"}, sample=True)
    assert provider.calls == 2 and construction.detail(second)["schema"] is None
    assert "抽取规则" in construction.detail(second)["error"]
    assert not construction.runner.store.claims({"p": "v"})


def test_source_coverage_and_length_controls_do_not_change_index(tmp_path: Path) -> None:
    construction, papers, _provider = setup(tmp_path)
    chunk = papers[0].chunks[0]
    more = chunk.model_copy(
        update={
            "chunk_id": "extra",
            "section": "Appendix",
            "ordinal": 2,
            "text": "Additional details about component interfaces and deployment constraints. "
            * 8,
        }
    )
    paper = replace(papers[0], chunks=(chunk, more))
    base = construction.plan([paper], ConstructionOptions(windows_per_paper=None))
    all_text = construction.plan(
        [paper], ConstructionOptions(windows_per_paper=None, include_appendix=True)
    )
    assert base["windows"] == 1 and all_text["windows"] == 2
    assert paper.processing_version == papers[0].processing_version and chunk.chunk_id == "c"


def test_semantic_review_requires_all_judgments() -> None:
    # 空候选、缺失判定和未知ID不能成为已核查关系。
    assert reviewed_claims([], {"decisions": [{"claim_id": "unknown", "supported": True}]}) == []


async def test_schema_dangling_types_are_narrowed_and_paid_response_recovered(
    tmp_path: Path,
) -> None:
    from kg_crag.knowledge.quality import normalize_contract

    construction, papers, provider = setup(tmp_path)
    raw = json.loads(json.dumps(CONTRACT))
    raw["relations"][0]["sources"].append("Experiment")
    raw["relations"].append(
        {
            "relation": "HAS_PROPERTY",
            "description": "Source supported attribute",
            "sources": ["Method"],
            "targets": ["Property"],
        }
    )
    valid = normalize_contract(raw)
    assert len(valid.relations) == 1 and valid.relations[0].sources == ["Paper", "Method"]
    invalid = json.loads(json.dumps(raw))
    invalid["relations"][0]["targets"] = ["Method"]
    with pytest.raises(ValueError):
        normalize_contract(invalid)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    store = construction.runner.store
    store.add_task(identifier, "schema-old", "schema", "")
    call = store.reserve(identifier, "schema-old", "schema", 2000)
    store.settle(call, 200, 100)
    store.finish_task(
        identifier, "schema-old", result={"response": json.dumps(raw)}, error="dangling"
    )
    result = await construction.runner.request(identifier, "schema-old", "schema", "", {})
    assert len(result["relations"]) == 1 and provider.calls == 0
    assert store.status(identifier)["accounted_tokens"] == 300


async def test_runtime_reset_never_loads_legacy_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kg_crag.application.live import _build_graph_tool
    from kg_crag.graph.config import load_graph_config
    from kg_crag.knowledge.store import KnowledgeStore

    _, papers, _ = setup(tmp_path)
    store = KnowledgeStore(tmp_path / "data/workbench/knowledge-v2.sqlite3")
    store.reset_graph()
    config = load_graph_config(Path("configs/retrieval.yaml"))
    monkeypatch.setattr("kg_crag.graph.config.load_graph_config", lambda _: config)
    monkeypatch.setattr("kg_crag.application.live.indexed_paper_versions", lambda _: {"p": "v"})
    monkeypatch.setattr("kg_crag.indexing.processed.discover_processed", lambda *a, **k: papers)

    def legacy_must_not_load(*args: object, **kwargs: object) -> None:
        raise AssertionError("legacy graph loaded after reset")

    monkeypatch.setattr("kg_crag.graph.cached.load_cached_graph", legacy_must_not_load)
    tool, version = await _build_graph_tool(tmp_path, tmp_path / "index.sqlite3")
    assert tool is not None and version and not tool.facts


def test_defined_generic_concepts_and_distinct_relations_remain_valid(tmp_path: Path) -> None:
    from kg_crag.knowledge.models import ClaimResponse, materialize
    from kg_crag.knowledge.windows import select_windows

    construction, papers, _ = setup(tmp_path)
    text = "Alpha uses a routing stage. Alpha addresses document retrieval. " * 5
    chunk = papers[0].chunks[0].model_copy(update={"text": text})
    paper = replace(papers[0], chunks=(chunk,))
    window = select_windows(paper, construction.runner.config, 1)[0]
    contract = GraphContract.model_validate(
        {
            "entities": [
                {"kind": k, "description": "An explicitly source-defined scientific concept"}
                for k in ["Method", "Component", "Task"]
            ],
            "relations": [
                {
                    "relation": "USES_COMPONENT",
                    "description": "Uses a defined workflow stage",
                    "sources": ["Method"],
                    "targets": ["Component"],
                },
                {
                    "relation": "ADDRESSES_TASK",
                    "description": "Explicitly addresses a task",
                    "sources": ["Method"],
                    "targets": ["Task"],
                },
            ],
        }
    )
    response = ClaimResponse.model_validate(
        {
            "claims": [
                {
                    "subject": {"name": "Alpha", "kind": "Method"},
                    "relation": r,
                    "object": {"name": name, "kind": kind},
                    "quote": quote,
                    "confidence": 0.99,
                }
                for r, name, kind, quote in [
                    ("USES_COMPONENT", "routing stage", "Component", "Alpha uses a routing stage."),
                    (
                        "ADDRESSES_TASK",
                        "document retrieval",
                        "Task",
                        "Alpha addresses document retrieval.",
                    ),
                ]
            ]
        }
    )
    claims, _ = materialize(window, response, model="mock", recipe="q", min_confidence=0.75)
    assert len(claims) == 2 and all(contract.accepts(c) for c in claims)
    decisions = [
        {
            "claim_id": c.claim_id,
            "supported": True,
            "identifiable": True,
            "types_correct": True,
            "direction_correct": True,
        }
        for c in claims
    ]
    assert len(reviewed_claims(claims, {"decisions": decisions})) == 2
    assert len(reviewed_claims(claims, {"decisions": [*decisions, decisions[0]]})) == 1
    assert reviewed_claims(claims, {"decisions": [{"claim_id": []}]}) == []
    decisions[1].pop("direction_correct")
    assert len(reviewed_claims(claims, {"decisions": decisions})) == 1


async def test_failed_numeric_response_recovers_locally_with_original_charge(
    tmp_path: Path,
) -> None:
    from kg_crag.knowledge.models import parse_claim_response

    construction, papers, provider = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    claim = {
        "subject": {"name": "Alpha", "kind": "Method"},
        "relation": "USES_MODEL",
        "object": {"name": "Beta", "kind": "Model"},
        "quote": "Alpha uses Beta to retrieve scientific documents.",
        "qualifiers": {"value": 100, "enabled": True},
        "confidence": 0.99,
    }
    parsed = parse_claim_response({"claims": [claim]})
    assert parsed.claims[0].qualifiers == {"value": "100", "enabled": "true"}
    with pytest.raises(ValueError):
        parse_claim_response({"claims": [{**claim, "qualifiers": {"value": [100]}}]})
    store = construction.runner.store
    store.add_task(identifier, "old", "extract", "p")
    call = store.reserve(identifier, "old", "extract", 5000)
    assert store.status(identifier)["reserved_tokens"] == 5000
    store.settle(call, 200, 100)
    store.finish_task(
        identifier, "old", result={"response": json.dumps({"claims": [claim]})}, error="old format"
    )
    result = await construction.runner.request(identifier, "old", "extract", "p", {})
    assert result["claims"][0]["qualifiers"]["value"] == "100" and provider.calls == 0
    status = store.status(identifier)
    assert status["settled_tokens"] == 300 and status["reserved_tokens"] == 0
    assert status["accounted_tokens"] == 300


async def test_interrupted_sampling_is_resumable_after_restart(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    construction._state(identifier, "running")
    assert construction.detail(identifier)["phase"] == "paused"
    assert construction.detail(identifier)["budget"]["running"] is False

"""查询规划的缺口反馈、失败计费和取消回归。"""

import asyncio
import json

import pytest

from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.requirements import analyze_question
from kg_crag.models import BudgetLedger, BudgetLimit, Evidence, EvidenceSourceType
from kg_crag.providers import MockLLMProvider
from kg_crag.retrieval.planning import QueryPlanner, QueryPlanningConfig


@pytest.mark.asyncio
async def test_query_plan_keeps_question_and_supplies_gap_feedback() -> None:
    raw = json.dumps(
        {
            "dense": "Compare A and B experimental conclusions",
            "sparse": "A B experiments conclusions",
            "web": "A B evaluation conclusions",
        }
    )
    llm = MockLLMProvider(raw)
    planner = QueryPlanner(llm, QueryPlanningConfig(), "query-prompt-v1")
    manager = BudgetManager(BudgetLedger())
    facets = analyze_question("q1", "B experimental conclusions").facets
    evidence = Evidence(
        evidence_id="a",
        source_id="a",
        source_type=EvidenceSourceType.CHUNK,
        content="A has already been retrieved",
    )
    queries, source = await planner.plan(
        "Compare A and B",
        manager,
        facets=facets,
        evidence=[evidence],
        previous=["A experiments"],
    )
    assert source == "model"
    assert queries.sparse == "A B experiments conclusions"
    payload = json.loads(llm.calls[0]["prompt"])
    assert payload["question"] == "Compare A and B"
    assert payload["feedback"]["missing_requirements"][0]["description"] == facets[0].description
    assert payload["feedback"]["retrieved_excerpts"] == [evidence.content]
    assert payload["feedback"]["previous_queries"] == ["A experiments"]
    assert manager.ledger.used.llm_calls == 1
    assert manager.ledger.reserved.llm_calls == 0


@pytest.mark.asyncio
async def test_invalid_plan_is_charged_once_and_focuses_fallback() -> None:
    llm = MockLLMProvider('{"dense": " "}')
    manager = BudgetManager(BudgetLedger())
    planner = QueryPlanner(llm, QueryPlanningConfig(), "query-prompt-v1")
    facets = analyze_question("q1", "missing experiment results").facets
    queries, source = await planner.plan("original question", manager, facets=facets)
    assert source == "failure_fallback"
    assert "experiment" in queries.dense
    assert manager.ledger.used.llm_calls == 1
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_exhausted_budget_does_not_call_model() -> None:
    llm = MockLLMProvider("{}")
    manager = BudgetManager(BudgetLedger(limit=BudgetLimit(llm_calls=0)))
    queries, source = await QueryPlanner(llm, QueryPlanningConfig(), "prompt").plan(
        "original", manager
    )
    assert source == "budget_fallback"
    assert queries.dense == "original"
    assert llm.calls == []


@pytest.mark.asyncio
async def test_fallback_preserves_constraints_at_end_of_long_question() -> None:
    question = "background " * 80 + "exclude A and compare B with C"
    manager = BudgetManager(BudgetLedger(limit=BudgetLimit(llm_calls=0)))
    queries, _ = await QueryPlanner(MockLLMProvider("{}"), QueryPlanningConfig(), "prompt").plan(
        question, manager
    )
    assert queries.dense == question
    assert queries.dense.endswith("exclude A and compare B with C")


@pytest.mark.asyncio
async def test_duplicate_plan_uses_gap_fallback() -> None:
    llm = MockLLMProvider(json.dumps({"dense": "old", "sparse": "old", "web": "old"}))
    queries, source = await QueryPlanner(llm, QueryPlanningConfig(), "prompt").plan(
        "question",
        BudgetManager(BudgetLedger()),
        facets=analyze_question("q1", "missing results").facets,
        previous=["old"],
    )
    assert source == "model"
    assert queries.dense != "old"
    assert "results" in queries.dense


class _CancelledProvider:
    async def generate(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> str:
        raise asyncio.CancelledError


class _SlowProvider:
    async def generate(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> str:
        await asyncio.sleep(1)
        raise AssertionError("timeout should cancel the provider")


@pytest.mark.asyncio
async def test_timeout_falls_back_and_charges_attempt() -> None:
    manager = BudgetManager(BudgetLedger())
    queries, source = await QueryPlanner(
        _SlowProvider(), QueryPlanningConfig(timeout_seconds=0.001), "prompt"
    ).plan("question", manager)
    assert queries.dense == "question"
    assert source == "failure_fallback"
    assert manager.ledger.used.llm_calls == 1


@pytest.mark.asyncio
async def test_cancellation_propagates() -> None:
    with pytest.raises(asyncio.CancelledError):
        await QueryPlanner(_CancelledProvider(), QueryPlanningConfig(), "prompt").plan(
            "question", BudgetManager(BudgetLedger())
        )


@pytest.mark.asyncio
async def test_bounded_feedback_keeps_gap_and_latest_query_instead_of_dropping_them() -> None:
    llm = MockLLMProvider('{"dense":"A conclusions","sparse":"A conclusion","web":"A conclusions"}')
    await QueryPlanner(llm, QueryPlanningConfig(max_input_chars=2000), "prompt").plan(
        "A conclusions",
        BudgetManager(BudgetLedger()),
        evidence=[
            Evidence(
                evidence_id=f"e{i}",
                source_id=f"c{i}",
                source_type=EvidenceSourceType.CHUNK,
                content="text " * 100,
            )
            for i in range(6)
        ],
        previous=[f"query {i} " + "words " * 60 for i in range(8)],
        gap_reasons=["Still missing the conclusion " * 5],
    )
    payload = json.loads(llm.calls[0]["prompt"])
    assert payload["feedback"]["gap_reasons"]
    assert payload["feedback"]["retrieved_excerpts"]
    assert payload["feedback"]["previous_queries"][-1].startswith("query 7")
    assert len(llm.calls[0]["prompt"]) <= 2000


async def test_oversized_single_feedback_entries_share_space_without_losing_types() -> None:
    llm = MockLLMProvider(
        '{"dense":"topic results","sparse":"topic results","web":"topic results"}'
    )
    question = "topic results with an explicit final constraint"
    await QueryPlanner(llm, QueryPlanningConfig(max_input_chars=2000), "prompt").plan(
        question,
        BudgetManager(BudgetLedger()),
        facets=analyze_question("q1", "topic missing results").facets,
        evidence=[
            Evidence(
                evidence_id="e1",
                source_id="c1",
                source_type=EvidenceSourceType.CHUNK,
                content="topic source " * 100,
            )
        ],
        previous=["old query " * 2000 + "latest ending"],
        gap_reasons=["missing result " * 2000 + "reason ending"],
    )
    assert len(llm.calls) == 1
    payload = json.loads(llm.calls[0]["prompt"])
    assert len(llm.calls[0]["prompt"]) <= 2000
    assert payload["question"] == question
    assert all(
        payload["feedback"][field]
        for field in (
            "missing_requirements",
            "retrieved_excerpts",
            "previous_queries",
            "gap_reasons",
        )
    )
    assert payload["feedback"]["previous_queries"][-1].endswith("latest ending")
    assert payload["feedback"]["gap_reasons"][0].endswith("reason ending")


async def test_cropped_source_does_not_authorize_term_or_graph_entity() -> None:
    llm = MockLLMProvider(
        '{"dense":"topic SOP","sparse":"topic SOP","web":"topic SOP","graph_entities":["SOP"]}'
    )
    evidence = [
        Evidence(
            evidence_id=f"e{i}",
            source_id=f"c{i}",
            source_type=EvidenceSourceType.CHUNK,
            content=text,
        )
        for i, text in enumerate(("topic source " * 60, "SOP describes a procedure"))
    ]
    queries, _ = await QueryPlanner(llm, QueryPlanningConfig(max_input_chars=2000), "prompt").plan(
        "topic",
        BudgetManager(BudgetLedger()),
        evidence=evidence,
        previous=["previous " * 2000],
        gap_reasons=["missing " * 2000],
    )
    payload = json.loads(llm.calls[0]["prompt"])
    assert "SOP" not in " ".join(payload["feedback"]["retrieved_excerpts"])
    assert queries.dense == "topic" and not queries.graph_entities


async def test_visible_source_terms_allowed_but_composite_entity_not_shortened() -> None:
    raw = (
        '{"dense":"GAIA-RAG uses SOP","sparse":"GAIA-RAG SOP",'
        '"web":"GAIA-RAG SOP","graph_entities":["GAIA","GAIA-RAG"]}'
    )
    evidence = Evidence(
        evidence_id="e1",
        source_id="c1",
        source_type=EvidenceSourceType.CHUNK,
        content="SOP is mentioned by this source",
    )
    queries, _ = await QueryPlanner(MockLLMProvider(raw), QueryPlanningConfig(), "prompt").plan(
        "GAIA-RAG mechanism",
        BudgetManager(BudgetLedger()),
        evidence=[evidence],
    )
    assert queries.dense == "GAIA-RAG uses SOP"
    assert queries.graph_entities == ["GAIA-RAG"]


async def test_question_that_fills_input_capacity_uses_intact_fallback_without_model() -> None:
    question = "x" * 1980 + " final condition"
    llm = MockLLMProvider("invalid")
    queries, source = await QueryPlanner(
        llm, QueryPlanningConfig(max_input_chars=2000), "prompt"
    ).plan(
        question,
        BudgetManager(BudgetLedger()),
        previous=["previous query"],
        gap_reasons=["missing"],
    )
    assert queries.dense == question and source == "fallback"
    assert not llm.calls

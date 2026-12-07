"""验证证据经过整理、去重和模型容量裁剪后仍保留各侧真实证明。"""

import json
from dataclasses import replace
from pathlib import Path

from tests.unit.test_atomic_gap_retrieval import evidence, task
from tests.unit.test_corrective_workflow import _deps, _state

from kg_crag.application.research import ResearchAssistant
from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.models import BudgetLedger, Evidence, EvidenceSourceType, StopReason
from kg_crag.models.ingestion import BoundingBox, PageStructure
from kg_crag.models.research import ResearchConfig, SemanticAssessmentConfig
from kg_crag.providers import MockLLMProvider
from kg_crag.retrieval.context_windows import query_windows
from kg_crag.retrieval.planning import QueryPlanner, QueryPlanningConfig
from kg_crag.retrieval.selection import graph_quote, ordered_sources
from kg_crag.retrieval.tasks import task_requirements
from kg_crag.workflow.corrective import run_corrective_workflow


def graph_source(name: str) -> Evidence:
    quote = f"{name} uses ModelOne in its experiments."
    return evidence(name).model_copy(
        update={
            "source_type": EvidenceSourceType.GRAPH,
            "content": (f"{name} background discussion. " * 100)
            + quote
            + (" Other context." * 100),
            "metadata": {
                "title": name,
                "support_quote": quote,
                "path_id": name,
                "graph_version": "v1",
                "graph_operation": "group",
            },
        }
    )


async def test_graph_proofs_survive_deduplication_tables_and_assessment_limit(
    tmp_path: Path,
) -> None:
    class WithTables(ResearchAssistant):
        def collect_tables(
            self, sources: list[Evidence]
        ) -> dict[str, tuple[Evidence, PageStructure]]:
            return {
                f"table-{i}": (
                    sources[0],
                    PageStructure(
                        kind="table",
                        columns=["Item", "Score"],
                        rows=[["Unrelated", "1"]],
                        bbox=BoundingBox(x0=0, y0=0, x1=100, y1=100),
                    ),
                )
                for i in range(4)
            }

    graphs = [graph_source("Orion"), graph_source("Lyra")]
    raw = [
        g.model_copy(
            update={
                "evidence_id": "raw-" + g.source_id,
                "source_type": EvidenceSourceType.CHUNK,
                "metadata": {},
            }
        )
        for g in graphs
    ]
    assistant = WithTables(
        MockLLMProvider("must not call"),
        ResearchConfig(max_sources=4, simple_max_sources=4, source_window_chars=500),
        "prompt",
        [],
        tmp_path,
    )
    inputs = [raw[0], graphs[0], raw[1], graphs[1]]
    expanded = assistant.expand_sources(inputs)
    assert len(expanded) == 2 and all(graph_quote(e) for e in expanded)
    assert all(e.source_type is EvidenceSourceType.GRAPH for e in expanded)
    refined = await assistant.refine("Orion and Lyra models", inputs)
    assert sum(bool(e.metadata.get("original_table")) for e in refined.evidence) == 4
    facets = task_requirements("q", [task("Orion"), task("Lyra")])

    class VerifyInputs:
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            payload = json.loads(prompt)
            sources = payload["evidence"]
            assert len(sources) == 2
            assert {e["title"] for e in sources} == {"Orion", "Lyra"}
            assert all(f"{e['title']} uses ModelOne" in e["text"] for e in sources)
            return json.dumps(
                {
                    "sufficient_facet_ids": [f.facet_id for f in facets],
                    "supports": [
                        {
                            "facet_id": f.facet_id,
                            "evidence_id": e["evidence_id"],
                            "subject_match": "direct",
                            "strength": 0.9,
                            "reason": "Explicit source",
                        }
                        for f, e in zip(facets, sources, strict=True)
                    ],
                }
            )

    result = await SemanticEvidenceAssessor(
        VerifyInputs(),
        SemanticAssessmentConfig(max_sources=2, max_input_chars=4000, source_window_chars=500),
        "prompt",
    ).assess("Orion and Lyra models", facets, refined.evidence)
    assert sum(e.matched for e in result.matrix.entries) == 2
    assert result.details["model_calls"] == 1


def test_window_keeps_real_anchor_and_does_not_invent_invalid_one() -> None:
    text = "Overview material. " * 100 + "Lyra uses\nModelOne." + " More material." * 100
    window = query_windows(text, "Lyra overview", 200, anchor="Lyra uses ModelOne.")
    assert "Lyra uses\nModelOne." in window and window in text and len(window) <= 200
    invalid = query_windows(text, "Lyra overview", 200, anchor="Nonexistent quoted fact")
    assert "Nonexistent quoted fact" not in invalid and len(invalid) <= 200


def test_source_rotation_and_graph_priority_require_actual_relation_proof() -> None:
    originals = [
        evidence("A").model_copy(update={"paper_id": "same", "evidence_id": f"a{i}"})
        for i in range(4)
    ]
    other = evidence("B")
    assert [e.paper_id for e in ordered_sources([*originals, other])[:2]] == ["same", "B"]
    graph = graph_source("Orion")
    assert ordered_sources([other, graph])[0] == graph
    for metadata in [
        {**graph.metadata, "support_quote": "Invented"},
        {**graph.metadata, "graph_operation": "related"},
    ]:
        assert ordered_sources([other, graph.model_copy(update={"metadata": metadata})])[0] == other


async def test_stale_single_task_uses_adjusted_channel_queries() -> None:
    old = task("Lyra")
    raw = {
        "dense": "Lyra models experimental setup",
        "sparse": "Lyra model experiments",
        "web": "Lyra model experiments",
        "tasks": [old.model_dump()],
    }
    planner = QueryPlanner(MockLLMProvider(json.dumps(raw)), QueryPlanningConfig(), "prompt")
    queries, _ = await planner.plan(
        "Orion and Lyra models",
        BudgetManager(BudgetLedger()),
        facets=task_requirements("q", [old]),
        previous=["Lyra models"],
    )
    assert queries.tasks[0].dense == raw["dense"]
    assert queries.tasks[0].sparse == raw["sparse"]


async def test_empty_correction_does_not_reassess_unchanged_sources() -> None:
    llm = MockLLMProvider('{"sufficient_facet_ids":[],"supports":[]}')
    deps = replace(
        _deps((evidence("Orion"),), []),
        semantic_assessor=SemanticEvidenceAssessor(llm, SemanticAssessmentConfig(), "prompt"),
    )
    initial = _state().model_copy(
        update={"question": "Lyra models", "facets": task_requirements("q", [task("Lyra")])}
    )
    result = await run_corrective_workflow(initial, deps)
    assert result.stop.reason is StopReason.INTERNAL_KNOWLEDGE_MISSING
    assert len(llm.calls) == 1 and len(result.state.action_history) == 1


async def test_rewritten_answer_uses_first_available_semantic_check() -> None:
    from tests.unit.test_grounded_answer_workflow import (
        QueueLLM,
        StubCritic,
        _answer_json,
        _correction,
        _evidence,
    )
    from tests.unit.test_grounded_answer_workflow import _deps as answer_deps

    from kg_crag.answering.config import GroundedAnswerConfig
    from kg_crag.models import AnswerFinding
    from kg_crag.workflow.answer import run_grounded_answer_workflow

    class Accept(StubCritic):
        async def evaluate(self, **values: object) -> list[AnswerFinding]:
            self.calls += 1
            return []

    critic = Accept()
    llm = QueueLLM([_answer_json("Insufficient evidence to answer."), _answer_json()])
    result = await run_grounded_answer_workflow(
        _correction(StopReason.SUFFICIENT, evidence=[_evidence()]),
        answer_deps(llm, critic=critic, config=GroundedAnswerConfig(enabled=True)),
    )
    assert result.stop_reason.value == "accepted"
    assert len(llm.calls) == 2 and critic.calls == 1
    assert result.evaluation is not None and result.evaluation.critic_used

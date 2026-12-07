"""跨对象需求、局部证据、补查补齐与集合语义的离线回归。"""

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from tests.unit.test_corrective_workflow import _deps, _state
from tests.unit.test_knowledge_store import source
from tests.unit.test_live_application import _StaticHybrid, _UnusedEmbedding

from kg_crag.answering.config import GroundedAnswerConfig
from kg_crag.answering.prompt import load_structured_prompt
from kg_crag.application.live import LiveQueryRuntime
from kg_crag.correction.actions import action_catalog, build_action_request
from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.config import CorrectiveWorkflowConfig
from kg_crag.correction.coverage import PermissiveInternalVerifier
from kg_crag.correction.executor import ActionExecutor, CompoundTool
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import KnowledgeConfig, materialize
from kg_crag.knowledge.relation_sets import relation_facts
from kg_crag.knowledge.retrieval import ResearchGraphTool
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import (
    ApplicationMode,
    BudgetLedger,
    Chunk,
    CorrectionAction,
    CorrectionDecision,
    Evidence,
    EvidenceSourceType,
    Paper,
    QueryRequest,
    RuntimeIdentitySummary,
    StopReason,
)
from kg_crag.models.research import SemanticAssessmentConfig
from kg_crag.providers import MockLLMProvider
from kg_crag.retrieval.mock import MockRetriever
from kg_crag.retrieval.planning import QueryPlanner, QueryPlanningConfig, RetrievalTask
from kg_crag.retrieval.tasks import balanced_evidence, task_requirements
from kg_crag.workflow.corrective import run_corrective_workflow
from kg_crag.workflow.nodes.answer import AnswerWorkflowDependencies
from kg_crag.workflow.nodes.corrective import WorkflowDependencies, execute_node
from kg_crag.workflow.state import agent_state_from_correction, correction_state_from_agent


def task(name: str) -> RetrievalTask:
    return RetrievalTask(
        question=f"{name} models",
        question_spans=[name, "models"],
        dense=f"{name} models",
        sparse=f"{name} models",
    )


def evidence(name: str) -> Evidence:
    return Evidence(
        evidence_id=name,
        source_id=name,
        source_type=EvidenceSourceType.CHUNK,
        paper_id=name,
        content=f"{name} uses the Model.",
    )


class Assessor:
    async def generate(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> str:
        data = json.loads(prompt)
        supports, sufficient, gaps = [], [], {}
        for f in data["requirements"]:
            name = f["description"].split()[0]
            found = [e for e in data["evidence"] if e["evidence_id"] == name]
            if found:
                sufficient.append(f["facet_id"])
                supports.append(
                    {
                        "facet_id": f["facet_id"],
                        "evidence_id": name,
                        "subject_match": "direct",
                        "strength": 0.9,
                        "reason": "explicit model source",
                    }
                )
            else:
                gaps[f["facet_id"]] = f"Missing {name} model evidence"
        return json.dumps({"supports": supports, "sufficient_facet_ids": sufficient, "gaps": gaps})


async def test_runtime_executes_separate_queries_and_keeps_overall_requirement() -> None:
    class Hybrid(_StaticHybrid):
        def __init__(self) -> None:
            super().__init__([])
            self.calls: list[tuple[str, str, str]] = []

        async def retrieve(self, question: str, **queries: str) -> object:
            self.calls.append((question, queries["dense_query"], queries["sparse_query"]))
            self.evidence = [evidence(question.split()[0])]
            return await super().retrieve(question)

    class Answer:
        async def generate(self, prompt: str, **_: object) -> str:
            return json.dumps(
                {
                    "claims": [
                        {
                            "text": "Orion and Lyra use the Model.",
                            "claim_type": "synthesis",
                            "citation_ids": ["E1", "E2"],
                            "facet_ids": list(
                                dict.fromkeys(re.findall(r"facet-[a-f0-9]{16}", prompt))
                            ),
                        }
                    ],
                    "confidence": 0.9,
                }
            )

    config = CorrectiveWorkflowConfig()
    executor = ActionExecutor({}, max_candidates=20, bounds=config.actions)
    plan_llm = MockLLMProvider(
        json.dumps(
            {
                "dense": "Orion and Lyra models",
                "sparse": "Orion Lyra models",
                "web": "Orion Lyra models",
                "tasks": [task("Orion").model_dump(), task("Lyra").model_dump()],
            }
        )
    )
    hybrid = Hybrid()
    runtime = LiveQueryRuntime(
        hybrid=hybrid,  # type: ignore[arg-type]
        correction_config=config,
        correction_dependencies=WorkflowDependencies(
            config=config,
            executor=executor,
            query_planner=QueryPlanner(plan_llm, QueryPlanningConfig(), "plan"),
        ),
        answer_dependencies=AnswerWorkflowDependencies(
            config=GroundedAnswerConfig(enabled=True, critic={"enabled": False}),
            llm=Answer(),
            answer_prompt=load_structured_prompt(
                Path("prompts/grounded-answer-v3.txt"),
                placeholders={"question", "facets", "evidence_context", "constraints"},
            ),
            correction_config=config,
            action_executor=executor,
        ),
        identity=RuntimeIdentitySummary(
            corpus_snapshot="a" * 64, dense_version="d" * 64, sparse_version="e" * 64
        ),
        embedding=_UnusedEmbedding(),  # type: ignore[arg-type]
        reranker=None,
    )
    result = await runtime.run(
        QueryRequest(question="Orion and Lyra models", mode=ApplicationMode.LIVE)
    )
    assert len(plan_llm.calls) == 1
    assert hybrid.calls == [
        ("Orion models", "Orion models", "Orion models"),
        ("Lyra models", "Lyra models", "Lyra models"),
    ]
    assert len(result.correction.state.facets) == 3
    assert result.correction.state.facets[-1].description == "Orion and Lyra models"
    assert {e.evidence_id for e in result.correction.state.candidates} == {"Orion", "Lyra"}
    assert result.correction.stop.reason is StopReason.SUFFICIENT
    assert result.correction.state.budget.used.subquestions == 2


@pytest.mark.parametrize("sub_limit", [1, 3])
async def test_online_planning_keeps_bounded_decomposition_queries(sub_limit: int) -> None:
    question = "Orion and Lyra models"
    tasks = [task("Orion"), task("Lyra")]
    facets = task_requirements("q1", tasks)
    config = CorrectiveWorkflowConfig(actions={"max_subquestions": sub_limit})
    request = build_action_request(CorrectionAction.DECOMPOSE, question, facets, config.actions)
    estimate = action_catalog(config.actions)[CorrectionAction.DECOMPOSE].worst_case
    state = _state().model_copy(
        update={
            "question": question,
            "facets": facets,
            "decision": CorrectionDecision(
                decision_id="decision-" + "a" * 16,
                selected=request,
                estimate=estimate,
                utility=1,
                reason_code="test",
            ),
        }
    )
    retriever = MockRetriever([evidence("Orion")])
    llm = MockLLMProvider(
        json.dumps(
            {
                "dense": question,
                "sparse": question,
                "web": question,
                "tasks": [t.model_dump() for t in tasks],
            }
        )
    )
    deps = WorkflowDependencies(
        config=config,
        executor=ActionExecutor(
            {CorrectionAction.DECOMPOSE: CompoundTool(retriever)}, max_candidates=20
        ),
        query_planner=QueryPlanner(llm, config.queries, "plan"),
    )
    result = correction_state_from_agent(
        await execute_node(agent_state_from_correction(state), deps)
    )
    expected = ["Orion models", "Lyra models"][:sub_limit]
    assert [c.query for c in retriever.calls] == expected
    assert result.action_history[0].request.subqueries == expected


async def test_research_graph_evidence_survives_shared_source_verifier(tmp_path: Path) -> None:
    window, response = source()
    claims, _ = materialize(window, response, model="m", recipe="r", min_confidence=0)
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish("paper", "v1", "Alpha", {}, [window], claims)
    chunk = Chunk(
        chunk_id="c",
        paper_id="paper",
        text=window.text,
        content_hash="h" * 64,
        processing_version="v1",
        token_count=20,
        page_start=1,
    )
    paper = ProcessedPaper(
        "paper", "v1", (chunk,), tmp_path, Paper(paper_id="paper", title="Alpha")
    )
    tool = ResearchGraphTool(store, [paper], KnowledgeConfig())
    config = CorrectiveWorkflowConfig(actions={"enabled": ["graph"]})
    request = build_action_request(
        CorrectionAction.GRAPH,
        "Alpha models",
        task_requirements("q1", [task("Alpha")]),
        config.actions,
    )
    request = request.model_copy(
        update={
            "graph_entities": ["Alpha"],
            "graph_relations": ["USES_MODEL"],
            "graph_operation": "group",
        }
    )
    executor = ActionExecutor({CorrectionAction.GRAPH: tool}, max_candidates=20)
    result = await executor.execute(
        request, action_catalog(config.actions)[CorrectionAction.GRAPH].worst_case
    )
    assert len(result.evidence) == 1
    assert result.evidence[0].metadata["support_quote"] in result.evidence[0].content
    assert PermissiveInternalVerifier().verify(result.evidence[0])[0]
    assert result.evidence[0].metadata["subject_id"] == claims[0].subject_id
    assert result.evidence[0].metadata["object_id"] == claims[0].object_id
    assert result.evidence[0].metadata["graph_direction"] == "outgoing"
    propagated = tool.retrieve("Alpha models", (), top_k=1, max_hops=1)
    assert len(propagated) == 1 and PermissiveInternalVerifier().verify(propagated[0])[0]


async def test_first_side_retained_second_side_filled_by_gap_query() -> None:
    question = "Orion and Lyra models"
    facets = task_requirements("q1", [task("Orion"), task("Lyra")])
    initial = _state().model_copy(update={"question": question, "facets": facets})
    raw = {
        "dense": "Lyra models",
        "sparse": "Lyra models",
        "web": "Lyra models",
        "tasks": [task("Lyra").model_dump()],
    }
    planner_llm = MockLLMProvider(json.dumps(raw))
    refined_ids = []

    async def refine(
        question: str, sources: list[Evidence]
    ) -> tuple[list[Evidence], dict[str, object]]:
        refined_ids.append([e.evidence_id for e in sources])
        return sources, {"research_calls": 0}

    deps = replace(
        _deps((evidence("Orion"),), [evidence("Lyra")]),
        query_planner=QueryPlanner(planner_llm, QueryPlanningConfig(), "plan"),
        semantic_assessor=SemanticEvidenceAssessor(
            Assessor(), SemanticAssessmentConfig(), "assess"
        ),
        evidence_refiner=refine,
    )
    result = await run_corrective_workflow(initial, deps)
    assert result.stop.reason is StopReason.SUFFICIENT
    assert len(result.state.action_history) == 1
    request = result.state.action_history[0].request
    assert request.dense_query == "Lyra models"
    assert request.target_facet_ids == [facets[1].facet_id]
    assert {e.evidence_id for e in result.state.candidates} == {"Orion", "Lyra"}
    feedback = json.loads(planner_llm.calls[0]["prompt"])["feedback"]
    assert len(feedback["missing_requirements"]) == 1
    assert "Lyra" in feedback["gap_reasons"][0]
    assert refined_ids == [["Lyra"]]


async def test_partial_support_retained_without_marking_whole_requirement_satisfied() -> None:
    facets = task_requirements("q1", [task("Orion")])
    raw = {
        "supports": [
            {
                "facet_id": facets[0].facet_id,
                "evidence_id": "Orion",
                "subject_match": "direct",
                "strength": 0.9,
                "reason": "only one part",
            }
        ],
        "gaps": {facets[0].facet_id: "missing evaluation setting"},
    }
    result = await SemanticEvidenceAssessor(
        MockLLMProvider(json.dumps(raw)), SemanticAssessmentConfig(), "assess"
    ).assess("Orion models", facets, [evidence("Orion")])
    entry = result.matrix.entries[0]
    assert not entry.matched and entry.support_strength == 0.9
    assert "semantic_partial" in entry.basis and "missing evaluation" in entry.reason


async def test_task_plan_preserves_entities_and_rejects_ungrounded_expansion() -> None:
    raw = {
        "dense": "Orion and Lyra models",
        "sparse": "Orion Lyra models",
        "web": "Orion Lyra models",
        "tasks": [task("Orion").model_dump(), task("Lyra").model_dump()],
    }
    planner = QueryPlanner(MockLLMProvider(json.dumps(raw)), QueryPlanningConfig(), "plan")
    queries, _ = await planner.plan("Orion and Lyra models", BudgetManager(BudgetLedger()))
    assert len(queries.tasks) == 2
    raw["tasks"][0]["dense"] = "Orion GPT-99 models"
    planner = QueryPlanner(MockLLMProvider(json.dumps(raw)), QueryPlanningConfig(), "plan")
    queries, _ = await planner.plan("Orion and Lyra models", BudgetManager(BudgetLedger()))
    assert not queries.tasks


def test_balanced_merge_does_not_let_one_object_occupy_all_slots() -> None:
    assert [
        e.evidence_id
        for e in balanced_evidence([[evidence("A"), evidence("C")], [evidence("B")]], 2)
    ] == ["A", "B"]


def test_intersection_requires_both_proofs_and_follows_aliases() -> None:
    window, response = source()
    first = materialize(window, response, model="m", recipe="r", min_confidence=0)[0][0]
    second = first.model_copy(
        update={
            "claim_id": "second",
            "subject_id": "other",
            "object_id": "alias",
            "candidate": first.candidate.model_copy(
                update={"subject": first.candidate.subject.model_copy(update={"name": "Lyra"})}
            ),
        }
    )
    facts = [first, second]
    selected = relation_facts(
        facts,
        {"alias": first.object_id},
        ["Alpha", "Lyra"],
        ["USES_MODEL"],
        "intersection",
        "outgoing",
        8,
    )
    assert {f.claim_id for f in selected} == {first.claim_id, "second"}
    assert not relation_facts(
        facts, {}, ["Alpha", "Lyra"], ["USES_MODEL"], "intersection", "outgoing", 8
    )
    assert not relation_facts(
        facts,
        {"alias": first.object_id},
        ["Alpha", "Lyra"],
        ["USES_MODEL"],
        "intersection",
        "outgoing",
        1,
    )
    assert relation_facts(facts, {}, ["GPT-4"], ["USES_MODEL"], "group", "incoming", 8)
    assert not relation_facts(facts, {}, ["Alpha"], ["USES_COMPONENT"], "group", "outgoing", 8)

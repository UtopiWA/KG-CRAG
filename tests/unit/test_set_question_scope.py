"""集合回答目标与逐侧检索任务解耦，图关系仍必须经原文语义验证。"""

import json
from pathlib import Path

import pytest
from tests.unit.test_atomic_gap_retrieval import task
from tests.unit.test_source_preservation import graph_source

from kg_crag.answering.config import AnswerGenerationConfig
from kg_crag.answering.context import build_answer_context, parse_grounded_answer
from kg_crag.answering.critic import SemanticCritic
from kg_crag.answering.prompt import load_structured_prompt
from kg_crag.correction.coverage import build_coverage_matrix
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.knowledge.relation_sets import canonical_entity
from kg_crag.models import Evidence
from kg_crag.models.research import SemanticAssessmentConfig
from kg_crag.providers import MockLLMProvider
from kg_crag.retrieval.planning import RetrievalQueries
from kg_crag.retrieval.selection import ordered_sources
from kg_crag.retrieval.tasks import task_requirements


@pytest.mark.parametrize(
    "operation,count", [("group", 3), ("related", 3), ("intersection", 1), ("union", 1)]
)
def test_set_goal_does_not_require_independent_complete_inventories(
    operation: str, count: int
) -> None:
    plan = RetrievalQueries(
        dense="Orion Lyra models",
        sparse="Orion Lyra models",
        web="models",
        graph_operation=operation,
    )
    question = "Which models have both Orion and Lyra used?"
    facets = task_requirements(
        "q", [task("Orion"), task("Lyra")], whole_question=question, operation=plan.graph_operation
    )
    assert len(facets) == count and facets[-1].description == question
    if count == 1:
        assert len(facets[0].condition.terms) > 1
        assert not any(
            e.matched
            for e in build_coverage_matrix(
                facets, [graph_source("Orion")], rule_version="test"
            ).entries
        )


@pytest.mark.parametrize("accepted", [True, False])
async def test_evaluation_receives_linked_facts_but_metadata_cannot_force_pass(
    accepted: bool,
) -> None:
    question = "Which models have both Orion and Lyra used?"
    facets = task_requirements(
        "q", [task("Orion"), task("Lyra")], whole_question=question, operation="intersection"
    )
    evidence = []
    for name in ["Orion", "Lyra"]:
        source = graph_source(name)
        evidence.append(
            source.model_copy(
                update={
                    "metadata": {
                        **source.metadata,
                        "subject": name,
                        "subject_id": "method-" + name,
                        "relation": "USES_MODEL",
                        "object": "ModelOne",
                        "object_id": "model-shared",
                        "graph_operation": "intersection",
                        "graph_direction": "outgoing",
                    }
                }
            )
        )

    class Check:
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            payload = json.loads(prompt)
            assert len(payload["requirements"]) == 1
            facts = [e["graph_relation"] for e in payload["evidence"]]
            assert {f["subject"] for f in facts} == {"Orion", "Lyra"}
            assert {f["object_id"] for f in facts} == {"model-shared"}
            assert all(f["graph_direction"] == "outgoing" for f in facts)
            assert all(
                e["graph_relation"]["subject"] + " uses ModelOne" in e["text"]
                for e in payload["evidence"]
            )
            return json.dumps(
                {
                    "sufficient_facet_ids": [facets[0].facet_id] if accepted else [],
                    "supports": [
                        {
                            "facet_id": facets[0].facet_id,
                            "evidence_id": e["evidence_id"],
                            "subject_match": "direct",
                            "strength": 0.9,
                            "reason": "verified relations",
                        }
                        for e in payload["evidence"]
                    ]
                    if accepted
                    else [],
                }
            )

    result = await SemanticEvidenceAssessor(
        Check(),
        SemanticAssessmentConfig(max_sources=2, source_window_chars=500, max_input_chars=6000),
        "prompt",
    ).assess(question, facets, evidence)
    assert result.details["assessment_status"] == "model"
    assert all(e.matched == accepted for e in result.matrix.entries)
    if accepted:
        context, bindings = build_answer_context(
            evidence,
            internal_matrix=result.matrix,
            external_coverage=[],
            config=AnswerGenerationConfig(),
        )
        assert context.count('"object_id": "model-shared"') == 2
        candidate = parse_grounded_answer(
            json.dumps(
                {
                    "claims": [
                        {
                            "text": "Both methods use ModelOne.",
                            "claim_type": "synthesis",
                            "facet_ids": [facets[0].facet_id],
                            "citation_ids": [b.citation_id for b in bindings],
                        }
                    ],
                    "confidence": 0.9,
                }
            ),
            bindings,
            facets,
            config=AnswerGenerationConfig(),
        )
        provider = MockLLMProvider('{"findings":[]}')
        critic = SemanticCritic(
            provider,
            load_structured_prompt(
                Path("prompts/answer-critic-v8.txt"),
                placeholders={"question", "claims", "evidence_context", "facets", "conflicts"},
            ),
            max_prompt_chars=12000,
            max_response_chars=2000,
        )
        assert (
            await critic.evaluate(
                question=question,
                candidate=candidate,
                evidence_context=context,
                evidence_bindings=bindings,
                facets=question,
                conflicts="none",
            )
            == []
        )
        assert str(provider.calls[0]["prompt"]).count('"object_id": "model-shared"') == 2


def test_common_proof_is_preserved_before_single_side_alternatives() -> None:
    def source(name: str, model: str) -> Evidence:
        item = graph_source(name)
        quote = f"{name} uses {model}."
        return item.model_copy(
            update={
                "evidence_id": name + model,
                "source_id": name + model,
                "content": quote,
                "metadata": {
                    **item.metadata,
                    "support_quote": quote,
                    "object_id": model,
                    "graph_direction": "outgoing",
                },
            }
        )

    a = source("Orion", "SharedModel")
    b = source("Lyra", "SharedModel")
    candidates = [a, source("Lyra", "GenericModel"), source("Orion", "OtherModel"), b]
    assert ordered_sources(candidates)[:2] == [a, b]


def test_node_identity_normalization_is_shared_and_cycle_bounded() -> None:
    assert canonical_entity("alias", {"alias": "normalized"}) == "normalized"
    assert canonical_entity("a", {"a": "b", "b": "a"}) == "a"
    assert canonical_entity("b", {"a": "b", "b": "a"}) == "a"

"""通用图身份、语义审核和两跳证明的离线边界。"""

import json
from pathlib import Path

import pytest
from tests.unit.test_knowledge_store import source

from kg_crag.answering.config import AnswerGenerationConfig
from kg_crag.answering.context import build_answer_context
from kg_crag.application.research import ResearchAssistant
from kg_crag.knowledge.campaign import GraphCampaign
from kg_crag.knowledge.identity import IdentityView, compatible, identity_view, review_signature
from kg_crag.knowledge.identity_review import review_entities
from kg_crag.knowledge.models import (
    EntityMention,
    KnowledgeConfig,
    PublishedClaim,
    entity_has_identity,
    materialize,
)
from kg_crag.knowledge.relation_paths import relation_paths
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import Evidence, EvidenceSourceType
from kg_crag.models.correction import GraphPathStep
from kg_crag.models.research import ResearchConfig
from kg_crag.providers import MockLLMProvider
from kg_crag.providers.base import LLMGeneration
from kg_crag.retrieval.selection import graph_relation, graph_set_context


def fact(
    identifier: str,
    subject: str,
    target: str,
    relation: str = "USES_MODEL",
    *,
    left_kind: str = "Method",
    right_kind: str = "Model",
) -> PublishedClaim:
    window, response = source()
    original = materialize(window, response, model="m", recipe="r", min_confidence=0)[0][0]
    return original.model_copy(
        update={
            "claim_id": identifier,
            "subject_id": left_kind + ":" + subject,
            "object_id": right_kind + ":" + target,
            "candidate": original.candidate.model_copy(
                update={
                    "subject": EntityMention(name=subject, kind=left_kind),
                    "object": EntityMention(name=target, kind=right_kind),
                    "relation": relation,
                }
            ),
        }
    )


def test_format_alias_and_unique_paper_title_share_identity_without_crossing_roles() -> None:
    a = fact("a", "Aurora", "GPT - 4")
    b = fact("b", "Aurora", "GPT-4")
    c = fact("c", "Aurora: A Research System", "GPT-4", left_kind="Paper")
    d = fact("d", "Aurora", "GPT-4", left_kind="Paper")
    view = IdentityView([a, b, c, d], {}, [("p", "Aurora: A Research System")])
    assert view.canonical(a.object_id) == view.canonical(b.object_id)
    assert view.canonical(c.subject_id) == view.canonical(d.subject_id)
    assert view.canonical(a.subject_id) != view.canonical(d.subject_id)


def test_ambiguous_short_paper_name_is_not_resolved() -> None:
    a = fact("a", "Aurora", "GPT-4", left_kind="Paper")
    b = fact("b", "Aurora: One System", "GPT-4", left_kind="Paper")
    view = IdentityView([a, b], {}, [("p", "Aurora: One System"), ("q", "Aurora: Another System")])
    assert view.canonical(a.subject_id) != view.canonical(b.subject_id)


def test_meaningful_name_punctuation_is_not_erased() -> None:
    a, b = fact("a", "C++", "Model-X"), fact("b", "C", "Model-X")
    view = IdentityView([a, b], {}, [])
    assert view.canonical(a.subject_id) != view.canonical(b.subject_id)


def test_cross_paper_scoped_names_require_identity_evidence() -> None:
    a = fact("a", "retriever", "Model-X", left_kind="Component")
    b = a.model_copy(
        update={"claim_id": "b", "paper_id": "other-paper", "subject_id": "other-retriever"}
    )
    view = IdentityView([a, b], {}, [])
    assert view.canonical(a.subject_id) != view.canonical(b.subject_id)
    confirmed = IdentityView([a, b], {a.subject_id: b.subject_id}, [])
    assert confirmed.canonical(a.subject_id) == confirmed.canonical(b.subject_id)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Llama-2-7B", "Llama-2-13B"),
        ("GPT-4", "GPT-4-0314"),
        ("Model-2", "Model-3"),
        ("GPT", "GPT-4"),
        ("GPT-4", "GPT-4-Turbo"),
        ("FLAN-T5", "FLAN-T5-XXL"),
    ],
)
def test_model_versions_and_sizes_cannot_merge(a: str, b: str) -> None:
    left, right = fact("a", "Aurora", a), fact("b", "Boreal", b)
    view = IdentityView([left, right], {left.object_id: right.object_id}, [])
    assert view.canonical(left.object_id) != view.canonical(right.object_id)


def test_resource_roles_require_audited_link_and_other_types_stay_distinct() -> None:
    a = fact("a", "Aurora", "NamedEval", "EVALUATED_ON", right_kind="Dataset")
    b = fact("b", "Boreal", "NamedEval", "EVALUATED_ON", right_kind="Benchmark")
    assert not IdentityView([a, b], {}, []).merges
    view = IdentityView([a, b], {a.object_id: b.object_id}, [])
    assert view.canonical(a.object_id) == view.canonical(b.object_id)
    assert not compatible(
        EntityMention(name="Aurora", kind="Paper"), EntityMention(name="Aurora", kind="Method")
    )


def test_quality_decisions_expire_with_source_and_preserve_raw_names() -> None:
    a = fact("a", "Aurora", "generic model")
    review = {
        a.object_id: {
            "signature": review_signature(a.candidate.object, [a.candidate.quote]),
            "identifiable": False,
            "sources": IdentityView([a], {}, []).sources[a.object_id],
        }
    }
    view = IdentityView([a], {}, [], review)
    assert not view.facts
    changed = a.model_copy(
        update={
            "candidate": a.candidate.model_copy(
                update={"quote": "A new context defines a different model."}
            )
        }
    )
    assert IdentityView([changed], {}, [], review).facts
    assert a.candidate.object.name == "generic model"
    review[a.object_id].update(identifiable=True, label="model")
    assert IdentityView([a], {}, [], review).facts[0].candidate.object.name == "model"
    assert a.candidate.object.name == "generic model"


def test_two_hop_proof_requires_real_bridge_direction_and_full_capacity() -> None:
    a = fact("a", "Aurora", "Model-X")
    b = fact("b", "Model-X", "planning", "ADDRESSES_TASK", left_kind="Model", right_kind="Task")
    steps = [GraphPathStep(relations=["USES_MODEL"]), GraphPathStep(relations=["ADDRESSES_TASK"])]
    assert relation_paths([a, b], {}, ["Aurora"], steps, "group", 2) == [[a, b]]
    assert not relation_paths([a, b], {}, ["Aurora"], steps, "group", 1)
    assert not relation_paths([a], {}, ["Aurora"], steps, "group", 4)
    assert not relation_paths(
        [a, b],
        {},
        ["Aurora"],
        [steps[0], GraphPathStep(relations=["ADDRESSES_TASK"], direction="incoming")],
        "group",
        4,
    )
    assert not relation_paths(
        [a, b], {}, ["Aurora"], [GraphPathStep(relations=["BOGUS"])], "group", 4
    )


def test_two_hop_intersection_includes_each_anchor_and_handles_alias_bridge() -> None:
    a = fact("a", "Aurora", "Model-X")
    b = fact("b", "Boreal", "Model-X-alias")
    c = fact("c", "Model-X", "planning", "ADDRESSES_TASK", left_kind="Model", right_kind="Task")
    steps = [GraphPathStep(relations=["USES_MODEL"]), GraphPathStep(relations=["ADDRESSES_TASK"])]
    assert not relation_paths([a, b, c], {}, ["Aurora", "Boreal"], steps, "intersection", 4)
    paths = relation_paths(
        [a, b, c], {b.object_id: c.subject_id}, ["Aurora", "Boreal"], steps, "intersection", 3
    )
    assert {f.claim_id for p in paths for f in p} == {"a", "b", "c"}
    assert not relation_paths(
        [a, b, c], {b.object_id: c.subject_id}, ["Aurora", "Boreal"], steps, "intersection", 2
    )


async def test_entity_review_is_grounded_persistent_and_reuses_paid_results(tmp_path: Path) -> None:
    window, response = source()
    claims = materialize(window, response, model="m", recipe="r", min_confidence=0)[0]
    store = KnowledgeStore(tmp_path / "g.sqlite3")
    store.publish("paper", "v1", "Alpha", {}, [window], claims)

    class Provider:
        calls = 0

        async def generate_with_usage(self, prompt: str, **kwargs: object) -> LLMGeneration:
            self.calls += 1
            payload = json.loads(prompt.split("SOURCE JSON:\n")[1])
            decisions = [
                {
                    "id": e["id"],
                    "identifiable": True,
                    "label": e["entity"]["name"],
                    "reason": "named source entity",
                }
                for e in payload["entities"]
            ]
            return LLMGeneration(
                content=json.dumps({"decisions": decisions}), input_tokens=100, output_tokens=100
            )

    provider = Provider()
    runner = GraphCampaign(
        store,
        KnowledgeConfig(),
        provider,
        workspace=Path(__file__).resolve().parents[2],
        model="test",
    )
    preview = await review_entities(runner, claims, limit=20000, apply=False)
    assert preview["entities"] == 2 and provider.calls == 0
    result = await review_entities(runner, claims, limit=20000, apply=True)
    assert result["reviewed"] == 2 and provider.calls == 1
    assert identity_view(store, claims).facts
    await review_entities(runner, claims, limit=20000, apply=True)
    assert provider.calls == 1


def test_final_packing_keeps_relationship_quote_instead_of_retruncating_prefix() -> None:
    quote = "Aurora explicitly uses the Model-X release for planning."
    item = Evidence(
        evidence_id="graph-proof",
        source_id="c",
        source_type=EvidenceSourceType.GRAPH,
        content="Background only. " * 80 + quote,
        metadata={"support_quote": quote},
    )
    text, bindings = build_answer_context(
        [item],
        internal_matrix=None,
        external_coverage=[],
        config=AnswerGenerationConfig(max_chars_per_evidence=150),
    )
    assert quote in text and quote in bindings[0].rendered_content


def test_shared_chunk_keeps_distinct_relation_bindings_and_filters_clipped_quotes(
    tmp_path: Path,
) -> None:
    first = "Aurora uses Model-X for planning."
    second = "Aurora also uses Model-Y for analysis."
    content = first + " " + second
    a = Evidence(
        evidence_id="a",
        source_id="c",
        source_type=EvidenceSourceType.GRAPH,
        content=content,
        metadata={
            "subject": "Aurora",
            "subject_id": "a",
            "object": "Model-X",
            "object_id": "x",
            "relation": "USES_MODEL",
            "support_quote": first,
        },
    )
    b = a.model_copy(
        update={
            "evidence_id": "b",
            "metadata": {
                **a.metadata,
                "object": "Model-Y",
                "object_id": "y",
                "support_quote": second,
            },
        }
    )
    assistant = ResearchAssistant(MockLLMProvider(), ResearchConfig(), "", [], tmp_path)
    combined = assistant.expand_sources([a, b])
    assert len(combined) == 1
    relation = graph_relation(combined[0])
    assert relation is not None and len(relation["bindings"]) == 2
    clipped = combined[0].model_copy(update={"content": first})
    assert "bindings" not in graph_relation(clipped)


def test_review_expires_on_source_version_even_if_quote_is_unchanged() -> None:
    a = fact("a", "Aurora", "Model-X")
    view = IdentityView([a], {}, [])
    reviews = {
        a.object_id: {
            "signature": review_signature(a.candidate.object, [a.candidate.quote]),
            "sources": view.sources[a.object_id],
            "identifiable": False,
        }
    }
    assert not IdentityView([a], {}, [], reviews).facts
    revised = a.model_copy(update={"processing_version": "new-version"})
    assert IdentityView([revised], {}, [], reviews).facts


def test_model_supplied_granularity_is_enforced_without_name_blacklists() -> None:
    assert not entity_has_identity(
        EntityMention(name="Named technique", kind="Method", referent="concept")
    )
    assert entity_has_identity(
        EntityMention(name="Named technique", kind="Method", referent="instance")
    )
    assert entity_has_identity(EntityMention(name="reasoning", kind="Task", referent="concept"))
    assert entity_has_identity(
        EntityMention(name="skill library", kind="Component", referent="local_component")
    )


def test_set_summary_requires_visible_proofs_from_all_sides_in_same_query_group() -> None:
    def proof(subject: str, group: str = "g") -> Evidence:
        quote = f"{subject} uses Model-X for planning."
        return Evidence(
            evidence_id=subject,
            source_id=subject,
            source_type=EvidenceSourceType.GRAPH,
            content=quote,
            metadata={
                "support_quote": quote,
                "subject": subject,
                "subject_id": subject,
                "object": "Model-X",
                "object_id": "x",
                "relation": "USES_MODEL",
                "graph_direction": "outgoing",
                "graph_operation": "intersection",
                "graph_group_size": 2,
                "graph_group_id": group,
                "graph_anchor_keys": json.dumps([subject]),
            },
        )

    a, b = proof("Aurora"), proof("Boreal")
    assert not graph_set_context([("E1", a)])
    summary = graph_set_context([("E1", a), ("E2", b)])
    assert "Model-X" in summary and "E1" in summary and "E2" in summary
    assert not graph_set_context([("E1", a), ("E2", proof("Boreal", "other"))])
    assert not graph_set_context([("E1", a), ("E2", b.model_copy(update={"content": "unrelated"}))])


async def test_selected_chunk_keeps_alternative_proof_after_another_chunk_is_dropped(
    tmp_path: Path,
) -> None:
    from kg_crag.indexing.processed import ProcessedPaper
    from kg_crag.knowledge.models import CandidateClaim, ClaimResponse, KnowledgeWindow
    from kg_crag.knowledge.retrieval import ResearchGraphTool
    from kg_crag.models import ActionEstimate, ActionRequest, Chunk, CorrectionAction, Paper

    store = KnowledgeStore(tmp_path / "g.sqlite3")
    papers = []
    specs_by_paper = [
        (
            "p1",
            "Aurora",
            [
                (
                    "a",
                    "Aurora uses Model-X and Model-Y for planning.",
                    [("a0", "Model-X"), ("a1", "Model-Y")],
                )
            ],
        ),
        (
            "p2",
            "Boreal",
            [
                ("b", "Boreal uses Model-X for planning.", [("b0", "Model-X")]),
                (
                    "c",
                    "Boreal uses Model-X and Model-Y for planning.",
                    [("b1", "Model-Y"), ("z0", "Model-X")],
                ),
            ],
        ),
    ]
    for pid, subject, specs in specs_by_paper:
        windows = []
        claims = []
        chunks = []
        for key, text, items in specs:
            window = KnowledgeWindow(
                window_id=key,
                paper_id=pid,
                processing_version="v",
                title=subject,
                section="Methods",
                chunk_ids=[key],
                chunk_hashes=["h" * 64],
                pages=[1],
                text=text,
            )
            windows.append(window)
            chunks.append(
                Chunk(
                    chunk_id=key,
                    paper_id=pid,
                    processing_version="v",
                    text=text,
                    content_hash="h" * 64,
                    token_count=20,
                )
            )
            for claim_id, target in items:
                response = ClaimResponse(
                    claims=[
                        CandidateClaim(
                            subject=EntityMention(name=subject, kind="Method"),
                            object=EntityMention(name=target, kind="Model"),
                            relation="USES_MODEL",
                            quote=text,
                            confidence=0.95,
                        )
                    ]
                )
                claim = materialize(window, response, model="m", recipe="r", min_confidence=0)[0][0]
                claims.append(claim.model_copy(update={"claim_id": claim_id}))
        store.publish(pid, "v", subject, {}, windows, claims)
        papers.append(
            ProcessedPaper(pid, "v", tuple(chunks), tmp_path, Paper(paper_id=pid, title=subject))
        )
    tool = ResearchGraphTool(store, papers, KnowledgeConfig())
    request = ActionRequest(
        action_id="action-" + "0" * 16,
        action=CorrectionAction.GRAPH,
        target_facet_ids=["f"],
        query="common models",
        graph_entities=["Aurora", "Boreal"],
        graph_relations=["USES_MODEL"],
        graph_operation="intersection",
    )
    result = await tool.execute(request, ActionEstimate())
    selected = [e for e in result.evidence if e.source_id != "b"]
    combined = ResearchAssistant(
        MockLLMProvider(), ResearchConfig(), "", [], tmp_path
    ).expand_sources(selected)
    summary = graph_set_context([(f"E{i}", e) for i, e in enumerate(combined, 1)])
    assert "Model-X" in summary and "Model-Y" in summary

    # 查询仅取一条事实时也不能使基于完整来源的质量决定失效。
    view = tool.identities
    key = next(k for k, e in view.entities.items() if e.name == "Model-X")
    with store.connect() as db:
        db.execute(
            "INSERT INTO entity_reviews VALUES(?,?)",
            (
                key,
                json.dumps(
                    {
                        "signature": review_signature(view.entities[key], view.quotes[key]),
                        "sources": view.sources[key],
                        "identifiable": False,
                    }
                ),
            ),
        )
    limited = ResearchGraphTool(store, papers, KnowledgeConfig(max_query_facts=1))
    assert not limited.facts


def test_two_roles_of_one_anchor_do_not_count_as_two_query_sides() -> None:
    quote = "Aurora uses Model-X for planning."
    a = Evidence(
        evidence_id="a",
        source_id="a",
        source_type=EvidenceSourceType.GRAPH,
        content=quote,
        metadata={
            "support_quote": quote,
            "subject_id": "paper-a",
            "object_id": "x",
            "object": "Model-X",
            "relation": "USES_MODEL",
            "graph_group_id": "g",
            "graph_operation": "intersection",
            "graph_group_size": 2,
            "graph_anchor_keys": '["Aurora"]',
        },
    )
    b = a.model_copy(
        update={"evidence_id": "b", "metadata": {**a.metadata, "subject_id": "method-a"}}
    )
    assert not graph_set_context([("E1", a), ("E2", b)])


@pytest.mark.parametrize("mode", ["all", "one-side", "foreign-source", "rejected"])
async def test_semantic_candidate_checks_keep_all_verified_members_without_extra_model_call(
    mode: str,
) -> None:
    from tests.unit.test_atomic_gap_retrieval import task

    from kg_crag.correction.semantic import SemanticEvidenceAssessor
    from kg_crag.models.research import SemanticAssessmentConfig
    from kg_crag.retrieval.tasks import task_requirements

    question = "Which models have both Aurora and Boreal used?"
    facets = task_requirements(
        "q", [task("Aurora"), task("Boreal")], whole_question=question, operation="intersection"
    )
    evidence = []
    for name in ["Aurora", "Boreal"]:
        for target in ["Model-X", "Model-Y"]:
            quote = f"{name} uses {target} for planning."
            key = name + target
            evidence.append(
                Evidence(
                    evidence_id=key,
                    source_id=key,
                    source_type=EvidenceSourceType.GRAPH,
                    content=quote,
                    metadata={
                        "subject": name,
                        "subject_id": name,
                        "object": target,
                        "object_id": target,
                        "relation": "USES_MODEL",
                        "support_quote": quote,
                        "graph_operation": "intersection",
                        "graph_group_id": "g",
                        "graph_group_size": 2,
                        "graph_anchor_keys": json.dumps([name]),
                        "path_id": key,
                        "graph_version": "v",
                    },
                )
            )

    class Check:
        calls = 0

        async def generate(self, prompt: str, **kwargs: object) -> str:
            self.calls += 1
            payload = json.loads(prompt)
            assert len(payload["graph_candidates"]) == 2
            decisions = []
            for candidate in payload["graph_candidates"]:
                ids = candidate["evidence_ids"]
                if mode == "one-side":
                    ids = ids[:1]
                if mode == "foreign-source":
                    ids = ["unknown"]
                decisions.append(
                    {
                        "candidate_id": candidate["candidate_id"],
                        "facet_id": facets[0].facet_id,
                        "supported": mode != "rejected",
                        "evidence_ids": ids,
                        "strength": 0.95,
                        "reason": "Both sources support the same model and use.",
                    }
                )
            return json.dumps(
                {
                    "supports": [],
                    "sufficient_facet_ids": [facets[0].facet_id],
                    "graph_decisions": decisions,
                }
            )

    provider = Check()
    result = await SemanticEvidenceAssessor(
        provider, SemanticAssessmentConfig(max_input_chars=24000), "assess"
    ).assess(question, facets, evidence)
    assert provider.calls == 1 and result.details["assessment_status"] == "model"
    assert sum(e.matched for e in result.matrix.entries) == (4 if mode == "all" else 0)

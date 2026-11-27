from kg_crag.answering.config import AnswerGenerationConfig
from kg_crag.answering.context import build_answer_context, parse_grounded_answer
from kg_crag.answering.packing import pack_source_text
from kg_crag.models import Evidence, EvidenceSourceType


def test_repeated_paragraphs_are_removed_without_rewriting() -> None:
    assert pack_source_text("A paragraph.\n\nA paragraph.\n\nA limitation.", 100) == (
        "A paragraph.\n\nA limitation."
    )


def test_relevant_complete_paragraph_fits_budget() -> None:
    text = "Background " * 30 + "\n\nResults have important limitations."
    assert pack_source_text(text, 60, ["limitations"]) == "Results have important limitations."


def test_small_budget_and_empty_content() -> None:
    assert pack_source_text("Some text", 0) == ""
    assert len(pack_source_text("A" * 100, 20)) == 20


def test_citation_excerpt_follows_the_actual_packed_source_window() -> None:
    config = AnswerGenerationConfig(max_chars_per_evidence=100)
    evidence = Evidence(
        evidence_id="e1",
        source_id="c1",
        paper_id="p1",
        source_type=EvidenceSourceType.CHUNK,
        content="Background " * 30 + "\n\nThe result has an important limitation.",
    )
    _, bindings = build_answer_context(
        [evidence],
        internal_matrix=None,
        external_coverage=[],
        config=config,
    )
    candidate = parse_grounded_answer(
        '{"claims":[{"text":"The result has an important limitation.",'
        '"claim_type":"uncertain","citation_ids":["E1"],"facet_ids":[]}],"confidence":0.5}',
        bindings,
        [],
        config=config,
    )
    assert candidate.citations[0].excerpt == "The result has an important limitation."
    assert bindings[0].evidence.content == evidence.content


def test_overlapping_sources_keep_one_paragraph_and_its_original_identity() -> None:
    evidence = Evidence(
        evidence_id="e1",
        source_id="c1",
        paper_id="p1",
        source_type=EvidenceSourceType.CHUNK,
        content="The same original paragraph.",
    )
    duplicate = evidence.model_copy(update={"evidence_id": "e2", "source_id": "c2"})
    context, bindings = build_answer_context(
        [evidence, duplicate],
        internal_matrix=None,
        external_coverage=[],
        config=AnswerGenerationConfig(),
    )
    assert context.count(evidence.content) == 1
    assert [item.evidence.source_id for item in bindings] == ["c1"]

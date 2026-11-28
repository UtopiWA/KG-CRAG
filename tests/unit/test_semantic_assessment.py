import asyncio
import json

import pytest

from kg_crag.correction.requirements import analyze_question
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.models import Evidence, EvidenceSourceType
from kg_crag.models.research import SemanticAssessmentConfig
from kg_crag.providers import MockLLMProvider
from kg_crag.retrieval.context_windows import query_windows, source_quote


def source(text: str = "HippoRAG is a retrieval framework.") -> Evidence:
    return Evidence(
        evidence_id="e1", source_id="c1", source_type=EvidenceSourceType.CHUNK, content=text
    )


async def test_entity_overlap_does_not_prove_semantic_sufficiency() -> None:
    facets = list(analyze_question("q", "What is HippoRAG?").facets)
    result = await SemanticEvidenceAssessor(
        MockLLMProvider('{"supports":[]}'),
        SemanticAssessmentConfig(),
        "prompt",
    ).assess("What is HippoRAG?", facets, [source("We compare against HippoRAG.")])
    assert not any(entry.matched for entry in result.matrix.entries)
    assert result.details["assessment_status"] == "model"


async def test_support_requires_real_ids_and_verbatim_source() -> None:
    facets = list(analyze_question("q", "What is HippoRAG?").facets)
    valid = {
        "facet_id": facets[0].facet_id,
        "evidence_id": "e1",
        "quote": source().content,
        "strength": 0.9,
        "reason": "Defines the method",
    }
    result = await SemanticEvidenceAssessor(
        MockLLMProvider(
            json.dumps(
                {
                    "sufficient_facet_ids": [facets[0].facet_id],
                    "supports": [
                        valid,
                        {**valid, "evidence_id": "invented"},
                        {**valid, "quote": "Invented fact"},
                    ],
                }
            )
        ),
        SemanticAssessmentConfig(),
        "prompt",
    ).assess("What is HippoRAG?", facets, [source()])
    assert result.matrix.entries[0].matched
    assert result.details["rejected"] == 2


async def test_invalid_model_response_fails_closed() -> None:
    facets = list(analyze_question("q", "What is HippoRAG?").facets)
    result = await SemanticEvidenceAssessor(
        MockLLMProvider("invalid"), SemanticAssessmentConfig(), "prompt"
    ).assess(
        "What is HippoRAG?",
        facets,
        [source()],
    )
    assert not any(entry.matched for entry in result.matrix.entries)
    assert result.details["assessment_status"] == "unavailable"


async def test_prompt_capacity_failure_is_not_reported_as_missing_documents() -> None:
    facets = list(analyze_question("q", "What is HippoRAG?").facets)
    result = await SemanticEvidenceAssessor(
        MockLLMProvider("must not call"),
        SemanticAssessmentConfig(max_input_chars=4000),
        "Schema or prompt overhead " * 300,
    ).assess("What is HippoRAG?", facets, [source()])
    assert result.details["assessment_status"] == "input_limit"
    assert result.details["model_calls"] == 0
    assert not any(entry.matched for entry in result.matrix.entries)


async def test_high_partial_score_requires_explicit_sufficiency_verdict() -> None:
    facets = list(analyze_question("q", "What is HippoRAG?").facets)
    payload = {
        "supports": [
            {
                "facet_id": facets[0].facet_id,
                "evidence_id": "e1",
                "quote": source().content,
                "strength": 0.99,
                "reason": "partial",
            }
        ],
        "sufficient_facet_ids": [],
    }
    result = await SemanticEvidenceAssessor(
        MockLLMProvider(json.dumps(payload)), SemanticAssessmentConfig(), "prompt"
    ).assess("What is HippoRAG?", facets, [source()])
    assert not any(entry.matched for entry in result.matrix.entries)


def test_query_child_windows_keep_late_relevant_text_and_original_words() -> None:
    definition = "HippoRAG is a retrieval framework."
    text = "Unrelated background material. " * 100 + definition
    window = query_windows(text, "What is HippoRAG?", 300)
    assert definition in window
    assert len(window) <= 300


async def test_fenced_json_and_pdf_whitespace_are_verified() -> None:
    facets = list(analyze_question("q", "What is HippoRAG?").facets)
    text = "HippoRAG is a\nretrieval framework."
    payload = {
        "sufficient_facet_ids": [facets[0].facet_id],
        "supports": [
            {
                "facet_id": facets[0].facet_id,
                "evidence_id": "e1",
                "quote": "HippoRAG is a retrieval framework.",
                "strength": 0.9,
                "reason": "definition",
            }
        ],
    }
    model = MockLLMProvider("```json\n" + json.dumps(payload) + "\n```")
    assessment = await SemanticEvidenceAssessor(model, SemanticAssessmentConfig(), "prompt").assess(
        "What is HippoRAG?",
        facets,
        [source(text)],
    )
    assert assessment.details["assessment_status"] == "model"
    assert assessment.matrix.entries[0].matched
    assert source_quote(text, "HippoRAG is a retrieval framework.") == text
    assert source_quote(text, "HippoRAG is a search engine.") is None


async def test_semantic_cancellation_is_not_converted_to_a_result() -> None:
    class Cancelled(MockLLMProvider):
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await SemanticEvidenceAssessor(Cancelled(""), SemanticAssessmentConfig(), "prompt").assess(
            "What is HippoRAG?",
            list(analyze_question("q", "What is HippoRAG?").facets),
            [source()],
        )

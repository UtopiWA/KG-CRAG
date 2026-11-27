import json

import pytest

from kg_crag.graph.extraction import LLMGraphExtractionProvider
from kg_crag.providers import LLMGeneration


class UsageProvider:
    async def generate_with_usage(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0,
    ) -> LLMGeneration:
        return LLMGeneration(
            content=await self.generate(prompt), input_tokens=123, output_tokens=45
        )

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0,
    ) -> str:
        return json.dumps(
            {
                "candidates": [
                    {
                        "source_type": "Method",
                        "source_name": "CRAG",
                        "relation": "USES_MODEL",
                        "target_type": "Model",
                        "target_name": "BGE",
                        "evidence_quote": "CRAG uses BGE.",
                        "confidence": 0.9,
                    },
                    {"source_type": "nonsense", "relation": "bad"},
                    {
                        "source_type": "Method",
                        "source_name": "CRAG",
                        "relation": "USES_MODEL",
                        "target_type": "Model",
                        "target_name": "Other",
                        "evidence_quote": "not in the text",
                        "confidence": 0.9,
                    },
                ]
            }
        )


async def test_invalid_candidates_do_not_discard_valid_facts_and_usage_is_actual() -> None:
    response = await LLMGraphExtractionProvider(
        UsageProvider(),
        max_output_chars=16000,
    ).extract("Schema\nChunk:\nCRAG uses BGE.")
    assert len(response.candidates) == 1
    assert response.usage is not None
    assert response.usage.input_tokens == 123
    assert response.usage.output_tokens == 45
    assert response.usage.estimated is False


async def test_all_invalid_candidates_fail_instead_of_caching_empty_success() -> None:
    class InvalidProvider(UsageProvider):
        async def generate(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> str:
            return '{"candidates":[{"relation":"unknown"}]}'

    with pytest.raises(ValueError, match="no valid candidates"):
        await LLMGraphExtractionProvider(
            InvalidProvider(),
            max_output_chars=16000,
        ).extract("Chunk:\nSome source.")

import asyncio
import json
from pathlib import Path

import pymupdf
import pytest

from kg_crag.application.research import ResearchAssistant
from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.models import Chunk, Evidence, EvidenceLocation, EvidenceSourceType, Paper
from kg_crag.models.ingestion import BoundingBox, PageStructure
from kg_crag.models.research import ResearchConfig
from kg_crag.providers import LLMGeneration


class Planner:
    async def generate_with_usage(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0,
    ) -> LLMGeneration:
        return LLMGeneration(
            content=await self.generate(prompt), input_tokens=120, output_tokens=80
        )

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0,
    ) -> str:
        data = json.loads(prompt)
        return json.dumps(
            {
                "source_ids": [data["sources"][0]["evidence_id"], "invented"],
            }
        )


def evidence() -> Evidence:
    return Evidence(
        evidence_id="e1",
        source_id="c1",
        paper_id="p1",
        source_type=EvidenceSourceType.CHUNK,
        content="GAIA results.",
        metadata={"title": "GAIA"},
    )


class TablesAssistant(ResearchAssistant):
    def collect_tables(self, sources: list[Evidence]) -> dict[str, tuple[Evidence, PageStructure]]:
        return {
            "t1": (
                sources[0],
                PageStructure(
                    kind="table",
                    columns=["Model", "Accuracy"],
                    rows=[["A", "90.5%"], ["B", "80%"]],
                    bbox=BoundingBox(x0=0, y0=0, x1=100, y1=100),
                ),
            )
        }


async def test_question_receives_original_values_without_calculation(tmp_path: Path) -> None:
    result = await TablesAssistant(
        Planner(), ResearchConfig(model_selection=True), "prompt", [], tmp_path
    ).refine("Tell me about GAIA", [evidence()])
    tables = [e for e in result.evidence if e.metadata.get("original_table")]
    assert len(tables) == 1
    assert "90.5%" in tables[0].content and "80%" in tables[0].content
    assert "10.5" not in tables[0].content
    assert "Verified calculation" not in tables[0].content
    assert result.rejected == 1
    assert result.input_tokens == 120 and result.output_tokens == 80
    assert result.estimated is False
    assert tables[0].source_id == "c1"


async def test_original_table_values_survive_provider_failure(tmp_path: Path) -> None:
    class Failure(Planner):
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            assert "tables" not in json.loads(prompt)
            raise RuntimeError("offline provider error")

    result = await TablesAssistant(
        Failure(), ResearchConfig(model_selection=True), "prompt", [], tmp_path
    ).refine("Explain", [evidence()])
    assert result.status == "provider_fallback"
    assert any("90.5%" in e.content for e in result.evidence)


async def test_source_limit_does_not_remove_all_original_tables(tmp_path: Path) -> None:
    class Failure(Planner):
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            raise RuntimeError("offline provider error")

    sources = [
        evidence().model_copy(update={"evidence_id": f"e{i}", "source_id": f"c{i}"})
        for i in range(20)
    ]
    result = await TablesAssistant(
        Failure(), ResearchConfig(max_sources=4), "prompt", [], tmp_path
    ).refine("Explain the results", sources)
    assert len(result.evidence) == 5
    assert result.evidence[1].metadata.get("original_table") is True
    assert "90.5%" in result.evidence[1].content


async def test_invalid_model_output_keeps_original_evidence(tmp_path: Path) -> None:
    class Invalid(Planner):
        async def generate(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> str:
            return "invalid JSON"

    original = evidence()
    result = await ResearchAssistant(
        Invalid(),
        ResearchConfig(model_selection=True),
        "prompt",
        [],
        tmp_path,
    ).refine("question", [original])
    assert result.evidence[0].content == original.content
    assert result.evidence[0].source_id == original.source_id
    assert result.status == "provider_fallback"


async def test_cancelled_research_does_not_proceed(tmp_path: Path) -> None:
    class Cancelled(Planner):
        async def generate(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> str:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await ResearchAssistant(
            Cancelled(),
            ResearchConfig(model_selection=True),
            "prompt",
            [],
            tmp_path,
        ).refine("question", [evidence()])


async def test_invalid_source_selection_does_not_repeat_model_call(tmp_path: Path) -> None:
    class Invalid(Planner):
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            return '{"source_ids":["missing"]}'

    original = evidence()
    result = await ResearchAssistant(
        Invalid(), ResearchConfig(model_selection=True), "prompt", [], tmp_path
    ).refine("question", [original])
    assert result.calls == 1
    assert result.rejected == 1
    assert result.evidence[0].content == original.content
    assert result.evidence[0].source_id == original.source_id


async def test_empty_sources_do_not_call_model(tmp_path: Path) -> None:
    result = await ResearchAssistant(
        Planner(), ResearchConfig(model_selection=True), "prompt", [], tmp_path
    ).refine(
        "question",
        [],
    )
    assert result.calls == 0
    assert result.status == "no_sources"


def test_tables_in_later_chunk_pages_keep_actual_page(tmp_path: Path) -> None:
    path = tmp_path / "source.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((50, 75), "Introduction")
        page = document.new_page()
        for x, y, text in (
            (50, 75, "Table 1: Results"),
            (50, 110, "Model"),
            (240, 110, "Score"),
            (50, 140, "Alpha"),
            (240, 140, "90%"),
            (50, 170, "Beta"),
            (240, 170, "80%"),
        ):
            page.insert_text((x, y), text)
        document.save(path)
    paper = ProcessedPaper(
        paper_id="p1",
        processing_version="v1",
        directory=tmp_path,
        paper=Paper(paper_id="p1", title="Source", pdf_path="source.pdf"),
        chunks=(
            Chunk(
                chunk_id="c1",
                paper_id="p1",
                text="Introduction and results.",
                page_start=1,
                page_end=2,
                token_count=5,
                content_hash="a" * 64,
            ),
        ),
    )
    assistant = ResearchAssistant(
        Planner(), ResearchConfig(max_pages=2), "prompt", [paper], tmp_path
    )
    tables = assistant.collect_tables(
        [evidence().model_copy(update={"location": EvidenceLocation(page=1)})]
    )
    assert len(tables) == 1
    original, _table = next(iter(tables.values()))
    assert original.location.page == 2
    assert original.source_id == "c1"


async def test_standard_preparation_never_copies_text_through_model(tmp_path: Path) -> None:
    class NoLLM(Planner):
        async def generate(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> str:
            raise AssertionError("standard preparation must not call a model")

    result = await TablesAssistant(NoLLM(), ResearchConfig(), "prompt", [], tmp_path).refine(
        "Introduce GAIA", [evidence()]
    )
    assert result.calls == result.input_tokens == result.output_tokens == 0
    assert result.status == "extractive"
    assert any("90.5%" in e.content for e in result.evidence)

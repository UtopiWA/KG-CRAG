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
                "windows": [
                    {"evidence_id": data["sources"][0]["evidence_id"], "quote": "GAIA results."},
                    {"evidence_id": "invented", "quote": "not available"},
                ],
                "calculations": [
                    {
                        "table_id": data["tables"][0]["table_id"],
                        "operation": "difference",
                        "column": 1,
                        "first": 0,
                        "second": 1,
                    },
                    {"table_id": "invented", "operation": "sort", "column": 0},
                ],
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


async def test_question_automatically_computes_difference_and_rejects_inventions(
    tmp_path: Path,
) -> None:
    result = await TablesAssistant(
        Planner(),
        ResearchConfig(),
        "prompt",
        [],
        tmp_path,
    ).refine("GAIA 两个模型的准确率相差多少?", [evidence()])
    computed = [e for e in result.evidence if e.metadata.get("verified_calculation")]
    assert len(computed) == 1
    assert '"difference": "10.5"' in computed[0].content
    assert "百分点" in computed[0].content
    assert result.rejected == 2
    assert result.input_tokens == 120
    assert result.output_tokens == 80
    assert result.estimated is False
    assert computed[0].source_id == "c1"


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
        ResearchConfig(),
        "prompt",
        [],
        tmp_path,
    ).refine("question", [original])
    assert result.evidence == [original]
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
            ResearchConfig(),
            "prompt",
            [],
            tmp_path,
        ).refine("question", [evidence()])


async def test_failed_calculation_is_replanned_once(tmp_path: Path) -> None:
    class Repair(Planner):
        async def generate(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> str:
            payload = json.loads(prompt)
            return json.dumps(
                {
                    "calculations": [
                        {
                            "table_id": "t1",
                            "operation": "difference",
                            "column": 1 if payload["tool_feedback"] else 0,
                            "first": 0,
                            "second": 1,
                        }
                    ]
                }
            )

    result = await TablesAssistant(Repair(), ResearchConfig(), "prompt", [], tmp_path).refine(
        "What is the difference?",
        [evidence()],
    )
    assert result.calls == 2
    assert result.calculations == 1
    assert result.rejected == 1
    assert result.input_tokens == 240


async def test_mean_needs_no_second_row(tmp_path: Path) -> None:
    class Mean(Planner):
        async def generate(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> str:
            return json.dumps(
                {
                    "calculations": [
                        {
                            "table_id": "t1",
                            "operation": "mean",
                            "column": 1,
                            "second": 79,
                        }
                    ]
                }
            )

    result = await TablesAssistant(Mean(), ResearchConfig(), "prompt", [], tmp_path).refine(
        "What is the mean?",
        [evidence()],
    )
    assert result.calculations == 1
    assert '"value": "85.25"' in result.evidence[0].content


async def test_invalid_calculation_retries_are_bounded(tmp_path: Path) -> None:
    class Invalid(Planner):
        async def generate(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> str:
            return '{"calculations":[{"table_id":"missing","operation":"sort","column":1}]}'

    original = evidence()
    result = await TablesAssistant(Invalid(), ResearchConfig(), "prompt", [], tmp_path).refine(
        "question",
        [original],
    )
    assert result.calls == 2
    assert result.rejected == 2
    assert result.evidence == [original]


async def test_empty_sources_do_not_call_model(tmp_path: Path) -> None:
    result = await ResearchAssistant(Planner(), ResearchConfig(), "prompt", [], tmp_path).refine(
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

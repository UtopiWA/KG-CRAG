"""按问题挑选原文窗口并提供有来源的原始表格数值。"""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any

from pydantic import Field

from kg_crag.application.tables import locate_pdf_quote, read_page_tables
from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.ingestion.pdf_layout import table_text
from kg_crag.models import Evidence, EvidenceLocation, EvidenceSourceType
from kg_crag.models.domain import StrictModel
from kg_crag.models.ingestion import PageStructure
from kg_crag.models.research import ResearchConfig
from kg_crag.providers import LLMGeneration, LLMProvider, UsageAwareLLMProvider
from kg_crag.providers.structured import json_body
from kg_crag.retrieval.context_windows import (
    broad_question,
    query_windows,
    source_quote,
)


class SourceWindow(StrictModel):
    evidence_id: str
    quote: str = Field(min_length=1, max_length=6000)


class ResearchPlan(StrictModel):
    windows: list[SourceWindow] = Field(default_factory=list, max_length=20)


@dataclass
class ResearchResult:
    evidence: list[Evidence]
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    tables: int = 0
    rejected: int = 0
    status: str = "disabled"
    estimated: bool = False


class ResearchAssistant:
    def __init__(
        self,
        llm: LLMProvider,
        config: ResearchConfig,
        prompt: str,
        papers: list[ProcessedPaper],
        workspace_root: Path,
        pdf_paths: dict[str, Path] | None = None,
    ) -> None:
        self.llm, self.config, self.prompt = llm, config, prompt
        self.papers = {p.paper_id: p for p in papers}
        self.root = workspace_root.resolve()
        self.pdf_paths = pdf_paths or {}

    def expand_sources(self, evidence: list[Evidence]) -> list[Evidence]:
        selected = {e.source_id: e for e in evidence}
        for item in evidence:
            paper = self.papers.get(item.paper_id or "")
            if paper is None:
                continue
            index = next(
                (i for i, c in enumerate(paper.chunks) if c.chunk_id == item.source_id), None
            )
            if index is None:
                continue
            for chunk in paper.chunks[max(0, index - 1) : index + 2]:
                if len(selected) >= self.config.max_sources:
                    break
                selected.setdefault(
                    chunk.chunk_id,
                    Evidence(
                        evidence_id="neighbor-" + chunk.chunk_id,
                        source_id=chunk.chunk_id,
                        paper_id=chunk.paper_id,
                        source_type=EvidenceSourceType.CHUNK,
                        content=chunk.text,
                        location=EvidenceLocation(page=chunk.page_start, section=chunk.section),
                        metadata={"title": paper.paper.title if paper.paper else ""},
                    ),
                )
        return list(selected.values())[: self.config.max_sources]

    def collect_tables(self, evidence: list[Evidence]) -> dict[str, tuple[Evidence, PageStructure]]:
        tables: dict[str, tuple[Evidence, PageStructure]] = {}
        visited: set[tuple[str, int]] = set()
        for item in evidence:
            paper = self.papers.get(item.paper_id or "")
            if paper is None or paper.paper is None:
                continue
            source = self.pdf_paths.get(paper.paper_id)
            if source is None:
                if not paper.paper.pdf_path:
                    continue
                source = self.root / paper.paper.pdf_path
            path = source.resolve()
            if not path.is_relative_to(self.root) or not path.is_file():
                continue
            if len(path.stem) == 64:
                with path.open("rb") as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != path.stem:
                        continue
            if item.location.page is None:
                continue
            chunk = next((c for c in paper.chunks if c.chunk_id == item.source_id), None)
            last_page = (chunk.page_end if chunk else None) or item.location.page
            for page in range(
                item.location.page,
                min(last_page, item.location.page + self.config.max_pages - 1) + 1,
            ):
                key = (paper.paper_id, page)
                if key in visited:
                    continue
                if len(visited) >= self.config.max_pages:
                    return tables
                visited.add(key)
                try:
                    structures = read_page_tables(path, page)
                except (OSError, ValueError, RuntimeError):
                    continue
                table_source = item.model_copy(
                    update={"location": item.location.model_copy(update={"page": page})}
                )
                for structure in structures:
                    identity = hashlib.sha256(
                        f"{key}{structure.model_dump_json()}".encode()
                    ).hexdigest()[:20]
                    tables["table-" + identity] = (table_source, structure)
                    if len(tables) >= self.config.max_tables:
                        return tables
        return tables

    async def refine(
        self,
        question: str,
        evidence: list[Evidence],
        *,
        remaining_repairs: int | None = None,
        feedback: str | None = None,
    ) -> ResearchResult:
        result = ResearchResult(evidence=list(evidence))
        if not self.config.enabled:
            return result
        if not evidence:
            result.status = "no_sources"
            return result
        sources = self.expand_sources(evidence)
        broad = broad_question(question)
        source_limit = (
            self.config.max_sources
            if broad
            else min(self.config.max_sources, self.config.simple_max_sources)
        )
        sources = sources[:source_limit]
        input_limit = (
            self.config.max_input_chars
            if broad
            else min(self.config.max_input_chars, self.config.simple_input_chars)
        )
        try:
            tables = await asyncio.to_thread(self.collect_tables, sources)
        except (OSError, ValueError, RuntimeError):
            tables = {}
        payload: dict[str, Any] = {
            "question": question,
            "tool_feedback": feedback,
            "sources": [
                {
                    "evidence_id": e.evidence_id,
                    "title": e.metadata.get("title"),
                    "section": e.location.section,
                    "page": e.location.page,
                    "text": query_windows(e.content, question, self.config.source_window_chars),
                }
                for e in sources
            ],
        }
        table_evidence = [
            original.model_copy(
                update={
                    "evidence_id": key,
                    "content": table_text(table),
                    "metadata": {
                        **original.metadata,
                        "table_id": key,
                        "original_table": True,
                        "highlight_text": table_text(table)[:8000],
                    },
                }
            )
            for key, (original, table) in tables.items()
        ]
        result.tables = len(table_evidence)

        def include_tables(texts: list[Evidence]) -> list[Evidence]:
            # 两类来源交替，避免后续来源上限把排在正文末尾的原表全部截掉。
            return [
                item
                for pair in zip_longest(texts[: self.config.max_sources], table_evidence)
                for item in pair
                if item is not None
            ]

        result.evidence = include_tables(evidence)
        serialized = json.dumps(payload, ensure_ascii=False)
        while len(serialized) > input_limit:
            if len(payload["sources"]) > max(4, len(evidence)):
                payload["sources"].pop()
            elif len(payload["sources"]) > 1:
                payload["sources"].pop()
            else:
                result.status = "input_limit"
                return result
            serialized = json.dumps(payload, ensure_ascii=False)
        schema = json.dumps(ResearchPlan.model_json_schema(), ensure_ascii=False)
        system = self.prompt + "\nJSON Schema:\n" + schema
        result.calls = 1
        result.estimated = True
        result.input_tokens = len(serialized + system)
        result.output_tokens = self.config.max_output_tokens
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                if isinstance(self.llm, UsageAwareLLMProvider):
                    generation = await self.llm.generate_with_usage(
                        serialized,
                        system_prompt=system,
                        temperature=0,
                    )
                else:
                    generation = LLMGeneration(
                        content=await self.llm.generate(
                            serialized,
                            system_prompt=system,
                            temperature=0,
                        )
                    )
            result.input_tokens = generation.input_tokens or result.input_tokens
            result.output_tokens = generation.output_tokens or max(1, len(generation.content))
            result.estimated = not generation.has_actual_usage
            plan = ResearchPlan.model_validate_json(json_body(generation.content))
        except Exception:
            result.status = "provider_fallback"
            return result
        allowed_sources = {entry["evidence_id"] for entry in payload["sources"]}
        by_id = {e.evidence_id: e for e in sources if e.evidence_id in allowed_sources}
        selected: list[Evidence] = []
        seen: set[str] = set()
        for window in plan.windows:
            original = by_id.get(window.evidence_id)
            quote = source_quote(original.content, window.quote) if original else None
            if original is None or quote is None:
                result.rejected += 1
                continue
            window = window.model_copy(update={"quote": quote})
            identity = (
                "window-"
                + hashlib.sha256((original.source_id + window.quote).encode()).hexdigest()[:24]
            )
            if identity not in seen:
                location = original.location
                paper = self.papers.get(original.paper_id or "")
                if paper and paper.paper:
                    path = self.pdf_paths.get(paper.paper_id)
                    if path is None and paper.paper.pdf_path:
                        path = self.root / paper.paper.pdf_path
                    chunk = next(
                        (c for c in paper.chunks if c.chunk_id == original.source_id), None
                    )
                    if (
                        path
                        and path.resolve().is_relative_to(self.root)
                        and chunk
                        and chunk.page_start
                    ):
                        try:
                            found = await asyncio.to_thread(
                                locate_pdf_quote,
                                path,
                                window.quote,
                                chunk.page_start,
                                min(chunk.page_start + 4, chunk.page_end or chunk.page_start),
                            )
                            if isinstance(found["page"], int):
                                location = location.model_copy(update={"page": found["page"]})
                        except (OSError, ValueError, RuntimeError):
                            pass
                selected.append(
                    original.model_copy(
                        update={
                            "evidence_id": identity,
                            "content": window.quote,
                            "location": location,
                            "metadata": {
                                **original.metadata,
                                "highlight_text": window.quote[:8000],
                                "original_evidence_id": original.evidence_id,
                            },
                        }
                    )
                )
                seen.add(identity)
        if selected:
            result.evidence = include_tables(selected)
        result.status = "refined" if selected else "original_fallback"
        repairs = self.config.max_repairs if remaining_repairs is None else remaining_repairs
        if repairs and result.rejected and not selected:
            repaired = await self.refine(
                question,
                evidence,
                remaining_repairs=repairs - 1,
                feedback="先前选择未通过程序校验。核对原文逐字摘录后重新规划。不要重复无效选择。",
            )
            repaired.calls += result.calls
            repaired.input_tokens += result.input_tokens
            repaired.output_tokens += result.output_tokens
            repaired.rejected += result.rejected
            repaired.estimated = repaired.estimated or result.estimated
            return repaired
        return result

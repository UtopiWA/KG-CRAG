"""按问题挑选原文窗口并提供有来源的原始表格数值。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import OrderedDict
from copy import copy
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import Field

from kg_crag.application.tables import read_page_tables
from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.ingestion.pdf_layout import table_text
from kg_crag.models import Evidence, EvidenceLocation, EvidenceSourceType
from kg_crag.models.domain import StrictModel
from kg_crag.models.ingestion import PageStructure
from kg_crag.models.research import ResearchConfig
from kg_crag.providers import (
    LLMGeneration,
    LLMProvider,
    OpenAICompatibleLLMProvider,
    UsageAwareLLMProvider,
)
from kg_crag.providers.structured import json_body
from kg_crag.retrieval.context_windows import (
    broad_question,
    query_windows,
)
from kg_crag.retrieval.selection import combine_graph_sources, graph_quote, ordered_sources


class ResearchPlan(StrictModel):
    source_ids: list[str] = Field(default_factory=list, max_length=20)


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
        self._table_cache: OrderedDict[tuple[str, int, int, int], list[PageStructure]] = (
            OrderedDict()
        )
        self._cache_lock = Lock()

    def configured(self, config: ResearchConfig) -> ResearchAssistant:
        scoped = copy(self)
        scoped.config = config
        if isinstance(self.llm, OpenAICompatibleLLMProvider):
            scoped.llm = self.llm.configured(max_output_tokens=config.max_output_tokens)
        return scoped

    def _page_tables(self, path: Path, page: int) -> list[PageStructure]:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size, page)
        with self._cache_lock:
            if key in self._table_cache:
                self._table_cache.move_to_end(key)
                return self._table_cache[key]
        tables = read_page_tables(path, page)
        with self._cache_lock:
            self._table_cache[key] = tables
            while len(self._table_cache) > self.config.table_cache_pages:
                self._table_cache.popitem(last=False)
        return tables

    def expand_sources(self, evidence: list[Evidence]) -> list[Evidence]:
        selected: dict[str, Evidence] = {}
        for item in evidence:
            previous = selected.get(item.source_id)
            if previous is None or (graph_quote(item) and not graph_quote(previous)):
                selected[item.source_id] = item
            elif graph_quote(item) and graph_quote(previous):
                selected[item.source_id] = combine_graph_sources(previous, item)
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
        return ordered_sources(list(selected.values()))[: self.config.max_sources]

    def collect_tables(self, evidence: list[Evidence]) -> dict[str, tuple[Evidence, PageStructure]]:
        tables: dict[str, tuple[Evidence, PageStructure]] = {}
        visited: set[tuple[str, int]] = set()
        verified_paths: set[Path] = set()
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
            if len(path.stem) == 64 and path not in verified_paths:
                with path.open("rb") as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != path.stem:
                        continue
                verified_paths.add(path)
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
                    structures = self._page_tables(path, page)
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
        if not self.config.enabled or not evidence:
            result.status = "disabled" if not self.config.enabled else "no_sources"
            return result
        broad = broad_question(question)
        count = (
            self.config.max_sources
            if broad
            else min(self.config.max_sources, self.config.simple_max_sources)
        )
        sources = self.expand_sources(evidence)[:count]
        prepared: list[Evidence] = []
        for source in sources:
            text = query_windows(
                source.content,
                question,
                self.config.source_window_chars,
                anchor=graph_quote(source),
            )
            identity = (
                "window-" + hashlib.sha256((source.source_id + text).encode()).hexdigest()[:24]
            )
            prepared.append(
                source.model_copy(
                    update={
                        "evidence_id": identity,
                        "content": text,
                        "metadata": {
                            **source.metadata,
                            "original_evidence_id": source.evidence_id,
                            "highlight_text": source.content[:8000],
                        },
                    }
                )
            )
        try:
            tables = await asyncio.to_thread(self.collect_tables, sources)
        except (OSError, ValueError, RuntimeError):
            tables = {}
        original_tables = [
            original.model_copy(
                update={
                    "evidence_id": key,
                    "content": query_windows(
                        table_text(table), question, self.config.source_window_chars * 2
                    ),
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
        result.tables = len(original_tables)
        candidates = [
            item
            for pair in zip_longest(prepared, original_tables)
            for item in pair
            if item is not None
        ]
        result.evidence = candidates
        result.status = "extractive"
        if not self.config.model_selection:
            return result
        # 深入档只选择已提供的 ID，不再让模型重复抄录长原文，也不为抄录错误重试。
        payload: dict[str, Any] = {
            "question": question,
            "sources": [
                {"evidence_id": e.evidence_id, "title": e.metadata.get("title"), "text": e.content}
                for e in candidates
            ],
        }
        limit = self.config.max_input_chars if broad else self.config.simple_input_chars
        serialized = json.dumps(payload, ensure_ascii=False)
        while len(serialized) > limit and payload["sources"]:
            payload["sources"].pop()
            serialized = json.dumps(payload, ensure_ascii=False)
        if not payload["sources"]:
            result.status = "input_limit"
            return result
        system = self.prompt + "\nJSON Schema:\n" + json.dumps(ResearchPlan.model_json_schema())
        result.calls, result.estimated = 1, True
        result.input_tokens = max(1, (len(serialized + system) + 2) // 3)
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                if isinstance(self.llm, UsageAwareLLMProvider):
                    generation = await self.llm.generate_with_usage(
                        serialized, system_prompt=system, temperature=0
                    )
                else:
                    generation = LLMGeneration(
                        content=await self.llm.generate(
                            serialized, system_prompt=system, temperature=0
                        )
                    )
            result.input_tokens = (
                generation.input_tokens
                if generation.input_tokens is not None
                else result.input_tokens
            )
            result.output_tokens = (
                generation.output_tokens
                if generation.output_tokens is not None
                else (len(generation.content) + 2) // 3
            )
            result.estimated = not generation.has_actual_usage
            plan = ResearchPlan.model_validate_json(json_body(generation.content))
            allowed = {e["evidence_id"] for e in payload["sources"]}
            selected = set(plan.source_ids) & allowed
            result.rejected = len(set(plan.source_ids) - allowed)
            if selected:
                result.evidence = [
                    e
                    for e in candidates
                    if e.evidence_id in selected or e.metadata.get("original_table")
                ]
                result.status = "refined"
            else:
                result.status = "original_fallback"
        except Exception:
            result.status = "provider_fallback"
        return result

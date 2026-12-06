"""用户选择的图谱来源窗口与本地估价，不调用模型。"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Literal

from pydantic import Field, model_validator

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import KnowledgeConfig, KnowledgeWindow
from kg_crag.knowledge.windows import appendix_section, select_windows
from kg_crag.models.domain import StrictModel

Section = Literal["overview", "method", "experiment", "limitation", "table", "other"]
SECTIONS = {
    "method": r"method|approach|architecture|framework|implementation|design|方法",
    "experiment": r"experiment|evaluat|result|ablation|benchmark|实验|评估",
    "limitation": r"limitation|discussion|conclusion|future|局限|结论",
    "overview": r"abstract|introduction|background|摘要|引言",
    "table": r"table|figure|caption|表格|图注",
}


def default_sections() -> list[Section]:
    return ["overview", "method", "experiment", "limitation", "table", "other"]


class ConstructionOptions(StrictModel):
    paper_ids: list[str] | None = Field(default=None, max_length=200)
    windows_per_paper: int | None = Field(default=8, ge=1, le=128)
    paper_limits: dict[str, int] = Field(default_factory=dict, max_length=200)
    window_tokens: int = Field(default=1000, ge=300, le=2000)
    sections: list[Section] = Field(default_factory=default_sections)
    include_appendix: bool = False
    focus: str = Field(default="", max_length=2000)
    extra_passes: int = Field(default=0, ge=0, le=1)
    review: Literal["standard", "full"] = "full"

    @model_validator(mode="after")
    def valid_selection(self) -> ConstructionOptions:
        if not self.sections or len(set(self.sections)) != len(self.sections):
            raise ValueError("select distinct sections")
        if self.paper_ids is not None and (
            not self.paper_ids or len(set(self.paper_ids)) != len(self.paper_ids)
        ):
            raise ValueError("select distinct indexed papers")
        if any(not 1 <= limit <= 128 for limit in self.paper_limits.values()):
            raise ValueError("paper window limit out of range")
        return self


def selected_windows(
    papers: list[ProcessedPaper],
    options: ConstructionOptions,
    config: KnowledgeConfig,
    max_papers: int,
    max_windows: int,
) -> tuple[list[ProcessedPaper], dict[str, list[KnowledgeWindow]]]:
    available = {p.paper_id: p for p in papers}
    selected = set(available if options.paper_ids is None else options.paper_ids)
    if not selected <= available.keys() or not 1 <= len(selected) <= max_papers:
        raise ValueError("only current indexed papers may be selected")
    if not options.paper_limits.keys() <= selected:
        raise ValueError("per-paper limits must belong to selected papers")
    configuration = KnowledgeConfig.model_validate(
        {
            **config.model_dump(),
            "window_chars": round(options.window_tokens * config.chars_per_token),
        }
    )
    result: dict[str, list[KnowledgeWindow]] = {}
    sources = [available[key] for key in sorted(selected)]
    for paper in sources:
        title = paper.paper.title if paper.paper else paper.paper_id
        ordered = sorted(paper.chunks, key=lambda c: (c.ordinal, c.chunk_id))
        references = next(
            (
                c.ordinal
                for c in ordered
                if re.match(
                    r"^\s*(?:\d+[.\s]*)?(references|bibliography)\b",
                    c.section or c.text[:100],
                    re.I,
                )
            ),
            None,
        )
        chunks = []
        for chunk in ordered:
            section = chunk.section or chunk.text[:180]
            if re.match(r"^\s*(?:\d+[.\s]*)?(references|bibliography)\b", section, re.I):
                continue
            appendix = appendix_section(section, title)
            if not options.include_appendix and (
                appendix or (references is not None and chunk.ordinal >= references)
            ):
                continue
            group = next(
                (key for key, pattern in SECTIONS.items() if re.search(pattern, section, re.I)),
                "other",
            )
            if group in options.sections:
                chunks.append(chunk)
        quota = options.paper_limits.get(paper.paper_id, options.windows_per_paper)
        result[paper.paper_id] = select_windows(
            replace(paper, chunks=tuple(chunks)),
            configuration,
            quota if quota is not None else max_windows + 1,
            exact_dedup=True,
        )
        if sum(map(len, result.values())) > max_windows:
            raise ValueError("selected source exceeds window limit")
    if any(not value for value in result.values()):
        raise ValueError("selected papers have no usable text in the chosen sections")
    return sources, result


def estimate_cost(
    windows: dict[str, list[KnowledgeWindow]],
    options: ConstructionOptions,
    config: KnowledgeConfig,
    prompt_chars: int,
    schema_chars: int = 0,
) -> dict[str, Any]:
    # 包含完整提示词、Schema预留、输出、复核、归一和有限重试；不是供应商精确分词。
    per_paper = []
    total_low = total_high = 0
    for paper_id, selected in windows.items():
        low = high = 0
        for window in selected:
            source = len(window.text) / config.chars_per_token
            base = (source + prompt_chars / config.chars_per_token + 350) * (
                1 + options.extra_passes
            )
            review = source + 900
            low += round(base + review)
            high += round((base + config.max_output_tokens + review + 500) * 1.25)
        if selected:
            low += 500
            high += 3000 if options.review == "full" else 1500
        total_low += low
        total_high += high
        per_paper.append({"paper_id": paper_id, "windows": len(selected), "low": low, "high": high})
    schema = schema_chars / config.chars_per_token
    return {
        "low": total_low + max(3000, round(schema + config.max_output_tokens / 2)),
        "high": total_high
        + max(12000, round((schema + config.max_output_tokens) * config.max_attempts)),
        "papers": per_paper,
    }

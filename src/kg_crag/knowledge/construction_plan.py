"""用户选择的图谱来源窗口与本地估价，不调用模型。"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from typing import Any, Literal

from pydantic import Field, model_validator

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.builds import BuildConfig
from kg_crag.knowledge.models import KnowledgeConfig, KnowledgeWindow
from kg_crag.knowledge.windows import appendix_section, select_windows
from kg_crag.models.domain import StrictModel

Section = Literal["overview", "method", "experiment", "limitation", "table", "other"]
BASELINE_FIELDS = {
    "estimate_output_fraction",
    "estimate_consistency_fraction",
    "schema_paper_chars",
}
COST_STAGES = ("schema", "extract", "review", "publication")


@dataclass(frozen=True)
class CostHistory:
    factors: dict[str, float]
    counts: dict[str, int]
    margin: float
    samples: int = 0


def cost_basis(config: KnowledgeConfig) -> dict[str, Any]:
    return {
        "version": "stage-work-v1",
        "max_output_tokens": config.max_output_tokens,
        "chars_per_token": config.chars_per_token,
        "max_facts_per_window": config.max_facts_per_window,
    }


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


def _conservative_cost(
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


def estimate_cost(
    windows: dict[str, list[KnowledgeWindow]],
    options: ConstructionOptions,
    config: KnowledgeConfig,
    prompt_chars: int,
    schema_chars: int = 0,
    *,
    review_prompt_chars: int = 0,
    normalize_prompt_chars: int = 0,
    build_config: BuildConfig | None = None,
    history: CostHistory | None = None,
) -> dict[str, Any]:
    settings = build_config or BuildConfig()
    conservative = _conservative_cost(windows, options, config, prompt_chars, schema_chars)
    output = config.max_output_tokens * settings.estimate_output_fraction
    schema = schema_chars / config.chars_per_token + output
    papers: list[dict[str, Any]] = []
    stages = {"schema": round(schema), "extract": 0, "review": 0, "publication": 0}
    decision_chars = len(
        json.dumps(
            {
                "claim_id": "c12",
                "supported": True,
                "identifiable": True,
                "types_correct": True,
                "direction_correct": True,
            }
        )
    )
    for paper_id, selected in windows.items():
        units: list[dict[str, Any]] = []
        for window in selected:
            source = len(window.text) / config.chars_per_token
            extraction = (source + prompt_chars / config.chars_per_token + output) * (
                1 + options.extra_passes
            ) + options.extra_passes * output
            # 复核输入包含候选JSON，输出只有逐项判断，不按抽取输出硬限算满。
            review = (
                source
                + review_prompt_chars / config.chars_per_token
                + output * (1 + options.extra_passes)
                + config.max_facts_per_window
                * decision_chars
                / config.chars_per_token
                * settings.estimate_output_fraction
                * (1 + options.extra_passes)
            )
            stages["extract"] += round(extraction)
            stages["review"] += round(review)
            units.append(
                {
                    "window_id": window.window_id,
                    "expected": round(extraction) + round(review),
                    "baseline_extract": round(extraction),
                    "baseline_review": round(review),
                }
            )
        publication = round(
            normalize_prompt_chars / config.chars_per_token
            + output
            + (
                len(units) * output * settings.estimate_consistency_fraction
                if options.review == "full"
                else 0
            )
        )
        stages["publication"] += publication
        subtotal = sum(w["expected"] for w in units) + publication
        papers.append(
            {
                "paper_id": paper_id,
                "windows": len(units),
                "low": math.floor(subtotal * (1 - settings.estimate_margin)),
                "high": math.ceil(subtotal * (1 + settings.estimate_margin)),
                "units": units,
                "publication": publication,
            }
        )
    baseline_stages = dict(stages)
    baseline_expected = sum(baseline_stages.values())
    history = history or CostHistory(
        dict.fromkeys(COST_STAGES, 1.0), dict.fromkeys(COST_STAGES, 0), settings.estimate_margin
    )
    factors, margin = history.factors, history.margin
    # 分阶段修正显示价格，保留原单价，安全准入不能使用历史折扣。
    stages = dict.fromkeys(COST_STAGES, 0)
    stages["schema"] = round(baseline_stages["schema"] * factors["schema"])
    for paper in papers:
        paper["baseline_publication"] = paper["publication"]
        for unit in paper["units"]:
            adjusted_extract = round(float(unit["baseline_extract"]) * factors["extract"])
            adjusted_review = round(float(unit["baseline_review"]) * factors["review"])
            unit["expected"] = adjusted_extract + adjusted_review
            stages["extract"] += adjusted_extract
            stages["review"] += adjusted_review
        paper["publication"] = round(paper["publication"] * factors["publication"])
        stages["publication"] += paper["publication"]
        subtotal = sum(w["expected"] for w in paper["units"]) + paper["publication"]
        paper["low"] = max(0, math.floor(subtotal * (1 - margin)))
        paper["high"] = math.ceil(subtotal * (1 + margin))
    expected = sum(stages.values())
    return {
        "version": "stage-cost-v4-units",
        "baseline_expected": baseline_expected,
        "baseline_stages": baseline_stages,
        "baseline_settings": settings.model_dump(include=BASELINE_FIELDS),
        "baseline_schema": baseline_stages["schema"],
        "cost_profile": cost_basis(config),
        "history_factor": expected / baseline_expected,
        "history_factors": factors,
        "history_samples": history.samples,
        "history_stage_samples": history.counts,
        "expected": expected,
        "low": max(0, math.floor(expected * (1 - margin))),
        "high": math.ceil(expected * (1 + margin)),
        "safety_high": max(conservative["high"], math.ceil(expected * (1 + margin))),
        "schema": stages["schema"],
        "stages": stages,
        "papers": papers,
        "margin": margin,
    }


def remaining_cost(
    manifest: dict[str, Any], draft: dict[str, Any], report: list[dict[str, Any]]
) -> dict[str, Any]:
    """后台按冻结单价扣除完成工作，不重估或校准用户看到的计划。"""
    original = manifest["estimate"]
    units = {w["window_id"]: w["expected"] for p in original["papers"] for w in p["units"]}
    done = set()
    for sample in draft["samples"]:
        key = sample.get("window_id")
        if key not in units or sample.get("reason") == "processing_failed":
            continue
        done.add(key)
    for record, summary in zip(manifest["papers"], report, strict=True):
        done.update(record["windows"][: summary["completed_windows"]])
    margin = original["margin"]
    work = sum(cost for key, cost in units.items() if key not in done)
    unfinished = {p["paper_id"] for p in report if p["status"] not in {"completed", "empty"}}
    overhead = sum(p["publication"] for p in original["papers"] if p["paper_id"] in unfinished)
    safety_overhead = sum(
        p.get("baseline_publication", p["publication"])
        for p in original["papers"]
        if p["paper_id"] in unfinished
    )
    if draft.get("schema") is None:
        overhead += original["schema"]
        safety_overhead += original.get("baseline_schema", original["schema"])
    expected = round(work + overhead)
    fraction = max(0, len(units) - len(done)) / max(1, len(units))
    # 保守准入与前台固定估算各自独立，已做工作不重复占用剩余额度。
    safety = (
        max(
            math.ceil(original["safety_high"] * fraction),
            safety_overhead,
            math.ceil(expected * (1 + margin)),
        )
        if expected
        else 0
    )
    return {
        "expected": expected,
        "low": max(0, math.floor(work * (1 - margin) + overhead * (1 - original["margin"]))),
        "high": math.ceil(work * (1 + margin) + overhead * (1 + original["margin"])),
        "safety_high": safety,
    }

"""按实际阶段工作量校准新估价，总账始终保留全部试抽和重试费用。"""

from __future__ import annotations

import json
import math
from collections import Counter
from statistics import median
from typing import Any

from kg_crag.knowledge.builds import BuildConfig
from kg_crag.knowledge.construction_plan import (
    BASELINE_FIELDS,
    COST_STAGES,
    ConstructionOptions,
    CostHistory,
)
from kg_crag.knowledge.store import KnowledgeStore


def _raw_stages(cost: dict[str, Any]) -> dict[str, float] | None:
    if cost["version"] == "stage-cost-v4-units":
        values = cost.get("baseline_stages", {})
    else:
        # v3曾统一缩放各阶段；只恢复未修正分母，不从已经打折的总价再学习。
        factor = cost.get("history_factor", 1.0)
        if not isinstance(factor, int | float) or factor <= 0:
            return None
        values = {key: value / factor for key, value in cost.get("stages", {}).items()}
    if any(
        not isinstance(values.get(key), int | float)
        or not math.isfinite(values[key])
        or values[key] <= 0
        for key in COST_STAGES
    ):
        return None
    return {key: float(values[key]) for key in COST_STAGES}


def _work_ratios(
    plan: dict[str, Any], groups: list[dict[str, Any]], minimum: int
) -> dict[str, float] | None:
    cost = plan["estimate"]
    raw = _raw_stages(cost)
    extracts = [g for g in groups if g["phase"] == "extract"]
    if raw is None or len(extracts) < minimum:
        return None
    papers = {p["paper_id"]: p for p in cost["papers"]}
    if any(g["paper"] not in papers for g in extracts):
        return None
    counts = Counter(g["paper"] for g in extracts)
    combined = sum(u["expected"] for p in papers.values() for u in p["units"])
    if not combined:
        return None
    denominator = dict.fromkeys(COST_STAGES, 0.0)
    for paper_id, paper in papers.items():
        units = paper["units"]
        if not units:
            return None
        work = len(units) * (1 + plan["options"]["extra_passes"])
        fraction = counts[paper_id] / work
        if cost["version"] == "stage-cost-v4-units":
            denominator["extract"] += sum(u["baseline_extract"] for u in units) * fraction
            denominator["review"] += sum(u["baseline_review"] for u in units) * fraction
        else:
            # 旧计划未拆逐窗阶段单价，用论文的原窗口份额近似分配阶段基线。
            share = sum(u["expected"] for u in units) / combined
            denominator["extract"] += raw["extract"] * share * fraction
            denominator["review"] += raw["review"] * share * fraction
    denominator["schema"] = raw["schema"] * sum(g["phase"] == "schema" for g in groups)
    denominator["publication"] = raw["publication"]
    actual = dict.fromkeys(COST_STAGES, 0)
    for group in groups:
        phase = "publication" if group["phase"] == "resolve" else group["phase"]
        if phase not in actual:
            return None
        actual[phase] += group["tokens"]
    return {key: actual[key] / value for key, value in denominator.items() if value > 0}


def historical_cost_profile(
    store: KnowledgeStore,
    *,
    model: str,
    recipe: str,
    options: ConstructionOptions,
    config: BuildConfig,
    profile: dict[str, Any],
    origin: str | None = None,
) -> CostHistory:
    ratios: dict[str, list[float]] = {key: [] for key in COST_STAGES}
    basis = config.model_dump(include=BASELINE_FIELDS)
    legacy_basis = BuildConfig().model_dump(include=BASELINE_FIELDS)
    samples = 0
    with store.connect() as db:
        rows = db.execute(
            "SELECT b.id,b.manifest,d.payload FROM graph_builds b "
            "JOIN graph_designs d ON d.id=b.id WHERE b.state='completed' "
            "ORDER BY b.created DESC,b.id LIMIT ?",
            (config.estimate_history_limit,),
        ).fetchall()
        for row in rows:
            plan, draft = json.loads(row["manifest"]), json.loads(row["payload"])
            cost, previous = plan.get("estimate", {}), plan.get("options", {})
            saved_basis = cost.get("baseline_settings")
            version = cost.get("version")
            if (
                plan.get("model") != model
                or version not in {"stage-cost-v2", "stage-cost-v3-history", "stage-cost-v4-units"}
                or (saved_basis != basis if saved_basis is not None else basis != legacy_basis)
                or (origin and plan.get("cost_origin") not in {None, origin})
                or not draft.get("approved")
                or plan.get("planned_windows", 0) < config.estimate_history_min_windows
                or any(previous.get(k) != getattr(options, k) for k in ("review", "extra_passes"))
            ):
                continue
            if version == "stage-cost-v4-units":
                if cost.get("cost_profile") != profile:
                    continue
            elif plan.get("recipe") != recipe:
                continue
            # 每行是一个逻辑任务，自动重试费用求和，多次手动试抽则有各自任务。
            groups = [
                dict(r)
                for r in db.execute(
                    "SELECT c.task,c.phase,t.paper,SUM(c.input+c.output) AS tokens,"
                    "SUM(c.status<>'actual') AS unknown FROM calls c "
                    "LEFT JOIN tasks t ON t.campaign=c.campaign AND t.key=c.task "
                    "WHERE c.campaign=? GROUP BY c.task,c.phase,t.paper",
                    (row["id"],),
                )
            ]
            if not groups or any(g["unknown"] for g in groups):
                continue
            values = _work_ratios(plan, groups, config.estimate_history_min_windows)
            if values is None:
                continue
            samples += 1
            # 一个构建每阶段只贡献一个比率，反复试抽不获得额外历史权重。
            for phase, value in values.items():
                ratios[phase].append(value)
    factors = {
        key: min(config.estimate_factor_max, max(config.estimate_factor_min, median(values)))
        if values
        else 1.0
        for key, values in ratios.items()
    }
    margin = max(
        [config.estimate_margin]
        + [abs(value / factors[key] - 1) for key, values in ratios.items() for value in values]
    )
    return CostHistory(
        factors, {key: len(values) for key, values in ratios.items()}, margin, samples
    )

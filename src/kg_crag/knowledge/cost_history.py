"""以兼容完整构建的实际/原始估价比率作一次修正，不启动模型调用。"""

from __future__ import annotations

import json
from statistics import median

from kg_crag.knowledge.builds import BuildConfig
from kg_crag.knowledge.construction_plan import BASELINE_FIELDS, ConstructionOptions
from kg_crag.knowledge.store import KnowledgeStore


def historical_cost_factor(
    store: KnowledgeStore,
    *,
    model: str,
    recipe: str,
    options: ConstructionOptions,
    config: BuildConfig,
    origin: str | None = None,
) -> tuple[float, float, int]:
    ratios: list[float] = []
    basis = config.model_dump(include=BASELINE_FIELDS)
    legacy_basis = BuildConfig().model_dump(include=BASELINE_FIELDS)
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
            if (
                plan.get("model") != model
                or plan.get("recipe") != recipe
                or cost.get("version") not in {"stage-cost-v2", "stage-cost-v3-history"}
                or (saved_basis != basis if saved_basis is not None else basis != legacy_basis)
                or (origin and plan.get("cost_origin") not in {None, origin})
                or draft.get("revision") != 1
                or not draft.get("approved")
                or plan.get("planned_windows", 0) < config.estimate_history_min_windows
                or any(
                    previous.get(k) != getattr(options, k)
                    for k in ("review", "extra_passes", "focus")
                )
            ):
                continue
            # v2的expected尚未修正；新版必须使用原始分母，避免反复打折。
            baseline = cost.get("baseline_expected")
            if baseline is None and cost.get("version") == "stage-cost-v2":
                baseline = cost.get("expected")
            if not baseline or baseline <= 0:
                continue
            calls = db.execute(
                "SELECT COUNT(*),SUM(input+output),SUM(status<>'actual') "
                "FROM calls WHERE campaign=?",
                (row["id"],),
            ).fetchone()
            extracted = db.execute(
                "SELECT COUNT(*) FROM tasks WHERE campaign=? AND phase='extract' AND status='done'",
                (row["id"],),
            ).fetchone()[0]
            if (
                not calls[0]
                or calls[2]
                or not calls[1]
                or extracted != plan["planned_windows"] * (1 + options.extra_passes)
            ):
                continue
            ratios.append(calls[1] / baseline)
    if not ratios:
        return 1.0, config.estimate_margin, 0
    factor = min(config.estimate_factor_max, max(config.estimate_factor_min, median(ratios)))
    margin = max(config.estimate_margin, max(abs(r / factor - 1) for r in ratios))
    return factor, margin, len(ratios)

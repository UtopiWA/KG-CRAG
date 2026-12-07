"""阶段单位成本、完整总账、冷启动与冻结计划；使用临时账本。"""

import json
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_graph_construction import setup

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.construction import GraphConstruction
from kg_crag.knowledge.construction_plan import (
    COST_STAGES,
    ConstructionOptions,
    CostHistory,
    cost_basis,
    remaining_cost,
)
from kg_crag.knowledge.cost_history import historical_cost_profile


def history(
    construction: GraphConstruction,
    papers: list[ProcessedPaper],
    *,
    actual: int = 700,
    baseline: int = 1000,
    changes: dict[str, Any] | None = None,
    revisions: int = 1,
    retries: int = 1,
    unknown: bool = False,
    reused: bool = False,
    state: str = "completed",
    legacy: str | None = None,
    no_review: bool = False,
    no_schema: bool = False,
) -> str:
    plan = construction.plan(papers, ConstructionOptions())
    identifier = construction.create(plan)
    row = construction.repo.get(identifier)
    manifest = row["manifest"]
    if changes:
        manifest.update(changes)
    cost = manifest["estimate"]
    cost.update(
        baseline_expected=baseline * 4,
        baseline_schema=baseline,
        baseline_stages=dict.fromkeys(COST_STAGES, baseline),
        expected=round(baseline * 4 * 0.7),
        stages=dict.fromkeys(COST_STAGES, round(baseline * 0.7)),
        history_factor=0.7,
    )
    paper = cost["papers"][0]
    paper.update(publication=round(baseline * 0.7), baseline_publication=baseline)
    paper["units"][0].update(
        expected=round(baseline * 2 * 0.7), baseline_extract=baseline, baseline_review=baseline
    )
    if legacy:
        cost.pop("baseline_stages")
        cost.pop("cost_profile")
        cost.update(version=legacy)
        if legacy == "stage-cost-v2":
            cost.pop("baseline_expected")
            cost.pop("baseline_settings")
            cost.pop("history_factor")
            cost.update(expected=baseline * 4, stages=dict.fromkeys(COST_STAGES, baseline))
    with construction.runner.store.connect() as db:
        db.execute(
            "UPDATE graph_builds SET manifest=? WHERE id=?", (json.dumps(manifest), identifier)
        )
    draft = construction.get(identifier)
    draft.update(revision=revisions, approved=True, phase="completed")
    construction.save(identifier, draft)
    store = construction.runner.store
    for phase in ("schema", "extract", "review", "resolve"):
        if (phase == "schema" and no_schema) or (phase == "review" and no_review):
            continue
        if reused and phase in {"extract", "review"}:
            continue
        for number in range(1 if phase == "resolve" else revisions):
            key = f"{phase}-{number}"
            store.add_task(identifier, key, phase, "" if phase == "schema" else "p")
            for _ in range(retries if phase == "extract" else 1):
                call = store.reserve(identifier, key, phase, max(1000, actual))
                missing = unknown and phase == "schema"
                store.settle(call, None if missing else actual, None if missing else 0)
            store.finish_task(identifier, key, result={"claims": []})
    row["report"][0].update(status="completed", completed_windows=1)
    construction.repo.save(identifier, state, manifest, row["report"])
    return identifier


def profile(construction: GraphConstruction, *, origin: str | None = None) -> CostHistory:
    return historical_cost_profile(
        construction.runner.store,
        model=construction.runner.model,
        recipe=construction.recipe,
        options=ConstructionOptions(),
        config=construction.builder.config,
        profile=cost_basis(construction.runner.config),
        origin=origin,
    )


def test_no_history_preserves_structural_formula_and_safety(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    result = profile(construction)
    assert result.factors == dict.fromkeys(COST_STAGES, 1)
    assert result.counts == dict.fromkeys(COST_STAGES, 0) and result.samples == 0
    cost = construction.plan(papers, ConstructionOptions())["estimate"]
    assert cost["expected"] == cost["baseline_expected"] == sum(cost["baseline_stages"].values())
    assert cost["stages"] == cost["baseline_stages"]
    assert cost["low"] < cost["expected"] < cost["high"] <= cost["safety_high"]
    assert provider.calls == 0


@pytest.mark.parametrize("legacy", [None, "stage-cost-v2", "stage-cost-v3-history"])
def test_original_stage_baselines_prevent_repeated_discount(
    tmp_path: Path, legacy: str | None
) -> None:
    construction, papers, provider = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    baseline = construction.plan(papers, ConstructionOptions())["estimate"]
    history(construction, papers, legacy=legacy)
    history(construction, papers, actual=1500, baseline=2000)
    result = profile(construction)
    assert result.factors == pytest.approx(dict.fromkeys(COST_STAGES, 0.725))
    assert result.margin == 0.25 and result.samples == 2
    cost = construction.plan(papers, ConstructionOptions())["estimate"]
    assert cost["baseline_expected"] == baseline["expected"]
    assert cost["expected"] == sum(cost["stages"].values())
    assert cost["expected"] == cost["schema"] + sum(
        p["publication"] + sum(u["expected"] for u in p["units"]) for p in cost["papers"]
    )
    assert cost["history_samples"] == 2 and cost["safety_high"] >= baseline["safety_high"]
    assert provider.calls == 0


def test_multiple_trials_preserve_total_without_inflating_unit_cost(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    first = history(construction, papers)
    total = construction.runner.store.status(first)["settled_tokens"]
    repeated = history(construction, papers, revisions=3)
    status = construction.runner.store.status(repeated)
    assert total == 2800 and status["settled_tokens"] == 7000 and status["calls"] == 10
    assert profile(construction).factors == pytest.approx(dict.fromkeys(COST_STAGES, 0.7))
    assert profile(construction).samples == 2
    assert construction.runner.store.status(repeated) == status


def test_retries_cost_more_without_becoming_extra_work_units(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    identifier = history(construction, papers, retries=2)
    result = profile(construction)
    assert result.factors["extract"] == pytest.approx(1.4)
    assert result.factors["review"] == pytest.approx(0.7)
    assert result.counts["extract"] == 1
    assert construction.runner.store.status(identifier)["settled_tokens"] == 3500


def test_builds_are_equally_weighted_regardless_of_trial_count(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    history(construction, papers, actual=600, revisions=10)
    history(construction, papers, actual=1400)
    assert profile(construction).factors == pytest.approx(dict.fromkeys(COST_STAGES, 1.0))
    assert profile(construction).counts == dict.fromkeys(COST_STAGES, 2)


def test_skipped_review_is_learned_and_missing_stage_falls_back(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    history(construction, papers, no_review=True, no_schema=True)
    result = profile(construction)
    assert result.factors["review"] == construction.builder.config.estimate_factor_min
    assert result.counts["review"] == 1
    assert result.factors["schema"] == 1 and result.counts["schema"] == 0
    assert result.factors["extract"] == pytest.approx(0.7)


@pytest.mark.parametrize(
    "case",
    ["model", "origin", "options", "settings", "profile", "unknown", "reused", "partial", "short"],
)
def test_incompatible_or_incomplete_history_is_excluded(tmp_path: Path, case: str) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    arguments: dict[str, Any] = {}
    if case == "model":
        arguments["changes"] = {"model": "different"}
    elif case == "origin":
        arguments["changes"] = {"cost_origin": "another-provider"}
    elif case == "options":
        arguments["changes"] = {"options": ConstructionOptions(review="standard").model_dump()}
    elif case in {"unknown", "reused"}:
        arguments[case] = True
    elif case == "partial":
        arguments["state"] = "completed_with_errors"
    history(construction, papers, **arguments)
    if case == "short":
        construction.builder.config.estimate_history_min_windows = 8
    if case == "settings":
        construction.builder.config.estimate_output_fraction = 0.3
    if case == "profile":
        construction.runner.config = construction.runner.config.model_copy(
            update={"max_output_tokens": 1600}
        )
    result = profile(construction, origin="current-provider")
    assert result.factors == dict.fromkeys(COST_STAGES, 1) and result.samples == 0


def test_new_cost_profile_can_cross_prompt_recipe_but_legacy_cannot(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    history(construction, papers, changes={"recipe": "another-recipe"})
    assert profile(construction).samples == 1
    history(construction, papers, legacy="stage-cost-v3-history", changes={"recipe": "old"})
    assert profile(construction).samples == 1


def test_factors_are_bounded_and_only_recent_records_are_read(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    history(construction, papers, actual=50)
    assert profile(construction).factors == dict.fromkeys(COST_STAGES, 0.5)
    history(construction, papers, actual=6000)
    construction.builder.config.estimate_history_limit = 1
    assert profile(construction).factors == dict.fromkeys(COST_STAGES, 1.5)
    assert profile(construction).samples == 1


def test_new_history_does_not_change_saved_plan_or_discount_safety_overhead(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    history(construction, papers)
    plan = construction.plan(papers, ConstructionOptions())
    identifier = construction.create(plan)
    history(construction, papers, actual=1200)
    assert construction.detail(identifier)["estimate"] == plan["estimate"]
    assert construction.plan(papers, ConstructionOptions())["preview_id"] != plan["preview_id"]
    manifest = plan["manifest"]
    draft = {"schema": {}, "samples": [{"window_id": manifest["papers"][0]["windows"][0]}]}
    remaining = remaining_cost(manifest, draft, construction.repo.get(identifier)["report"])
    assert remaining["safety_high"] >= manifest["estimate"]["papers"][0]["baseline_publication"]

"""轻量历史估价的兼容性、真实计量、固定计划及不重复缩放。"""

import json
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_graph_construction import setup

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.construction import GraphConstruction
from kg_crag.knowledge.construction_plan import ConstructionOptions, remaining_cost
from kg_crag.knowledge.cost_history import historical_cost_factor


def history(
    construction: GraphConstruction,
    papers: list[ProcessedPaper],
    *,
    actual: int = 700,
    baseline: int = 1000,
    changes: dict[str, Any] | None = None,
    revision: int = 1,
    unknown: bool = False,
    reused: bool = False,
    state: str = "completed",
    legacy: bool = False,
) -> str:
    plan = construction.plan(papers, ConstructionOptions())
    identifier = construction.create(plan)
    row = construction.repo.get(identifier)
    manifest = row["manifest"]
    if changes:
        manifest.update(changes)
    manifest["estimate"].update(baseline_expected=baseline, expected=round(baseline * 0.7))
    if legacy:
        manifest["estimate"].pop("baseline_expected")
        manifest["estimate"].pop("baseline_settings")
        manifest["estimate"].update(version="stage-cost-v2", expected=baseline)
    with construction.runner.store.connect() as db:
        db.execute(
            "UPDATE graph_builds SET manifest=? WHERE id=?", (json.dumps(manifest), identifier)
        )
    draft = construction.get(identifier)
    draft.update(revision=revision, approved=True, phase="completed")
    construction.save(identifier, draft)
    store = construction.runner.store
    call = store.reserve(identifier, "extract", "extract", max(1000, actual))
    store.settle(call, None if unknown else actual, None if unknown else 0)
    if not reused:
        store.add_task(identifier, "extract", "extract", "p")
        store.finish_task(identifier, "extract", result={"claims": []})
    row["report"][0].update(status="completed", completed_windows=1)
    construction.repo.save(identifier, state, manifest, row["report"])
    return identifier


def profile(
    construction: GraphConstruction, *, origin: str | None = None
) -> tuple[float, float, int]:
    return historical_cost_factor(
        construction.runner.store,
        model=construction.runner.model,
        recipe=construction.recipe,
        options=ConstructionOptions(),
        config=construction.builder.config,
        origin=origin,
    )


def test_history_median_uses_original_baseline_not_corrected_estimate(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    assert profile(construction) == (1, 0.25, 0)
    baseline = construction.plan(papers, ConstructionOptions())["estimate"]
    history(construction, papers, legacy=True)
    history(construction, papers, actual=1500, baseline=2000)
    factor, margin, count = profile(construction)
    assert factor == pytest.approx(0.725) and margin == 0.25 and count == 2
    estimate = construction.plan(papers, ConstructionOptions())["estimate"]
    assert estimate["baseline_expected"] == baseline["expected"]
    assert estimate["expected"] == sum(estimate["stages"].values())
    assert estimate["history_samples"] == 2
    assert estimate["safety_high"] >= baseline["safety_high"]
    assert provider.calls == 0


@pytest.mark.parametrize(
    "case",
    [
        "model",
        "recipe",
        "origin",
        "options",
        "settings",
        "revision",
        "unknown",
        "reused",
        "partial",
        "short",
    ],
)
def test_incompatible_or_incomplete_history_is_excluded(tmp_path: Path, case: str) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    options: dict[str, Any] = {}
    if case in {"model", "recipe"}:
        options["changes"] = {case: "different"}
    elif case == "origin":
        options["changes"] = {"cost_origin": "another-provider"}
    elif case == "options":
        options["changes"] = {"options": ConstructionOptions(review="standard").model_dump()}
    elif case == "revision":
        options["revision"] = 2
    elif case in {"unknown", "reused"}:
        options[case] = True
    elif case == "partial":
        options["state"] = "completed_with_errors"
    history(construction, papers, **options)
    if case == "short":
        construction.builder.config.estimate_history_min_windows = 8
    if case == "settings":
        construction.builder.config.estimate_output_fraction = 0.3
    assert profile(construction, origin="current-provider") == (1, 0.25, 0)


def test_factors_are_bounded_and_only_recent_records_are_read(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    construction.builder.config.estimate_history_min_windows = 1
    history(construction, papers, actual=50)
    assert profile(construction)[0] == 0.5
    history(construction, papers, actual=6000)
    construction.builder.config.estimate_history_limit = 1
    assert profile(construction)[0] == 1.5
    assert profile(construction)[2] == 1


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
    report = construction.repo.get(identifier)["report"]
    remaining = remaining_cost(manifest, draft, report)
    assert remaining["safety_high"] >= manifest["estimate"]["papers"][0]["baseline_publication"]

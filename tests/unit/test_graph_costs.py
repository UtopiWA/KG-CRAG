"""估价口径、实际计量与增量覆盖，不调用真实模型。"""

import json
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_graph_construction import setup

from kg_crag.knowledge.construction_plan import ConstructionOptions, remaining_cost


def test_expected_cost_separates_safety_and_preserves_start_guard(tmp_path: Path) -> None:
    construction, papers, provider = setup(tmp_path)
    plan = construction.plan(papers, ConstructionOptions())
    cost = plan["estimate"]
    assert cost["low"] < cost["expected"] < cost["high"] <= cost["safety_high"]
    assert sum(cost["stages"].values()) == cost["expected"]
    assert cost["papers"][0]["windows"] == plan["windows"]
    assert cost["papers"][0]["low"] < cost["papers"][0]["high"]
    assert cost["high"] / cost["low"] < 2
    more = construction.plan(papers, ConstructionOptions(extra_passes=1))
    assert more["estimate"]["expected"] > cost["expected"]
    standard = construction.plan(papers, ConstructionOptions(review="standard"))
    assert standard["estimate"]["expected"] < cost["expected"]
    plan["hard_limit"] = cost["high"] - 1
    plan["estimate"]["high"] = 1
    with pytest.raises(ValueError, match="safety limit"):
        construction.create(plan)
    assert provider.calls == 0


def estimate_fixture() -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    manifest = {
        "papers": [{"paper_id": "p", "windows": ["a", "b", "c"]}],
        "estimate": {
            "margin": 0.25,
            "schema": 100,
            "safety_high": 1200,
            "papers": [
                {
                    "paper_id": "p",
                    "publication": 50,
                    "units": [
                        {"window_id": k, "expected": n}
                        for k, n in zip("abc", [100, 200, 300], strict=True)
                    ],
                }
            ],
        },
    }
    return (
        manifest,
        {"schema": {}, "samples": []},
        [{"paper_id": "p", "status": "pending", "completed_windows": 0}],
    )


def test_remaining_safety_uses_frozen_prices_and_counts_completion_once() -> None:
    manifest, draft, report = estimate_fixture()
    draft["samples"] = [
        {"window_id": "b", "usage": {"calls": 2, "input_tokens": 70, "output_tokens": 30}}
    ]
    result = remaining_cost(manifest, draft, report)
    assert result["expected"] == 450
    assert result["safety_high"] >= 800
    draft["samples"][0]["usage"]["input_tokens"] = 99999
    assert remaining_cost(manifest, draft, report) == result
    report[0]["completed_windows"] = 2
    assert remaining_cost(manifest, draft, report)["expected"] == 350
    report[0].update(status="completed", completed_windows=3)
    assert remaining_cost(manifest, draft, report)["expected"] == 0
    assert remaining_cost(manifest, draft, report)["safety_high"] == 0


def test_failed_windows_still_need_budget_and_schema_is_counted_once() -> None:
    manifest, draft, report = estimate_fixture()
    draft["schema"] = None
    draft["samples"] = [
        {
            "window_id": "a",
            "reason": "processing_failed",
            "usage": {"calls": 1, "input_tokens": 1, "output_tokens": 1},
        }
    ]
    result = remaining_cost(manifest, draft, report)
    assert result["expected"] == 750
    draft["schema"] = {}
    draft["samples"] = [{"window_id": "a", "usage": None}]
    result = remaining_cost(manifest, draft, report)
    assert result["expected"] == 550
    draft["samples"] = []
    assert remaining_cost(manifest, draft, report)["expected"] == 650


async def test_fixed_estimate_survives_usage_reuse_completion_and_legacy_fallback(
    tmp_path: Path,
) -> None:
    construction, papers, provider = setup(tmp_path)
    plan = construction.plan(papers, ConstructionOptions())
    identifier = construction.create(plan)
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    detail = construction.detail(identifier)
    assert detail["samples"][0]["usage"] is None
    assert detail["estimate"] == plan["estimate"]
    charged = detail["budget"]["settled_tokens"]
    construction.prepare_sample(identifier, None)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert construction.detail(identifier)["budget"]["settled_tokens"] == charged
    assert construction.detail(identifier)["estimate"] == plan["estimate"]
    draft = construction.get(identifier)
    draft.update(approved=True, phase="building")
    construction.save(identifier, draft)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=False)
    assert construction.detail(identifier)["remaining_estimate"]["expected"] == 0
    assert construction.detail(identifier)["estimate"] == plan["estimate"]
    assert provider.calls == 3
    row = construction.repo.get(identifier)
    row["manifest"]["estimate"] = {"low": 1000, "high": 2000}
    with construction.runner.store.connect() as db:
        db.execute(
            "UPDATE graph_builds SET manifest=? WHERE id=?",
            (json.dumps(row["manifest"]), identifier),
        )
    assert set(construction.detail(identifier)["remaining_estimate"]) == {"low", "high"}


def test_actual_usage_unknown_cost_and_call_reservations_stay_separate(tmp_path: Path) -> None:
    construction, papers, _ = setup(tmp_path)
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    store = construction.runner.store
    first = store.reserve(identifier, "task", "extract", 1000)
    store.settle(first, 200, 100)
    second = store.reserve(identifier, "task", "extract", 1000)
    pending = store.status(identifier)
    assert pending["settled_tokens"] == 300 and pending["reserved_tokens"] == 1000
    store.settle(second, 300, 200)
    settled = store.status(identifier)
    assert settled["calls"] == 2 and settled["settled_tokens"] == 800
    assert settled["input_tokens"] == 500 and settled["output_tokens"] == 300
    unknown = store.reserve(identifier, "task", "extract", 1000)
    store.settle(unknown, None, None)
    uncertain = store.status(identifier)
    assert uncertain["settled_tokens"] == 800 and uncertain["uncertain_tokens"] == 1000
    assert uncertain["accounted_tokens"] == 1800


async def test_coverage_excludes_samples_stale_versions_and_invalid_identities(
    tmp_path: Path,
) -> None:
    construction, papers, _ = setup(tmp_path)
    store = construction.runner.store
    identifier = construction.create(construction.plan(papers, ConstructionOptions()))
    construction.prepare_sample(identifier, "")
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=True)
    assert store.covered_papers({"p": "v"}) == set()
    draft = construction.get(identifier)
    draft.update(approved=True, phase="building")
    construction.save(identifier, draft)
    await construction.execute(identifier, papers, lambda: {"p": "v"}, sample=False)
    assert store.covered_papers({"p": "v", "missing": "v"}) == {"p"}
    assert store.covered_papers({"p": "new"}) == set()
    claim = store.claims({"p": "v"})[0]
    payload = claim.model_dump()
    payload["candidate"]["object"].update(kind="Result", name="85.5%", aliases=[])
    with store.connect() as db:
        db.execute("UPDATE claims SET payload=?", (json.dumps(payload),))
    assert store.covered_papers({"p": "v"}) == set()

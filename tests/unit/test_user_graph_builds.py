"""用户图构建的费用、来源、增量和恢复边界，全程离线。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from tests.unit.test_knowledge_campaign import prepare

from kg_crag.knowledge.builds import BuildConfig, BuildRequest, UserGraphBuilder
from kg_crag.knowledge.campaign import CampaignPaused
from kg_crag.providers.base import LLMGeneration


def setup_builder(tmp_path: Path) -> UserGraphBuilder:
    runner, _manifest, _papers, _provider = prepare(tmp_path)
    return UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))


async def test_user_build_reuses_across_jobs_and_preserves_deeper_coverage(tmp_path: Path) -> None:
    builder = setup_builder(tmp_path)
    _runner, _manifest, papers, _provider = prepare(tmp_path / "other")
    paper = papers[0]
    second = paper.chunks[0].model_copy(
        update={
            "chunk_id": "c2",
            "ordinal": 1,
            "section": "Results",
            "content_hash": "b" * 64,
            "text": "Alpha uses Beta to retrieve scientific documents. "
            "Additional properties involve graphs memory synchronization tokens "
            "evaluation datasets reasoning policies actions.",
        }
    )
    paper = replace(paper, chunks=(*paper.chunks, second))

    def versions() -> dict[str, str]:
        return {"p": "v"}

    first = builder.plan([paper], BuildRequest(depth="quick"))
    assert first["new_windows"] == 1
    identifier = builder.create(first)
    await builder.run(identifier, versions, [paper])
    calls = builder.runner.store.status(identifier)["calls"]
    assert calls == 1 and builder.repo.public(identifier)["state"] == "completed"
    again = builder.plan([paper], BuildRequest(depth="quick"))
    assert again["new_windows"] == 0 and again["reused_windows"] == 1
    deeper = builder.plan([paper], BuildRequest(depth="deep"))
    assert deeper["new_windows"] == 1 and deeper["reused_windows"] == 1
    second_id = builder.create(deeper)
    await builder.run(second_id, versions, [paper])
    assert builder.runner.store.status(second_id)["calls"] == 1
    quick_id = builder.create(builder.plan([paper], BuildRequest(depth="quick")))
    await builder.run(quick_id, versions, [paper])
    assert builder.runner.store.status(quick_id)["calls"] == 0
    with builder.runner.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM windows").fetchone()[0] == 2


async def test_user_build_can_reuse_legacy_published_windows(tmp_path: Path) -> None:
    runner, manifest, papers, provider = prepare(tmp_path)
    await runner.run("legacy", manifest, papers)
    calls = provider.calls
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    plan = builder.plan(papers, BuildRequest())
    assert plan["new_windows"] == 0
    assert provider.calls == calls
    altered = runner.workspace / "prompts/research-graph-extract-v1.txt"
    altered.write_text(
        altered.read_text(encoding="utf-8") + "\nNew extraction semantics", encoding="utf-8"
    )
    from kg_crag.knowledge.campaign import GraphCampaign

    changed = UserGraphBuilder(
        GraphCampaign(
            runner.store, runner.config, provider, workspace=runner.workspace, model=runner.model
        ),
        builder.config,
    )
    assert changed.plan(papers, BuildRequest())["new_windows"] == 1


async def test_user_build_stop_budget_and_source_invalidation(tmp_path: Path) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path)
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    identifier = builder.create(builder.plan(papers, BuildRequest()))
    runner.store.stop(identifier)
    with pytest.raises(CampaignPaused, match="stopped"):
        await builder.run(identifier, lambda: {"p": "v"}, papers)
    assert provider.calls == 0 and builder.repo.public(identifier)["state"] == "paused"
    runner.store.stop(identifier, False)
    await builder.run(identifier, lambda: {}, papers)
    assert (
        provider.calls == 0 and builder.repo.public(identifier)["report"][0]["status"] == "skipped"
    )
    assert not runner.store.claims({"p": "v"})
    low = builder.plan(papers, BuildRequest(budget_tokens=10000))
    budget_id = builder.create(low)
    runner.store.reserve(budget_id, "earlier-unknown", "extract", 9900)
    with pytest.raises(CampaignPaused, match="budget"):
        await builder.run(budget_id, lambda: {"p": "v"}, papers)
    assert provider.calls == 0
    assert runner.store.status(budget_id)["accounted_tokens"] == 9900


async def test_user_build_failure_can_resume_without_erasing_usage(tmp_path: Path) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path)
    provider.fail = True
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    identifier = builder.create(builder.plan(papers, BuildRequest()))
    await builder.run(identifier, lambda: {"p": "v"}, papers)
    assert builder.repo.public(identifier)["state"] == "completed_with_errors"
    charged = runner.store.status(identifier)["accounted_tokens"]
    assert charged > 0 and provider.calls == 2
    provider.fail = False
    await builder.run(identifier, lambda: {"p": "v"}, papers)
    assert builder.repo.public(identifier)["state"] == "completed"
    assert runner.store.status(identifier)["accounted_tokens"] > charged
    assert provider.calls == 3


async def test_user_build_global_lease_and_unlimited_deletable_history(tmp_path: Path) -> None:
    runner, _manifest, papers, _provider = prepare(tmp_path)
    builder = UserGraphBuilder(
        runner, BuildConfig(history_limit=2, depths={"quick": 1, "standard": 1, "deep": 2})
    )
    plan = builder.plan(papers, BuildRequest())
    identifier = builder.create(plan)
    runner.store.lease("knowledge-build", "another-owner", 60)
    with pytest.raises(ValueError, match="running"):
        await builder.run(identifier, lambda: {"p": "v"}, papers)
    runner.store.release("knowledge-build", "another-owner")
    await builder.run(identifier, lambda: {"p": "v"}, papers)
    for _ in range(24):
        builder.create(plan)
    assert builder.repo.history(0, 10)["total"] == 25
    assert len(builder.repo.history(20, 10)["items"]) == 5
    assert "history_limit" not in builder.config.model_dump()
    claims = runner.store.claims({"p": "v"})
    usage = runner.store.status(identifier)
    from kg_crag.knowledge.builds import BuildRunningError

    runner.store.lease("knowledge-build", identifier, 60)
    with pytest.raises(BuildRunningError):
        builder.repo.delete(identifier)
    assert builder.repo.history(0, 10)["total"] == 25
    runner.store.release("knowledge-build", identifier)
    builder.repo.delete(identifier)
    assert builder.repo.history(0, 10)["total"] == 24
    with pytest.raises(ValueError, match="not found"):
        builder.repo.get(identifier)
    with pytest.raises(ValueError, match="not found"):
        builder.repo.delete(identifier)
    assert runner.store.claims({"p": "v"}) == claims
    assert runner.store.status(identifier) == usage
    assert builder.plan(papers, BuildRequest())["new_windows"] == 0


async def test_missing_relation_coverage_only_backfills_and_keeps_existing_facts(
    tmp_path: Path,
) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path)
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    first = builder.create(builder.plan(papers, BuildRequest()))
    await builder.run(first, lambda: {"p": "v"}, papers)
    from kg_crag.knowledge.windows import select_windows

    window = select_windows(papers[0], runner.config, 1)[0]
    unit = builder.repo.unit(window, builder.semantics)
    assert unit is not None
    from kg_crag.knowledge.models import PublishedClaim

    builder.repo.cache(
        window,
        builder.semantics,
        [PublishedClaim.model_validate(c) for c in unit["claims"]],
        [r for r in builder.relations if r != "USES_MODEL"],
    )
    next_plan = builder.plan(papers, BuildRequest())
    assert next_plan["new_windows"] == 1
    calls = provider.calls
    second = builder.create(next_plan)
    await builder.run(second, lambda: {"p": "v"}, papers)
    assert provider.calls == calls + 1
    assert len(runner.store.claims({"p": "v"})) == 1
    assert builder.plan(papers, BuildRequest())["new_windows"] == 0


async def test_source_changes_during_provider_call_never_publish_stale_facts(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path)
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    plan = builder.plan(papers, BuildRequest())
    active = {"p": "v"}
    original = provider.generate_with_usage

    async def generate(
        prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> LLMGeneration:
        result = await original(prompt, system_prompt=system_prompt, temperature=temperature)
        active.clear()
        return result

    monkeypatch.setattr(provider, "generate_with_usage", generate)
    identifier = builder.create(plan)
    await builder.run(identifier, lambda: active, papers)
    assert builder.repo.public(identifier)["report"][0]["status"] == "skipped"
    assert not runner.store.claims({"p": "v"})


def test_build_configuration_rejects_unbounded_or_incomplete_controls() -> None:
    with pytest.raises(ValueError):
        BuildConfig(depths={"quick": 1})
    with pytest.raises(ValueError):
        BuildConfig(default_budget=500000, max_budget=10000)


def test_omitted_budget_uses_configured_default(tmp_path: Path) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path)
    builder = UserGraphBuilder(runner, BuildConfig(default_budget=20000))
    assert builder.plan(papers, BuildRequest())["budget_tokens"] == 20000
    assert provider.calls == 0


async def test_one_paper_failure_does_not_stop_other_papers(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    runner, _manifest, papers, provider = prepare(tmp_path)
    broken = replace(papers[0], paper=papers[0].paper.model_copy(update={"title": "Broken"}))
    good = replace(
        papers[0],
        paper_id="q",
        paper=papers[0].paper.model_copy(update={"paper_id": "q"}),
        chunks=(papers[0].chunks[0].model_copy(update={"paper_id": "q", "chunk_id": "qc"}),),
    )
    original = provider.generate_with_usage

    async def generate(
        prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> LLMGeneration:
        if '"title": "Broken"' in prompt:
            provider.calls += 1
            raise TimeoutError("offline mock")
        return await original(prompt, system_prompt=system_prompt, temperature=temperature)

    monkeypatch.setattr(provider, "generate_with_usage", generate)
    builder = UserGraphBuilder(runner, BuildConfig(depths={"quick": 1, "standard": 1, "deep": 2}))
    identifier = builder.create(builder.plan([broken, good], BuildRequest()))
    await builder.run(identifier, lambda: {"p": "v", "q": "v"}, [broken, good])
    result = builder.repo.public(identifier)
    assert result["state"] == "completed_with_errors"
    assert [p["status"] for p in result["report"]] == ["failed", "completed"]
    assert runner.store.claims({"q": "v"}) and not runner.store.claims({"p": "v"})

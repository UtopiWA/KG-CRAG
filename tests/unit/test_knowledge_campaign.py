"""窗口覆盖和活动中断恢复，不访问在线 Provider。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.campaign import CampaignPaused, GraphCampaign
from kg_crag.knowledge.models import KnowledgeConfig, load_knowledge_config
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.knowledge.windows import select_windows
from kg_crag.models import Chunk, Paper
from kg_crag.providers.base import LLMGeneration

ROOT = Path(__file__).resolve().parents[2]


def test_checked_in_knowledge_configuration_loads() -> None:
    config = load_knowledge_config(ROOT / "configs/knowledge.yaml")
    assert "on" in config.query_stop_words and config.campaign_limit == 2_000_000


class FixedProvider:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    async def generate_with_usage(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> LLMGeneration:
        self.calls += 1
        if self.fail:
            raise TimeoutError("offline mock")
        if "Extract only source-grounded" in prompt:
            body = {
                "claims": [
                    {
                        "subject": {"name": "Alpha", "kind": "Method"},
                        "relation": "USES_MODEL",
                        "object": {"name": "Beta", "kind": "Model"},
                        "quote": "Alpha uses Beta to retrieve scientific documents.",
                        "qualifiers": {},
                        "confidence": 0.99,
                    }
                ]
            }
        elif "produce JSON" in prompt:
            body = {
                "overview": "Alpha uses Beta",
                "methods": ["Alpha"],
                "evaluation": [],
                "limitations": [],
                "claim_ids": [],
            }
        else:
            body = {"merges": []}
        return LLMGeneration(content=json.dumps(body), input_tokens=100, output_tokens=50)


def prepare(
    tmp_path: Path, *, batch_calls: int = 50
) -> tuple[GraphCampaign, dict[str, object], list[ProcessedPaper], FixedProvider]:
    shutil.copytree(ROOT / "prompts", tmp_path / "prompts")
    config = KnowledgeConfig(
        regular_windows=1, core_windows=1, review_fraction=0, batch_calls=batch_calls
    )
    provider = FixedProvider()
    runner = GraphCampaign(
        KnowledgeStore(tmp_path / "graph.sqlite3"),
        config,
        provider,
        workspace=tmp_path,
        model="mock-graph",
    )
    text = (
        "Alpha uses Beta to retrieve scientific documents. "
        + "The experiment reports contextual evidence. " * 8
    )
    chunk = Chunk(
        chunk_id="c",
        paper_id="p",
        text=text,
        token_count=80,
        content_hash="a" * 64,
        processing_version="v",
        section="Methods",
    )
    paper = ProcessedPaper("p", "v", (chunk,), tmp_path, Paper(paper_id="p", title="Alpha"))
    manifest = {
        "recipe": runner.recipe,
        "model": runner.model,
        "papers": [{"paper_id": "p", "windows": 1}],
    }
    return runner, manifest, [paper], provider


async def test_campaign_resume_does_not_repeat_completed_calls(tmp_path: Path) -> None:
    runner, manifest, papers, provider = prepare(tmp_path)
    result = await runner.run("campaign", manifest, papers)
    assert result["processed_papers"] == 1
    assert len(runner.store.claims({"p": "v"})) == 1
    calls = provider.calls
    query_tuned = runner.config.model_copy(
        update={
            "query_weights": runner.config.query_weights.model_copy(update={"entity_seed": 4.0})
        }
    )
    assert (
        GraphCampaign(
            runner.store, query_tuned, provider, workspace=tmp_path, model=runner.model
        ).recipe
        == runner.recipe
    )
    await runner.run("campaign", manifest, papers)
    assert (
        provider.calls == calls
        and runner.store.status("campaign")["accounted_tokens"] == calls * 150
    )


async def test_batch_pause_and_resume_preserves_completed_window(tmp_path: Path) -> None:
    runner, manifest, papers, provider = prepare(tmp_path, batch_calls=1)
    with pytest.raises(CampaignPaused, match="batch call"):
        await runner.run("campaign", manifest, papers)
    assert runner.store.status("campaign")["calls"] == 1
    await runner.run("campaign", manifest, papers)
    assert provider.calls == 2
    runner.store.stop("campaign")
    with pytest.raises(CampaignPaused):
        await runner.request("campaign", "new", "extract", "p", {})


async def test_unknown_usage_failure_is_charged_and_does_not_publish(tmp_path: Path) -> None:
    runner, manifest, papers, provider = prepare(tmp_path)
    provider.fail = True
    with pytest.raises(CampaignPaused, match="retry limit"):
        await runner.run("campaign", manifest, papers)
    result = runner.store.status("campaign")
    assert result["calls"] == 2 and result["accounted_tokens"] > 0
    assert not runner.store.claims({"p": "v"})
    assert runner.store.task("campaign", "publication:p") is None


def test_windows_preserve_source_mapping_and_are_deterministic(tmp_path: Path) -> None:
    runner, _, papers, _ = prepare(tmp_path)
    selected = select_windows(papers[0], runner.config, 1)
    assert selected == select_windows(papers[0], runner.config, 1)
    assert selected[0].chunk_ids == ["c"] and selected[0].chunk_hashes == ["a" * 64]
    assert len(selected[0].text) <= runner.config.window_chars
    assert not select_windows(papers[0], runner.config, 0)


def test_window_selection_prioritizes_body_over_long_appendix(tmp_path: Path) -> None:
    runner, _, papers, _ = prepare(tmp_path)
    base = papers[0].chunks[0]
    body = base.model_copy(update={"chunk_id": "body", "ordinal": 0, "section": "3 Methods"})
    reference = base.model_copy(update={"chunk_id": "refs", "ordinal": 1, "section": "References"})
    appendix = base.model_copy(
        update={"chunk_id": "appendix", "ordinal": 2, "section": "A Methods", "text": base.text * 3}
    )
    paper = ProcessedPaper("p", "v", (body, reference, appendix), tmp_path, papers[0].paper)
    assert select_windows(paper, runner.config, 1)[0].chunk_ids == ["body"]


async def test_all_ready_sources_freeze_before_next_paid_call(tmp_path: Path) -> None:
    runner, manifest, papers, provider = prepare(tmp_path, batch_calls=1)
    extra = ProcessedPaper("p2", "v", papers[0].chunks, tmp_path, papers[0].paper)
    manifest["papers"].append({"paper_id": "p2", "windows": 1})
    with pytest.raises(CampaignPaused, match="batch call"):
        await runner.run("campaign", manifest, [*papers, extra], paper_limit=1)
    changed = ProcessedPaper("p2", "new", extra.chunks, tmp_path, extra.paper)
    with pytest.raises(CampaignPaused, match="source processing version"):
        await runner.run("campaign", manifest, [*papers, changed], paper_limit=1)
    assert provider.calls == 1


async def test_invalid_profile_is_bounded_and_paid_not_unhandled(tmp_path: Path) -> None:
    runner, manifest, papers, _ = prepare(tmp_path)

    class BrokenProfile(FixedProvider):
        async def generate_with_usage(
            self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
        ) -> LLMGeneration:
            if "produce JSON" in prompt:
                self.calls += 1
                return LLMGeneration(
                    content='{"overview":"Alpha","claim_ids":null}',
                    input_tokens=100,
                    output_tokens=50,
                )
            return await super().generate_with_usage(prompt)

    provider = BrokenProfile()
    runner.provider = provider
    with pytest.raises(CampaignPaused, match="retry limit"):
        await runner.run("campaign", manifest, papers)
    assert provider.calls == 3
    assert runner.store.status("campaign")["accounted_tokens"] == 450

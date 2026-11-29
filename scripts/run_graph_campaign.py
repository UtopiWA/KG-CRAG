"""运行有预算的科研图活动；默认只做本地计划，不访问模型。"""

from __future__ import annotations

import argparse
import asyncio
import json

from kg_crag.application.services import PROJECT_ROOT
from kg_crag.knowledge.campaign import CampaignPaused, GraphCampaign
from kg_crag.knowledge.corpus import corpus_records
from kg_crag.knowledge.models import load_knowledge_config
from kg_crag.knowledge.preparation import campaign_manifest, prepare_sources, processed_sources
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.providers.base import LLMGeneration
from kg_crag.providers.openai_compatible import OpenAICompatibleLLMProvider
from kg_crag.settings import Settings


class OfflineProvider:
    async def generate_with_usage(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> LLMGeneration:
        raise ValueError("online calls require --online --confirm-budget")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/knowledge.yaml")
    parser.add_argument("--corpus", default="configs/research-corpus.json")
    parser.add_argument("--campaign", default="research-fifty-v1")
    parser.add_argument("--paper-limit", type=int, choices=range(1, 51))
    parser.add_argument("--pilot-windows", type=int, choices=range(1, 27))
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--confirm-budget", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--revise-plan", action="store_true")
    parser.add_argument("--batches", type=int, choices=range(1, 101), default=1)
    return parser.parse_args()


async def run(args: argparse.Namespace) -> int:
    workspace = PROJECT_ROOT
    config = load_knowledge_config(workspace / args.config)
    settings = Settings()
    records = corpus_records(workspace / args.corpus)
    if args.prepare:
        versions = await asyncio.to_thread(
            prepare_sources, workspace, records, limit=args.paper_limit
        )
        print(json.dumps({"prepared": len(versions)}), flush=True)
        return 0
    store = KnowledgeStore(workspace / config.database)
    if args.stop or args.resume:
        store.stop(args.campaign, args.stop)
    if args.status or args.stop:
        print(json.dumps(store.status(args.campaign), ensure_ascii=False, indent=2), flush=True)
        return 0
    provider = OfflineProvider()
    runner = GraphCampaign(store, config, provider, workspace=workspace, model=settings.llm_model)
    manifest = campaign_manifest(records, config, model=settings.llm_model, recipe=runner.recipe)
    if args.revise_plan:
        store.revise_campaign(
            args.campaign,
            manifest,
            "Five-paper pilot calibration: prioritize body sections, 18/10 windows, "
            "explicit result/limitation entities and compact profiles; preserve all paid usage.",
        )
        print(json.dumps({"revised": True, **store.status(args.campaign)}), flush=True)
        return 0
    if not args.run:
        papers = processed_sources(workspace, records, limit=args.paper_limit)
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "papers_ready": len(papers),
                    "selected_papers": len(records),
                    "planned_windows": sum(p["windows"] for p in manifest["papers"]),
                    "token_limit": config.campaign_limit,
                    "recipe": runner.recipe,
                }
            ),
            flush=True,
        )
        return 0
    if not args.online or not args.confirm_budget or settings.llm_provider != "openai-compatible":
        raise ValueError(
            "online execution requires --online --confirm-budget and configured provider"
        )
    llm = OpenAICompatibleLLMProvider(
        settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout_seconds=config.timeout_seconds,
        max_output_tokens=config.max_output_tokens,
        structured_output=True,
        purpose="knowledge_campaign",
    )
    runner = GraphCampaign(store, config, llm, workspace=workspace, model=settings.llm_model)
    papers = processed_sources(workspace, records, limit=args.paper_limit)
    for batch in range(args.batches):
        try:
            result = await runner.run(
                args.campaign,
                manifest,
                papers,
                paper_limit=args.paper_limit,
                pilot_windows=args.pilot_windows,
            )
        except CampaignPaused as error:
            result = {**store.status(args.campaign), "paused": True, "reason": str(error)}
        print(json.dumps({"batch": batch + 1, **result}, ensure_ascii=False), flush=True)
        if result.get("reason") != "batch call limit reached":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))

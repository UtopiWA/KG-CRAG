"""从工作台已有原稿批量扩充索引，默认只检查计划。"""

import argparse
import asyncio
from dataclasses import dataclass

from kg_crag.application.library import LibraryService
from kg_crag.application.services import PROJECT_ROOT, build_default_application_service
from kg_crag.settings import Settings


@dataclass(frozen=True)
class ExpansionArgs:
    paper_ids: list[str]
    activate: bool


def parse_args() -> ExpansionArgs:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paper_ids", nargs="+", metavar="PAPER_ID")
    parser.add_argument("--activate", action="store_true", help="实际构建、校验并启用候选")
    args = parser.parse_args()
    if len(args.paper_ids) > 20 or len(args.paper_ids) != len(set(args.paper_ids)):
        parser.error("请选择 1 至 20 个互不重复的论文 ID")
    return ExpansionArgs(args.paper_ids, args.activate)


async def run(args: ExpansionArgs) -> None:
    settings = Settings(
        enable_live_query=True,
        llm_provider="mock",
        llm_api_key=None,
        llm_base_url=None,
        enable_web_fallback=False,
        live_preload_models=False,
    )
    service = build_default_application_service(settings)
    library = LibraryService(PROJECT_ROOT, settings, service)
    try:
        raw = await library.resolve_existing_papers(args.paper_ids)
        print(f"Verified {len(raw)} local PDFs", flush=True)
        if not args.activate:
            return
        snapshot = await library.expand_index(raw, lambda stage: print(stage, flush=True))
        print(f"Active index: {len(snapshot.versions)} papers", flush=True)
    finally:
        await service.shutdown()


if __name__ == "__main__":
    asyncio.run(run(parse_args()))

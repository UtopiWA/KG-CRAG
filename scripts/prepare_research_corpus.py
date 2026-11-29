"""检查冻结的50篇研究语料；显式选项才下载或替换文本索引。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket

from kg_crag.application.library import LibraryService
from kg_crag.application.services import PROJECT_ROOT, build_default_application_service
from kg_crag.knowledge.corpus import acquire_missing, corpus_records, discover_corpus
from kg_crag.settings import Settings


async def run(args: argparse.Namespace) -> None:
    # 仅约束本地维护进程，在线程池加载Torch之前设置，避免默认线程争抢与额外内存。
    os.environ.setdefault("OMP_NUM_THREADS", "8")
    os.environ.setdefault("MKL_NUM_THREADS", "8")
    records = corpus_records(PROJECT_ROOT / "configs/research-corpus.json")
    raw, missing = discover_corpus(PROJECT_ROOT, records)
    print(json.dumps({"verified": len(raw), "missing": missing}), flush=True)
    if args.acquire:
        await asyncio.to_thread(acquire_missing, PROJECT_ROOT, records, dry_run=False)
        raw, missing = discover_corpus(PROJECT_ROOT, records)
    if not args.activate:
        return
    if missing:
        raise ValueError("missing selected PDFs")
    settings = Settings(
        enable_live_query=True,
        llm_provider="mock",
        llm_api_key=None,
        llm_base_url=None,
        enable_web_fallback=False,
        live_preload_models=False,
        library_build_timeout_seconds=3600,
    )
    for port in {settings.api_port, 7860}:
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise ValueError("stop the running workbench before replacing the research corpus")
    application = build_default_application_service(settings)
    library = LibraryService(PROJECT_ROOT, settings, application)
    last_progress = -1

    def progress(value: float) -> None:
        nonlocal last_progress
        bucket = int(value) // 5
        if bucket > last_progress:
            last_progress = bucket
            print(json.dumps({"progress_percent": round(value, 1)}), flush=True)

    library.indexer.progress = progress
    try:
        snapshot = await library.replace_research_corpus(
            raw, lambda stage: print(stage, flush=True)
        )
        print(json.dumps({"indexed_papers": len(snapshot.versions)}), flush=True)
    finally:
        await application.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acquire", action="store_true")
    parser.add_argument("--activate", action="store_true")
    try:
        asyncio.run(run(parser.parse_args()))
    except TimeoutError:
        print(
            json.dumps(
                {
                    "paused": True,
                    "reason": "build_timeout",
                    "message": "单次期限已到，完成点和缓存已保留；再次运行同一命令可续建。",
                },
                ensure_ascii=True,
            ),
            flush=True,
        )
        raise SystemExit(2) from None

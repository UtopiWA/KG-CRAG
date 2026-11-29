"""本地研究语料处理和活动清单准备；无在线模型调用。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kg_crag.indexing.processed import ProcessedPaper, discover_processed
from kg_crag.ingestion.config import load_ingestion_config
from kg_crag.ingestion.pdf import PyMuPDFParser
from kg_crag.ingestion.pipeline import IngestionPipeline
from kg_crag.ingestion.storage import ArtifactStore
from kg_crag.knowledge.corpus import discover_corpus
from kg_crag.knowledge.models import KnowledgeConfig


def prepare_sources(
    workspace: Path, records: list[dict[str, Any]], *, limit: int | None = None
) -> dict[str, str]:
    selected = records[:limit] if limit else records
    raw, missing = discover_corpus(workspace, selected)
    if missing:
        raise ValueError("missing raw PDFs: " + ", ".join(missing))
    config = load_ingestion_config(workspace / "configs/default.yaml")
    pipeline = IngestionPipeline(
        config,
        PyMuPDFParser(config.parsing),
        ArtifactStore(
            workspace / config.paths.interim_root, workspace / config.paths.processed_root
        ),
    )
    versions = {}
    for item in raw:
        result = pipeline.process(item)
        if result.processing_version is None or result.status.value == "failed":
            raise ValueError("paper parsing failed: " + item.paper_id)
        versions[item.paper_id] = result.processing_version
    return versions


def processed_sources(
    workspace: Path, records: list[dict[str, Any]], *, limit: int | None = None
) -> list[ProcessedPaper]:
    selected = records[:limit] if limit else records
    raw, missing = discover_corpus(workspace, selected)
    if missing:
        raise ValueError("missing raw PDFs: " + ", ".join(missing))
    config = load_ingestion_config(workspace / "configs/default.yaml")
    pipeline = IngestionPipeline(
        config,
        PyMuPDFParser(config.parsing),
        ArtifactStore(
            workspace / config.paths.interim_root, workspace / config.paths.processed_root
        ),
    )
    versions = {r.paper_id: pipeline.version_for(r) for r in raw}
    return discover_processed(workspace / config.paths.processed_root, versions=versions)


def campaign_manifest(
    records: list[dict[str, Any]], config: KnowledgeConfig, *, model: str, recipe: str
) -> dict[str, Any]:
    return {
        "version": "research-campaign-v1",
        "model": model,
        "recipe": recipe,
        "papers": [
            {**r, "windows": config.core_windows if r["core"] else config.regular_windows}
            for r in records
        ],
    }

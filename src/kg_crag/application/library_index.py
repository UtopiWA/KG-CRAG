"""复用已有摄取与索引流水线，构建隔离的工作台候选快照。"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import Field

from kg_crag.application.live import (
    _dense_manifest_identity,
    _select_sparse_identity,
    indexed_paper_versions,
)
from kg_crag.errors import KGCRAGError
from kg_crag.indexing.pipeline import DenseIndexPipeline
from kg_crag.indexing.processed import ProcessedPaper, discover_processed
from kg_crag.indexing.sparse import SparseIndexPipeline
from kg_crag.ingestion.arxiv import atomic_write
from kg_crag.ingestion.config import load_ingestion_config
from kg_crag.ingestion.pdf import PyMuPDFParser
from kg_crag.ingestion.pipeline import IngestionPipeline
from kg_crag.ingestion.raw import RawPaperInput
from kg_crag.ingestion.storage import ArtifactStore, stable_json_bytes
from kg_crag.models.domain import StrictModel
from kg_crag.models.library import BuildStage
from kg_crag.retrieval import load_hybrid_retrieval_config
from kg_crag.runtime import build_embedding_service, build_vector_store
from kg_crag.settings import Settings
from kg_crag.sparse_store import SQLiteSparseStore, build_sqlite_index_identity
from kg_crag.vector_store import collection_identity, corpus_snapshot_hash


class LibrarySnapshot(StrictModel):
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    dense_prefix: str = Field(pattern=r"^[a-z][a-z0-9_]{1,47}$")
    sparse_root: str
    sparse_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    versions: dict[str, str] = Field(max_length=200)
    managed: bool = True

    def settings_for(self, settings: Settings) -> Settings:
        payload = settings.model_dump()
        payload.update(
            live_dense_collection_prefix=self.dense_prefix,
            live_sparse_index_root=self.sparse_root,
            live_sparse_index_version=self.sparse_version,
            live_corpus_snapshot=self.snapshot_id,
        )
        return Settings.model_validate(payload)


def _snapshot(papers: list[ProcessedPaper]) -> str:
    return corpus_snapshot_hash([chunk for paper in papers for chunk in paper.chunks])


class LibraryIndexer:
    def __init__(self, workspace: Path, settings: Settings) -> None:
        self.workspace = workspace
        self.settings = settings
        self.progress: Callable[[float], None] | None = None
        self.candidate: LibrarySnapshot | None = None

    def configuration_hash(self) -> str:
        digest = hashlib.sha256()
        for relative in (
            self.settings.live_workflow_config_path,
            self.settings.live_retrieval_config_path,
        ):
            data = (self.workspace / relative).read_bytes()
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
        return digest.hexdigest()

    def baseline(self) -> LibrarySnapshot | None:
        config = load_hybrid_retrieval_config(
            self.workspace / self.settings.live_retrieval_config_path
        )
        sparse_root = self.settings.live_sparse_index_root or config.sparse.index_root
        configured = self.settings.live_sparse_index_version or self.settings.live_corpus_snapshot
        if not configured and not any((self.workspace / sparse_root).glob("*/index.sqlite3")):
            return None
        db_path, sparse = _select_sparse_identity(self.workspace, self.settings, sparse_root)
        if (
            self.settings.live_corpus_snapshot
            and self.settings.live_corpus_snapshot != sparse.corpus_snapshot_hash
        ):
            raise ValueError("configured corpus does not match the baseline")
        dense = config.dense
        if self.settings.live_dense_collection_prefix:
            dense = dense.model_copy(
                update={
                    "collection": dense.collection.model_copy(
                        update={"prefix": self.settings.live_dense_collection_prefix}
                    )
                }
            )
        identity = collection_identity(dense)
        _dense_manifest_identity(
            self.workspace,
            identity.collection_version,
            sparse.corpus_snapshot_hash,
            collection_name=identity.collection_name,
            manifest_root=config.dense.indexing.manifest_root,
        )
        versions = indexed_paper_versions(db_path)
        return LibrarySnapshot(
            snapshot_id=sparse.corpus_snapshot_hash,
            dense_prefix=dense.collection.prefix,
            sparse_root=sparse_root,
            sparse_version=sparse.index_version,
            versions=versions,
            managed=False,
        )

    def _parse(
        self, raw_papers: Sequence[RawPaperInput], base: LibrarySnapshot | None
    ) -> list[ProcessedPaper]:
        config = load_ingestion_config(self.workspace / self.settings.live_workflow_config_path)
        store = ArtifactStore(
            self.workspace / config.paths.interim_root,
            self.workspace / config.paths.processed_root,
        )
        versions = dict(base.versions) if base else {}
        if len(versions | {raw.paper_id: "" for raw in raw_papers}) > min(
            config.limits.max_papers, 200
        ):
            raise ValueError("candidate exceeds paper limit")
        if base:
            baseline = discover_processed(store.processed_root, versions=versions)
            if len(baseline) != len(versions) or _snapshot(baseline) != base.snapshot_id:
                raise ValueError("baseline processed artifacts do not match the active index")
        pipeline = IngestionPipeline(config, PyMuPDFParser(config.parsing), store)
        for raw in raw_papers:
            item = pipeline.process(raw)
            if item.processing_version is None:
                raise ValueError("ingestion did not produce a verifiable version")
            versions[raw.paper_id] = item.processing_version
        papers = discover_processed(store.processed_root, versions=versions)
        if len(papers) != len(versions):
            raise ValueError("candidate processed artifacts are incomplete")
        return papers

    async def build(
        self,
        raw: RawPaperInput,
        base: LibrarySnapshot | None,
        stage: Callable[[BuildStage], None],
    ) -> LibrarySnapshot:
        return await self.build_many([raw], base, stage)

    async def build_many(
        self,
        raw_papers: Sequence[RawPaperInput],
        base: LibrarySnapshot | None,
        stage: Callable[[BuildStage], None],
    ) -> LibrarySnapshot:
        if not 1 <= len(raw_papers) <= 20 or len({item.paper_id for item in raw_papers}) != len(
            raw_papers
        ):
            raise ValueError("select one to twenty distinct papers")
        deadline = time.monotonic() + self.settings.library_build_timeout_seconds
        stage("parsing")
        papers = await asyncio.to_thread(self._parse, raw_papers, base)
        return await self._build_processed(papers, base, stage, deadline)

    async def remove(
        self, paper_id: str, base: LibrarySnapshot, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        config = load_ingestion_config(self.workspace / self.settings.live_workflow_config_path)
        papers = await asyncio.to_thread(
            discover_processed, self.workspace / config.paths.processed_root, versions=base.versions
        )
        if len(papers) != len(base.versions) or _snapshot(papers) != base.snapshot_id:
            raise ValueError("active processed artifacts do not match the index")
        remaining = [paper for paper in papers if paper.paper_id != paper_id]
        return await self._build_processed(
            remaining, base, stage, time.monotonic() + self.settings.library_build_timeout_seconds
        )

    async def replace_corpus(
        self,
        raw_papers: Sequence[RawPaperInput],
        base: LibrarySnapshot | None,
        stage: Callable[[BuildStage], None],
    ) -> LibrarySnapshot:
        """研究活动一次构建整份有界候选，避免逐篇生成整库快照。"""
        if not 1 <= len(raw_papers) <= 50 or len({p.paper_id for p in raw_papers}) != len(
            raw_papers
        ):
            raise ValueError("select one to fifty distinct research papers")
        deadline = time.monotonic() + self.settings.library_build_timeout_seconds
        stage("parsing")
        papers = await asyncio.to_thread(self._parse, raw_papers, None)
        return await self._build_processed(papers, base, stage, deadline)

    async def _build_processed(
        self,
        papers: list[ProcessedPaper],
        base: LibrarySnapshot | None,
        stage: Callable[[BuildStage], None],
        deadline: float,
    ) -> LibrarySnapshot:
        snapshot = await asyncio.to_thread(_snapshot, papers)
        config = load_hybrid_retrieval_config(
            self.workspace / self.settings.live_retrieval_config_path
        )
        if len(papers) > config.dense.indexing.max_papers:
            raise ValueError("candidate exceeds index paper limit")
        identity = build_sqlite_index_identity(
            schema_version=config.sparse.schema_version,
            tokenizer=config.sparse.tokenizer,
            bm25_version=config.sparse.bm25_version,
            corpus_snapshot_hash=snapshot,
        )
        if base and base.snapshot_id == snapshot:
            return base
        prefix = f"lib_{snapshot[:32]}"
        sparse_root = f"{self.settings.library_data_root}/sparse"
        candidate = LibrarySnapshot(
            snapshot_id=snapshot,
            dense_prefix=prefix,
            sparse_root=sparse_root,
            sparse_version=identity.index_version,
            versions={paper.paper_id: paper.processing_version for paper in papers},
        )
        self.candidate = candidate
        # 写索引前登记归属，异常/超时留下的半成品也能在下次安全回收。
        atomic_write(
            self.workspace / self.settings.library_data_root / "snapshots" / f"{snapshot}.json",
            stable_json_bytes(candidate),
        )
        dense = config.dense.model_copy(
            update={"collection": config.dense.collection.model_copy(update={"prefix": prefix})}
        )
        db = self.workspace / sparse_root / identity.index_version / "index.sqlite3"
        sparse = SQLiteSparseStore(
            db,
            identity,
            max_top_k=config.sparse.max_top_k,
            max_candidates=config.sparse.max_candidates,
            max_query_chars=config.sparse.max_query_chars,
            max_query_tokens=config.sparse.max_query_tokens,
        )
        embedding = build_embedding_service(
            dense,
            workspace_root=self.workspace,
            settings=self.settings.model_copy(update={"model_local_files_only": True}),
        )
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            stage("dense")
            store = build_vector_store(dense, self.settings)
            progress = self.progress
            try:
                dense_run = await DenseIndexPipeline(
                    dense, embedding, store, workspace_root=self.workspace
                ).run(
                    papers,
                    dry_run=False,
                    progress=(
                        (lambda done, total: progress(15 + 65 * done / max(1, total)))
                        if progress
                        else None
                    ),
                )
                if any(item.status.value == "failed" for item in dense_run.items):
                    failure = next((item.error for item in dense_run.items if item.error), None)
                    if failure:
                        raise KGCRAGError(failure)
                    raise ValueError("dense candidate contains failed papers")
                stage("sparse")
                sparse_run = await SparseIndexPipeline(
                    config, sparse, workspace_root=self.workspace
                ).run(papers, dry_run=False)
                if any(item.status.value == "failed" for item in sparse_run.items):
                    failure = next((item.error for item in sparse_run.items if item.error), None)
                    if failure:
                        raise KGCRAGError(failure)
                    raise ValueError("sparse candidate contains failed papers")
                stage("validating")
                if dense_run.corpus_snapshot_hash != sparse_run.corpus_snapshot_hash:
                    raise ValueError("candidate index snapshots differ")
                await store.ensure_existing_collection()
                await sparse.ensure_index(identity)
            finally:
                await store.close()
        return candidate

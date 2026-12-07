"""快照回收的归属、并发保护、失败重试和物理参数兼容性。"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock

import pytest
from qdrant_client import AsyncQdrantClient
from qdrant_client import models as qm

from kg_crag.application import library_cleanup, library_index
from kg_crag.application.library import ActiveIndex, LibraryService
from kg_crag.application.library_cleanup import collect_snapshots, safe_child
from kg_crag.application.library_index import LibrarySnapshot
from kg_crag.application.services import build_default_application_service
from kg_crag.ingestion.storage import stable_json_bytes
from kg_crag.models import ApplicationMode, QueryRequest
from kg_crag.models.library import BuildStage, LibraryBuild
from kg_crag.retrieval.config import load_dense_rag_config
from kg_crag.settings import Settings
from kg_crag.vector_store import QdrantVectorStore, collection_identity

ROOT = Path(__file__).resolve().parents[2]


@asynccontextmanager
async def memory_client() -> AsyncIterator[AsyncQdrantClient]:
    client = AsyncQdrantClient(":memory:")
    try:
        yield client
    finally:
        await client.close()


def snapshot(key: str, *, sparse_root: str = "data/workbench/sparse") -> LibrarySnapshot:
    return LibrarySnapshot(
        snapshot_id=key * 64,
        dense_prefix=f"lib_{key * 32}",
        sparse_root=sparse_root,
        sparse_version=key * 64,
        versions={},
    )


async def register(workspace: Path, client: AsyncQdrantClient, item: LibrarySnapshot) -> Path:
    directory = workspace / "data/workbench/snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{item.snapshot_id}.json").write_bytes(stable_json_bytes(item))
    sparse = workspace / item.sparse_root / item.sparse_version
    sparse.mkdir(parents=True, exist_ok=True)
    (sparse / "index.sqlite3").write_bytes(b"fixture")
    await client.create_collection(
        f"{item.dense_prefix}_{'f' * 16}", vectors_config=qm.VectorParams(size=2, distance="Cosine")
    )
    return sparse


async def test_cleanup_protects_active_versions_and_bounds_each_batch(tmp_path: Path) -> None:
    root = tmp_path / "data/workbench"
    async with memory_client() as client:
        versions = [snapshot(key) for key in "abcde"]
        sparse = [await register(tmp_path, client, item) for item in versions]
        await client.create_collection(
            "unregistered", vectors_config=qm.VectorParams(size=2, distance="Cosine")
        )
        plan = await collect_snapshots(tmp_path, root, versions[:2], client=client, limit=1)
        assert plan.candidates == [versions[2].snapshot_id] and not plan.removed
        assert all(path.exists() for path in sparse)
        result = await collect_snapshots(
            tmp_path, root, versions[:2], client=client, limit=1, apply=True
        )
        assert result.removed == plan.candidates
        assert not sparse[2].exists() and sparse[0].exists() and sparse[1].exists()
        assert await client.collection_exists("unregistered")
        assert not result.errors


async def test_cleanup_rejects_escape_and_retries_partial_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data/workbench"
    async with memory_client() as client:
        unsafe = snapshot("a", sparse_root="outside")
        unsafe_sparse = await register(tmp_path, client, unsafe)
        good = snapshot("b")
        sparse = await register(tmp_path, client, good)
        original = library_cleanup.shutil.rmtree
        monkeypatch.setattr(
            library_cleanup.shutil, "rmtree", lambda _: (_ for _ in ()).throw(OSError())
        )
        failed = await collect_snapshots(tmp_path, root, [], client=client, apply=True)
        assert len(failed.errors) == 2 and not failed.removed
        assert unsafe_sparse.exists() and sparse.exists()
        assert (root / "snapshots" / f"{good.snapshot_id}.json").exists()
        assert not await client.collection_exists(f"{good.dense_prefix}_{'f' * 16}")
        monkeypatch.setattr(library_cleanup.shutil, "rmtree", original)
        retried = await collect_snapshots(tmp_path, root, [], client=client, apply=True)
        assert retried.removed == [good.snapshot_id] and unsafe_sparse.exists()


def test_cleanup_rejects_link_and_parent_escape(tmp_path: Path) -> None:
    root = tmp_path / "owned"
    root.mkdir()
    with pytest.raises(ValueError):
        safe_child(root, root / ".." / "outside")
    link = root / "link"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("此 Windows 用户没有创建软链接的权限")
    with pytest.raises(ValueError):
        safe_child(root, link / "file")


async def test_failed_build_registers_candidate_before_allocating_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copytree(ROOT / "configs", tmp_path / "configs")
    settings = Settings(_env_file=None)
    indexer = library_index.LibraryIndexer(tmp_path, settings)

    def fail(*args: object, **kwargs: object) -> None:
        assert list((tmp_path / "data/workbench/snapshots").glob("*.json"))
        raise ValueError("model unavailable")

    monkeypatch.setattr(library_index, "build_embedding_service", fail)
    with pytest.raises(ValueError, match="model unavailable"):
        await indexer._build_processed([], None, lambda _: None, time.monotonic() + 5)


async def test_service_defers_inflight_queries_and_protects_both_active_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copytree(ROOT / "configs", tmp_path / "configs")
    settings = Settings(_env_file=None)
    application = build_default_application_service(settings)
    service = LibraryService(tmp_path, settings, application)
    async with memory_client() as client:
        versions = [snapshot(key) for key in "abc"]
        for item in versions:
            await register(tmp_path, client, item)
        (service.root / "active.json").write_bytes(
            stable_json_bytes(ActiveIndex(current=versions[0], previous=versions[1]))
        )
        factory = AsyncMock(wraps=client)
        # 服务请求结束不关闭测试复用的内存后端。
        factory.close = AsyncMock()
        monkeypatch.setattr("kg_crag.application.library.AsyncQdrantClient", lambda **_: factory)
        application.active_queries = 1
        assert (await service.cleanup_snapshots(apply=True)).deferred
        application.active_queries = 0
        result = await service.cleanup_snapshots(apply=True)
        assert result.removed == [versions[2].snapshot_id]
        assert not result.errors
        monkeypatch.setattr(service, "cleanup_snapshots", AsyncMock(side_effect=[result, result]))
        service.settings.library_snapshot_gc_interval_seconds = 10
        task = asyncio.create_task(service._cleanup_loop())
        await asyncio.sleep(0)
        service._closing = True
        service._cleanup_wakeup.set()
        await task


async def test_segment_target_does_not_change_identity(tmp_path: Path) -> None:
    config = load_dense_rag_config(ROOT / "configs/retrieval.yaml")
    changed = config.model_copy(
        update={"collection": config.collection.model_copy(update={"default_segment_number": 4})}
    )
    assert collection_identity(config) == collection_identity(changed)
    async with memory_client() as client:
        create = AsyncMock(wraps=client.create_collection)
        client.create_collection = create
        store = QdrantVectorStore(collection_identity(config), client=client)
        # 内存后端不支持 payload index，替身仅跳过与本测试无关的索引警告。
        client.create_payload_index = AsyncMock()
        await store.ensure_collection()
        assert create.call_args.kwargs["optimizers_config"].default_segment_number == 2


@pytest.mark.parametrize("stage", ["ready", "dense", "failed"])
async def test_maintenance_candidates_and_running_jobs_are_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: BuildStage
) -> None:
    shutil.copytree(ROOT / "configs", tmp_path / "configs")
    settings = Settings(_env_file=None)
    application = build_default_application_service(settings)
    service = LibraryService(tmp_path, settings, application)
    async with memory_client() as client:
        current, candidate = snapshot("a"), snapshot("b")
        for item in (current, candidate):
            await register(tmp_path, client, item)
        (service.root / "active.json").write_bytes(stable_json_bytes(ActiveIndex(current=current)))
        job = LibraryBuild(
            build_id="c" * 32,
            paper_id="demo",
            stage=stage,
            created_at=datetime.now(UTC),
            configuration_hash=service.indexer.configuration_hash(),
            base_snapshot=current.snapshot_id,
            candidate_snapshot=candidate.snapshot_id,
        )
        service._write_job(job)
        proxy = AsyncMock(wraps=client)
        proxy.close = AsyncMock()
        monkeypatch.setattr("kg_crag.application.library.AsyncQdrantClient", lambda **_: proxy)
        # 各状态独立构造，不能经生产入口将已完成任务复活为运行中。
        if stage == "ready":
            assert not (await service.cleanup_snapshots(apply=True)).candidates
        elif stage == "dense":
            assert (await service.cleanup_snapshots(apply=True)).deferred
        else:
            proxy.delete_collection.return_value = False
            failed = await service.cleanup_snapshots(apply=True)
            assert failed.errors and not failed.removed
            assert (service.root / "snapshots" / f"{candidate.snapshot_id}.json").exists()


async def test_active_query_barrier_is_released_on_cancellation() -> None:
    application = build_default_application_service(Settings(_env_file=None))
    entered = asyncio.Event()

    async def query(*args: object, **kwargs: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    application.live_query = AsyncMock(query=query)
    task = asyncio.create_task(
        application.query(QueryRequest(question="demo", mode=ApplicationMode.LIVE), request_id="x")
    )
    await entered.wait()
    assert application.active_queries == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert application.active_queries == 0


@pytest.mark.parametrize("fail", [False, True])
async def test_cancellation_waits_for_filesystem_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    entered, release = Event(), Event()

    def remove(path: Path) -> None:
        entered.set()
        assert release.wait(timeout=5)
        if fail:
            raise OSError("file busy")

    monkeypatch.setattr(library_cleanup.shutil, "rmtree", remove)
    task = asyncio.create_task(library_cleanup._remove_sparse(tmp_path))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

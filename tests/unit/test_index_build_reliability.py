"""索引瞬时故障、检查点和任务状态回归，不访问在线服务。"""

import asyncio
import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from typing import cast

import httpx
import pytest
from pytest import LogCaptureFixture, MonkeyPatch
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from tests.integration.test_pdf_library_workflow import _library
from tests.unit.test_sparse_indexing import _chunk, _paper, _pipeline, _store

from kg_crag.application.library_index import LibrarySnapshot
from kg_crag.errors import KGCRAGError
from kg_crag.file_io import atomic_write_bytes, read_bytes
from kg_crag.ingestion.raw import RawPaperInput
from kg_crag.models import ErrorCode, ErrorDetail, IndexItemStatus
from kg_crag.models.library import BuildStage, LibraryBuild
from kg_crag.retrieval import load_dense_rag_config
from kg_crag.vector_store import QdrantVectorStore, collection_identity

ROOT = Path(__file__).resolve().parents[2]


def test_atomic_replace_recovers_sharing_failure_and_keeps_original_on_exhaustion(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    original = os.replace
    calls = 0

    def replace(source: Path, destination: Path) -> None:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise PermissionError("busy")
        original(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    atomic_write_bytes(target, b"new", retry_delay_seconds=0)
    assert calls == 3 and target.read_bytes() == b"new"
    calls = 0
    with pytest.raises(PermissionError):
        atomic_write_bytes(target, b"unpublished", attempts=2, retry_delay_seconds=0)
    assert target.read_bytes() == b"new" and list(tmp_path.iterdir()) == [target]


def test_atomic_concurrent_writers_have_distinct_staging_files(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    target, barrier = tmp_path / "state.json", Barrier(2)
    original = os.replace
    stages = []

    def replace(source: Path, destination: Path) -> None:
        first_attempt = source not in stages
        stages.append(source)
        if first_attempt:
            barrier.wait(timeout=5)
        original(source, destination)

    monkeypatch.setattr(os, "replace", replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(atomic_write_bytes, target, value) for value in (b"A" * 100, b"B" * 200)
        ]
        for future in futures:
            future.result()
    assert len(set(stages)) == 2
    assert target.read_bytes() in (b"A" * 100, b"B" * 200)
    assert list(tmp_path.iterdir()) == [target]


def test_read_retries_permission_but_not_missing_file(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    target = tmp_path / "data"
    target.write_bytes(b"valid")
    original, calls = Path.read_bytes, 0

    def read(path: Path) -> bytes:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise PermissionError("busy")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert read_bytes(target, retry_delay_seconds=0) == b"valid" and calls == 3
    with pytest.raises(FileNotFoundError):
        read_bytes(tmp_path / "missing", retry_delay_seconds=0)
    assert calls == 4


@pytest.mark.parametrize("status", [400, 401, 429, 503])
async def test_qdrant_status_retries_are_bounded_and_sanitized(status: int) -> None:
    error = UnexpectedResponse(status, "PRIVATE", b"PRIVATE", httpx.Headers())
    await _assert_qdrant_error(error, retryable=status in {429, 503})


@pytest.mark.parametrize(
    "source", [httpx.ReadError("PRIVATE"), httpx.ReadTimeout("PRIVATE"), ValueError("PRIVATE")]
)
async def test_qdrant_unwraps_transport_but_not_invalid_response(source: Exception) -> None:
    await _assert_qdrant_error(
        ResponseHandlingException(source), retryable=not isinstance(source, ValueError)
    )


async def _assert_qdrant_error(error: Exception, *, retryable: bool) -> None:
    class Client:
        calls = 0

        async def collection_exists(self, name: str) -> bool:
            self.calls += 1
            raise error

    client = Client()
    identity = collection_identity(load_dense_rag_config(ROOT / "configs/retrieval.yaml"))
    store = QdrantVectorStore(identity, client=client, retry_delay_seconds=0)
    with pytest.raises(KGCRAGError) as caught:
        await store.record_state("p")
    assert caught.value.detail.retryable is retryable
    assert client.calls == (3 if retryable else 1)
    assert "PRIVATE" not in caught.value.detail.model_dump_json()
    assert (
        caught.value.detail.context["source_type"] == type(getattr(error, "source", error)).__name__
    )


async def test_qdrant_transient_recovery_and_cancellation() -> None:
    class Client:
        calls = 0
        cancel = False

        async def collection_exists(self, name: str) -> bool:
            self.calls += 1
            if self.cancel:
                raise asyncio.CancelledError
            if self.calls == 1:
                raise ResponseHandlingException(httpx.ConnectError("busy"))
            return False

    client = Client()
    identity = collection_identity(load_dense_rag_config(ROOT / "configs/retrieval.yaml"))
    store = QdrantVectorStore(identity, client=client, retry_delay_seconds=0)
    assert await store.record_state("p") == {} and client.calls == 2
    client.cancel = True
    with pytest.raises(asyncio.CancelledError):
        await store.record_state("p")
    assert client.calls == 3


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
async def test_upsert_retry_after_acknowledgment_loss_does_not_duplicate_points(
    monkeypatch: MonkeyPatch,
) -> None:
    identity = collection_identity(load_dense_rag_config(ROOT / "configs/retrieval.yaml"))
    client = AsyncQdrantClient(":memory:")
    store = QdrantVectorStore(identity, client=client, retry_delay_seconds=0)
    try:
        await store.ensure_collection()
        original, calls = client.upsert, 0

        async def upsert(*args: object, **kwargs: object) -> object:
            nonlocal calls
            calls += 1
            result = await original(*args, **kwargs)
            if calls == 1:
                raise ResponseHandlingException(httpx.ReadError("acknowledgment lost"))
            return result

        monkeypatch.setattr(client, "upsert", upsert)
        chunk = _chunk("c1", "p").model_copy(update={"processing_version": "v"})
        await store.upsert([(chunk, [0.0] * identity.dimensions)])
        assert calls == 2 and set(await store.record_state("p")) == {"c1"}
    finally:
        await store.close()


@pytest.mark.parametrize("rebuild", [False, True])
async def test_qdrant_collection_mutations_are_not_blindly_replayed(rebuild: bool) -> None:
    class Client:
        mutations = 0

        async def collection_exists(self, name: str) -> bool:
            return rebuild

        async def create_collection(self, *args: object, **kwargs: object) -> bool:
            self.mutations += 1
            raise ResponseHandlingException(httpx.ReadTimeout("busy"))

        async def delete_collection(self, name: str) -> bool:
            self.mutations += 1
            raise ResponseHandlingException(httpx.ReadTimeout("busy"))

    client = Client()
    identity = collection_identity(load_dense_rag_config(ROOT / "configs/retrieval.yaml"))
    store = QdrantVectorStore(identity, client=client, retry_delay_seconds=0)
    with pytest.raises(KGCRAGError):
        await store.ensure_collection(rebuild=rebuild)
    assert client.mutations == 1


@pytest.mark.parametrize("already_indexed", [False, True])
async def test_sparse_checkpoint_failure_has_one_result_and_next_paper_continues(
    tmp_path: Path, monkeypatch: MonkeyPatch, already_indexed: bool
) -> None:
    store = _store()
    pipeline = _pipeline(tmp_path, store)
    papers = [_paper(p, _chunk(p, p), directory=tmp_path) for p in ("p1", "p2")]
    if already_indexed:
        await pipeline.run(papers, dry_run=False)
    original, calls = pipeline._write_checkpoint, 0

    def checkpoint(path: Path, completed: set[str]) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise PermissionError("PRIVATE")
        original(path, completed)

    monkeypatch.setattr(pipeline, "_write_checkpoint", checkpoint)
    result = await pipeline.run(papers, dry_run=False)
    assert [r.paper_id for r in result.items] == ["p1", "p2"]
    assert result.items[0].status is IndexItemStatus.FAILED
    assert result.items[1].status is (
        IndexItemStatus.SKIPPED if already_indexed else IndexItemStatus.SUCCEEDED
    )
    error = result.items[0].error
    assert error and error.retryable and error.context["operation"] == "checkpoint_write"
    assert "PRIVATE" not in error.model_dump_json()
    restored = await pipeline.run(papers, dry_run=False)
    assert all(r.status is IndexItemStatus.SKIPPED for r in restored.items)
    saved = json.loads(pipeline._checkpoint_path().read_text(encoding="utf-8"))
    assert saved["completed_paper_ids"] == ["p1", "p2"]


def test_job_state_preserves_progress_candidate_stop_and_terminal(tmp_path: Path) -> None:
    library = _library(tmp_path, live_enabled=True)
    queued = LibraryBuild(
        build_id="a" * 32, paper_id="p", stage="queued", created_at=datetime.now(UTC)
    )
    library._write_job(queued)
    library._write_job(
        queued.model_copy(
            update={
                "stage": "dense",
                "progress_percent": 65,
                "candidate_snapshot": "b" * 64,
                "stop_requested": True,
            }
        )
    )
    library._write_job(queued.model_copy(update={"stage": "failed"}))
    library._write_job(queued.model_copy(update={"stage": "validating", "progress_percent": 95}))
    result = library.build_details(queued.build_id)
    assert result.stage == "failed" and result.progress_percent == 65
    assert result.candidate_snapshot == "b" * 64 and result.stop_requested


async def test_failed_job_retains_latest_progress_and_safe_dependency_message(
    tmp_path: Path, monkeypatch: MonkeyPatch, caplog: LogCaptureFixture
) -> None:
    library = _library(tmp_path, live_enabled=True)
    queued = LibraryBuild(
        build_id="a" * 32, paper_id="p", stage="queued", created_at=datetime.now(UTC)
    )
    library._write_job(queued)

    async def build(
        raw: RawPaperInput, base: LibrarySnapshot | None, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        library.indexer.candidate = LibrarySnapshot(
            snapshot_id="b" * 64,
            dense_prefix="papers",
            sparse_root="data/workbench/sparse",
            sparse_version="c" * 64,
            versions={"p": "v"},
        )
        stage("dense")
        assert library.indexer.progress
        library.indexer.progress(65)
        raise KGCRAGError(
            ErrorDetail(code=ErrorCode.EXTERNAL_SERVICE, message="safe", retryable=True)
        ) from httpx.ReadError("PRIVATE")

    monkeypatch.setattr(library.indexer, "build", build)
    await library._run_job(queued, cast(RawPaperInput, None), None)
    result = library.build_details(queued.build_id)
    assert result.stage == "failed" and result.progress_percent == 65
    assert result.candidate_snapshot == "b" * 64
    assert result.message and "向量服务" in result.message
    assert "PRIVATE" not in caplog.text

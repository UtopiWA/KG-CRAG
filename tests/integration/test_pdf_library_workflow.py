"""PDF 文献库的本地摄取、索引隔离与快照切换。"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from qdrant_client import AsyncQdrantClient

from kg_crag.api.app import create_app
from kg_crag.application import library_index, live
from kg_crag.application.library import ActiveIndex, LibraryOverview, LibraryService
from kg_crag.application.library_index import LibrarySnapshot
from kg_crag.application.services import ApplicationServiceError, build_default_application_service
from kg_crag.ingestion.config import IngestionConfig
from kg_crag.ingestion.raw import RawPaperInput
from kg_crag.models import ApplicationErrorCode
from kg_crag.models.library import BuildStage, LibraryBuild, LibraryBuildRequest
from kg_crag.providers import EmbeddingService
from kg_crag.retrieval import DenseRAGConfig
from kg_crag.settings import Settings
from kg_crag.vector_store import QdrantVectorStore, collection_identity

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = "/v1/library"


@pytest.mark.parametrize("fail", [False, True])
async def test_index_only_removal_preserves_pdf_and_invalidates_citation(
    tmp_path: Path, monkeypatch: MonkeyPatch, fail: bool
) -> None:
    import httpx

    from kg_crag.ingestion.storage import stable_json_bytes

    library = _library(tmp_path, live_enabled=True)

    async def stream() -> AsyncIterator[bytes]:
        yield _pdf("Index removal", "original")

    document = await library.upload(stream(), "original.pdf")
    base = LibrarySnapshot(
        snapshot_id="a" * 64,
        dense_prefix="papers",
        sparse_root="data/workbench/sparse",
        sparse_version="b" * 64,
        versions={document.paper_id: "c" * 64},
    )
    candidate = base.model_copy(update={"snapshot_id": "d" * 64, "versions": {}})
    monkeypatch.setattr(library.indexer, "baseline", lambda: base)

    async def remove(*args: object) -> LibrarySnapshot:
        return candidate

    async def publish(active: ActiveIndex, *, persist: bool = False) -> None:
        if fail:
            raise OSError("dependency offline")
        (library.root / "active.json").write_bytes(stable_json_bytes(active))

    monkeypatch.setattr(library.indexer, "remove", remove)
    monkeypatch.setattr(library, "_load_active", publish)
    app = create_app(settings=library.settings, service=library.application, library=library)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.delete(
            f"{LIBRARY}/documents/by-id/index", params={"paper_id": document.paper_id}
        )
        assert result.status_code == 202
        assert library._build is not None
        await library._build
        assert library.build_details(result.json()["build_id"]).stage == (
            "failed" if fail else "ready"
        )
        assert (await library.document(document.paper_id)).pdf_available
        assert (
            await client.get(
                f"{LIBRARY}/documents/by-id/pdf", params={"paper_id": document.paper_id}
            )
        ).status_code == 200
        citation = await client.get(
            f"{LIBRARY}/documents/by-id", params={"paper_id": document.paper_id, "citation": "true"}
        )
        assert citation.status_code == (200 if fail else 410)
        if not fail:
            with pytest.raises(ApplicationServiceError):
                await library.activate(base.snapshot_id)
            library._set_index_removed(document.paper_id, False)
            library.check_citation(document.paper_id)


async def test_enqueue_does_not_hash_pdf_or_scan_storage(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path, live_enabled=True)

    async def stream() -> AsyncIterator[bytes]:
        yield _pdf("Quick enqueue", "queue")

    document = await library.upload(stream(), "quick.pdf")
    await library.list(0, 10)

    def forbidden(*args: object) -> None:
        raise AssertionError("expensive work in enqueue")

    monkeypatch.setattr(library, "_input", forbidden)
    monkeypatch.setattr(library, "_space_check", forbidden)
    monkeypatch.setattr(library, "document", forbidden)
    monkeypatch.setattr(library, "_ensure_worker", lambda: None)
    result = await library.create_build(document.paper_id, auto_activate=True)
    assert result.stage == "queued"
    async with library._changes:
        with pytest.raises(ApplicationServiceError, match="索引维护"):
            await library.create_build(document.paper_id, auto_activate=True)


async def test_stop_build_waits_for_checkpoint_cleans_candidate_and_continues_queue(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from qdrant_client import models as qm

    from kg_crag.ingestion.storage import stable_json_bytes

    library = _library(tmp_path, live_enabled=True)
    papers = []
    for n in range(2):

        async def stream(n: int = n) -> AsyncIterator[bytes]:
            yield _pdf(f"Stop paper {n}", str(n))

        papers.append(await library.upload(stream(), f"stop{n}.pdf"))
    entered, release = asyncio.Event(), asyncio.Event()
    candidate = LibrarySnapshot(
        snapshot_id="a" * 64,
        dense_prefix="lib_" + "a" * 32,
        sparse_root="data/workbench/sparse",
        sparse_version="b" * 64,
        versions={papers[0].paper_id: "c" * 64},
    )
    memory = AsyncQdrantClient(":memory:")
    name = candidate.dense_prefix + "_" + "f" * 16
    await memory.create_collection(name, vectors_config=qm.VectorParams(size=2, distance="Cosine"))
    proxy = AsyncMock(wraps=memory)
    proxy.close = AsyncMock()
    monkeypatch.setattr("kg_crag.application.library.AsyncQdrantClient", lambda **_: proxy)

    async def build(
        raw: RawPaperInput, base: LibrarySnapshot | None, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        if raw.paper_id == papers[0].paper_id:
            library.indexer.candidate = candidate
            path = library.root / "snapshots" / f"{candidate.snapshot_id}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(stable_json_bytes(candidate))
            sparse = tmp_path / candidate.sparse_root / candidate.sparse_version
            sparse.mkdir(parents=True)
            (sparse / "index.sqlite3").write_bytes(b"partial")
            stage("dense")
            entered.set()
            await release.wait()
            stage("sparse")
        return candidate.model_copy(
            update={"snapshot_id": "d" * 64, "versions": {raw.paper_id: "c" * 64}}
        )

    async def publish(active: ActiveIndex, *, persist: bool = False) -> None:
        (library.root / "active.json").write_bytes(stable_json_bytes(active))

    monkeypatch.setattr(library.indexer, "build", build)
    monkeypatch.setattr(library, "_load_active", publish)
    first = await library.create_build(papers[0].paper_id, auto_activate=True)
    await entered.wait()
    second = await library.create_build(papers[1].paper_id, auto_activate=True)
    stopping = await library.cancel_queued_build(first.build_id, allow_running=True)
    assert stopping.stop_requested and stopping.stage == "dense"
    assert await memory.collection_exists(name)
    release.set()
    assert library._build is not None
    await library._build
    assert library.build_details(first.build_id).stage == "cancelled"
    assert library.build_details(second.build_id).stage == "ready"
    assert not await memory.collection_exists(name)
    assert not (library.root / "snapshots" / f"{candidate.snapshot_id}.json").exists()
    await memory.close()


class FixedEmbedding:
    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, *([0.0] * (self.dimensions - 1))] for _ in texts]


def _pdf(title: str, marker: str) -> bytes:
    with pymupdf.open() as document:
        document.set_metadata({"title": title})
        page = document.new_page()
        page.insert_textbox(
            pymupdf.Rect(30, 40, 550, 700),
            f"Abstract\nThe paper studies Agent retrieval using {marker}.\n"
            + "The retained evidence includes a reproducible experimental result.\n" * 12,
        )
        return document.tobytes()


def _library(tmp_path: Path, *, live_enabled: bool = False) -> LibraryService:
    for name in ("configs", "prompts"):
        shutil.copytree(ROOT / name, tmp_path / name)
    settings = Settings(
        _env_file=None,
        enable_live_query=live_enabled,
        live_enable_reranker=False,
        llm_provider="mock",
        library_snapshot_gc_enabled=False,
        replay_fixture_path="src/kg_crag/application/replay_cases.json",
    )
    application = build_default_application_service(settings)
    return LibraryService(tmp_path, settings, application)


def _upload(client: TestClient, document: bytes, name: str = "test.pdf") -> str:
    response = client.post(
        f"{LIBRARY}/documents",
        params={"filename": name},
        headers={"Content-Type": "application/pdf"},
        content=document,
    )
    assert response.status_code == 201, response.text
    paper_id: str = response.json()["paper_id"]
    return paper_id


async def test_catalog_coalesces_reads_and_invalidates_on_upload(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path)
    count = 0
    original = library._overview

    def overview() -> LibraryOverview:
        nonlocal count
        count += 1
        return original()

    monkeypatch.setattr(library, "_overview", overview)
    await asyncio.gather(library.list(0, 10), library.list(10, 10))
    assert count == 1

    async def stream() -> AsyncIterator[bytes]:
        yield _pdf("Cache invalidation", "cache marker")

    document = await library.upload(stream(), "cache.pdf")
    assert (await library.list(0, 10)).total == 1
    assert (await library.document(document.paper_id)).title == "Cache invalidation"
    assert count == 2
    library.settings.library_catalog_cache_seconds = 0
    library._invalidate_catalog()
    await library.list(0, 10)
    await library.list(0, 10)
    assert count == 4


def test_cold_catalog_uses_directory_entries_and_refreshes_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import json

    import kg_crag.application.library as module

    library = _library(tmp_path)
    root = tmp_path / "data/raw"
    (root / "papers").mkdir(parents=True)
    (root / "metadata").mkdir()
    for i in range(3):
        (root / "papers" / f"p{i}.pdf").write_bytes(b"fixture")
        (root / "metadata" / f"p{i}.json").write_text(
            json.dumps(
                {
                    "paper_id": f"paper-{i}",
                    "title": f"Paper {i}",
                    "pdf_path": f"p{i}.pdf",
                    "acquisition": {"size_bytes": 7, "sha256": "a" * 64},
                }
            ),
            encoding="utf-8",
        )
    loader = module.load_ingestion_config
    calls = 0

    def load(path: Path) -> IngestionConfig:
        nonlocal calls
        calls += 1
        return loader(path)

    original_is_file = Path.is_file

    def is_file(path: Path) -> bool:
        assert path.parent != root / "papers", "must not stat each PDF"
        return original_is_file(path)

    monkeypatch.setattr(module, "load_ingestion_config", load)
    monkeypatch.setattr(Path, "is_file", is_file)
    assert len(library._legacy()) == 3
    assert len(library._legacy()) == 3 and calls == 1
    config = tmp_path / library.settings.live_workflow_config_path
    config.write_text(config.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    (root / "papers" / "p0.pdf").unlink()
    assert not library._legacy()["paper-0"][0].pdf_available
    assert calls == 2


async def test_startup_primes_catalog(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    library = _library(tmp_path)
    await library.start()

    def unexpected() -> LibraryOverview:
        raise AssertionError("first page must use primed catalog")

    monkeypatch.setattr(library, "_overview", unexpected)
    assert (await library.list(0, 10)).total == 0


def _await_build(client: TestClient, paper_id: str) -> dict[str, str]:
    response = client.post(f"{LIBRARY}/builds", json={"paper_id": paper_id, "auto_activate": False})
    assert response.status_code == 202, response.text
    build_id = response.json()["build_id"]
    for _ in range(80):
        job: dict[str, str] = client.get(f"{LIBRARY}/builds/{build_id}").json()
        if job["stage"] in {"ready", "failed", "interrupted"}:
            return job
        time.sleep(0.025)
    raise AssertionError("build did not finish")


def _await_delete(client: TestClient, paper_id: str) -> dict[str, str]:
    response = client.delete(f"{LIBRARY}/documents/by-id", params={"paper_id": paper_id})
    assert response.status_code == 202, response.text
    for _ in range(160):
        job = client.get(f"{LIBRARY}/builds/{response.json()['build_id']}").json()
        if job["stage"] in {"ready", "failed", "interrupted"}:
            assert job["operation"] == "delete"
            return job
        time.sleep(0.025)
    raise AssertionError("delete did not finish")


def test_delete_unindexed_document_and_restore_upload(tmp_path: Path) -> None:
    library = _library(tmp_path)
    app = create_app(settings=library.settings, service=library.application, library=library)
    data = _pdf("Delete a document", "restore marker")
    with TestClient(app) as client:
        paper = _upload(client, data)
        pdf = library._input(paper).pdf_path
        job = _await_delete(client, paper)
        assert job["stage"] == "ready"
        assert pdf.read_bytes() == data
        initial = client.get(f"{LIBRARY}/documents")
        assert initial.json()["total"] == 0
        assert initial.headers["server-timing"].startswith("library;dur=")
        assert (
            client.get(f"{LIBRARY}/documents/by-id", params={"paper_id": paper}).status_code == 410
        )
        assert (
            client.delete(f"{LIBRARY}/documents/by-id", params={"paper_id": paper}).status_code
            == 410
        )
        assert _upload(client, data) == paper
        restored = client.get(f"{LIBRARY}/documents/by-id", params={"paper_id": paper}).json()
        assert not restored["indexed"] and restored["pdf_available"]


async def test_delete_cancellation_releases_task_without_hiding_document(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path, live_enabled=True)

    async def stream() -> AsyncIterator[bytes]:
        yield _pdf("Cancellation", "cancel marker")

    document = await library.upload(stream(), "cancel.pdf")
    base = LibrarySnapshot(
        snapshot_id="a" * 64,
        dense_prefix="papers",
        sparse_root="sparse",
        sparse_version="b" * 64,
        versions={document.paper_id: "c" * 64},
    )
    monkeypatch.setattr(library, "_current", lambda: base)
    started = asyncio.Event()

    async def remove(
        paper_id: str, base: LibrarySnapshot, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(library.indexer, "remove", remove)
    job = await library.delete_document(document.paper_id)
    await started.wait()
    with pytest.raises(ApplicationServiceError) as captured:
        await library.delete_document(document.paper_id)
    assert captured.value.status_code == 409
    await library.shutdown()
    assert library.build_details(job.build_id).stage == "interrupted"

    assert (await library.document(document.paper_id)).pdf_available
    assert not library._deleted()


@pytest.mark.parametrize("fail_second", [False, True])
async def test_build_queue_fifo_latest_base_failure_and_cancellation(
    tmp_path: Path, monkeypatch: MonkeyPatch, fail_second: bool
) -> None:
    from kg_crag.ingestion.arxiv import atomic_write
    from kg_crag.ingestion.storage import stable_json_bytes

    library = _library(tmp_path, live_enabled=True)
    library.settings.library_build_queue_limit = 3
    papers = []
    for index in range(4):

        async def stream(index: int = index) -> AsyncIterator[bytes]:
            yield _pdf(f"Queued paper {index}", f"marker {index}")

        papers.append(await library.upload(stream(), f"queue{index}.pdf"))
    entered = asyncio.Event()
    release = asyncio.Event()
    bases: list[set[str]] = []

    async def build(
        raw: RawPaperInput, base: LibrarySnapshot | None, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        bases.append(set(base.versions) if base else set())
        if raw.paper_id == papers[0].paper_id:
            entered.set()
            await release.wait()
        if fail_second and raw.paper_id == papers[1].paper_id:
            raise OSError("offline failure")
        versions = {**(base.versions if base else {}), raw.paper_id: "c" * 64}
        return LibrarySnapshot(
            snapshot_id=str(len(versions)) * 64,
            dense_prefix="papers",
            sparse_root="data/processed/sparse-index",
            sparse_version="b" * 64,
            versions=versions,
        )

    async def publish(active: ActiveIndex, *, persist: bool = False) -> None:
        atomic_write(library.root / "active.json", stable_json_bytes(active))
        library._invalidate_catalog()

    monkeypatch.setattr(library.indexer, "build", build)
    monkeypatch.setattr(library, "_load_active", publish)
    await library.start()
    first = await library.create_build(papers[0].paper_id, auto_activate=True)
    await entered.wait()
    second = await library.create_build(papers[1].paper_id, auto_activate=True)
    third = await library.create_build(papers[2].paper_id, auto_activate=True)
    assert (
        await library.create_build(papers[1].paper_id, auto_activate=True)
    ).build_id == second.build_id
    with pytest.raises(ApplicationServiceError, match="队列已满"):
        await library.create_build(papers[3].paper_id, auto_activate=True)
    with pytest.raises(ApplicationServiceError):
        await library.cancel_queued_build(first.build_id)
    overview = await library.list(0, 10, "not matching")
    assert [job.build_id for job in overview.build_queue] == [second.build_id, third.build_id]
    assert (await library.cancel_queued_build(third.build_id)).stage == "cancelled"
    fourth = await library.create_build(papers[3].paper_id, auto_activate=True)
    release.set()
    assert library._build is not None
    await library._build
    assert bases == [
        set(),
        {papers[0].paper_id},
        {p.paper_id for p in papers[: 1 if fail_second else 2]},
    ]
    assert library.build_details(first.build_id).stage == "ready"
    assert library.build_details(second.build_id).stage == ("failed" if fail_second else "ready")
    assert library.build_details(third.build_id).stage == "cancelled"
    assert library.build_details(fourth.build_id).stage == "ready"
    current = library._current()
    assert current and set(current.versions) == {
        p.paper_id for p in papers[: 1 if fail_second else 2]
    } | {papers[3].paper_id}
    assert not (await library.list(0, 10)).build_queue


async def test_queue_restart_keeps_waiting_jobs_and_does_not_repeat_interrupted_job(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path, live_enabled=True)
    papers = []
    for index in range(2):

        async def stream(index: int = index) -> AsyncIterator[bytes]:
            yield _pdf(f"Restart paper {index}", f"restart {index}")

        papers.append(await library.upload(stream(), f"restart{index}.pdf"))
    entered = asyncio.Event()
    called: list[str] = []

    async def build(
        raw: RawPaperInput, base: LibrarySnapshot | None, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        called.append(raw.paper_id)
        if raw.paper_id == papers[0].paper_id:
            entered.set()
            await asyncio.Event().wait()
        raise OSError("offline end")

    monkeypatch.setattr(library.indexer, "build", build)
    await library.start()
    first = await library.create_build(papers[0].paper_id, auto_activate=True)
    await entered.wait()
    second = await library.create_build(papers[1].paper_id, auto_activate=True)
    await library.shutdown()
    assert library.build_details(first.build_id).stage == "interrupted"
    assert library.build_details(second.build_id).stage == "queued"
    library = LibraryService(tmp_path, library.settings, library.application)
    monkeypatch.setattr(library.indexer, "build", build)
    await library.start()
    assert library._build is not None
    await library._build
    assert called == [paper.paper_id for paper in papers]
    assert library.build_details(second.build_id).stage == "failed"


@pytest.mark.parametrize("index_only", [False, True])
async def test_deleted_sources_cannot_return_through_startup_fallback(
    tmp_path: Path, monkeypatch: MonkeyPatch, index_only: bool
) -> None:
    library = _library(tmp_path, live_enabled=True)
    snapshot = LibrarySnapshot(
        snapshot_id="a" * 64,
        dense_prefix="papers",
        sparse_root="sparse",
        sparse_version="b" * 64,
        versions={},
    )
    monkeypatch.setattr(library, "_active", lambda: ActiveIndex(current=snapshot))
    if index_only:
        library._set_index_removed("deleted-paper", True)
    else:
        library._set_deleted("deleted-paper", True)

    async def unavailable(active: ActiveIndex, *, persist: bool = False) -> None:
        raise ApplicationServiceError(
            ApplicationErrorCode.DEPENDENCY_UNAVAILABLE, "offline", status_code=503
        )

    monkeypatch.setattr(library, "_load_active", unavailable)
    await library.start()
    assert library.application.live_query is None


def test_pdf_upload_duplicate_invalid_and_range(tmp_path: Path) -> None:
    library = _library(tmp_path)
    app = create_app(settings=library.settings, service=library.application, library=library)
    data = _pdf("A local paper", "a unique marker")
    with TestClient(app) as client:
        assert client.get(f"{LIBRARY}/documents").json()["total"] == 0
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(_upload, client, data)
            second = workers.submit(_upload, client, data, "duplicate.pdf")
            paper_id = first.result()
            assert second.result() == paper_id
        response = client.post(
            f"{LIBRARY}/documents?filename=other.pdf",
            content=_pdf("A local paper", "different content"),
            headers={"Content-Type": "application/pdf"},
        )
        assert response.status_code == 409
        response = client.post(
            f"{LIBRARY}/documents?filename=fake.pdf",
            content=b"%PDF-bad",
            headers={"Content-Type": "application/pdf"},
        )
        assert response.status_code == 422
        response = client.post(
            f"{LIBRARY}/documents?filename=other.pdf",
            content=data,
            headers={"Content-Type": "application/pdf", "Origin": "https://example.com"},
        )
        assert response.status_code == 403
        assert client.get(f"{LIBRARY}/documents").json()["total"] == 1
        preview = client.get(
            f"{LIBRARY}/documents/by-id/pdf",
            params={"paper_id": paper_id},
            headers={"Range": "bytes=0-4"},
        )
        assert preview.status_code == 206
        assert preview.content == b"%PDF-"
        assert not (tmp_path / "data/raw").exists()


def test_pdf_upload_limits_and_interrupted_job_recovery(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path)
    monkeypatch.setattr(library.settings, "api_max_pdf_bytes", 4096)
    app = create_app(settings=library.settings, service=library.application, library=library)
    interrupted = LibraryBuild(
        build_id="a" * 32,
        paper_id="test-paper",
        stage="dense",
        created_at=datetime.now(UTC),
    )
    library._write_job(interrupted)
    with pymupdf.open() as document:
        document.new_page()
        encrypted = document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=tmp_path.name)
    with TestClient(app) as client:
        job = client.get(f"{LIBRARY}/builds/{interrupted.build_id}").json()
        assert job["stage"] == "interrupted" and job["retryable"]
        for content, expected in ((b"%PDF-" + bytes(4096), 413), (encrypted, 422)):
            response = client.post(
                f"{LIBRARY}/documents?filename=limited.pdf",
                content=content,
                headers={"Content-Type": "application/pdf"},
            )
            assert response.status_code == expected
        assert client.get(f"{LIBRARY}/documents").json()["total"] == 0


def test_library_reports_snapshot_membership_in_replay(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path)
    app = create_app(settings=library.settings, service=library.application, library=library)
    with TestClient(app) as client:
        indexed = _upload(client, _pdf("Z indexed paper", "indexed marker"))
        other = _upload(client, _pdf("A other paper", "other marker"))
        assert client.get(f"{LIBRARY}/documents").json()["index_status"] == "missing"

        baseline = LibrarySnapshot(
            snapshot_id="a" * 64,
            dense_prefix="papers",
            sparse_root="data/processed/sparse-index",
            sparse_version="b" * 64,
            versions={indexed: "c" * 64},
            managed=False,
        )
        monkeypatch.setattr(library.indexer, "baseline", lambda: baseline)
        payload = client.get(f"{LIBRARY}/documents").json()
        assert payload["index_status"] == "available"
        assert payload["active_snapshot"] == baseline.snapshot_id
        assert not payload["build_enabled"]
        first_page = client.get(f"{LIBRARY}/documents", params={"limit": 1}).json()
        second_page = client.get(f"{LIBRARY}/documents", params={"offset": 1, "limit": 1}).json()
        assert [item["paper_id"] for item in first_page["items"]] == [indexed]
        assert [item["paper_id"] for item in second_page["items"]] == [other]
        items = {item["paper_id"]: item for item in payload["items"]}
        assert items[indexed]["indexed"] and not items[indexed]["searchable"]
        assert items[other]["indexed"] is False
        detail = client.get(f"{LIBRARY}/documents/by-id", params={"paper_id": indexed}).json()
        assert detail["indexed"] and not detail["searchable"]

        def broken_baseline() -> LibrarySnapshot:
            raise sqlite3.DatabaseError("broken fixture index")

        monkeypatch.setattr(library.indexer, "baseline", broken_baseline)
        unavailable = client.get(f"{LIBRARY}/documents").json()
        assert unavailable["index_status"] == "unverified"
        assert unavailable["active_snapshot"] is None
        assert all(item["pdf_available"] for item in unavailable["items"])
        assert client.get(f"{LIBRARY}/documents/by-id/pdf", params={"paper_id": indexed}).is_success


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_pdf_candidate_does_not_change_live_until_activated(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path, live_enabled=True)
    original_live = library.application.live_query
    app = create_app(settings=library.settings, service=library.application, library=library)
    clients: dict[str, AsyncQdrantClient] = {}

    class BuildStore(QdrantVectorStore):
        async def close(self) -> None:
            # 构建和查询共享测试进程中的内存集合。
            pass

    def vector_store(config: DenseRAGConfig, _settings: Settings) -> QdrantVectorStore:
        identity = collection_identity(config)
        if identity.collection_name not in clients:
            clients[identity.collection_name] = AsyncQdrantClient(":memory:")
        return BuildStore(identity, client=clients[identity.collection_name])

    def embedding(
        config: DenseRAGConfig,
        *,
        workspace_root: Path,
        settings: Settings | None = None,
    ) -> EmbeddingService:
        return EmbeddingService(
            FixedEmbedding(config.embedding.dimensions),
            config.embedding,
            workspace_root=workspace_root,
        )

    monkeypatch.setattr(library_index, "build_vector_store", vector_store)
    monkeypatch.setattr(library_index, "build_embedding_service", embedding)
    monkeypatch.setattr(live, "build_vector_store", vector_store)
    monkeypatch.setattr(live, "build_embedding_service", embedding)

    with TestClient(app) as client:
        first = _upload(client, _pdf("First paper", "first marker"))
        job = _await_build(client, first)
        assert job["stage"] == "ready", job
        snapshot = job["candidate_snapshot"]
        assert library.application.live_query is original_live
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] is None
        assert client.post(f"{LIBRARY}/snapshots/{snapshot}/activate").status_code == 200
        assert library.application.live_query is not original_live
        indexed = client.get(f"{LIBRARY}/documents").json()["items"][0]
        assert indexed["indexed"] and indexed["searchable"]
        second_pdf = _pdf("Second paper", "second marker")
        second = _upload(client, second_pdf)
        normal_build = library.indexer.build

        async def failed_build(
            raw: RawPaperInput,
            base: LibrarySnapshot | None,
            stage: Callable[[BuildStage], None],
        ) -> LibrarySnapshot:
            stage("sparse")
            raise OSError("test failure")

        monkeypatch.setattr(library.indexer, "build", failed_build)
        failed = _await_build(client, second)
        assert failed["stage"] == "failed"
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] == snapshot
        monkeypatch.setattr(library.indexer, "build", normal_build)
        next_job = _await_build(client, second)
        assert next_job["stage"] == "ready", next_job
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] == snapshot
        assert len(clients) == 2
        assert (
            client.post(
                f"{LIBRARY}/snapshots/{next_job['candidate_snapshot']}/activate"
            ).status_code
            == 200
        )
        assert client.post(f"{LIBRARY}/snapshots/{snapshot}/activate").status_code == 200
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] == snapshot

    restarted = LibraryService(tmp_path, library.settings, library.application)
    restarted_app = create_app(
        settings=library.settings, service=library.application, library=restarted
    )
    with TestClient(restarted_app) as client:
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] == snapshot
        assert (
            client.delete(
                f"{LIBRARY}/documents/by-id",
                params={"paper_id": first},
                headers={"Origin": "https://example.com"},
            ).status_code
            == 403
        )
        original_remove = restarted.indexer.remove

        async def failed_remove(
            paper_id: str, base: LibrarySnapshot, stage: Callable[[BuildStage], None]
        ) -> LibrarySnapshot:
            raise OSError("offline deletion failure")

        monkeypatch.setattr(restarted.indexer, "remove", failed_remove)
        assert _await_delete(client, first)["stage"] == "failed"
        assert (
            client.get(f"{LIBRARY}/documents/by-id/pdf", params={"paper_id": first}).status_code
            == 200
        )
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] == snapshot

        async def unchanged_remove(
            paper_id: str, base: LibrarySnapshot, stage: Callable[[BuildStage], None]
        ) -> LibrarySnapshot:
            return base

        monkeypatch.setattr(restarted.indexer, "remove", unchanged_remove)
        assert _await_delete(client, first)["stage"] == "failed"
        assert not restarted._deleted()
        monkeypatch.setattr(restarted.indexer, "remove", original_remove)

        # 未入索引的删除不动现有快照，重复上传恢复文献后再建库。
        assert _await_delete(client, second)["stage"] == "ready"
        assert client.get(f"{LIBRARY}/documents").json()["active_snapshot"] == snapshot
        assert (
            client.get(f"{LIBRARY}/documents/by-id/pdf", params={"paper_id": second}).status_code
            == 410
        )
        assert _upload(client, second_pdf) == second
        combined = _await_build(client, second)
        assert (
            client.post(
                f"{LIBRARY}/snapshots/{combined['candidate_snapshot']}/activate"
            ).status_code
            == 200
        )
        deletion = _await_delete(client, first)
        assert deletion["stage"] == "ready", deletion
        current = restarted._current()
        assert current and set(current.versions) == {second}
        assert (
            live.indexed_paper_versions(
                tmp_path / current.sparse_root / current.sparse_version / "index.sqlite3"
            )
            == current.versions
        )
        assert (
            client.post(
                f"{LIBRARY}/snapshots/{combined['candidate_snapshot']}/activate"
            ).status_code
            == 409
        )
        for suffix in ("", "/pdf", "/tables"):
            assert (
                client.get(
                    f"{LIBRARY}/documents/by-id{suffix}", params={"paper_id": first}
                ).status_code
                == 410
            )
        assert (
            client.post(
                f"{LIBRARY}/documents/by-id/locate",
                json={"paper_id": first, "page": 1, "quote": "deleted quote"},
            ).status_code
            == 410
        )
        empty = _await_delete(client, second)
        assert empty["stage"] == "ready", empty
        assert restarted._current() and restarted._current().versions == {}
        assert client.get(f"{LIBRARY}/documents").json()["total"] == 0

    empty_library = LibraryService(tmp_path, library.settings, library.application)
    empty_app = create_app(
        settings=library.settings, service=library.application, library=empty_library
    )
    with TestClient(empty_app) as client:
        assert client.get(f"{LIBRARY}/documents").json()["total"] == 0
        assert empty_library._current() and empty_library._current().versions == {}
        assert (
            client.get(f"{LIBRARY}/documents/by-id/pdf", params={"paper_id": first}).status_code
            == 410
        )


@pytest.mark.parametrize("fail_publish", [False, True])
async def test_automatic_build_publishes_or_keeps_previous_snapshot(
    tmp_path: Path, monkeypatch: MonkeyPatch, fail_publish: bool
) -> None:
    library = _library(tmp_path, live_enabled=True)

    async def stream() -> AsyncIterator[bytes]:
        yield _pdf("Automatic paper", "auto marker")

    paper = await library.upload(stream(), "automatic.pdf")
    base = LibrarySnapshot(
        snapshot_id="d" * 64,
        dense_prefix="papers",
        sparse_root="data/processed/sparse-index",
        sparse_version="e" * 64,
        versions={},
        managed=False,
    )
    monkeypatch.setattr(library.indexer, "baseline", lambda: base)
    candidate = LibrarySnapshot(
        snapshot_id="a" * 64,
        dense_prefix="papers",
        sparse_root="data/processed/sparse-index",
        sparse_version="b" * 64,
        versions={paper.paper_id: "c" * 64},
    )
    observed: list[str] = []
    build_calls = 0

    async def build(
        raw: RawPaperInput, base: LibrarySnapshot | None, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        nonlocal build_calls
        build_calls += 1
        stage("parsing")
        assert (await library.list(0, 10, "not found")).active_build is not None
        # 重复初始化不能把本进程任务改成中断。
        await library.start()
        await library.start()
        return candidate

    async def publish(active: ActiveIndex, *, persist: bool = False) -> None:
        from kg_crag.ingestion.arxiv import atomic_write
        from kg_crag.ingestion.storage import stable_json_bytes

        observed.append(library._jobs()[0].stage)
        assert persist and active.current == candidate
        if fail_publish:
            raise OSError("offline prepare failure")
        atomic_write(library.root / "active.json", stable_json_bytes(active))
        library._invalidate_catalog()

    monkeypatch.setattr(library.indexer, "build", build)
    monkeypatch.setattr(library, "_load_active", publish)
    await library.start()
    payload = LibraryBuildRequest(paper_id=paper.paper_id)
    job = await library.create_build(payload.paper_id, auto_activate=payload.auto_activate)
    assert library._build is not None
    await library._build
    result = library.build_details(job.build_id)
    assert observed == ["activating"]
    assert result.stage == ("failed" if fail_publish else "ready")
    assert library._current() == (base if fail_publish else candidate)
    assert (await library.list(0, 10)).active_build is None
    assert (await library.document(paper.paper_id)).indexed is not fail_publish

    if not fail_publish:
        from kg_crag.ingestion.arxiv import atomic_write
        from kg_crag.ingestion.storage import stable_json_bytes

        # 旧维护任务的候选可接续自动发布，不重复解析。
        previous = candidate
        candidate = candidate.model_copy(update={"snapshot_id": "f" * 64})
        atomic_write(
            library.root / "snapshots" / f"{candidate.snapshot_id}.json",
            stable_json_bytes(candidate),
        )
        legacy = LibraryBuild(
            build_id="b" * 32,
            paper_id=paper.paper_id,
            stage="ready",
            created_at=datetime.now(UTC),
            configuration_hash=library.indexer.configuration_hash(),
            base_snapshot=previous.snapshot_id,
            candidate_snapshot=candidate.snapshot_id,
        )
        library._write_job(legacy)
        resumed = await library.create_build(paper.paper_id, auto_activate=True)
        assert library._build is not None
        await library._build
        assert library.build_details(resumed.build_id).stage == "ready"
        assert library._current() == candidate and build_calls == 1


async def test_cancelled_build_ignores_late_thread_progress(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    library = _library(tmp_path, live_enabled=True)

    async def stream() -> AsyncIterator[bytes]:
        yield _pdf("Cancelled paper", "cancel marker")

    paper = await library.upload(stream(), "cancel.pdf")
    callbacks: list[Callable[[BuildStage], None]] = []
    entered = asyncio.Event()

    async def build(
        raw: RawPaperInput, base: LibrarySnapshot | None, stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        callbacks.append(stage)
        stage("parsing")
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(library.indexer, "build", build)
    job = await library.create_build(paper.paper_id, auto_activate=True)
    await entered.wait()
    await library.shutdown()
    callbacks[0]("dense")
    assert library.build_details(job.build_id).stage == "interrupted"

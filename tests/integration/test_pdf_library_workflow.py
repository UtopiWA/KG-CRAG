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
from kg_crag.application.library import LibraryOverview, LibraryService
from kg_crag.application.library_index import LibrarySnapshot
from kg_crag.application.services import build_default_application_service
from kg_crag.ingestion.raw import RawPaperInput
from kg_crag.models.library import BuildStage, LibraryBuild
from kg_crag.providers import EmbeddingService
from kg_crag.retrieval import DenseRAGConfig
from kg_crag.settings import Settings
from kg_crag.vector_store import QdrantVectorStore, collection_identity

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = "/v1/library"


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


def _await_build(client: TestClient, paper_id: str) -> dict[str, str]:
    response = client.post(f"{LIBRARY}/builds", json={"paper_id": paper_id})
    assert response.status_code == 202, response.text
    build_id = response.json()["build_id"]
    for _ in range(80):
        job: dict[str, str] = client.get(f"{LIBRARY}/builds/{build_id}").json()
        if job["stage"] in {"ready", "failed", "interrupted"}:
            return job
        time.sleep(0.025)
    raise AssertionError("build did not finish")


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
        second = _upload(client, _pdf("Second paper", "second marker"))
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

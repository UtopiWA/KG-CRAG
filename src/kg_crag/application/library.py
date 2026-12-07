"""本地 PDF 资源、构建任务与活动快照的应用服务。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import AsyncIterable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, RLock

import pymupdf
from pydantic import Field
from qdrant_client import AsyncQdrantClient

from kg_crag.application.library_cleanup import CleanupReport, collect_snapshots
from kg_crag.application.library_index import LibraryIndexer, LibrarySnapshot
from kg_crag.application.live import build_live_query_service
from kg_crag.application.search import search_terms, search_text
from kg_crag.application.services import ApplicationServiceError, DefaultApplicationService
from kg_crag.errors import KGCRAGError
from kg_crag.file_io import read_bytes
from kg_crag.ingestion.arxiv import atomic_write
from kg_crag.ingestion.config import load_ingestion_config
from kg_crag.ingestion.metadata import canonical_paper_id, normalize_text
from kg_crag.ingestion.raw import RawPaperInput, validate_raw_record
from kg_crag.ingestion.storage import stable_json_bytes
from kg_crag.models import ApplicationErrorCode
from kg_crag.models.domain import StrictModel
from kg_crag.models.library import (
    BuildStage,
    IndexStatus,
    LibraryActivation,
    LibraryBuild,
    LibraryDocument,
    LibraryDocuments,
)
from kg_crag.settings import Settings

_TERMINAL = frozenset({"ready", "failed", "interrupted", "cancelled"})
_PDF_LIMIT = 50 * 1024 * 1024
_PAGE_LIMIT = 500
_LOGGER = logging.getLogger(__name__)


class UploadRecord(StrictModel):
    document: LibraryDocument
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    imported_at: datetime


class ActiveIndex(StrictModel):
    current: LibrarySnapshot
    previous: LibrarySnapshot | None = None


@dataclass(frozen=True)
class LibraryOverview:
    documents: list[LibraryDocument]
    current: LibrarySnapshot | None
    previous: LibrarySnapshot | None
    index_status: IndexStatus
    active_build: LibraryBuild | None = None
    build_queue: tuple[LibraryBuild, ...] = ()


def _regular_names(directory: Path) -> set[str]:
    try:
        with os.scandir(directory) as entries:
            return {entry.name for entry in entries if entry.is_file(follow_symlinks=False)}
    except FileNotFoundError:
        return set()


def _error(
    code: ApplicationErrorCode, message: str, status: int, *, retryable: bool = False
) -> ApplicationServiceError:
    return ApplicationServiceError(code, message, status_code=status, retryable=retryable)


class LibraryService:
    def __init__(
        self, workspace: Path, settings: Settings, application: DefaultApplicationService
    ) -> None:
        self.workspace = workspace
        self.root = workspace / settings.library_data_root
        self.settings = settings
        self.application = application
        self.indexer = LibraryIndexer(workspace, settings)
        self._changes = asyncio.Lock()
        self._uploads = asyncio.Lock()
        self._build: asyncio.Task[None] | None = None
        self._started = False
        self._closing = False
        self._catalog_lock = asyncio.Lock()
        self._catalog: tuple[float, object, LibraryOverview] | None = None
        self._catalog_generation = 0
        self._queue_documents: dict[str, LibraryDocument] = {}
        self._deleted_lock = Lock()
        self._job_lock = RLock()
        self._raw_path_cache: tuple[tuple[str, int, int], Path] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None
        self._cleanup_wakeup = asyncio.Event()

    async def cleanup_snapshots(self, *, apply: bool = False) -> CleanupReport:
        try:
            return await self._collect_snapshots(apply=apply)
        except Exception:
            return CleanupReport(errors=["index cleanup unavailable; retry later"])

    async def _collect_snapshots(self, *, apply: bool) -> CleanupReport:
        async with self._changes:
            jobs = self._jobs()
            # 整体延后，避免回收旧运行时和未登记完毕的构建产物。
            if self.application.active_queries or any(
                job.stage not in _TERMINAL and job.stage != "queued" for job in jobs
            ):
                return CleanupReport(deferred=True)
            active = self._active()
            current = active.current if active else self.indexer.baseline()
            protected = [item for item in (current, active.previous if active else None) if item]
            protected_ids = {item.snapshot_id for item in protected}
            config_hash = self.indexer.configuration_hash()
            for job in jobs:
                eligible = (
                    job.stage == "ready"
                    and job.base_snapshot == (current.snapshot_id if current else None)
                    and job.configuration_hash == config_hash
                )
                if job.stage not in _TERMINAL or eligible:
                    protected_ids.update(
                        item for item in (job.base_snapshot, job.candidate_snapshot) if item
                    )
            for key in protected_ids - {item.snapshot_id for item in protected}:
                path = self.root / "snapshots" / f"{key}.json"
                if path.is_file():
                    protected.append(LibrarySnapshot.model_validate_json(path.read_bytes()))
            try:
                async with asyncio.timeout(45):
                    client = AsyncQdrantClient(
                        url=self.settings.qdrant_url,
                        api_key=self.settings.qdrant_api_key,
                        timeout=10,
                    )
                    try:
                        return await collect_snapshots(
                            self.workspace,
                            self.root,
                            protected,
                            client=client,
                            apply=apply,
                            limit=self.settings.library_snapshot_gc_batch_size,
                            priority_ids={
                                job.candidate_snapshot
                                for job in jobs
                                if job.stage == "cancelled" and job.candidate_snapshot
                            },
                        )
                    finally:
                        await client.close()
            except Exception:
                return CleanupReport(errors=["index cleanup unavailable; retry later"])

    async def _cleanup_loop(self) -> None:
        while not self._closing:
            self._cleanup_wakeup.clear()
            try:
                report = await self.cleanup_snapshots(apply=True)
                if report.errors:
                    _LOGGER.warning("Index cleanup deferred after %s errors", len(report.errors))
            except (OSError, ValueError, KGCRAGError):
                _LOGGER.warning("Index cleanup metadata unavailable; retry later")
            try:
                await asyncio.wait_for(
                    self._cleanup_wakeup.wait(),
                    timeout=self.settings.library_snapshot_gc_interval_seconds,
                )
            except TimeoutError:
                pass

    def _invalidate_catalog(self) -> None:
        self._catalog_generation += 1
        self._catalog = None

    def _deleted(self) -> set[str]:
        path = self.root / "deleted.json"
        if not path.is_file():
            return set()
        values = json.loads(path.read_bytes())
        if (
            not isinstance(values, list)
            or len(values) > 200
            or any(not isinstance(v, str) for v in values)
        ):
            raise ValueError("invalid deleted document registry")
        return set(values)

    def _set_deleted(self, paper_id: str, deleted: bool) -> None:
        with self._deleted_lock:
            values = self._deleted()
            if deleted:
                values.add(paper_id)
            else:
                values.discard(paper_id)
            atomic_write(self.root / "deleted.json", json.dumps(sorted(values)).encode())
        self._invalidate_catalog()

    def _check_deleted(self, paper_id: str) -> None:
        if paper_id in self._deleted():
            raise _error(ApplicationErrorCode.NOT_FOUND, "该文献已删除，引用已失效。", 410)

    def _index_removed(self) -> set[str]:
        path = self.root / "index_deleted.json"
        return set(json.loads(path.read_bytes())) if path.is_file() else set()

    def check_citation(self, paper_id: str) -> None:
        self._check_deleted(paper_id)
        if paper_id in self._index_removed():
            raise _error(ApplicationErrorCode.NOT_FOUND, "该文献索引已删除，引用已失效。", 410)

    def _set_index_removed(self, paper_id: str, removed: bool) -> None:
        values = self._index_removed()
        values.add(paper_id) if removed else values.discard(paper_id)
        atomic_write(self.root / "index_deleted.json", json.dumps(sorted(values)).encode())
        self._invalidate_catalog()

    def _catalog_key(self) -> object:
        paths = [
            self.root / "active.json",
            self.root / "deleted.json",
            self.workspace / self.settings.live_workflow_config_path,
            self.workspace / self.settings.live_retrieval_config_path,
        ]
        return (
            self._catalog_generation,
            self.indexer.baseline,
            tuple(
                (path.stat().st_mtime_ns, path.stat().st_size) if path.is_file() else None
                for path in paths
            ),
        )

    async def _catalog_overview(self) -> LibraryOverview:
        async with self._catalog_lock:
            key = self._catalog_key()
            cached = self._catalog
            if cached and cached[0] > time.monotonic() and cached[1] == key:
                return cached[2]
            overview = await asyncio.to_thread(self._overview)
            self._queue_documents = {item.paper_id: item for item in overview.documents}
            # 构建线程在读目录期间推进状态时，不缓存过期结果。
            if self._catalog_key() == key:
                self._catalog = (
                    time.monotonic() + self.settings.library_catalog_cache_seconds,
                    key,
                    overview,
                )
            return overview

    @property
    def _raw_root(self) -> Path:
        path = self.workspace / self.settings.live_workflow_config_path
        info = path.stat()
        key = (str(path), info.st_mtime_ns, info.st_size)
        if self._raw_path_cache is None or self._raw_path_cache[0] != key:
            config = load_ingestion_config(path)
            self._raw_path_cache = (key, self.workspace / config.paths.raw_root)
        return self._raw_path_cache[1]

    def _active(self) -> ActiveIndex | None:
        path = self.root / "active.json"
        if not path.is_file():
            return None
        return ActiveIndex.model_validate_json(path.read_bytes())

    def _current(self) -> LibrarySnapshot | None:
        state = self._active()
        return state.current if state else self.indexer.baseline()

    def _upload_records(self) -> list[UploadRecord]:
        return [
            UploadRecord.model_validate_json(path.read_bytes())
            for path in sorted((self.root / "documents").glob("*.json"))
        ]

    def _legacy(self) -> dict[str, tuple[LibraryDocument, Path, str]]:
        documents: dict[str, tuple[LibraryDocument, Path, str]] = {}
        raw = self._raw_root
        pdf_names = _regular_names(raw / "papers")
        metadata_names = _regular_names(raw / "metadata")
        for name in sorted(name for name in metadata_names if name.endswith(".json"))[:200]:
            path = raw / "metadata" / name
            try:
                data = json.loads(path.read_bytes())
                paper_id, title = str(data["paper_id"]), str(data["title"]).strip()
                pdf = raw / "papers" / Path(data["pdf_path"]).name
                size = data["acquisition"].get("size_bytes")
                document = LibraryDocument(
                    paper_id=paper_id,
                    title=title[:300],
                    source="corpus",
                    pdf_available=pdf.name in pdf_names,
                    size_bytes=size,
                )
                documents[paper_id] = document, path, str(data["acquisition"].get("sha256", ""))
            except (OSError, ValueError, KeyError, AttributeError, TypeError):
                continue
        return documents

    def _jobs(self) -> list[LibraryBuild]:
        jobs = [
            LibraryBuild.model_validate_json(read_bytes(path))
            for path in (self.root / "jobs").glob("*.json")
        ]
        return sorted(jobs, key=lambda job: job.created_at, reverse=True)

    def _write_job(self, job: LibraryBuild) -> None:
        path = self.root / "jobs" / f"{job.build_id}.json"
        with self._job_lock:
            previous = (
                LibraryBuild.model_validate_json(read_bytes(path)) if path.is_file() else None
            )
            if previous:
                if previous.stage in _TERMINAL and job.stage not in _TERMINAL:
                    return
                job = job.model_copy(
                    update={
                        "progress_percent": max(previous.progress_percent, job.progress_percent),
                        "candidate_snapshot": job.candidate_snapshot or previous.candidate_snapshot,
                        "stop_requested": previous.stop_requested or job.stop_requested,
                    }
                )
            atomic_write(path, stable_json_bytes(job))
            self._invalidate_catalog()

    def _overview(self) -> LibraryOverview:
        active = None
        index_status: IndexStatus
        try:
            active = self._active()
            current = active.current if active else self.indexer.baseline()
            index_status = "available" if current else "missing"
        except (KGCRAGError, OSError, ValueError, KeyError, sqlite3.Error):
            current = None
            index_status = "unverified"
        documents = [item[0] for item in self._legacy().values()]
        upload_names = _regular_names(self.root / "pdf")
        for item in self._upload_records():
            pdf = self.root / "pdf" / f"{item.sha256}.pdf"
            documents.append(
                item.document.model_copy(update={"pdf_available": pdf.name in upload_names})
            )
        latest_jobs: dict[str, LibraryBuild] = {}
        cleared_jobs: set[str] = set()
        jobs = self._jobs()
        for job in jobs:
            if job.paper_id in latest_jobs or job.paper_id in cleared_jobs:
                continue
            if job.operation == "delete" and job.stage == "ready":
                cleared_jobs.add(job.paper_id)
                continue
            latest_jobs.setdefault(job.paper_id, job)
        versions = current.versions if current else {}
        deleted = self._deleted()
        items = [
            item.model_copy(
                update={
                    "indexed": item.paper_id in versions,
                    "searchable": self.settings.enable_live_query and item.paper_id in versions,
                    "build_stage": latest_jobs[item.paper_id].stage
                    if item.paper_id in latest_jobs
                    else None,
                    "latest_build_id": latest_jobs[item.paper_id].build_id
                    if item.paper_id in latest_jobs
                    else None,
                }
            )
            for item in sorted(
                [item for item in documents if item.paper_id not in deleted],
                key=lambda item: (
                    item.paper_id not in versions,
                    item.source != "upload",
                    item.title.casefold(),
                    item.paper_id,
                ),
            )
        ]
        return LibraryOverview(
            items,
            current,
            active.previous if active else None,
            index_status,
            next(
                (
                    job
                    for job in jobs
                    if job.stage not in _TERMINAL
                    and (job.stage != "queued" or not job.auto_activate)
                ),
                None,
            ),
            tuple(job for job in reversed(jobs) if job.stage == "queued" and job.auto_activate),
        )

    async def list(self, offset: int, limit: int, query: str = "") -> LibraryDocuments:
        overview = await self._catalog_overview()
        terms = search_terms(query)
        items = [
            item
            for item in overview.documents
            if all(term in search_text(item.title + " " + item.paper_id) for term in terms)
        ]
        return LibraryDocuments(
            items=items[offset : offset + limit],
            total=len(items),
            build_enabled=self.settings.enable_live_query,
            index_status=overview.index_status,
            active_snapshot=overview.current.snapshot_id if overview.current else None,
            previous_snapshot=overview.previous.snapshot_id if overview.previous else None,
            active_build=overview.active_build,
            build_queue=list(overview.build_queue),
        )

    def _input(self, paper_id: str) -> RawPaperInput:
        self._check_deleted(paper_id)
        for record in self._upload_records():
            if record.document.paper_id != paper_id:
                continue
            pdf = self.root / "pdf" / f"{record.sha256}.pdf"
            if not pdf.is_file() or pdf.is_symlink():
                break
            with pdf.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != record.sha256:
                break
            return RawPaperInput(
                paper_id=paper_id,
                arxiv_id="",
                pdf_path=pdf,
                metadata_path=self.root / "documents" / f"{record.sha256}.json",
                metadata={"paper_id": paper_id, "title": record.document.title, "authors": []},
                input_sha256=digest,
                size_bytes=pdf.stat().st_size,
            )
        legacy = self._legacy().get(paper_id)
        if legacy and legacy[0].pdf_available:
            try:
                return validate_raw_record(
                    legacy[1],
                    self._raw_root / "papers",
                    max_pdf_bytes=100 * 1024 * 1024,
                )
            except KGCRAGError:
                pass
        raise _error(ApplicationErrorCode.NOT_FOUND, "找不到已校验的 PDF 原文。", 404)

    async def document(self, paper_id: str) -> LibraryDocument:
        self._check_deleted(paper_id)
        overview = await self._catalog_overview()
        for item in overview.documents:
            if item.paper_id == paper_id:
                return item
        raise _error(ApplicationErrorCode.NOT_FOUND, "文献不存在。", 404)

    async def pdf(self, paper_id: str, *, citation: bool = False) -> Path:
        if citation and paper_id in self._index_removed():
            raise _error(ApplicationErrorCode.NOT_FOUND, "该文献索引已删除，引用已失效。", 410)
        item = await asyncio.to_thread(self._input, paper_id)
        return item.pdf_path

    def _remaining_space(self) -> int:
        self.root.mkdir(parents=True, exist_ok=True)
        used = sum(
            path.stat().st_size
            for path in self.root.rglob("*")
            if path.is_file() and not path.is_symlink()
        )
        return min(
            self.settings.library_storage_limit_bytes - used, shutil.disk_usage(self.root).free
        )

    def _space_check(self, required: int = 0) -> None:
        if self._remaining_space() < required:
            raise _error(ApplicationErrorCode.BUDGET_STOPPED, "文献库可用存储不足。", 507)

    def _publish_upload(self, file: Path, filename: str, digest: str, size: int) -> LibraryDocument:
        legacy = self._legacy()
        stored = self._upload_records()
        duplicate = next((record.document for record in stored if record.sha256 == digest), None)
        duplicate = duplicate or next(
            (item[0] for item in legacy.values() if item[2] == digest), None
        )
        if duplicate:
            if duplicate.paper_id in self._deleted():
                if self._build is not None and not self._build.done():
                    raise _error(ApplicationErrorCode.CONFLICT, "文献任务完成后才能重新上传。", 409)
                self._set_deleted(duplicate.paper_id, False)
            return duplicate
        try:
            # 字节输入避免损坏 PDF 在 Windows 解析失败时留下打开的文件句柄。
            pdf_handle = pymupdf.open(  # type: ignore[no-untyped-call]
                stream=file.read_bytes(), filetype="pdf"
            )
            with pdf_handle as pdf:
                if pdf.needs_pass or pdf.is_repaired or not 1 <= pdf.page_count <= _PAGE_LIMIT:
                    raise ValueError("unsupported PDF")
                pages = pdf.page_count
                metadata = pdf.metadata or {}
                title = normalize_text(metadata.get("title") or Path(filename).stem)[:300]
        except (pymupdf.FileDataError, ValueError, RuntimeError) as exc:
            raise _error(
                ApplicationErrorCode.VALIDATION, "PDF 无法打开、已加密或超出页数限制。", 422
            ) from exc
        if not title:
            raise _error(ApplicationErrorCode.VALIDATION, "请使用包含文献标题的文件名。", 422)
        paper_id = canonical_paper_id({"title": title})
        if paper_id in legacy or any(item.document.paper_id == paper_id for item in stored):
            raise _error(ApplicationErrorCode.CONFLICT, "同一论文标识已对应不同文件。", 409)
        if len(legacy) + len(stored) >= 200:
            raise _error(ApplicationErrorCode.BUDGET_STOPPED, "文献库已达到 200 篇上限。", 409)
        self._space_check()
        target = self.root / "pdf" / f"{digest}.pdf"
        target.parent.mkdir(exist_ok=True)
        file.replace(target)
        document = LibraryDocument(
            paper_id=paper_id,
            title=title,
            source="upload",
            pdf_available=True,
            page_count=pages,
            size_bytes=size,
        )
        record = UploadRecord(document=document, sha256=digest, imported_at=datetime.now(UTC))
        atomic_write(self.root / "documents" / f"{digest}.json", stable_json_bytes(record))
        self._invalidate_catalog()
        return document

    async def upload(self, stream: AsyncIterable[bytes], filename: str) -> LibraryDocument:
        if Path(filename).suffix.casefold() != ".pdf":
            raise _error(ApplicationErrorCode.VALIDATION, "请选择 PDF 文件。", 415)
        async with self._uploads:
            limit = min(self.settings.api_max_pdf_bytes, _PDF_LIMIT)
            available = await asyncio.to_thread(self._remaining_space)
            if available <= 0:
                raise _error(ApplicationErrorCode.BUDGET_STOPPED, "文献库可用存储不足。", 507)
            temp = self.root / f"upload-{uuid.uuid4().hex}.part"
            try:
                digest = hashlib.sha256()
                size = 0
                with temp.open("xb") as handle:
                    async for chunk in stream:
                        size += len(chunk)
                        if size > limit:
                            raise _error(
                                ApplicationErrorCode.VALIDATION, "PDF 超出文件大小限制。", 413
                            )
                        if size > available:
                            raise _error(
                                ApplicationErrorCode.BUDGET_STOPPED, "文献库可用存储不足。", 507
                            )
                        digest.update(chunk)
                        handle.write(chunk)
                with temp.open("rb") as handle:
                    if handle.read(5) != b"%PDF-":
                        raise _error(
                            ApplicationErrorCode.VALIDATION, "文件没有有效的 PDF 签名。", 422
                        )
                item = await asyncio.to_thread(
                    self._publish_upload, temp, filename, digest.hexdigest(), size
                )
                return await self.document(item.paper_id)
            finally:
                temp.unlink(missing_ok=True)

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._closing = False
        for job in self._jobs():
            if job.stage not in _TERMINAL and not (job.stage == "queued" and job.auto_activate):
                self._write_job(
                    job.model_copy(
                        update={
                            "stage": "interrupted",
                            "message": "上次删除已中断。"
                            if job.operation == "delete"
                            else "上次构建已中断。",
                            "retryable": True,
                        }
                    )
                )
        # 提前准备纯本地目录，首个页面请求不与模型预热竞争文件解析。
        with suppress(OSError, ValueError, KGCRAGError, sqlite3.Error):
            await self._catalog_overview()
        await self._restore_active()
        self._ensure_worker()
        if self.settings.library_snapshot_gc_enabled and self.settings.enable_live_query:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def _restore_active(self) -> None:
        active = self._active()
        if active and self.settings.enable_live_query:
            try:
                await self._load_active(active)
                return
            except ApplicationServiceError:
                if self._deleted() or self._index_removed():
                    # 已删除来源不能因启动降级重新进入基线运行时。
                    await self.application.shutdown()
                    self.application.live_query = None
                    return
                if active.previous is None:
                    return
            if not (set(active.previous.versions) & (self._deleted() | self._index_removed())):
                with suppress(ApplicationServiceError):
                    await self._load_active(
                        ActiveIndex(current=active.previous, previous=active.current), persist=True
                    )

    async def shutdown(self) -> None:
        self._closing = True
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._cleanup_task
        if self._build is not None and not self._build.done():
            self._build.cancel()
            with suppress(asyncio.CancelledError):
                await self._build
        self._started = False

    def build_details(self, build_id: str) -> LibraryBuild:
        path = self.root / "jobs" / f"{build_id}.json"
        if not path.is_file():
            raise _error(ApplicationErrorCode.NOT_FOUND, "构建任务不存在。", 404)
        return LibraryBuild.model_validate_json(read_bytes(path))

    async def create_build(self, paper_id: str, *, auto_activate: bool = False) -> LibraryBuild:
        if not self.settings.enable_live_query:
            raise _error(ApplicationErrorCode.DEPENDENCY_UNAVAILABLE, "请先启用实时问答配置。", 503)
        if auto_activate:
            return await self._enqueue_build(paper_id)
        async with self._changes:
            jobs = self._jobs()
            for job in jobs:
                if job.stage not in _TERMINAL:
                    if job.paper_id == paper_id and job.operation == "build":
                        return job
                    raise _error(
                        ApplicationErrorCode.CONFLICT, "已有构建正在运行。", 409, retryable=True
                    )
            try:
                base = await asyncio.to_thread(self._current)
            except (KGCRAGError, OSError, ValueError, KeyError) as exc:
                raise _error(
                    ApplicationErrorCode.DEPENDENCY_UNAVAILABLE, "当前索引身份无法校验。", 503
                ) from exc
            base_id = base.snapshot_id if base else None
            configuration_hash = await asyncio.to_thread(self.indexer.configuration_hash)
            ready = next(
                (
                    job
                    for job in jobs
                    if job.stage == "ready"
                    and job.operation == "build"
                    and job.base_snapshot == base_id
                    and job.candidate_snapshot != base_id
                    and job.configuration_hash == configuration_hash
                ),
                None,
            )
            if ready and not auto_activate:
                if ready.paper_id == paper_id:
                    return ready
                raise _error(ApplicationErrorCode.CONFLICT, "已有待启用的候选索引。", 409)
            raw = await asyncio.to_thread(self._input, paper_id)
            await asyncio.to_thread(self._space_check, raw.size_bytes)
            job = LibraryBuild(
                build_id=uuid.uuid4().hex,
                paper_id=paper_id,
                stage="queued",
                base_snapshot=base_id,
                configuration_hash=configuration_hash,
                created_at=datetime.now(UTC),
                auto_activate=auto_activate,
                candidate_snapshot=ready.candidate_snapshot
                if ready and ready.paper_id == paper_id
                else None,
            )
            self._write_job(job)
            self._build = asyncio.create_task(self._run_job(job, raw, base))
            return job

    async def _enqueue_build(self, paper_id: str) -> LibraryBuild:
        if self._changes.locked():
            raise _error(ApplicationErrorCode.CONFLICT, "索引维护正在收尾，请稍后重试。", 409)
        async with self._changes:
            pending = [job for job in self._jobs() if job.stage not in _TERMINAL]
            same = next(
                (job for job in pending if job.paper_id == paper_id and job.operation == "build"),
                None,
            )
            if same is not None:
                return same
            if self._closing or any(not job.auto_activate for job in pending):
                raise _error(ApplicationErrorCode.CONFLICT, "索引维护中，请稍后提交。", 409)
            if len(pending) >= self.settings.library_build_queue_limit:
                raise _error(ApplicationErrorCode.BUDGET_STOPPED, "索引队列已满，请稍后提交。", 409)
            self._check_deleted(paper_id)
            document = self._queue_documents.get(paper_id) or await self.document(paper_id)
            if not document.pdf_available:
                raise _error(ApplicationErrorCode.NOT_FOUND, "找不到 PDF 原文。", 404)
            job = LibraryBuild(
                build_id=uuid.uuid4().hex,
                paper_id=paper_id,
                title=document.title,
                stage="queued",
                configuration_hash=await asyncio.to_thread(self.indexer.configuration_hash),
                created_at=datetime.now(UTC),
                auto_activate=True,
            )
            self._write_job(job)
            self._ensure_worker()
            return job

    def _ensure_worker(self) -> None:
        if self._closing or not self.settings.enable_live_query:
            return
        if (self._build is None or self._build.done()) and any(
            job.stage == "queued" and job.auto_activate for job in self._jobs()
        ):
            self._build = asyncio.create_task(self._drain_builds())

    async def _drain_builds(self) -> None:
        current: LibraryBuild | None = None
        try:
            while not self._closing:
                async with self._changes:
                    current = next(
                        (
                            job
                            for job in reversed(self._jobs())
                            if job.stage == "queued" and job.auto_activate
                        ),
                        None,
                    )
                    if current is None:
                        return
                    current = current.model_copy(update={"stage": "parsing"})
                    self._write_job(current)
                    try:
                        config_hash = await asyncio.to_thread(self.indexer.configuration_hash)
                        if current.configuration_hash != config_hash:
                            raise ValueError("queued configuration changed")
                        # 出队才绑定基准，保证后续任务包含前序刚发布的文献。
                        base = await asyncio.to_thread(self._current)
                        raw = await asyncio.to_thread(self._input, current.paper_id)
                        await asyncio.to_thread(self._space_check, raw.size_bytes)
                        base_id = base.snapshot_id if base else None
                        ready = next(
                            (
                                job
                                for job in self._jobs()
                                if job.stage == "ready"
                                and job.operation == "build"
                                and job.paper_id == current.paper_id
                                and job.base_snapshot == base_id
                                and job.candidate_snapshot != base_id
                                and job.configuration_hash == config_hash
                            ),
                            None,
                        )
                        current = current.model_copy(
                            update={
                                "base_snapshot": base_id,
                                "candidate_snapshot": ready.candidate_snapshot if ready else None,
                            }
                        )
                        self._write_job(current)
                    except Exception:
                        self._write_job(
                            current.model_copy(
                                update={
                                    "stage": "failed",
                                    "retryable": True,
                                    "message": "排队任务的输入、配置或基准无法校验，请重试。",
                                }
                            )
                        )
                        continue
                await self._run_job(current, raw, base)
                # 队列长时也在两篇之间回收，避免整条队列结束前累积所有副本。
                if self.settings.library_snapshot_gc_enabled:
                    await self.cleanup_snapshots(apply=True)
        except asyncio.CancelledError:
            if current and self.build_details(current.build_id).stage not in _TERMINAL:
                self._write_job(
                    current.model_copy(
                        update={
                            "stage": "interrupted",
                            "retryable": True,
                            "message": "构建已中断。",
                        }
                    )
                )
            raise

    async def cancel_queued_build(
        self, build_id: str, *, allow_running: bool = False
    ) -> LibraryBuild:
        async with self._changes:
            job = self.build_details(build_id)
            if job.stage == "cancelled":
                return job
            if (
                allow_running
                and job.operation == "build"
                and job.stage not in _TERMINAL
                and job.stage != "queued"
            ):
                if job.stage == "activating":
                    raise _error(ApplicationErrorCode.CONFLICT, "索引正在发布，请等待完成。", 409)
                stopping = job.model_copy(
                    update={"stop_requested": True, "message": "正在停止，等待当前批次完成…"}
                )
                self._write_job(stopping)
                return stopping
            if job.stage != "queued" or not job.auto_activate:
                raise _error(ApplicationErrorCode.CONFLICT, "该任务已经结束或不能停止。", 409)
            cancelled = job.model_copy(update={"stage": "cancelled", "message": "已取消排队。"})
            self._write_job(cancelled)
            return cancelled

    async def delete_document(self, paper_id: str, *, index_only: bool = False) -> LibraryBuild:
        async with self._changes:
            if self._build is not None and not self._build.done():
                raise _error(ApplicationErrorCode.CONFLICT, "已有文献处理任务，请等待完成。", 409)
            await self.document(paper_id)
            try:
                base = await asyncio.to_thread(self._current)
            except (KGCRAGError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
                raise _error(
                    ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                    "当前索引无法校验，删除尚未执行。",
                    503,
                ) from exc
            if base and paper_id in base.versions and not self.settings.enable_live_query:
                raise _error(
                    ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                    "请启用实时模式以同步检索索引。",
                    503,
                )
            job = LibraryBuild(
                build_id=uuid.uuid4().hex,
                paper_id=paper_id,
                title=(await self.document(paper_id)).title,
                operation="delete_index" if index_only else "delete",
                stage="queued",
                created_at=datetime.now(UTC),
                base_snapshot=base.snapshot_id if base else None,
                configuration_hash=self.indexer.configuration_hash(),
            )
            self._write_job(job)
            self._build = asyncio.create_task(self._run_delete(job, base))
            return job

    async def _run_delete(self, job: LibraryBuild, base: LibrarySnapshot | None) -> None:
        def advance(stage: BuildStage) -> None:
            if stage != "ready":
                self._space_check()
            self._write_job(
                job.model_copy(
                    update={
                        "stage": stage,
                        "progress_percent": {
                            "parsing": 3,
                            "dense": 15,
                            "sparse": 82,
                            "validating": 92,
                            "ready": 100,
                        }.get(stage, 0),
                    }
                )
            )

        try:
            if base and job.paper_id in base.versions:
                candidate = await self.indexer.remove(job.paper_id, base, advance)
                expected = {
                    paper: version
                    for paper, version in base.versions.items()
                    if paper != job.paper_id
                }
                if candidate.versions != expected:
                    raise ValueError("deletion candidate does not preserve the remaining corpus")
                async with self._changes:
                    if (
                        self._current() != base
                        or self.indexer.configuration_hash() != job.configuration_hash
                    ):
                        raise ValueError("index changed during deletion")
                    if set(candidate.versions) & self._deleted():
                        raise ValueError("candidate contains deleted documents")
                    atomic_write(
                        self.root / "snapshots" / f"{candidate.snapshot_id}.json",
                        stable_json_bytes(candidate),
                    )
                    await self._load_active(
                        ActiveIndex(current=candidate, previous=base), persist=True
                    )
                    if job.operation == "delete_index":
                        self._set_index_removed(job.paper_id, True)
                    else:
                        self._set_deleted(job.paper_id, True)
            else:
                if job.operation == "delete_index":
                    self._set_index_removed(job.paper_id, True)
                else:
                    self._set_deleted(job.paper_id, True)
            advance("ready")
        except asyncio.CancelledError:
            self._write_job(
                job.model_copy(
                    update={
                        "stage": "interrupted",
                        "message": "删除已中断，可重试。",
                        "retryable": True,
                    }
                )
            )
            raise
        except Exception:
            self._write_job(
                job.model_copy(
                    update={
                        "stage": "failed",
                        "message": "删除未完成，请检查索引依赖并重试。",
                        "retryable": True,
                    }
                )
            )
        finally:
            self._cleanup_wakeup.set()

    async def _run_job(
        self,
        job: LibraryBuild,
        raw: RawPaperInput,
        base: LibrarySnapshot | None,
    ) -> None:
        stage: BuildStage = "queued"
        progress_lock = Lock()
        active = True
        completed = False
        self.indexer.candidate = None

        def report(percent: float) -> None:
            latest = self.build_details(job.build_id)
            if latest.stop_requested:
                raise asyncio.CancelledError
            self._write_job(
                latest.model_copy(
                    update={"progress_percent": max(latest.progress_percent, percent)}
                )
            )

        self.indexer.progress = report

        def advance(next_stage: BuildStage) -> None:
            nonlocal stage
            with progress_lock:
                if not active:
                    return
                report(
                    {"parsing": 3, "dense": 15, "sparse": 82, "validating": 92}.get(next_stage, 0)
                )
                stage = next_stage
                latest = self.build_details(job.build_id)
                self._write_job(
                    latest.model_copy(
                        update={
                            "stage": stage,
                            "candidate_snapshot": self.indexer.candidate.snapshot_id
                            if self.indexer.candidate
                            else latest.candidate_snapshot,
                        }
                    )
                )

        try:
            candidate = (
                LibrarySnapshot.model_validate_json(
                    (self.root / "snapshots" / f"{job.candidate_snapshot}.json").read_bytes()
                )
                if job.candidate_snapshot
                else await self.indexer.build(raw, base, advance)
            )
            with progress_lock:
                active = False
            report(96)
            if job.configuration_hash != self.indexer.configuration_hash():
                stage = "validating"
                raise ValueError("build configuration changed during the run")
            self._space_check()
            atomic_write(
                self.root / "snapshots" / f"{candidate.snapshot_id}.json",
                stable_json_bytes(candidate),
            )
            finished = job.model_copy(
                update={
                    "stage": "ready",
                    "candidate_snapshot": candidate.snapshot_id,
                    "progress_percent": 100,
                }
            )
            if job.auto_activate:
                stage = "activating"
                self._write_job(
                    self.build_details(job.build_id).model_copy(
                        update={"stage": stage, "progress_percent": 98}
                    )
                )
                async with self._changes:
                    if (
                        self._current() != base
                        or job.configuration_hash != self.indexer.configuration_hash()
                    ):
                        raise ValueError("active index changed before publishing")
                    await self._load_active(
                        ActiveIndex(current=candidate, previous=base), persist=True
                    )
                    self._set_index_removed(job.paper_id, False)
                    self._write_job(finished)
                    completed = True
            else:
                self._write_job(finished)
                completed = True
        except asyncio.CancelledError:
            stopped = self.build_details(job.build_id).stop_requested
            with progress_lock:
                active = False
                if not completed:
                    self._write_job(
                        job.model_copy(
                            update={
                                "stage": "cancelled" if stopped else "interrupted",
                                "candidate_snapshot": self.indexer.candidate.snapshot_id
                                if self.indexer.candidate
                                else job.candidate_snapshot,
                                "message": "已停止，正在回收候选产物。"
                                if stopped
                                else "构建已中断。",
                                "retryable": True,
                            }
                        )
                    )
            if stopped:
                await self.cleanup_snapshots(apply=True)
                latest = self.build_details(job.build_id)
                pending = bool(
                    latest.candidate_snapshot
                    and (self.root / "snapshots" / f"{latest.candidate_snapshot}.json").exists()
                )
                self._write_job(
                    latest.model_copy(
                        update={
                            "message": "已停止；候选清理待重试或仍受保护。"
                            if pending
                            else "已停止，半成品已清理。"
                        }
                    )
                )
                return
            raise
        except Exception as exc:
            with progress_lock:
                active = False
            message = {
                "parsing": "PDF 解析失败，请检查可提取文本和摄取门限。",
                "dense": "向量索引构建失败，请检查 Qdrant 和本地模型。",
                "sparse": "关键词索引构建失败，请检查 SQLite 和磁盘空间。",
                "validating": "候选索引未通过一致性校验。",
                "activating": "索引启用未完成，原有索引保持生效，请重试。",
            }.get(stage, "构建未能完成。")
            if isinstance(exc, TimeoutError):
                message = "构建已达到时间上限。"
            elif isinstance(exc, ApplicationServiceError):
                message = exc.message
            elif isinstance(exc, PermissionError):
                message = "索引状态文件写入失败，文件可能被占用，请重试。"
            elif isinstance(exc, KGCRAGError):
                if exc.detail.context.get("operation") == "checkpoint_write":
                    message = "索引检查点写入失败，文件可能被占用，请重试。"
                elif exc.detail.retryable and stage == "dense":
                    message = "向量服务请求暂时失败，自动重试后仍未恢复，请重试。"
            _LOGGER.warning(
                "Library build failed build=%s stage=%s error_type=%s source_type=%s",
                job.build_id,
                stage,
                type(exc).__name__,
                type(exc.__cause__).__name__ if exc.__cause__ else "none",
            )
            self._write_job(
                job.model_copy(
                    update={
                        "stage": "failed",
                        "message": message,
                        "retryable": True,
                    }
                )
            )
        finally:
            self.indexer.progress = None
            with progress_lock:
                active = False
            self._cleanup_wakeup.set()

    async def _load_active(self, active: ActiveIndex, *, persist: bool = False) -> None:
        if set(active.current.versions) & self._deleted():
            raise _error(ApplicationErrorCode.CONFLICT, "此索引包含已删除的文献，不能恢复。", 409)
        candidate = build_live_query_service(
            active.current.settings_for(self.settings), workspace_root=self.workspace
        )
        await candidate.prepare()
        if persist:
            atomic_write(self.root / "active.json", stable_json_bytes(active))
            self._invalidate_catalog()
            self._cleanup_wakeup.set()
        self.application.replace_live_query(candidate)

    async def resolve_existing_papers(self, paper_ids: Sequence[str]) -> tuple[RawPaperInput, ...]:
        if not 1 <= len(paper_ids) <= 20 or len(set(paper_ids)) != len(paper_ids):
            raise ValueError("select one to twenty distinct papers")
        return await asyncio.to_thread(
            lambda: tuple(self._input(paper_id) for paper_id in paper_ids)
        )

    async def expand_index(
        self, raw: Sequence[RawPaperInput], stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        """为本地批任务复用候选构建和启用，保留当前快照作为回退。"""
        async with self._changes:
            if self._build is not None and not self._build.done():
                raise _error(ApplicationErrorCode.CONFLICT, "已有构建任务。", 409)
            base = await asyncio.to_thread(self._current)
            config_hash = self.indexer.configuration_hash()

            def advance(next_stage: BuildStage) -> None:
                self._space_check()
                stage(next_stage)

            candidate = await self.indexer.build_many(raw, base, advance)
            if candidate == base:
                return candidate
            if self.indexer.configuration_hash() != config_hash or self._current() != base:
                raise _error(ApplicationErrorCode.CONFLICT, "构建期间基准或配置已变化。", 409)
            self._space_check()
            atomic_write(
                self.root / "snapshots" / f"{candidate.snapshot_id}.json",
                stable_json_bytes(candidate),
            )
            await self._load_active(ActiveIndex(current=candidate, previous=base), persist=True)
            return candidate

    async def replace_research_corpus(
        self, raw: Sequence[RawPaperInput], stage: Callable[[BuildStage], None]
    ) -> LibrarySnapshot:
        """仅供显式本地维护；发布成功后失效移出语料的旧引用，原 PDF 保留。"""
        async with self._changes:
            if self.application.active_queries or any(
                j.stage not in _TERMINAL for j in self._jobs()
            ):
                raise _error(ApplicationErrorCode.CONFLICT, "请先完成问答和索引队列。", 409)
            base = await asyncio.to_thread(self._current)
            config_hash = self.indexer.configuration_hash()

            def advance(next_stage: BuildStage) -> None:
                self._space_check()
                stage(next_stage)

            candidate = await self.indexer.replace_corpus(raw, base, advance)
            if candidate == base:
                return candidate
            if self.indexer.configuration_hash() != config_hash or self._current() != base:
                raise _error(ApplicationErrorCode.CONFLICT, "构建期间配置或索引已变化。", 409)
            self._space_check()
            await self._load_active(ActiveIndex(current=candidate, previous=base), persist=True)
            for paper_id in set(base.versions if base else {}) - set(candidate.versions):
                self._set_index_removed(paper_id, True)
            for paper_id in candidate.versions:
                self._set_index_removed(paper_id, False)
            return candidate

    async def activate(self, snapshot_id: str) -> LibraryActivation:
        if not self.settings.enable_live_query:
            raise _error(ApplicationErrorCode.DEPENDENCY_UNAVAILABLE, "请先启用实时问答配置。", 503)
        async with self._changes:
            if self._build is not None and not self._build.done():
                raise _error(ApplicationErrorCode.CONFLICT, "构建完成后才能切换索引。", 409)
            current = await asyncio.to_thread(self._current)
            active = self._active()
            if current and current.snapshot_id == snapshot_id:
                return LibraryActivation(
                    active_snapshot=snapshot_id,
                    previous_snapshot=active.previous.snapshot_id
                    if active and active.previous
                    else None,
                )
            config_hash = self.indexer.configuration_hash()
            eligible = next(
                (
                    job
                    for job in self._jobs()
                    if job.stage == "ready"
                    and job.candidate_snapshot == snapshot_id
                    and job.base_snapshot == (current.snapshot_id if current else None)
                    and job.configuration_hash == config_hash
                ),
                None,
            )
            if active and active.previous and active.previous.snapshot_id == snapshot_id:
                candidate = active.previous
            elif eligible:
                path = self.root / "snapshots" / f"{snapshot_id}.json"
                try:
                    candidate = LibrarySnapshot.model_validate_json(path.read_bytes())
                except (OSError, ValueError) as exc:
                    message = "候选索引清单无法校验，请重新构建。"
                    self._fail_activation(eligible, message)
                    raise _error(
                        ApplicationErrorCode.CONFLICT, message, 409, retryable=True
                    ) from exc
            else:
                raise _error(
                    ApplicationErrorCode.CONFLICT, "候选索引不可启用或已脱离当前基准。", 409
                )
            if set(candidate.versions) & self._index_removed():
                raise _error(
                    ApplicationErrorCode.CONFLICT, "此索引包含已移除索引的文献，请重新构建。", 409
                )
            try:
                await self._load_active(
                    ActiveIndex(current=candidate, previous=current), persist=True
                )
            except ApplicationServiceError:
                if eligible:
                    self._fail_activation(eligible, "候选索引不可用，请检查依赖并重试构建。")
                raise
            return LibraryActivation(
                active_snapshot=snapshot_id,
                previous_snapshot=current.snapshot_id if current else None,
            )

    def _fail_activation(self, job: LibraryBuild, message: str) -> None:
        self._write_job(
            job.model_copy(update={"stage": "failed", "message": message, "retryable": True})
        )

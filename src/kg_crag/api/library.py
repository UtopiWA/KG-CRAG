"""工作台 PDF、自动发布构建与维护索引切换的 HTTP 资源。"""

from __future__ import annotations

import asyncio
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field

from kg_crag.api.origin import require_same_origin
from kg_crag.application.library import LibraryService
from kg_crag.application.library_cleanup import CleanupReport
from kg_crag.application.services import ApplicationServiceError
from kg_crag.application.tables import locate_pdf_quote, read_page_tables
from kg_crag.ingestion.pdf_layout import table_text
from kg_crag.models import ApplicationErrorCode
from kg_crag.models.domain import StrictModel
from kg_crag.models.library import (
    LibraryActivation,
    LibraryBuild,
    LibraryBuildRequest,
    LibraryDocument,
    LibraryDocuments,
)

PaperKey = Annotated[str, Query(min_length=1, max_length=160)]
BuildKey = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
SnapshotKey = Annotated[str, Path(pattern=r"^[a-f0-9]{64}$")]


class QuoteLocation(StrictModel):
    paper_id: str = Field(min_length=1, max_length=160)
    page: int = Field(ge=1, le=500)
    quote: str = Field(min_length=8, max_length=8000)


def create_library_router(library: LibraryService) -> APIRouter:
    router = APIRouter(prefix="/v1/library", tags=["PDF 文献库"])
    table_lock = asyncio.Lock()

    @router.post("/maintenance/cleanup")
    async def cleanup(request: Request, apply: bool = False) -> CleanupReport:
        require_same_origin(request)
        return await library.cleanup_snapshots(apply=apply)

    @router.get("/documents")
    async def documents(
        response: Response,
        offset: Annotated[int, Query(ge=0, le=200)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        q: Annotated[str, Query(max_length=200)] = "",
    ) -> LibraryDocuments:
        started = time.perf_counter()
        result = await library.list(offset, limit, q)
        response.headers["Server-Timing"] = (
            f"library;dur={(time.perf_counter() - started) * 1000:.2f}"
        )
        return result

    @router.get("/documents/by-id")
    async def document(paper_id: PaperKey, citation: bool = False) -> LibraryDocument:
        if citation:
            library.check_citation(paper_id)
        return await library.document(paper_id)

    @router.delete("/documents/by-id/index", status_code=202)
    async def delete_index(paper_id: PaperKey, request: Request) -> LibraryBuild:
        require_same_origin(request)
        return await library.delete_document(paper_id, index_only=True)

    @router.delete("/documents/by-id", status_code=202)
    async def delete_document(paper_id: PaperKey, request: Request) -> LibraryBuild:
        require_same_origin(request)
        return await library.delete_document(paper_id)

    @router.get("/documents/by-id/pdf", response_class=FileResponse)
    async def pdf(paper_id: PaperKey, citation: bool = False) -> FileResponse:
        path = await library.pdf(paper_id, citation=citation)
        return FileResponse(
            path,
            media_type="application/pdf",
            headers={"X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"},
        )

    @router.get("/documents/by-id/tables")
    async def tables(
        paper_id: PaperKey,
        page: Annotated[int, Query(ge=1, le=500)] = 1,
        operation: Literal["none"] = "none",
    ) -> dict[str, object]:
        path = await library.pdf(paper_id)
        try:
            async with asyncio.timeout(library.settings.api_request_timeout_seconds):
                async with table_lock:
                    items = await asyncio.to_thread(read_page_tables, path, page)
                return {
                    "paper_id": paper_id,
                    "page": page,
                    "tables": [
                        {**item.model_dump(mode="json"), "text": table_text(item)} for item in items
                    ],
                }
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.VALIDATION,
                str(error),
                status_code=422,
            ) from error
        except TimeoutError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.TIMEOUT,
                "读取表格超时，请重试。",
                status_code=504,
            ) from error

    @router.get("/documents/by-id/locate")
    async def locate(
        paper_id: PaperKey,
        quote: Annotated[str, Query(min_length=8, max_length=300)],
        page: Annotated[int, Query(ge=1, le=500)] = 1,
    ) -> dict[str, object]:
        path = await library.pdf(paper_id)
        try:
            async with asyncio.timeout(library.settings.api_request_timeout_seconds):
                return await asyncio.to_thread(
                    locate_pdf_quote,
                    path,
                    quote,
                    max(1, page - 2),
                    min(500, page + 2),
                )
        except TimeoutError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.TIMEOUT,
                "定位原文超时，请重试。",
                status_code=504,
            ) from error

    @router.post("/documents/by-id/locate")
    async def locate_long(payload: QuoteLocation, request: Request) -> dict[str, object]:
        require_same_origin(request)
        path = await library.pdf(payload.paper_id)
        try:
            async with asyncio.timeout(library.settings.api_request_timeout_seconds):
                return await asyncio.to_thread(
                    locate_pdf_quote,
                    path,
                    payload.quote,
                    max(1, payload.page - 2),
                    min(500, payload.page + 4),
                )
        except TimeoutError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.TIMEOUT,
                "定位原文超时，请重试。",
                status_code=504,
            ) from error

    @router.post(
        "/documents",
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/pdf": {"schema": {"type": "string", "format": "binary"}},
                },
            }
        },
    )
    async def upload(
        request: Request, filename: Annotated[str, Query(min_length=1, max_length=255)]
    ) -> LibraryDocument:
        require_same_origin(request)
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/pdf":
            raise ApplicationServiceError(
                ApplicationErrorCode.VALIDATION,
                "请求必须包含单个 PDF。",
                status_code=415,
            )
        try:
            async with asyncio.timeout(library.settings.api_request_timeout_seconds):
                return await library.upload(request.stream(), filename)
        except TimeoutError as exc:
            raise ApplicationServiceError(
                ApplicationErrorCode.TIMEOUT,
                "上传请求已超时。",
                status_code=504,
                retryable=True,
            ) from exc

    @router.post("/builds", status_code=202)
    async def build(payload: LibraryBuildRequest, request: Request) -> LibraryBuild:
        require_same_origin(request)
        return await library.create_build(payload.paper_id, auto_activate=payload.auto_activate)

    @router.get("/builds/{build_id}")
    async def build_status(build_id: BuildKey) -> LibraryBuild:
        return await asyncio.to_thread(library.build_details, build_id)

    @router.delete("/builds/{build_id}")
    async def cancel_build(build_id: BuildKey, request: Request) -> LibraryBuild:
        require_same_origin(request)
        return await library.cancel_queued_build(build_id, allow_running=True)

    @router.post("/snapshots/{snapshot_id}/activate")
    async def activate(snapshot_id: SnapshotKey, request: Request) -> LibraryActivation:
        require_same_origin(request)
        return await library.activate(snapshot_id)

    return router

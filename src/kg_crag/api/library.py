"""工作台 PDF、后台构建和显式索引切换的 HTTP 资源。"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import FileResponse

from kg_crag.application.library import LibraryService
from kg_crag.application.services import ApplicationServiceError
from kg_crag.models import ApplicationErrorCode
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


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
    if (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
        raise ApplicationServiceError(
            ApplicationErrorCode.VALIDATION,
            "工作台只接受同源浏览器写入。",
            status_code=403,
        )


def create_library_router(library: LibraryService) -> APIRouter:
    router = APIRouter(prefix="/v1/library", tags=["PDF 文献库"])

    @router.get("/documents")
    async def documents(
        offset: Annotated[int, Query(ge=0, le=200)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
    ) -> LibraryDocuments:
        return await library.list(offset, limit)

    @router.get("/documents/by-id")
    async def document(paper_id: PaperKey) -> LibraryDocument:
        return await library.document(paper_id)

    @router.get("/documents/by-id/pdf", response_class=FileResponse)
    async def pdf(paper_id: PaperKey) -> FileResponse:
        path = await library.pdf(paper_id)
        return FileResponse(
            path,
            media_type="application/pdf",
            headers={"X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"},
        )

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
        _require_same_origin(request)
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
        _require_same_origin(request)
        return await library.create_build(payload.paper_id)

    @router.get("/builds/{build_id}")
    async def build_status(build_id: BuildKey) -> LibraryBuild:
        return await asyncio.to_thread(library.build_details, build_id)

    @router.post("/snapshots/{snapshot_id}/activate")
    async def activate(snapshot_id: SnapshotKey, request: Request) -> LibraryActivation:
        _require_same_origin(request)
        return await library.activate(snapshot_id)

    return router

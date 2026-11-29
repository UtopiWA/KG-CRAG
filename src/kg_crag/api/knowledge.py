"""科研图的只读覆盖、来源关系及显式停止/恢复接口。"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request

from kg_crag.api.origin import require_same_origin
from kg_crag.knowledge.application import KnowledgeApplication


def create_knowledge_router(service: KnowledgeApplication) -> APIRouter:
    router = APIRouter(prefix="/v1/knowledge", tags=["科研图谱"])

    @router.get("/overview")
    async def overview() -> dict[str, Any]:
        return await asyncio.to_thread(service.overview)

    @router.get("/relations")
    async def relations(
        q: Annotated[str, Query(max_length=200)] = "",
        paper_id: Annotated[str, Query(max_length=160)] = "",
        limit: Annotated[int, Query(ge=1, le=50)] = 30,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(service.relations, q, paper_id, limit)

    @router.post("/campaigns/{identifier}/stop")
    async def stop(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")], request: Request
    ) -> dict[str, Any]:
        require_same_origin(request)
        return await asyncio.to_thread(service.stop, identifier)

    @router.post("/campaigns/{identifier}/resume", status_code=202)
    async def resume(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")], request: Request
    ) -> dict[str, Any]:
        require_same_origin(request)
        return await service.resume(identifier)

    return router

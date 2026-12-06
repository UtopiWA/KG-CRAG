"""科研图的只读覆盖、来源关系及显式停止/恢复接口。"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request, Response
from pydantic import Field

from kg_crag.api.origin import require_same_origin
from kg_crag.application.services import ApplicationServiceError
from kg_crag.knowledge.application import KnowledgeApplication
from kg_crag.knowledge.builds import BuildRequest, load_build_config
from kg_crag.knowledge.construction_plan import ConstructionOptions
from kg_crag.knowledge.models import Relation
from kg_crag.models import ApplicationErrorCode
from kg_crag.models.domain import StrictModel


class ConstructionCreate(StrictModel):
    options: ConstructionOptions
    preview_id: str = Field(min_length=1, max_length=100)


class SampleRequest(StrictModel):
    feedback: str | None = Field(default="", max_length=2000)


class ApprovalRequest(StrictModel):
    revision: int = Field(ge=1)


def create_knowledge_router(service: KnowledgeApplication) -> APIRouter:
    router = APIRouter(prefix="/v1/knowledge", tags=["科研图谱"])

    def invalid_plan(error: Exception) -> ApplicationServiceError:
        message = "计划或来源已变化，请重新估算并确认样本。"
        for code, text in (
            (
                "selected papers have no usable text",
                "所选范围中有文献没有可用正文，请调整章节或检查索引。",
            ),
            ("sample coverage is insufficient", "有效样本覆盖不足，请调整抽取要求后重新试抽取。"),
            (
                "model or extraction configuration changed",
                "构建规则或模型已更新，请新建计划并重新估算。",
            ),
        ):
            if str(error).startswith(code):
                message = text
                break
        return ApplicationServiceError(
            ApplicationErrorCode.VALIDATION,
            message,
            status_code=422,
        )

    @router.get("/construction/options")
    async def construction_options() -> dict[str, Any]:
        sources = await asyncio.to_thread(service.sources)
        config = load_build_config(service.workspace)
        return {
            "papers": [
                {"paper_id": p.paper_id, "title": p.paper.title if p.paper else p.paper_id}
                for p in sources
            ],
            "hard_limit": config.max_budget,
            "test_target": config.test_target,
            "max_windows": config.max_windows,
        }

    @router.post("/construction/estimate")
    async def construction_estimate(body: ConstructionOptions, request: Request) -> dict[str, Any]:
        require_same_origin(request)
        try:
            return await asyncio.to_thread(service.estimate_construction, body)
        except (ValueError, OSError) as error:
            raise invalid_plan(error) from error

    @router.post("/construction", status_code=201)
    async def construction_create(body: ConstructionCreate, request: Request) -> dict[str, Any]:
        require_same_origin(request)
        try:
            return await service.create_construction(body.options, body.preview_id)
        except (ValueError, OSError) as error:
            raise invalid_plan(error) from error

    @router.get("/construction/{identifier}")
    async def construction_detail(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")],
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(service.construction().detail, identifier)
        except (ValueError, OSError) as error:
            raise invalid_plan(error) from error

    @router.post("/construction/{identifier}/sample", status_code=202)
    async def construction_sample(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")],
        body: SampleRequest,
        request: Request,
    ) -> dict[str, Any]:
        require_same_origin(request)
        try:
            return await service.start_construction(identifier, feedback=body.feedback)
        except (ValueError, OSError) as error:
            raise invalid_plan(error) from error

    @router.post("/construction/{identifier}/approve", status_code=202)
    async def construction_approve(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")],
        body: ApprovalRequest,
        request: Request,
    ) -> dict[str, Any]:
        require_same_origin(request)
        try:
            return await service.start_construction(identifier, revision=body.revision)
        except (ValueError, OSError) as error:
            raise invalid_plan(error) from error

    @router.get("/overview")
    async def overview() -> dict[str, Any]:
        return await asyncio.to_thread(service.overview)

    @router.delete("/graph")
    async def clear_graph(request: Request) -> dict[str, Any]:
        require_same_origin(request)
        return await service.clear_graph()

    @router.get("/relations")
    async def relations(
        q: Annotated[str, Query(max_length=200)] = "",
        paper_id: Annotated[str, Query(max_length=160)] = "",
        limit: Annotated[int, Query(ge=1, le=50)] = 30,
        offset: Annotated[int, Query(ge=0, le=20000)] = 0,
        relation: Relation | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            service.relations, q, paper_id, limit, offset, relation or ""
        )

    @router.get("/neighborhood")
    async def neighborhood(
        q: Annotated[str, Query(max_length=200)] = "",
        paper_id: Annotated[str, Query(max_length=160)] = "",
        relation: Relation | None = None,
        node_id: Annotated[str, Query(max_length=100)] = "",
    ) -> dict[str, Any]:
        return await asyncio.to_thread(service.neighborhood, q, paper_id, relation or "", node_id)

    @router.get("/build-options")
    async def build_options() -> dict[str, Any]:
        config = load_build_config(service.workspace)
        return {
            "default_budget": config.default_budget,
            "min_budget": config.min_budget,
            "max_budget": config.max_budget,
        }

    @router.post("/builds/preview")
    async def preview(body: BuildRequest, request: Request) -> dict[str, Any]:
        require_same_origin(request)
        return await asyncio.to_thread(service.preview_build, body)

    @router.post("/builds", status_code=202)
    async def create_build(body: BuildRequest, request: Request) -> dict[str, Any]:
        require_same_origin(request)
        return await service.create_build(body)

    @router.get("/builds")
    async def history(
        offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
        limit: Annotated[int, Query(ge=1, le=20)] = 10,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(service.build_history, offset, limit)

    @router.get("/builds/{identifier}")
    async def detail(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")],
    ) -> dict[str, Any]:
        return await asyncio.to_thread(service.build_detail, identifier)

    @router.delete("/builds/{identifier}", status_code=204)
    async def delete_build(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")], request: Request
    ) -> Response:
        require_same_origin(request)
        await asyncio.to_thread(service.delete_build, identifier)
        return Response(status_code=204)

    @router.post("/builds/{identifier}/resume", status_code=202)
    async def resume_build(
        identifier: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")], request: Request
    ) -> dict[str, Any]:
        require_same_origin(request)
        return await service.resume_build(identifier)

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

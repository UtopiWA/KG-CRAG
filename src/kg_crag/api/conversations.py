"""本地会话 REST 接口与浏览器断开检测。"""

import asyncio
from collections.abc import Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request, Response

from kg_crag.api.origin import require_same_origin
from kg_crag.application.conversation_store import ConversationStore
from kg_crag.application.services import ApplicationServiceError
from kg_crag.models.application import ApplicationErrorCode, QueryResponse
from kg_crag.models.conversation import (
    ConversationDetail,
    ConversationList,
    ConversationRenameRequest,
    ConversationSummary,
)

ConversationKey = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
ActiveQueries = dict[str, set[asyncio.Task[QueryResponse]]]


def create_conversation_router(store: ConversationStore, active: ActiveQueries) -> APIRouter:
    router = APIRouter(prefix="/v1/conversations", tags=["本地会话"])

    @router.get("")
    async def list_conversations(
        request: Request, q: Annotated[str, Query(max_length=200)] = ""
    ) -> ConversationList:
        require_same_origin(request)
        return await asyncio.to_thread(store.list_conversations, q)

    @router.patch("/{conversation_id}")
    async def rename(
        request: Request, conversation_id: ConversationKey, payload: ConversationRenameRequest
    ) -> ConversationSummary:
        require_same_origin(request)
        return await asyncio.to_thread(store.rename, conversation_id, payload.title)

    @router.post("", status_code=201)
    async def create_conversation(request: Request) -> ConversationSummary:
        require_same_origin(request)
        return await asyncio.to_thread(store.create)

    @router.get("/{conversation_id}")
    async def detail(request: Request, conversation_id: ConversationKey) -> ConversationDetail:
        require_same_origin(request)
        return await asyncio.to_thread(store.detail, conversation_id)

    @router.delete("/{conversation_id}", status_code=204)
    async def delete(request: Request, conversation_id: ConversationKey) -> Response:
        require_same_origin(request)
        await asyncio.to_thread(store.delete, conversation_id)
        for task in active.get(conversation_id, ()):
            task.cancel()
        return Response(status_code=204)

    return router


async def _wait_for_disconnect(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def run_until_disconnect(
    request: Request,
    conversation_id: str,
    active: ActiveQueries,
    work: Coroutine[Any, Any, QueryResponse],
) -> QueryResponse:
    query_task = asyncio.create_task(work)
    conversation_tasks = active.setdefault(conversation_id, set())
    conversation_tasks.add(query_task)
    disconnect_task = asyncio.create_task(_wait_for_disconnect(request))
    try:
        done, _ = await asyncio.wait(
            (query_task, disconnect_task), return_when=asyncio.FIRST_COMPLETED
        )
        if query_task in done and not query_task.cancelled():
            return query_task.result()
        raise ApplicationServiceError(
            ApplicationErrorCode.CANCELLED, "请求已取消。", status_code=499
        )
    finally:
        for task in (query_task, disconnect_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(query_task, disconnect_task, return_exceptions=True)
        conversation_tasks.discard(query_task)
        if not conversation_tasks:
            active.pop(conversation_id, None)

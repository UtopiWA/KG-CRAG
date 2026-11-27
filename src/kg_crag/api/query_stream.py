"""将既有实时查询投影成可取消的有界 NDJSON 流。"""

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Awaitable, Callable

from anyio import CancelScope

from kg_crag.api.conversations import ActiveQueries
from kg_crag.application.services import ApplicationServiceError
from kg_crag.models.application import QueryResponse
from kg_crag.workflow.progress import QueryStage, observe_answer_drafts, observe_query_stages

_SENTENCE_END = re.compile(r"(?<=[。\uff01\uff1f；\n])|(?<=[.!?])(?=\s)")


def _line(**fields: object) -> str:
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":")) + "\n"


async def stream_query(
    run: Callable[[], Awaitable[QueryResponse]],
    active: ActiveQueries,
    conversation_id: str | None,
) -> AsyncGenerator[str, None]:
    queue: asyncio.Queue[dict[str, object] | None] = asyncio.Queue()
    seen: set[QueryStage] = set()
    draft_seen = False

    def report(stage: QueryStage) -> None:
        if stage not in seen:
            seen.add(stage)
            queue.put_nowait({"type": "stage", "stage": stage})

    def report_draft(text: str) -> None:
        nonlocal draft_seen
        draft_seen = draft_seen or bool(text)
        queue.put_nowait({"type": "draft", "text": text})

    async def execute() -> QueryResponse:
        with observe_query_stages(report), observe_answer_drafts(report_draft):
            report("preparing")
            return await run()

    task = asyncio.create_task(execute())
    task.add_done_callback(lambda _: queue.put_nowait(None))
    tasks = active.setdefault(conversation_id, set()) if conversation_id is not None else set()
    tasks.add(task)
    try:
        while (event := await queue.get()) is not None:
            yield _line(**event)
        if task.cancelled():
            yield _line(type="error", code="cancelled", retryable=False)
            return
        response = task.result()
        if not draft_seen:
            for sentence in _SENTENCE_END.split(response.answer):
                for offset in range(0, len(sentence), 240):
                    yield _line(type="delta", text=sentence[offset : offset + 240])
        yield _line(type="result", result=response.model_dump(mode="json"))
    except ApplicationServiceError as error:
        if draft_seen:
            yield _line(type="draft", text="")
        yield _line(type="error", code=error.code.value, retryable=error.retryable)
    except Exception:
        if draft_seen:
            yield _line(type="draft", text="")
        yield _line(type="error", code="internal_error", retryable=False)
    finally:
        if not task.done():
            task.cancel()
        # ASGI 连接断开时也要等会话落下取消状态，避免下次提交读到占用。
        with CancelScope(shield=True):
            await asyncio.gather(task, return_exceptions=True)
        tasks.discard(task)
        if conversation_id is not None and not tasks:
            active.pop(conversation_id, None)

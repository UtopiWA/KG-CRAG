"""按请求投影工作流阶段，普通查询无需安装监听器。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

QueryStage = Literal["preparing", "retrieving", "answering", "checking"]
_listener: ContextVar[Callable[[QueryStage], None] | None] = ContextVar(
    "query_progress", default=None
)
_draft_listener: ContextVar[Callable[[str], None] | None] = ContextVar("answer_draft", default=None)


@contextmanager
def observe_answer_drafts(listener: Callable[[str], None]) -> Iterator[None]:
    token = _draft_listener.set(listener)
    try:
        yield
    finally:
        _draft_listener.reset(token)


def answer_drafts_enabled() -> bool:
    return _draft_listener.get() is not None


def report_answer_draft(text: str) -> None:
    listener = _draft_listener.get()
    if listener is not None:
        listener(text)


@contextmanager
def observe_query_stages(listener: Callable[[QueryStage], None]) -> Iterator[None]:
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


def report_query_stage(stage: QueryStage) -> None:
    callback = _listener.get()
    if callback is not None:
        callback(stage)

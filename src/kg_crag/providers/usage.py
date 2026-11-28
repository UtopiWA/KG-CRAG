"""逐请求收集 Provider 用量；不保存提示词、正文或私有思考。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import cast


@dataclass(frozen=True)
class ProviderUsage:
    stage: str
    input_tokens: int
    output_tokens: int
    estimated: bool
    finish_reason: str | None = None


_usage: ContextVar[list[ProviderUsage] | None] = ContextVar("provider_usage", default=None)


@contextmanager
def observe_provider_usage() -> Iterator[list[ProviderUsage]]:
    events: list[ProviderUsage] = []
    token = _usage.set(events)
    try:
        yield events
    finally:
        _usage.reset(token)


def record_provider_usage(
    stage: str,
    input_tokens: object,
    output_tokens: object,
    *,
    prompt_chars: int,
    output_chars: int,
    finish_reason: object = None,
) -> None:
    events = _usage.get()
    if events is None:
        return
    actual = all(
        isinstance(v, int) and not isinstance(v, bool) and v >= 0
        for v in (input_tokens, output_tokens)
    )
    events.append(
        ProviderUsage(
            stage,
            cast(int, input_tokens) if actual else max(1, (prompt_chars + 2) // 3),
            cast(int, output_tokens) if actual else max(0, (output_chars + 2) // 3),
            not actual,
            finish_reason if isinstance(finish_reason, str) else None,
        )
    )

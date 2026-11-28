"""有界、脱敏且序号稳定的纠错 Trace 记录器。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from kg_crag.models import TraceEvent
from kg_crag.models.foundation import ScalarValue
from kg_crag.retrieval.diagnostics import split_query_details


def append_query_trace(
    existing: list[TraceEvent],
    *,
    trace_id: str,
    node: str,
    phase: str,
    records: Sequence[Mapping[str, ScalarValue]],
    max_events: int = 100,
) -> list[TraceEvent]:
    trace = existing
    for record in records:
        trace = append_trace(
            trace,
            trace_id=trace_id,
            node=node,
            event="retrieval_query_executed",
            details={"retrieval_phase": phase, **split_query_details(record)},
            max_events=max_events,
        )
    return trace


_FORBIDDEN = (
    "prompt",
    "reasoning",
    "password",
    "secret",
    "api_key",
    "authorization",
    "credential",
    "excerpt",
    "content",
    "body",
    "raw_response",
)


def safe_trace_details(details: dict[str, Any]) -> dict[str, ScalarValue]:
    """Trace 只保留有限标量，禁止正文、Prompt、凭据和私有推理。"""

    safe: dict[str, ScalarValue] = {}
    for key, value in details.items():
        normalized = key.casefold().replace("-", "_")
        if any(marker in normalized for marker in _FORBIDDEN):
            raise ValueError(f"trace detail key is forbidden: {key}")
        if not isinstance(value, str | int | float | bool) and value is not None:
            raise ValueError("trace details must be bounded scalar values")
        if isinstance(value, str) and len(value) > 300:
            raise ValueError("trace string detail exceeds the bounded length")
        safe[key] = value
    return safe


def append_trace(
    existing: list[TraceEvent],
    *,
    trace_id: str,
    node: str,
    event: str,
    details: dict[str, Any] | None = None,
    max_events: int = 100,
    occurred_at: datetime | None = None,
) -> list[TraceEvent]:
    if len(existing) >= max_events:
        raise ValueError("trace event limit reached")
    item = TraceEvent(
        trace_id=trace_id,
        sequence=len(existing),
        node=node,
        event=event,
        occurred_at=occurred_at or datetime.now(UTC),
        details=safe_trace_details(details or {}),
    )
    return [*existing, item]

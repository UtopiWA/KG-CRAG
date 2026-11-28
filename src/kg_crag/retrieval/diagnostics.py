"""记录工具实际收到的查询，长文本按 Trace 标量边界分段。"""

import json
from collections.abc import Mapping, Sequence

from kg_crag.models.foundation import ScalarValue


def query_record(
    channel: str, query: str | None, status: str, count: int | None = None
) -> dict[str, ScalarValue]:
    return {
        "channel": channel,
        "query": query[:2000] if query is not None else None,
        "truncated": query is not None and len(query) > 2000,
        "status": status,
        "result_count": count,
    }


def query_diagnostics(records: Sequence[Mapping[str, ScalarValue]]) -> dict[str, str]:
    return {"executed_queries": json.dumps(list(records), ensure_ascii=False)}


def execution_queries(diagnostics: Mapping[str, ScalarValue]) -> list[dict[str, ScalarValue]]:
    raw = diagnostics.get("executed_queries")
    if not isinstance(raw, str):
        return []
    try:
        values = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(values, list):
        return []
    return [value for value in values[:20] if isinstance(value, dict)]


def split_query_details(record: Mapping[str, ScalarValue]) -> dict[str, ScalarValue]:
    details = dict(record)
    query = details.pop("query", None)
    if isinstance(query, str):
        details.update(
            {
                "query" if offset == 0 else f"query_{offset // 300}": query[offset : offset + 300]
                for offset in range(0, len(query), 300)
            }
        )
    else:
        details["query"] = None
    return details


def restore_query(details: Mapping[str, ScalarValue]) -> str | None:
    if not isinstance(details.get("query"), str):
        return None
    return "".join(
        str(details.get("query" if index == 0 else f"query_{index}", "")) for index in range(7)
    )[:2000]

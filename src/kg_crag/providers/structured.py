"""兼容单层 JSON 围栏，保留严格 Schema 及多余文本拒绝。"""


def json_body(raw: str) -> str:
    normalized = raw.strip()
    if normalized.startswith("```") and normalized.endswith("```"):
        header, separator, body = normalized.partition("\n")
        if separator and header.casefold() in {"```", "```json"}:
            return body[:-3].strip()
    return normalized

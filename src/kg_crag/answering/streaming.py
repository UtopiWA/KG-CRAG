"""从不完整的结构化回答中读取 claims.text，拒绝输出其他字段。"""

import json
import re

from kg_crag.answering.context import claim_separator

_DECODER = json.JSONDecoder()


def _space(raw: str, position: int) -> int:
    while position < len(raw) and raw[position].isspace():
        position += 1
    return position


def _prefix_string(raw: str, position: int) -> tuple[str, int, bool]:
    end, escaped = position + 1, False
    while end < len(raw):
        value = raw[end]
        if not escaped and value == '"':
            return str(json.loads(raw[position : end + 1])), end + 1, True
        if not escaped and value == "\\":
            escaped = True
        else:
            escaped = False
        end += 1
    # 尚未闭合的转义最多回退六个字符，完整代理对才进入可显示文本。
    for trim in range(7):
        partial = raw[position : len(raw) - trim if trim else len(raw)] + '"'
        try:
            value = json.loads(partial)
            return (
                str(value).encode("utf-16", "surrogatepass").decode("utf-16", "ignore"),
                len(raw),
                False,
            )
        except (ValueError, UnicodeError):
            pass
    return "", len(raw), False


def answer_draft(raw: str, sources: dict[str, str] | None = None) -> str:
    raw = raw.lstrip()
    header, separator, body = raw.partition("\n")
    if separator and header.casefold() in {"```", "```json"}:
        raw = body
    if not raw.startswith("{"):
        return ""
    position = 1
    claims: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    text_complete = False
    try:
        while True:
            position = _space(raw, position)
            key, position = _DECODER.raw_decode(raw, position)
            position = _space(raw, position)
            if raw[position] != ":":
                return ""
            position = _space(raw, position + 1)
            if key == "claims" and raw[position] == "[":
                position += 1
                break
            _, position = _DECODER.raw_decode(raw, position)
            position = _space(raw, position)
            if raw[position] != ",":
                return ""
            position += 1
        while True:
            position = _space(raw, position)
            if raw[position] != "{":
                break
            position += 1
            current, text_complete = {}, False
            while True:
                position = _space(raw, position)
                key, position = _DECODER.raw_decode(raw, position)
                position = _space(raw, position)
                if raw[position] != ":":
                    raise ValueError("incomplete field")
                position = _space(raw, position + 1)
                if key == "text" and raw[position] == '"':
                    value, position, text_complete = _prefix_string(raw, position)
                    current["text"] = value.strip()
                    if not text_complete:
                        raise ValueError("incomplete text")
                else:
                    value, position = _DECODER.raw_decode(raw, position)
                    if key in {"citation_ids", "facet_ids"} and isinstance(value, list):
                        current[key] = [v for v in value if isinstance(v, str)]
                position = _space(raw, position)
                if raw[position] == "}":
                    position = _space(raw, position + 1)
                    break
                if raw[position] != ",":
                    raise ValueError("incomplete object")
                position += 1
            current["complete"] = text_complete
            claims.append(current)
            current = None
            position = _space(raw, position)
            if raw[position] != ",":
                break
            position += 1
    except (ValueError, IndexError):
        if current and current.get("text"):
            current["complete"] = text_complete
            claims.append(current)
    # 仅投影已知文本与来源 ID，段落规则与最终回答一致，绝不显示其他 JSON 字段。
    parts: list[str] = []
    previous_text = ""
    previous_facets: list[str] = []
    used: list[str] = []
    for claim in claims:
        text = str(claim.get("text", ""))
        if not text:
            continue
        facets = claim.get("facet_ids", [])
        facet_ids = [f for f in facets if isinstance(f, str)] if isinstance(facets, list) else []
        if parts:
            parts.append(claim_separator(previous_text, previous_facets, text, facet_ids))
        parts.append(text)
        ids = claim.get("citation_ids", [])
        if claim.get("complete") and isinstance(ids, list):
            first_citation = True
            for citation in dict.fromkeys(ids):
                if re.fullmatch(r"E[1-9][0-9]*", citation) and (
                    sources is None or citation in sources
                ):
                    separator = "\n\n" if first_citation and "\n" in text else " "
                    parts.append(f"{separator}[{citation}]")
                    first_citation = False
                    if citation not in used:
                        used.append(citation)
        previous_text, previous_facets = text, facet_ids
    answer = "".join(parts)
    if sources is not None:
        groups: dict[str, list[str]] = {}
        for citation in used:
            groups.setdefault(sources[citation], []).append(citation)
        aliases = {
            value: f"E{i}"
            for i, value in enumerate((v for values in groups.values() for v in values), 1)
        }
        answer = re.sub(
            r"\[(E[1-9][0-9]*)\]", lambda match: "[" + aliases.get(match[1], match[1]) + "]", answer
        )
    return answer

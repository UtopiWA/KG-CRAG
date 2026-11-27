"""从不完整的结构化回答中读取 claims.text，拒绝输出其他字段。"""

import json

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


def answer_draft(raw: str) -> str:
    raw = raw.lstrip()
    header, separator, body = raw.partition("\n")
    if separator and header.casefold() in {"```", "```json"}:
        raw = body
    if not raw.startswith("{"):
        return ""
    position = 1
    texts: list[str] = []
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
            while True:
                position = _space(raw, position)
                key, position = _DECODER.raw_decode(raw, position)
                position = _space(raw, position)
                if raw[position] != ":":
                    return "\n\n".join(texts)
                position = _space(raw, position + 1)
                if key == "text" and raw[position] == '"':
                    value, position, complete = _prefix_string(raw, position)
                    texts.append(value)
                    if not complete:
                        return "\n\n".join(texts)
                else:
                    _, position = _DECODER.raw_decode(raw, position)
                position = _space(raw, position)
                if raw[position] == "}":
                    position = _space(raw, position + 1)
                    break
                if raw[position] != ",":
                    return "\n\n".join(texts)
                position += 1
            if raw[position] != ",":
                break
            position += 1
    except (ValueError, IndexError):
        pass
    return "\n\n".join(texts)

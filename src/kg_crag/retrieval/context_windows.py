"""查询时选择父片段中的原文子窗口，不改变索引或稳定来源。"""

import re
import unicodedata


def source_quote(text: str, quote: str) -> str | None:
    if quote in text:
        return quote
    normalized: list[str] = []
    positions: list[int] = []
    for index, character in enumerate(text):
        for value in unicodedata.normalize("NFKC", character):
            if not value.isspace() and value != "\u00ad":
                normalized.append(value)
                positions.append(index)
    needle = "".join(
        value
        for value in unicodedata.normalize("NFKC", quote)
        if not value.isspace() and value != "\u00ad"
    )
    offset = "".join(normalized).find(needle)
    if not needle or offset < 0:
        return None
    return text[positions[offset] : positions[offset + len(needle) - 1] + 1]


def query_windows(text: str, question: str, limit: int, *, anchor: str | None = None) -> str:
    if len(text) <= limit:
        return text
    if anchor:
        matched = source_quote(text, anchor)
        if matched and len(matched) <= limit:
            offset = text.index(matched)
            start = max(0, min(offset - (limit - len(matched)) // 2, len(text) - limit))
            return text[start : start + limit]
    terms = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}|[\u4e00-\u9fff]{2,6}", question.casefold()))
    spans = [
        match.span()
        for match in re.finditer(r".+?(?:\n\s*\n|(?<=[.!?。\uFF01\uFF1F])\s+|$)", text, re.S)
    ]
    ranked = sorted(
        spans,
        key=lambda span: (-sum(t in text[span[0] : span[1]].casefold() for t in terms), span[0]),
    )
    selected: list[tuple[int, str]] = []
    remaining = limit
    for start, end in ranked:
        if remaining < 120:
            break
        value = text[start:end].strip()
        if not value:
            continue
        if len(value) > remaining:
            value = value[:remaining].rsplit(" ", 1)[0] or value[:remaining]
        selected.append((start, value))
        remaining -= len(value) + 2
    return "\n\n".join(value for _, value in sorted(selected))


def broad_question(question: str) -> bool:
    return len(question) > 180 or bool(
        re.search(r"比较|对比|区别|异同|分别|\b(?:compare|versus|both|vs)\b", question, re.I)
    )

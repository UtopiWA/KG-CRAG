"""按原文段落整理上下文，保留顺序、限定和来源。"""

import re
from collections.abc import Sequence


def pack_source_text(text: str, limit: int, terms: Sequence[str] = ()) -> str:
    if limit <= 0:
        return ""
    paragraphs = list(dict.fromkeys(p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()))
    if len(text) <= limit:
        return "\n\n".join(paragraphs)
    tokens = [term.casefold() for term in terms if term.strip()]
    ranked = sorted(
        range(len(paragraphs)),
        key=lambda i: (-sum(t in paragraphs[i].casefold() for t in tokens), i),
    )
    selected: list[int] = []
    used = 0
    for index in ranked:
        cost = len(paragraphs[index]) + (2 if selected else 0)
        if used + cost <= limit:
            selected.append(index)
            used += cost
    if selected:
        return "\n\n".join(paragraphs[i] for i in sorted(selected))
    # 单段超过预算时优先保留完整句子，最后才使用长度上限。
    first = paragraphs[ranked[0]] if ranked else text
    window = first[:limit]
    endings = [m.end() for m in re.finditer(r"[.!?。\uFF01\uFF1F](?:\s|$)", window)]
    return window[: endings[-1]].rstrip() if endings else window

"""连续词/符号对齐，仅容忍PDF排版差异并保留原字符跨度。"""

from __future__ import annotations

import re
import unicodedata

_SYMBOLS = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2212": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)


def _tokens(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    folded = []
    offsets = []
    index = 0
    while index < len(text):
        end = index + 1
        while end < len(text) and unicodedata.combining(text[end]):
            end += 1
        character = text[index:end]
        if character == "\u00ad":
            index = end
            continue
        value = unicodedata.normalize("NFKC", character).casefold().translate(_SYMBOLS)
        folded.append(value)
        offsets.extend([(index, end)] * len(value))
        index = end
    values, spans = [], []
    for match in re.finditer(r"\w+|[^\w\s]", "".join(folded)):
        values.append(match.group())
        spans.append((offsets[match.start()][0], offsets[match.end() - 1][1]))
    return values, spans


def source_span(text: str, quote: str) -> tuple[int, int] | None:
    source, offsets = _tokens(text)
    target, _ = _tokens(quote)
    if not target:
        return None
    size = len(target)
    for start in range(len(source) - size + 1):
        if source[start : start + size] == target:
            return offsets[start][0], offsets[start + size - 1][1]
    return None

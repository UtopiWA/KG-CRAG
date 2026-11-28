"""目录与会话共用的有界字面搜索归一化，不解释 SQL 通配符。"""

import unicodedata


def search_text(value: str | None) -> str:
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def search_terms(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(search_text(query).split()))

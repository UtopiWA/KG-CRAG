"""按章节覆盖选择来源窗口，保持原有 Chunk 身份。"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import KnowledgeConfig, KnowledgeWindow, normalized, stable_id, words

_GROUPS = (
    ("method", r"method|approach|architecture|framework|implementation|design|方法"),
    ("experiment", r"experiment|evaluat|result|ablation|benchmark|实验|评估"),
    ("limitation", r"limitation|discussion|conclusion|future|局限|结论"),
    ("overview", r"abstract|introduction|background|摘要|引言"),
    ("table", r"table|figure|caption|表格|图注"),
)


def select_windows(
    paper: ProcessedPaper, config: KnowledgeConfig, quota: int
) -> list[KnowledgeWindow]:
    chunks = sorted(paper.chunks, key=lambda c: (c.ordinal, c.chunk_id))
    reference_start = next(
        (
            c.ordinal
            for c in chunks
            if re.match(
                r"^(?:\d+[.\s]*)?(?:references|bibliography)\b", (c.section or "").strip(), re.I
            )
            or re.match(r"^\s*(?:references|bibliography)\b", c.text[:100], re.I)
        ),
        None,
    )
    groups: dict[str, list[int]] = defaultdict(list)
    for i, chunk in enumerate(chunks):
        if len(chunk.text) < config.min_chunk_chars or re.match(
            r"^(references|bibliography)\b", chunk.section or "", re.I
        ):
            continue
        # 以章节本身确定用途，避免附录里的代码/对话恰含 experiment 而挤掉正文。
        description = chunk.section or chunk.text[:180]
        group = next(
            (name for name, pattern in _GROUPS if re.search(pattern, description, re.I)), "other"
        )
        groups[group].append(i)
    # 先覆盖正文各节，再补充实验/局限附录；参考文献之后的示例对话不优先。
    for indices in groups.values():
        indices.sort(
            key=lambda i: (
                bool(reference_start is not None and chunks[i].ordinal >= reference_start),
                bool(re.match(r"^[A-Z](?:[.\s]|$)", chunks[i].section or "")),
                chunks[i].ordinal,
            )
        )
    order = [
        "method",
        "experiment",
        "method",
        "experiment",
        "limitation",
        "overview",
        "table",
        "other",
    ]
    selected: list[KnowledgeWindow] = []
    used: set[str] = set()
    signatures: list[set[str]] = []
    while len(selected) < quota:
        changed = False
        for group in order:
            while groups[group] and chunks[groups[group][0]].chunk_id in used:
                groups[group].pop(0)
            if not groups[group]:
                continue
            index = groups[group].pop(0)
            changed = True
            anchor = chunks[index]
            signature = words(anchor.text)
            if any(
                len(signature & prev) / max(1, len(signature | prev)) > config.duplicate_similarity
                for prev in signatures
            ):
                continue
            members = [anchor]
            length = len(anchor.text)
            for adjacent in chunks[index + 1 : index + config.max_window_chunks]:
                if (
                    adjacent.chunk_id in used
                    or adjacent.section != anchor.section
                    or length + len(adjacent.text) + 2 > config.window_chars
                ):
                    break
                members.append(adjacent)
                length += len(adjacent.text) + 2
            text = "\n\n".join(c.text for c in members)
            if len(text) > config.window_chars:
                cut = text.rfind(". ", 0, config.window_chars)
                text = text[: cut + 1 if cut > config.window_chars // 2 else config.window_chars]
            used.update(c.chunk_id for c in members)
            signatures.append(signature)
            title = paper.paper.title if paper.paper else paper.paper_id
            selected.append(
                KnowledgeWindow(
                    window_id=stable_id(
                        "window",
                        config.schema_version,
                        paper.processing_version,
                        [c.chunk_id for c in members],
                        text,
                    ),
                    paper_id=paper.paper_id,
                    processing_version=paper.processing_version,
                    title=title,
                    section=anchor.section or "正文",
                    chunk_ids=[c.chunk_id for c in members],
                    chunk_hashes=[c.content_hash for c in members],
                    pages=sorted({c.page_start for c in members if c.page_start}),
                    chunk_pages=[c.page_start for c in members],
                    chunk_ends=[
                        len(normalized(" ".join(c.text for c in members[: i + 1])))
                        for i in range(len(members))
                    ],
                    text=text,
                )
            )
            changed = True
            if len(selected) >= quota:
                break
        if not changed:
            break
    return selected


def coverage(windows: list[KnowledgeWindow]) -> dict[str, int]:
    return dict(Counter(w.section for w in windows))

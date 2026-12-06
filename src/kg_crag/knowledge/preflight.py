"""代表窗口、可解释拒收与预审批准边界，不生成语义事实。"""

from __future__ import annotations

import math
import re
from typing import Any

from kg_crag.knowledge.builds import BuildConfig
from kg_crag.knowledge.models import KnowledgeWindow, words


def _genre(title: str) -> str:
    for genre, pattern in (
        ("survey", r"\b(?:survey|review)\b"),
        ("evaluation", r"\b(?:benchmark|evaluation)\b"),
        ("data", r"\b(?:dataset|corpus)\b"),
    ):
        if re.search(pattern, title, re.I):
            return genre
    return "research"


def representative_windows(
    windows: dict[str, list[KnowledgeWindow]], config: BuildConfig
) -> list[KnowledgeWindow]:
    pools = [pool for _, pool in sorted(windows.items()) if pool]
    if not pools:
        return []
    selected = [pools.pop(0)[0]]
    signatures = [words(selected[0].title)]
    genres = {_genre(selected[0].title)}
    while pools and len(selected) < config.sample_windows:
        # 先覆盖题目显式表明的文献类型，再分散主题；不将分类当作抽取事实。
        def distance(pool: list[KnowledgeWindow]) -> float:
            signature = words(pool[0].title)
            return min(
                1 - len(signature & old) / max(1, len(signature | old)) for old in signatures
            )

        index = max(
            range(len(pools)),
            key=lambda i: (_genre(pools[i][0].title) not in genres, distance(pools[i])),
        )
        window = pools.pop(index)[0]
        selected.append(window)
        signatures.append(words(window.title))
        genres.add(_genre(window.title))
    return selected


def sample_reason(diagnostics: dict[str, int]) -> str:
    if diagnostics.get("accepted", 0):
        return "accepted"
    if diagnostics.get("semantic_rejected", 0):
        return "semantic_rejected"
    if diagnostics.get("contract_rejected", 0):
        return "contract_rejected"
    keys = ("quote_rejected", "entity_rejected", "confidence_rejected", "self_rejected")
    rejected = max(keys, key=lambda key: diagnostics.get(key, 0))
    return rejected if diagnostics.get(rejected, 0) else "no_candidates"


def sampling_summary(
    samples: list[dict[str, Any]],
    representatives: list[KnowledgeWindow],
    selected_papers: int,
    config: BuildConfig,
) -> dict[str, Any]:
    expected = {w.paper_id for w in representatives}
    represented = {s["paper_id"] for s in samples}
    successful = {s["paper_id"] for s in samples if s["claims"]}
    required = max(
        min(config.sample_min_success_papers, len(expected)),
        math.ceil(len(expected) * config.sample_min_success_ratio),
    )
    allowed = bool(expected) and expected <= represented and len(successful) >= required
    return {
        "selected_papers": selected_papers,
        "sampled_papers": len(represented),
        "representative_papers": len(expected),
        "successful_papers": len(successful),
        "attempted_windows": len(samples),
        "required_successful_papers": required,
        "can_approve": allowed,
        "reason": "" if allowed else "有效样本覆盖不足，请调整抽取要求后重新试抽取。",
    }

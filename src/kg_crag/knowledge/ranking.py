"""以查询和Hybrid原文作温和相关性偏置，不调用模型或硬路由。"""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path

import yaml  # type: ignore[import-untyped]
from pydantic import Field

from kg_crag.knowledge.models import PublishedClaim, normalized, words
from kg_crag.models.domain import StrictModel


class GraphRankingConfig(StrictModel):
    enabled: bool = True
    edge_boost: float = Field(default=0.6, ge=0, le=2)
    rerank_boost: float = Field(default=0.35, ge=0, le=2)
    context_weight: float = Field(default=0.2, ge=0, le=1)
    max_context_terms: int = Field(default=32, ge=1, le=100)


def load_ranking_config(path: Path) -> GraphRankingConfig:
    return (
        GraphRankingConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if path.is_file()
        else GraphRankingConfig()
    )


def terms(text: str, stop: set[str]) -> set[str]:
    found = words(text) - stop
    # 中文连续文本也保留局部词项，避免整句话成为唯一索引词。
    for match in re.finditer(r"[\u3400-\u9fff]+", normalized(text)):
        value = match.group()
        found.update(value[i : i + 2] for i in range(len(value) - 1))
    return found


class QueryAlignment:
    def __init__(self, facts: list[PublishedClaim], stop_words: list[str]) -> None:
        self.stop = {normalized(w) for w in stop_words}
        self.documents = {
            f.claim_id: terms(
                " ".join(
                    [
                        f.candidate.subject.name,
                        f.candidate.object.name,
                        f.candidate.relation.replace("_", " "),
                        f.candidate.quote,
                        *f.candidate.qualifiers.values(),
                    ]
                ),
                self.stop,
            )
            for f in facts
        }
        counts: Counter[str] = Counter()
        for document in self.documents.values():
            counts.update(document)
        self.idf = {word: math.log(1 + len(facts) / count) for word, count in counts.items()}

    def scores(
        self, question: str, contexts: list[str], config: GraphRankingConfig
    ) -> dict[str, float]:
        if not config.enabled:
            return {}
        query = {word: 1.0 for word in terms(question, self.stop) if word in self.idf}
        context_counts: Counter[str] = Counter()
        for text in contexts:
            context_counts.update(terms(text[:3400], self.stop))
        # 查询直接词项优先，语义匹配已由Hybrid完成；这里只复用其有界原文上下文。
        context_terms = sorted(
            context_counts, key=lambda w: (-context_counts[w] * self.idf.get(w, 0), w)
        )[: config.max_context_terms]
        for word in context_terms:
            if word in self.idf:
                query.setdefault(word, config.context_weight)
        norm = math.sqrt(sum((weight * self.idf[word]) ** 2 for word, weight in query.items()))
        if not norm:
            return {}
        scores = {}
        for identifier, document in self.documents.items():
            denominator = math.sqrt(sum(self.idf[word] ** 2 for word in document)) * norm
            overlap = sum(query.get(word, 0) * self.idf[word] ** 2 for word in document)
            scores[identifier] = overlap / denominator if denominator else 0
        return scores

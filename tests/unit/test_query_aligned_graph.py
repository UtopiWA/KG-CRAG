"""通用词项/原文偏置，不使用论文名或领域关键词规则。"""

from pathlib import Path

from tests.unit.test_knowledge_store import source

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import KnowledgeConfig, materialize
from kg_crag.knowledge.ranking import GraphRankingConfig, QueryAlignment
from kg_crag.knowledge.retrieval import ResearchGraphTool
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import Chunk, Paper


def test_query_alignment_changes_preferences_without_removing_bridge_sources(
    tmp_path: Path,
) -> None:
    window, response = source()
    first = window.model_copy(
        update={
            "window_id": "w1",
            "chunk_ids": ["c1"],
            "text": "Alpha uses GPT-4 to improve accuracy on noisy documents.",
        }
    )
    second = window.model_copy(
        update={
            "window_id": "w2",
            "chunk_ids": ["c2"],
            "text": "Alpha uses GPT-4 but has high latency and memory requirements.",
        }
    )
    claims = []
    for w in [first, second]:
        item = response.claims[0].model_copy(update={"quote": w.text, "qualifiers": {}})
        claims.extend(
            materialize(
                w,
                response.model_copy(update={"claims": [item]}),
                model="m",
                recipe="v",
                min_confidence=0.75,
            )[0]
        )
    alignment = QueryAlignment(claims, KnowledgeConfig().query_stop_words)
    scores = alignment.scores("Alpha latency memory", [], GraphRankingConfig())
    assert scores[claims[1].claim_id] > scores[claims[0].claim_id]
    assert alignment.scores("", [], GraphRankingConfig()) == {}
    assert alignment.scores("Alpha", [], GraphRankingConfig(enabled=False)) == {}
    contextual = alignment.scores("Alpha", [second.text], GraphRankingConfig())
    assert contextual[claims[1].claim_id] > contextual[claims[0].claim_id]
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish("paper", "v1", "Alpha", {}, [first, second], claims)
    chunks = tuple(
        Chunk(
            chunk_id=w.chunk_ids[0],
            paper_id="paper",
            text=w.text,
            content_hash="h" * 64,
            processing_version="v1",
            token_count=20,
        )
        for w in [first, second]
    )
    paper = ProcessedPaper("paper", "v1", chunks, tmp_path, Paper(paper_id="paper", title="Alpha"))
    enabled = ResearchGraphTool(store, [paper], KnowledgeConfig())
    disabled = ResearchGraphTool(
        store, [paper], KnowledgeConfig(), ranking=GraphRankingConfig(enabled=False)
    )
    assert enabled.version != disabled.version
    result = enabled.retrieve("Alpha latency memory", (), top_k=2, max_hops=2)
    assert result[0].source_id == "c2" and {e.source_id for e in result} == {"c1", "c2"}
    assert not enabled.retrieve("Alpha-RAG", (), top_k=2, max_hops=2)

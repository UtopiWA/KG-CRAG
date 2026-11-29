"""图传播必须落回活动版本的真实原文，不依赖回答模型。"""

from pathlib import Path

from tests.unit.test_knowledge_store import source

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import KnowledgeConfig, materialize
from kg_crag.knowledge.retrieval import ResearchGraphTool
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import Chunk, Paper


def test_entity_and_passage_seeds_return_real_bounded_sources(tmp_path: Path) -> None:
    window, response = source()
    window = window.model_copy(update={"text": window.text + " This is a scientific paper."})
    claims, _ = materialize(window, response, model="old-model", recipe="v2", min_confidence=0.75)
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.publish("paper", "v1", "Alpha", {"authors": [{"name": "Alice"}]}, [window], claims)
    chunk = Chunk(
        chunk_id="c",
        paper_id="paper",
        text=window.text,
        content_hash="h" * 64,
        processing_version="v1",
        token_count=20,
        page_start=1,
    )
    paper = ProcessedPaper(
        "paper", "v1", (chunk,), tmp_path, Paper(paper_id="paper", title="Alpha")
    )
    tool = ResearchGraphTool(store, [paper], KnowledgeConfig())
    tuned = KnowledgeConfig(query_weights={"entity_seed": 4})
    assert ResearchGraphTool(store, [paper], tuned).version != tool.version
    found = tool.retrieve("Alpha uses which model?", (), top_k=1, max_hops=2)
    assert len(found) == 1 and found[0].source_id == "c" and found[0].content == window.text
    assert found[0].metadata["support_quote"] == response.claims[0].quote
    assert tool.retrieve("unrelated", ("c",), top_k=1, max_hops=1)
    assert not tool.retrieve("Alpha-RAG", (), top_k=1, max_hops=2)
    assert not tool.retrieve("What is Alpha-RAG?", (), top_k=1, max_hops=2)
    assert tool.retrieve("介绍Alpha", (), top_k=1, max_hops=2)
    assert tool.retrieve("Alice", (), top_k=1, max_hops=3)[0].content == window.text
    assert not tool.retrieve("unknown", (), top_k=1, max_hops=2)
    assert not ResearchGraphTool(store, [], KnowledgeConfig()).facts
    changed = paper.__class__(
        "paper", "v1", (chunk.model_copy(update={"content_hash": "z" * 64}),), tmp_path, paper.paper
    )
    assert not ResearchGraphTool(store, [changed], KnowledgeConfig()).facts
    new_version = paper.__class__("paper", "v2", (chunk,), tmp_path, paper.paper)
    assert not ResearchGraphTool(store, [new_version], KnowledgeConfig()).facts

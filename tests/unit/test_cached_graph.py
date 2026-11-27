from datetime import UTC, datetime
from pathlib import Path

from kg_crag.graph.cached import load_cached_graph
from kg_crag.graph.config import load_graph_config
from kg_crag.graph.extraction import ExtractionCache, extraction_cache_key
from kg_crag.graph.metadata import plan_metadata_graph
from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.models import Chunk, GraphExtractionResponse, GraphRelationType, Paper


def test_runtime_graph_uses_only_matching_source_cache_and_versions_facts(tmp_path: Path) -> None:
    config = load_graph_config(Path("configs/retrieval.yaml"))
    chunk = Chunk(
        chunk_id="c1",
        paper_id="p1",
        text="Method A uses Model B.",
        content_hash="a" * 64,
        token_count=5,
        section="Methods",
    )
    config = config.model_copy(
        update={
            "selection": config.selection.model_copy(update={"min_chunk_chars": 1}),
        }
    )
    paper = ProcessedPaper(
        "p1", "v1", (chunk,), tmp_path, Paper(paper_id="p1", title="Title"), "b" * 64
    )
    empty = load_cached_graph([paper], config, workspace_root=tmp_path, model="mock")
    identity = plan_metadata_graph([paper], config, model="mock").identity
    response = GraphExtractionResponse.model_validate(
        {
            "candidates": [
                {
                    "source_type": "Method",
                    "source_name": "Method A",
                    "relation": "USES_MODEL",
                    "target_type": "Model",
                    "target_name": "Model B",
                    "evidence_quote": chunk.text,
                    "confidence": 0.95,
                }
            ]
        }
    )
    ExtractionCache(tmp_path / config.paths.cache_root).store(
        extraction_cache_key(chunk, identity, config, model="mock"),
        response,
        extracted_at=datetime.now(UTC),
    )
    loaded = load_cached_graph([paper], config, workspace_root=tmp_path, model="mock")
    assert any(f.relation is GraphRelationType.USES_MODEL for f in loaded.bundles[0].facts)
    assert loaded.identity.graph_version != empty.identity.graph_version
    other = load_cached_graph([paper], config, workspace_root=tmp_path, model="other")
    assert not any(f.relation is GraphRelationType.USES_MODEL for f in other.bundles[0].facts)

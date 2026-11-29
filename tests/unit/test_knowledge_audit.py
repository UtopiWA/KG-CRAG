"""离线来源审计不会因查询候选上限丢弃有效图事实。"""

import json
from pathlib import Path

from tests.unit.test_knowledge_store import source

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.audit import audit_graph
from kg_crag.knowledge.models import ClaimResponse, EntityMention, KnowledgeConfig, materialize
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import Chunk, Paper


def test_offline_audit_repairs_self_edge_and_keeps_budget_and_profile(tmp_path: Path) -> None:
    window, response = source()
    dataset = response.claims[0].model_copy(
        update={
            "relation": "EVALUATED_ON",
            "object": EntityMention(name="Example dataset", kind="Dataset"),
        }
    )
    claims, _ = materialize(
        window,
        ClaimResponse(claims=[*response.claims, dataset]),
        model="m",
        recipe="r",
        min_confidence=0.75,
    )
    invalid = claims[0].model_copy(update={"claim_id": "bad", "object_id": claims[0].subject_id})
    store = KnowledgeStore(tmp_path / "graph.sqlite3")
    store.create_campaign("test", {}, 1000)
    store.publish("paper", "v1", "Alpha", {}, [window], [*claims, invalid])
    with store.connect() as db:
        db.execute(
            "UPDATE papers SET profile=?",
            (
                json.dumps(
                    {"overview": "Existing profile", "claim_ids": [claims[0].claim_id, "bad"]}
                ),
            ),
        )
    chunk = Chunk(
        chunk_id="c",
        paper_id="paper",
        text=window.text,
        content_hash="h" * 64,
        token_count=20,
        processing_version="v1",
    )
    papers = [
        ProcessedPaper("paper", "v1", (chunk,), tmp_path, Paper(paper_id="paper", title="Alpha"))
    ]
    result = audit_graph(
        store, papers, KnowledgeConfig(max_query_facts=1), repair=True, campaign="test"
    )
    assert result["rejected_claims"] == 1 and result["valid_claims"] == 2
    assert len(store.claims({"paper": "v1"})) == 2
    assert store.status("test")["accounted_tokens"] == 0
    with store.connect() as db:
        profile = json.loads(db.execute("SELECT profile FROM papers").fetchone()[0])
    assert profile == {"overview": "Existing profile", "claim_ids": [claims[0].claim_id]}

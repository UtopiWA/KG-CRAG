"""检查已发布图事实；只重建可证明来源，不访问在线模型。"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from typing import Any

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import (
    KnowledgeConfig,
    KnowledgeWindow,
    PublishedClaim,
    normalized,
    stable_id,
)
from kg_crag.knowledge.retrieval import ResearchGraphTool
from kg_crag.knowledge.store import KnowledgeStore


def audit_graph(
    store: KnowledgeStore,
    papers: list[ProcessedPaper],
    config: KnowledgeConfig,
    *,
    repair: bool = False,
    campaign: str = "research-fifty-v1",
) -> dict[str, Any]:
    owner = uuid.uuid4().hex
    if repair:
        store.lease(campaign, owner, 120)
    try:
        return _audit_graph(store, papers, config, repair=repair, campaign=campaign)
    finally:
        if repair:
            store.release(campaign, owner)


def _audit_graph(
    store: KnowledgeStore,
    papers: list[ProcessedPaper],
    config: KnowledgeConfig,
    *,
    repair: bool,
    campaign: str,
) -> dict[str, Any]:
    versions = {p.paper_id: p.processing_version for p in papers}
    with store.connect() as db:
        records = [dict(r) for r in db.execute("SELECT * FROM papers")]
        facts = [
            PublishedClaim.model_validate_json(r[0])
            for r in db.execute("SELECT payload FROM claims")
        ]
        windows = [
            KnowledgeWindow.model_validate_json(r[0])
            for r in db.execute("SELECT payload FROM windows")
        ]
        merges = [dict(r) for r in db.execute("SELECT * FROM merges")]
    selected = [c for c in facts if versions.get(c.paper_id) == c.processing_version]
    if len(selected) > 20000:
        raise ValueError("offline audit exceeds verification bound; no repair performed")
    # 查询候选上限不能被当成有效性结论，审计必须检查所选语料的全部已存事实。
    projection = ResearchGraphTool(
        store, papers, config.model_copy(update={"max_query_facts": 20000})
    )
    valid = {c.claim_id for c in projection.facts}
    rejected = [c for c in selected if c.claim_id not in valid]
    if repair:
        chunks = {c.chunk_id: c for paper in papers for c in paper.chunks}
        windows = [
            w.model_copy(
                update={
                    "chunk_pages": [chunks[key].page_start for key in w.chunk_ids],
                    "chunk_ends": [
                        len(normalized(" ".join(chunks[key].text for key in w.chunk_ids[: i + 1])))
                        for i in range(len(w.chunk_ids))
                    ],
                }
            )
            if all(key in chunks for key in w.chunk_ids)
            else w
            for w in windows
        ]
        # 全部验证完成后逐篇原子替换；同版本概况保留，仅剔除失效事实编号。
        for record in records:
            paper_id = record["id"]
            if versions.get(paper_id) != record["version"]:
                continue
            accepted = [c for c in selected if c.paper_id == paper_id and c.claim_id in valid]
            store.publish(
                paper_id,
                record["version"],
                record["title"],
                json.loads(record["metadata"]),
                [w for w in windows if w.paper_id == paper_id],
                accepted,
            )
            profile = json.loads(record["profile"])
            identifiers = {c.claim_id for c in accepted}
            profile["claim_ids"] = [
                key for key in profile.get("claim_ids", []) if key in identifiers
            ]
            with store.connect() as db:
                db.execute(
                    "UPDATE papers SET profile=? WHERE id=?", (json.dumps(profile), paper_id)
                )
        for merge in merges:
            store.merge_entities(
                merge["source"],
                merge["target"],
                merge["basis"],
                campaign=campaign,
                task="offline-alias-normalization",
            )
    result = {
        "selected_papers": len(papers),
        "published_papers": len({c.paper_id for c in selected}),
        "windows": len(windows),
        "stored_claims": len(selected),
        "valid_claims": len(valid),
        "rejected_claims": len(rejected),
        "self_relations": sum(c.subject_id == c.object_id for c in rejected),
        "verified_claims": sum(c.verified for c in projection.facts),
        "relations": dict(Counter(c.candidate.relation for c in projection.facts)),
        "entity_kinds": dict(
            Counter(
                e.kind for c in projection.facts for e in [c.candidate.subject, c.candidate.object]
            )
        ),
        "per_paper": [
            {
                "paper_id": p.paper_id,
                "title": p.paper.title if p.paper else p.paper_id,
                "windows": sum(w.paper_id == p.paper_id for w in windows),
                "claims": sum(c.paper_id == p.paper_id for c in projection.facts),
            }
            for p in papers
        ],
        "database_bytes": store.path.stat().st_size,
        "repaired": repair,
    }
    if repair:
        key = stable_id("offline-audit", result)
        store.add_task(campaign, key, "audit", "")
        store.finish_task(campaign, key, result=result)
    return result

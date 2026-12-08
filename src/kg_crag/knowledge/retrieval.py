"""实体与召回原文共同播种，有界传播后回到真实来源。"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from kg_crag.correction.executor import GraphTool
from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import (
    ClaimResponse,
    KnowledgeConfig,
    KnowledgeWindow,
    PublishedClaim,
    materialize,
    normalized,
    stable_id,
    visible_name,
    words,
)
from kg_crag.knowledge.ranking import GraphRankingConfig, QueryAlignment
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import (
    ActionEstimate,
    ActionRequest,
    ActionResult,
    ActionStatus,
    BudgetUsage,
    Evidence,
    EvidenceLocation,
    EvidenceScores,
    EvidenceSourceType,
)

_SEEDS: ContextVar[tuple[str, ...]] = ContextVar("knowledge_chunk_seeds", default=())


@contextmanager
def evidence_seeds(evidence: Sequence[Evidence]) -> Iterator[None]:
    token = _SEEDS.set(tuple(e.source_id for e in evidence if not e.external))
    try:
        yield
    finally:
        _SEEDS.reset(token)


class ResearchGraphTool(GraphTool):
    """只消费已发布事实；不因查询请求在线抽图或加载第二套模型。"""

    def __init__(
        self,
        store: KnowledgeStore,
        papers: list[ProcessedPaper],
        config: KnowledgeConfig,
        fallback: GraphTool | None = None,
        ranking: GraphRankingConfig | None = None,
    ) -> None:
        self.store, self.config = store, config
        self.fallback = None if store.reset_time() else fallback
        self.papers = {p.paper_id: p for p in papers}
        self.chunks = {c.chunk_id: c for p in papers for c in p.chunks}
        from kg_crag.knowledge.identity import IDENTITY_VERSION, identity_view

        versions = {p.paper_id: p.processing_version for p in self.papers.values()}
        # 身份审核基于与浏览一致的完整来源视图，不能因查询候选截断而失效。
        self.identities = identity_view(store, store.claims(versions, limit=20000))
        valid_ids = {fact.claim_id for fact in self._valid_claims()}
        self.facts = [fact for fact in self.identities.facts if fact.claim_id in valid_ids]
        self.ranking = ranking or GraphRankingConfig()
        self.alignment = QueryAlignment(self.facts, config.query_stop_words)
        self.version = stable_id(
            "research-graph",
            IDENTITY_VERSION,
            store.revision(),
            [c.claim_id for c in self.facts],
            self.identities.merges,
            sorted(self.identities.excluded),
            self.identities.labels,
            self.ranking.model_dump(),
            config.model_dump(
                include={
                    "ppr_iterations",
                    "ppr_restart",
                    "max_query_facts",
                    "max_query_evidence",
                    "max_query_seeds",
                    "query_weights",
                    "query_stop_words",
                }
            ),
        )
        self._graph_version = self.version

    def _valid_claims(self) -> list[PublishedClaim]:
        versions = {p.paper_id: p.processing_version for p in self.papers.values()}
        candidates = self.store.claims(versions, limit=self.config.max_query_facts)
        identifiers = sorted({c.window_id for c in candidates})
        with self.store.connect() as db:
            windows: dict[str, KnowledgeWindow] = {}
            for offset in range(0, len(identifiers), 500):
                batch = identifiers[offset : offset + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = db.execute(
                    "SELECT payload FROM windows WHERE id IN (" + placeholders + ")",  # noqa: S608 — 仅拼固定占位符
                    batch,
                )
                for row in rows:
                    parsed_window = KnowledgeWindow.model_validate_json(row[0])
                    windows[parsed_window.window_id] = parsed_window
        accepted = []
        for claim in candidates:
            if claim.subject_id == claim.object_id:
                continue
            window = windows.get(claim.window_id)
            if window is None or len(window.chunk_ids) != len(window.chunk_hashes):
                continue
            if not materialize(
                window,
                ClaimResponse(claims=[claim.candidate]),
                model=claim.model,
                recipe=claim.recipe,
                min_confidence=self.config.min_confidence,
            )[0]:
                continue
            source = []
            for identifier, digest in zip(window.chunk_ids, window.chunk_hashes, strict=True):
                chunk = self.chunks.get(identifier)
                if (
                    chunk is None
                    or chunk.paper_id != claim.paper_id
                    or chunk.content_hash != digest
                ):
                    break
                source.append(chunk.text)
            else:
                if normalized(claim.candidate.quote) in normalized(" ".join(source)):
                    accepted.append(claim)
        return accepted

    def retrieve(
        self, query: str, seed_chunks: tuple[str, ...], *, top_k: int, max_hops: int
    ) -> list[Evidence]:
        if not self.facts:
            return []
        with self.store.connect() as db:
            merges = self.identities.merges
            papers = sorted({fact.paper_id for fact in self.facts})
            placeholders = ",".join("?" for _ in papers)
            metadata = list(
                db.execute(
                    "SELECT m.paper,m.subject,m.relation,m.target,s.name AS subject_name,"  # noqa: S608 — 仅拼固定占位符
                    "t.name AS target_name FROM metadata_edges m "
                    "LEFT JOIN entities s ON s.id=m.subject LEFT JOIN entities t ON t.id=m.target "
                    "WHERE m.paper IN (" + placeholders + ") ORDER BY m.paper,m.relation LIMIT ?",
                    (*papers, self.config.max_query_facts),
                )
            )

        def canonical(identifier: str) -> str:
            visited = set()
            while identifier in merges and identifier not in visited:
                visited.add(identifier)
                identifier = merges[identifier]
            return min(visited | {identifier}) if identifier in visited else identifier

        adjacency: dict[str, dict[str, float]] = defaultdict(dict)
        names: dict[str, set[str]] = defaultdict(set)
        query_words = words(query) - {normalized(word) for word in self.config.query_stop_words}
        seeds: dict[str, float] = defaultdict(float)
        endpoints = {}
        selected_seeds = set(seed_chunks[: self.config.max_query_seeds])
        relevance = self.alignment.scores(
            query, [self.chunks[i].text for i in selected_seeds if i in self.chunks], self.ranking
        )
        weights = self.config.query_weights
        for fact in self.facts:
            subject, target = canonical(fact.subject_id), canonical(fact.object_id)
            window = fact.window_id
            endpoints[fact.claim_id] = (subject, target, window)
            for identifier, entity in (
                (subject, fact.candidate.subject),
                (target, fact.candidate.object),
            ):
                names[identifier].update([entity.name, *entity.aliases])
            weight = fact.candidate.confidence * (1.0 if fact.verified else weights.unverified)
            weight *= 1 + self.ranking.edge_boost * relevance.get(fact.claim_id, 0)
            for left, right, scale in (
                (subject, target, 1.0),
                (subject, window, weights.window_edge),
                (target, window, weights.window_edge),
            ):
                adjacency[left][right] = max(adjacency[left].get(right, 0), weight * scale)
                adjacency[right][left] = max(adjacency[right].get(left, 0), weight * scale)
            if selected_seeds.intersection(fact.chunk_ids):
                seeds[window] += weights.passage_seed
            overlap = len(query_words & words(fact.candidate.quote))
            if overlap:
                seeds[window] += overlap / max(1, len(query_words)) * weights.lexical_seed
        valid_windows = {fact.window_id for fact in self.facts}
        paper_nodes: dict[str, str] = {}
        for row in metadata:
            if row["relation"] == "CONTAINS" and row["target"] not in valid_windows:
                continue
            left = canonical(row["subject"])
            right = canonical(row["target"]) if row["relation"] != "CONTAINS" else row["target"]
            adjacency[left][right] = weights.metadata_edge
            adjacency[right][left] = weights.metadata_edge
            paper_nodes[row["paper"]] = left
            if row["subject_name"]:
                names[left].add(row["subject_name"])
            if row["target_name"]:
                names[right].add(row["target_name"])
        seed_papers = {self.chunks[key].paper_id for key in selected_seeds if key in self.chunks}
        for paper_id in seed_papers:
            if paper_id in paper_nodes:
                seeds[paper_nodes[paper_id]] += weights.passage_seed
        question = normalized(query)
        for identifier, aliases in names.items():
            if any(visible_name(alias, question) for alias in aliases):
                seeds[identifier] += weights.entity_seed
        if not seeds:
            return []
        seeds = dict(
            sorted(seeds.items(), key=lambda item: (-item[1], item[0]))[
                : self.config.max_query_seeds
            ]
        )
        reachable = set(seeds)
        pending = deque((node, 0) for node in seeds)
        while pending and len(reachable) < self.config.max_query_facts:
            node, depth = pending.popleft()
            if depth >= max_hops:
                continue
            for neighbor in sorted(adjacency[node]):
                if neighbor not in reachable:
                    reachable.add(neighbor)
                    pending.append((neighbor, depth + 1))
                    if len(reachable) >= self.config.max_query_facts:
                        break
        total = sum(seeds.values())
        reset = {node: score / total for node, score in seeds.items()}
        rank = dict(reset)
        for _ in range(self.config.ppr_iterations):
            updated = {node: self.config.ppr_restart * reset.get(node, 0) for node in reachable}
            for node, score in rank.items():
                links = {
                    target: weight
                    for target, weight in adjacency[node].items()
                    if target in reachable
                }
                denominator = sum(links.values())
                if denominator:
                    for target, weight in links.items():
                        updated[target] += (
                            (1 - self.config.ppr_restart) * score * weight / denominator
                        )
                else:
                    for target, weight in reset.items():
                        updated[target] += (1 - self.config.ppr_restart) * score * weight
            rank = updated
        scored = []
        for fact in self.facts:
            nodes = endpoints[fact.claim_id]
            score = sum(rank.get(node, 0) for node in nodes) * fact.candidate.confidence
            score *= 1 + self.ranking.rerank_boost * relevance.get(fact.claim_id, 0)
            if score > 0:
                scored.append((score, fact))
        scored.sort(key=lambda row: (-row[0], row[1].claim_id))
        evidence = []
        seen = set()
        for score, fact in scored:
            # 原文是最终证据，路径只是发现依据；相同 Chunk 不重复占用预算。
            for identifier in fact.chunk_ids:
                if identifier in seen or identifier not in self.chunks:
                    continue
                chunk = self.chunks[identifier]
                if normalized(fact.candidate.quote) not in normalized(chunk.text):
                    continue
                seen.add(identifier)
                paper = self.papers[fact.paper_id].paper
                evidence.append(
                    Evidence(
                        evidence_id="graph-v2:" + fact.claim_id + ":" + identifier,
                        source_id=identifier,
                        source_type=EvidenceSourceType.GRAPH,
                        paper_id=fact.paper_id,
                        content=chunk.text,
                        location=EvidenceLocation(page=chunk.page_start, section=chunk.section),
                        scores=EvidenceScores(graph=score),
                        metadata={
                            "title": paper.title if paper else fact.paper_id,
                            "claim_id": fact.claim_id,
                            "path_id": fact.claim_id,
                            "hop_count": 1,
                            "graph_version": self.version,
                            "relation": fact.candidate.relation,
                            "subject": fact.candidate.subject.name,
                            "object": fact.candidate.object.name,
                            "qualifiers": json.dumps(fact.candidate.qualifiers, ensure_ascii=False),
                            "support_quote": fact.candidate.quote,
                        },
                    )
                )
                if len(evidence) >= min(top_k, self.config.max_query_evidence):
                    return evidence
        return evidence

    def _binding(
        self, fact: PublishedClaim, request: ActionRequest, groups: dict[str, set[str]]
    ) -> dict[str, str | int]:
        endpoints = (
            {self.identities.canonical(fact.subject_id)}
            if request.graph_direction == "outgoing"
            else {self.identities.canonical(fact.object_id)}
        )
        if request.graph_direction == "either":
            endpoints.add(self.identities.canonical(fact.subject_id))
        anchors = [name for name, keys in groups.items() if endpoints & keys]
        return {
            "subject": fact.candidate.subject.name,
            "object": fact.candidate.object.name,
            "subject_id": self.identities.canonical(fact.subject_id),
            "object_id": self.identities.canonical(fact.object_id),
            "graph_direction": request.graph_direction,
            "relation": fact.candidate.relation,
            "support_quote": fact.candidate.quote,
            "graph_operation": request.graph_operation,
            "graph_group_size": len(request.graph_entities) if not request.graph_path else 0,
            "graph_group_id": stable_id(
                "graph-group",
                sorted(request.graph_entities),
                sorted(request.graph_relations),
                request.graph_direction,
                request.graph_operation,
            ),
            "graph_anchor_keys": json.dumps(anchors, ensure_ascii=False),
            "qualifiers": json.dumps(fact.candidate.qualifiers, ensure_ascii=False),
            "claim_id": fact.claim_id,
        }

    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult:
        structured_query = bool(
            (request.graph_operation != "related" or request.graph_path)
            and request.graph_entities
            and (request.graph_relations or request.graph_path)
        )
        if structured_query:
            from kg_crag.knowledge.relation_sets import (
                anchor_entities,
                canonical_entity,
                relation_facts,
            )

            merges = self.identities.merges
            eligible = [
                fact
                for fact in self.facts
                if any(
                    key in self.chunks
                    and normalized(fact.candidate.quote) in normalized(self.chunks[key].text)
                    for key in fact.chunk_ids
                )
            ]
            paths: list[list[PublishedClaim]] = []
            groups = {
                anchor: anchor_entities(eligible, merges, anchor)
                for anchor in request.graph_entities
            }
            if request.graph_path:
                from kg_crag.knowledge.relation_paths import relation_paths

                paths = (
                    relation_paths(
                        eligible,
                        merges,
                        request.graph_entities,
                        request.graph_path,
                        request.graph_operation,
                        min(request.top_k, self.config.max_query_evidence),
                    )
                    if len(request.graph_path) <= request.max_hops
                    else []
                )
                facts = list({fact.claim_id: fact for path in paths for fact in path}.values())
            else:
                facts = relation_facts(
                    eligible,
                    merges,
                    request.graph_entities,
                    request.graph_relations,
                    request.graph_operation,
                    request.graph_direction,
                    min(request.top_k, self.config.max_query_evidence),
                )
            evidence = []
            targets = {
                (
                    f.candidate.relation,
                    self.identities.canonical(
                        f.subject_id if request.graph_direction == "incoming" else f.object_id
                    ),
                )
                for f in facts
            }
            for fact in facts:
                chunks = [
                    self.chunks[k]
                    for k in fact.chunk_ids
                    if k in self.chunks
                    and normalized(fact.candidate.quote) in normalized(self.chunks[k].text)
                ]
                if not chunks:
                    continue
                chunk = chunks[0]
                paper = self.papers[fact.paper_id].paper
                path = next((p for p in paths if fact in p), [fact])
                binding = self._binding(fact, request, groups)
                bindings = [binding]
                if not request.graph_path and request.graph_direction != "either":
                    # 片段既已入选，其余同范围、同属性的原文关系也应随源保留。
                    for other in eligible:
                        if len(bindings) >= self.config.max_query_evidence:
                            break
                        if (
                            other.claim_id == fact.claim_id
                            or chunk.chunk_id not in other.chunk_ids
                            or other.candidate.relation not in request.graph_relations
                            or (
                                other.candidate.relation,
                                self.identities.canonical(
                                    other.subject_id
                                    if request.graph_direction == "incoming"
                                    else other.object_id
                                ),
                            )
                            not in targets
                        ):
                            continue
                        alternative = self._binding(other, request, groups)
                        if json.loads(str(alternative["graph_anchor_keys"])) and normalized(
                            other.candidate.quote
                        ) in normalized(chunk.text):
                            bindings.append(alternative)
                evidence.append(
                    Evidence(
                        evidence_id="graph-set:" + fact.claim_id,
                        source_id=chunk.chunk_id,
                        source_type=EvidenceSourceType.GRAPH,
                        paper_id=fact.paper_id,
                        content=chunk.text,
                        location=EvidenceLocation(page=chunk.page_start, section=chunk.section),
                        scores=EvidenceScores(graph=fact.candidate.confidence),
                        metadata={
                            "title": paper.title if paper else fact.paper_id,
                            **binding,
                            "graph_bindings": json.dumps(bindings, ensure_ascii=False),
                            "graph_version": self.version,
                            "path_id": stable_id("relation-path", [f.claim_id for f in path]),
                            "hop_count": len(path),
                            "graph_path": json.dumps(
                                [
                                    {
                                        "subject_id": canonical_entity(f.subject_id, merges),
                                        "relation": f.candidate.relation,
                                        "object_id": canonical_entity(f.object_id, merges),
                                        "claim_id": f.claim_id,
                                        "paper_id": f.paper_id,
                                        "qualifiers": f.candidate.qualifiers,
                                    }
                                    for f in path
                                ]
                            ),
                        },
                    )
                )
        else:
            evidence = await asyncio.to_thread(
                self.retrieve,
                request.query,
                _SEEDS.get(),
                top_k=request.top_k,
                max_hops=request.max_hops,
            )
        if not self.facts and self.fallback:
            return await self.fallback.execute(request, estimate)
        from kg_crag.retrieval.diagnostics import query_diagnostics, query_record

        return ActionResult(
            request=request,
            status=ActionStatus.SUCCEEDED if evidence else ActionStatus.EMPTY,
            evidence=evidence,
            estimated_usage=estimate,
            actual_usage=BudgetUsage(retrieval_rounds=1, candidates=len(evidence)),
            diagnostics={
                "graph_version": self.version,
                "published_claims": len(self.facts),
                **query_diagnostics(
                    [
                        query_record(
                            "graph",
                            json.dumps(
                                {
                                    "question": request.query,
                                    "entities": request.graph_entities,
                                    "relations": request.graph_relations,
                                    "path": [step.model_dump() for step in request.graph_path],
                                    "operation": request.graph_operation,
                                    "direction": request.graph_direction,
                                },
                                ensure_ascii=False,
                            )
                            if structured_query
                            else request.query,
                            "succeeded" if evidence else "empty",
                            len(evidence),
                        )
                    ]
                ),
            },
        )

"""有方向两步真实关系连接，只交付完整来源证明。"""

from __future__ import annotations

from kg_crag.knowledge.models import PublishedClaim, normalized, visible_name
from kg_crag.knowledge.quality import PATTERNS
from kg_crag.knowledge.relation_sets import canonical_entity
from kg_crag.models.correction import GraphPathStep


def relation_paths(
    facts: list[PublishedClaim],
    merges: dict[str, str],
    anchors: list[str],
    steps: list[GraphPathStep],
    operation: str,
    limit: int,
) -> list[list[PublishedClaim]]:
    if (
        not anchors
        or not 1 <= len(steps) <= 2
        or any(not set(s.relations) <= PATTERNS.keys() for s in steps)
    ):
        return []
    groups: list[dict[str, list[PublishedClaim]]] = []
    for anchor in anchors:
        seeds = {
            canonical_entity(key, merges)
            for f in facts
            for key, e in [(f.subject_id, f.candidate.subject), (f.object_id, f.candidate.object)]
            if any(
                normalized(anchor) == normalized(n) or visible_name(anchor, n)
                for n in [e.name, *e.aliases]
            )
        }
        paths: dict[str, list[PublishedClaim]] = {key: [] for key in seeds}
        for step in steps:
            found: dict[str, list[PublishedClaim]] = {}
            for fact in facts:
                if fact.candidate.relation not in step.relations:
                    continue
                pairs = [(fact.subject_id, fact.object_id)] if step.direction != "incoming" else []
                if step.direction != "outgoing":
                    pairs.append((fact.object_id, fact.subject_id))
                for a, b in pairs:
                    a, b = canonical_entity(a, merges), canonical_entity(b, merges)
                    if a in paths and all(f.claim_id != fact.claim_id for f in paths[a]):
                        candidate = [*paths[a], fact]
                        # 同一终点保留最短、最高可信的完整证明，空间受现有事实数约束。
                        previous = found.get(b)
                        if previous is None or sum(f.candidate.confidence for f in candidate) > sum(
                            f.candidate.confidence for f in previous
                        ):
                            found[b] = candidate
            paths = found
        groups.append(paths)
    targets = (
        set.intersection(*(set(g) for g in groups))
        if operation == "intersection"
        else set.union(*(set(g) for g in groups))
    )
    result: list[list[PublishedClaim]] = []
    seen: set[str] = set()
    for target in sorted(targets):
        batch = [g[target] for g in groups if target in g]
        fresh = {f.claim_id for path in batch for f in path} - seen
        if len(seen) + len(fresh) > limit:
            continue
        result.extend(batch)
        seen.update(fresh)
    return result

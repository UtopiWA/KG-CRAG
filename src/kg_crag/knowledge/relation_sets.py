"""在已发布论断上执行有方向的关系集合操作，不用连接度推断事实。"""

from itertools import zip_longest

from kg_crag.knowledge.models import PublishedClaim, normalized, visible_name
from kg_crag.knowledge.quality import PATTERNS


def canonical_entity(key: str, merges: dict[str, str]) -> str:
    visited: set[str] = set()
    while key in merges and key not in visited:
        visited.add(key)
        key = merges[key]
    return min(visited | {key}) if key in visited else key


def anchor_entities(facts: list[PublishedClaim], merges: dict[str, str], anchor: str) -> set[str]:
    return {
        canonical_entity(key, merges)
        for fact in facts
        for entity, key in [
            (fact.candidate.subject, fact.subject_id),
            (fact.candidate.object, fact.object_id),
        ]
        if any(
            normalized(anchor) == normalized(name) or visible_name(anchor, name)
            for name in [entity.name, *entity.aliases]
        )
    }


def relation_facts(
    facts: list[PublishedClaim],
    merges: dict[str, str],
    anchors: list[str],
    relations: list[str],
    operation: str,
    direction: str,
    limit: int,
) -> list[PublishedClaim]:
    if (
        not anchors
        or not relations
        or not set(relations) <= PATTERNS.keys()
        or limit < len(anchors)
    ):
        return []

    def canonical(key: str) -> str:
        return canonical_entity(key, merges)

    groups: list[dict[str, list[PublishedClaim]]] = []
    for anchor in anchors:
        anchor_ids = anchor_entities(facts, merges, anchor)
        group: dict[str, list[PublishedClaim]] = {}
        for fact in facts:
            c = fact.candidate
            if c.relation not in relations:
                continue
            endpoints = (
                [(fact.subject_id, fact.object_id)]
                if direction == "outgoing"
                else [(fact.object_id, fact.subject_id)]
            )
            if direction == "either":
                endpoints += [(fact.subject_id, fact.object_id)]
            for key, target in endpoints:
                if canonical(key) in anchor_ids:
                    group.setdefault(canonical(target), []).append(fact)
        groups.append(group)
    targets = (
        set.intersection(*(set(g) for g in groups))
        if operation == "intersection"
        else set.union(*(set(g) for g in groups))
    )
    result: list[PublishedClaim] = []
    seen: set[str] = set()
    # 每个共同结果先收齐所有起点的证明，不能截断成只剩单侧。
    batches = (
        [[f for g in groups for f in g[key][:1]] for key in sorted(targets)]
        if operation == "intersection"
        else [[f for key in sorted(g) for f in g[key][:1]] for g in groups]
    )
    rows = (
        batches
        if operation == "intersection"
        else ([f for f in row if f is not None] for row in zip_longest(*batches))
    )
    for row in rows:
        fresh = [f for f in row if f.claim_id not in seen]
        if len(result) + len(fresh) > limit:
            break
        result.extend(fresh)
        seen.update(f.claim_id for f in fresh)
    return result

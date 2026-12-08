"""在上下文上限内保留论断依据，并避免单篇论文占满输入。"""

import json
from collections import defaultdict
from collections.abc import Sequence
from typing import TypedDict

from kg_crag.models import Evidence, EvidenceSourceType
from kg_crag.retrieval.context_windows import source_quote
from kg_crag.retrieval.tasks import balanced_evidence


def graph_quote(evidence: Evidence) -> str | None:
    quote = evidence.metadata.get("support_quote")
    if (
        evidence.source_type is EvidenceSourceType.GRAPH
        and not evidence.metadata.get("original_table")
        and isinstance(quote, str)
        and quote
    ):
        return source_quote(evidence.content, quote)
    return None


def ordered_sources(evidence: Sequence[Evidence]) -> list[Evidence]:
    result: list[Evidence] = []
    coverage: dict[str, set[str]] = defaultdict(set)
    target_order: dict[str, int] = {}

    def target(item: Evidence) -> str:
        key = "subject_id" if item.metadata.get("graph_direction") == "incoming" else "object_id"
        value = item.metadata.get(key)
        return value if isinstance(value, str) and value else item.evidence_id

    # 先估计共同目标的跨论文覆盖，避免容量裁剪把一组证明拆成不同目标的单侧片段。
    for item in evidence:
        if graph_quote(item):
            key = target(item)
            coverage[key].add(item.paper_id or item.source_id)
            target_order.setdefault(key, len(target_order))
    for anchored in (True, False):
        groups: dict[str, list[Evidence]] = defaultdict(list)
        candidates = (
            sorted(
                evidence,
                key=lambda item: (
                    -len(coverage.get(target(item), ())),
                    target_order.get(target(item), len(evidence)),
                ),
            )
            if anchored
            else evidence
        )
        for item in candidates:
            explicit = item.metadata.get("graph_operation") in {"group", "union", "intersection"}
            if bool(explicit and graph_quote(item)) == anchored:
                groups[item.paper_id or item.source_id].append(item)
        result.extend(balanced_evidence(list(groups.values()), len(evidence)))
    return result


def graph_relation(evidence: Evidence) -> dict[str, object] | None:
    if not graph_quote(evidence) or not evidence.metadata.get("object_id"):
        return None
    result: dict[str, object] = {
        key: evidence.metadata.get(key)
        for key in (
            "subject",
            "subject_id",
            "relation",
            "object",
            "object_id",
            "qualifiers",
            "graph_operation",
            "graph_direction",
        )
    }
    bindings = graph_bindings(evidence)
    if len(bindings) > 1:
        result["bindings"] = [
            {
                key: value
                for key, value in row.items()
                if key in {"subject", "subject_id", "relation", "object", "object_id", "qualifiers"}
            }
            for row in bindings
        ]
    return result


def graph_bindings(evidence: Evidence) -> list[dict[str, object]]:
    """同一原文可证明多条关系，裁剪后只保留当前正文仍能核验的项。"""
    raw = evidence.metadata.get("graph_bindings")
    if isinstance(raw, str):
        try:
            candidates = json.loads(raw)
        except ValueError:
            candidates = []
    else:
        candidates = [
            {
                key: evidence.metadata.get(key)
                for key in (
                    "subject",
                    "subject_id",
                    "relation",
                    "object",
                    "object_id",
                    "qualifiers",
                    "support_quote",
                    "claim_id",
                    "graph_operation",
                    "graph_direction",
                    "graph_group_size",
                    "graph_group_id",
                    "graph_anchor_keys",
                )
            }
        ]
    return (
        [
            row
            for row in candidates
            if isinstance(row, dict)
            and isinstance(row.get("support_quote"), str)
            and source_quote(evidence.content, row["support_quote"])
        ]
        if isinstance(candidates, list)
        else []
    )


def combine_graph_sources(previous: Evidence, current: Evidence) -> Evidence:
    bindings = graph_bindings(previous)
    for binding in graph_bindings(current):
        if binding not in bindings and source_quote(
            previous.content, str(binding["support_quote"])
        ):
            bindings.append(binding)
    return previous.model_copy(
        update={
            "metadata": {
                **previous.metadata,
                "graph_bindings": json.dumps(bindings, ensure_ascii=False),
            }
        }
    )


class _SetProof(TypedDict):
    target: object
    relation: str
    sources: set[str]
    citations: list[str]
    size: int


def graph_set_candidates(sources: Sequence[tuple[str, Evidence]]) -> list[dict[str, object]]:
    """汇总仍有全侧原文的集合候选，不把结构匹配当成语义充分。"""
    groups: dict[tuple[str, str, str], _SetProof] = {}
    for citation, evidence in sources:
        if not graph_quote(evidence):
            continue
        for binding in graph_bindings(evidence):
            size = binding.get("graph_group_size")
            group_id = binding.get("graph_group_id")
            if (
                binding.get("graph_operation") != "intersection"
                or not isinstance(size, int)
                or size < 2
                or not isinstance(group_id, str)
            ):
                continue
            incoming = binding.get("graph_direction") == "incoming"
            if binding.get("graph_direction") == "either":
                continue
            target = binding.get("subject_id" if incoming else "object_id")
            source = binding.get("object_id" if incoming else "subject_id")
            relation = binding.get("relation")
            if not all(isinstance(value, str) and value for value in (target, source, relation)):
                continue
            key = (group_id, str(relation), str(target))
            group = groups.setdefault(
                key,
                {
                    "target": binding.get("subject" if incoming else "object"),
                    "relation": str(relation),
                    "sources": set(),
                    "citations": [],
                    "size": size,
                },
            )
            # 同一查询起点的Paper/Method角色不应被算作两个独立起点。
            try:
                anchors = json.loads(str(binding.get("graph_anchor_keys", "[]")))
            except ValueError:
                anchors = []
            if isinstance(anchors, list):
                group["sources"].update(a for a in anchors if isinstance(a, str))
            if citation not in group["citations"]:
                group["citations"].append(citation)
    return [
        {"_key": key, "target": g["target"], "relation": g["relation"], "citations": g["citations"]}
        for key, g in groups.items()
        if len(g["sources"]) >= g["size"]
    ]


def graph_set_context(sources: Sequence[tuple[str, Evidence]]) -> str:
    rows = [
        {key: value for key, value in row.items() if key != "_key"}
        for row in graph_set_candidates(sources)
    ]
    return "graph_set_candidates=" + json.dumps(rows, ensure_ascii=False) + "\n" if rows else ""

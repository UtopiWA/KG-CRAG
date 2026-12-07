"""在上下文上限内保留论断依据，并避免单篇论文占满输入。"""

from collections import defaultdict
from collections.abc import Sequence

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


def graph_relation(evidence: Evidence) -> dict[str, str | int | float | bool | None] | None:
    if not graph_quote(evidence) or not evidence.metadata.get("object_id"):
        return None
    return {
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

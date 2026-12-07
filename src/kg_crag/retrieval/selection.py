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
    for anchored in (True, False):
        groups: dict[str, list[Evidence]] = defaultdict(list)
        for item in evidence:
            explicit = item.metadata.get("graph_operation") in {"group", "union", "intersection"}
            if bool(explicit and graph_quote(item)) == anchored:
                groups[item.paper_id or item.source_id].append(item)
        result.extend(balanced_evidence(list(groups.values()), len(evidence)))
    return result

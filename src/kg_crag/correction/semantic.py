"""模型判断语义支撑，程序复核真实来源和逐字原文。"""

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from kg_crag.correction.coverage import SourceVerifier, build_coverage_matrix
from kg_crag.correction.identity import stable_digest
from kg_crag.models import (
    CoverageMatrix,
    CoverageStatus,
    Evidence,
    EvidenceRequirement,
    EvidenceSourceType,
)
from kg_crag.models.domain import StrictModel
from kg_crag.models.research import SemanticAssessmentConfig
from kg_crag.providers import LLMGeneration, LLMProvider, UsageAwareLLMProvider
from kg_crag.providers.structured import json_body
from kg_crag.retrieval.context_windows import query_windows, source_quote
from kg_crag.retrieval.selection import (
    graph_quote,
    graph_relation,
    graph_set_candidates,
    ordered_sources,
)


class SemanticSupport(StrictModel):
    facet_id: str
    evidence_id: str
    quote: str | None = Field(default=None, min_length=1, max_length=6000)
    strength: float = Field(ge=0, le=1)
    reason: str = Field(min_length=1, max_length=300)
    subject_match: Literal["direct", "alias", "different", "uncertain"] = "uncertain"
    identity_quote: str | None = Field(default=None, min_length=1, max_length=300)


class GraphDecision(StrictModel):
    candidate_id: str = Field(min_length=1, max_length=20)
    facet_id: str
    supported: bool
    evidence_ids: list[str] = Field(default_factory=list, max_length=40)
    strength: float = Field(ge=0, le=1)
    reason: str = Field(min_length=1, max_length=300)


class SupportPlan(StrictModel):
    graph_decisions: list[GraphDecision] = Field(default_factory=list, max_length=100)
    gaps: dict[str, str] = Field(default_factory=dict, max_length=40)
    supports: list[SemanticSupport] = Field(default_factory=list, max_length=100)
    sufficient_facet_ids: list[str] = Field(
        default_factory=list,
        max_length=40,
        description="仅列证据已经完整覆盖、可以回答的需求ID；部分相关或仍缺关键条件时不列",
    )


def _graph_supports(
    decisions: list[GraphDecision],
    candidates: dict[str, dict[str, object]],
    visible: dict[str, Evidence],
    facet_ids: set[str],
) -> tuple[dict[tuple[str, str], SemanticSupport], int, int]:
    supports: dict[tuple[str, str], SemanticSupport] = {}
    rejected = verified_candidates = 0
    # 模型逐候选确认，程序再核对当前原文中是否仍有每个起点的证明。
    counts: dict[tuple[str, str], int] = {}
    for decision in decisions:
        key = (decision.facet_id, decision.candidate_id)
        counts[key] = counts.get(key, 0) + 1
    for decision in decisions:
        candidate = candidates.get(decision.candidate_id)
        if (
            not decision.supported
            or not candidate
            or decision.facet_id not in facet_ids
            or counts[(decision.facet_id, decision.candidate_id)] != 1
        ):
            continue
        ids = set(decision.evidence_ids)
        allowed = candidate["citations"]
        if not isinstance(allowed, list) or not ids or not ids <= set(allowed):
            rejected += 1
            continue
        verified = graph_set_candidates([(eid, visible[eid]) for eid in sorted(ids)])
        if not any(row["_key"] == candidate["_key"] for row in verified):
            rejected += 1
            continue
        verified_candidates += 1
        for eid in sorted(ids):
            supports.setdefault(
                (decision.facet_id, eid),
                SemanticSupport(
                    facet_id=decision.facet_id,
                    evidence_id=eid,
                    strength=decision.strength,
                    reason=decision.reason,
                    subject_match="direct",
                ),
            )
    return supports, rejected, verified_candidates


@dataclass(frozen=True)
class SemanticAssessment:
    matrix: CoverageMatrix
    details: dict[str, object]


class SemanticEvidenceAssessor:
    def __init__(
        self, provider: LLMProvider, config: SemanticAssessmentConfig, prompt: str
    ) -> None:
        self.provider, self.config, self.prompt = provider, config, prompt

    async def assess(
        self,
        question: str,
        facets: list[EvidenceRequirement],
        evidence: list[Evidence],
        *,
        verifier: SourceVerifier | None = None,
        external: bool = False,
    ) -> SemanticAssessment:
        started = time.monotonic()

        class ExternalVerifier:
            def verify(self, item: Evidence) -> tuple[bool, str | None]:
                valid = (
                    item.external
                    and item.source_type is EvidenceSourceType.WEB
                    and item.location.url is not None
                )
                return valid, None if valid else "external_source_invalid"

        base = build_coverage_matrix(
            facets,
            evidence,
            rule_version="semantic-support-v8",
            verifier=ExternalVerifier() if external else verifier,
        )
        valid_ids = {
            entry.evidence_id
            for entry in base.entries
            if entry.status
            not in {
                CoverageStatus.INVALID_SOURCE,
                CoverageStatus.EXTERNAL_EXCLUDED,
            }
        }
        sources = ordered_sources([item for item in evidence if item.evidence_id in valid_ids])[
            : self.config.max_sources
        ]
        payload: dict[str, Any] = {
            "question": question,
            "requirements": [
                {"facet_id": f.facet_id, "description": f.description, "required": f.required}
                for f in facets
            ],
            "evidence": [
                {
                    "evidence_id": e.evidence_id,
                    "title": e.metadata.get("title"),
                    "url": str(e.location.url) if e.location.url else None,
                    "external": e.external,
                    "graph_relation": graph_relation(e),
                    "text": query_windows(
                        e.content, question, self.config.source_window_chars, anchor=graph_quote(e)
                    ),
                }
                for e in sources
            ],
        }
        system = self.prompt + "\nJSON Schema:\n" + json.dumps(SupportPlan.model_json_schema())
        source_objects = {e.evidence_id: e for e in sources}

        def prepare_candidates() -> tuple[dict[str, dict[str, object]], dict[str, Evidence]]:
            visible = {
                row["evidence_id"]: source_objects[row["evidence_id"]].model_copy(
                    update={"content": row["text"]}
                )
                for row in payload["evidence"]
            }
            candidates = {
                f"g{i}": row for i, row in enumerate(graph_set_candidates(list(visible.items())), 1)
            }
            payload["graph_candidates"] = [
                {
                    "candidate_id": key,
                    "target": row["target"],
                    "relation": row["relation"],
                    "evidence_ids": row["citations"],
                }
                for key, row in candidates.items()
            ]
            return candidates, visible

        candidates, visible = prepare_candidates()
        serialized = json.dumps(payload, ensure_ascii=False)
        while len(serialized) + len(system) > self.config.max_input_chars and payload["evidence"]:
            payload["evidence"].pop()
            candidates, visible = prepare_candidates()
            serialized = json.dumps(payload, ensure_ascii=False)
        calls, input_count, output_count, estimated = 0, 0, 0, False
        status, rejected = "input_limit" if sources and not payload["evidence"] else "no_sources", 0
        supports: dict[tuple[str, str], SemanticSupport] = {}
        sufficient_ids: set[str] = set()
        gaps: dict[str, str] = {}
        verified_candidates = 0
        if (
            facets
            and payload["evidence"]
            and len(serialized) + len(system) <= self.config.max_input_chars
        ):
            calls, input_count, output_count, estimated = (
                1,
                max(1, (len(serialized + system) + 2) // 3),
                self.config.max_output_tokens,
                True,
            )
            try:
                async with asyncio.timeout(self.config.timeout_seconds):
                    if isinstance(self.provider, UsageAwareLLMProvider):
                        generation = await self.provider.generate_with_usage(
                            serialized, system_prompt=system, temperature=0
                        )
                    else:
                        generation = LLMGeneration(
                            content=await self.provider.generate(
                                serialized, system_prompt=system, temperature=0
                            )
                        )
                input_count = (
                    generation.input_tokens if generation.input_tokens is not None else input_count
                )
                output_count = (
                    generation.output_tokens
                    if generation.output_tokens is not None
                    else (len(generation.content) + 2) // 3
                )
                estimated = not generation.has_actual_usage
                plan = SupportPlan.model_validate_json(json_body(generation.content))
                by_id = {e["evidence_id"]: e["text"] for e in payload["evidence"]}
                facet_ids = {f.facet_id for f in facets}
                sufficient_ids = set(plan.sufficient_facet_ids) & facet_ids
                gaps = {k: v[:300] for k, v in plan.gaps.items() if k in facet_ids}
                for item in plan.supports:
                    if (
                        item.facet_id not in facet_ids
                        or item.evidence_id not in by_id
                        or item.subject_match not in {"direct", "alias"}
                        or (
                            item.subject_match == "alias"
                            and (
                                not item.identity_quote
                                or source_quote(by_id[item.evidence_id], item.identity_quote)
                                is None
                            )
                        )
                        or (
                            item.quote is not None
                            and source_quote(by_id[item.evidence_id], item.quote) is None
                        )
                    ):
                        rejected += 1
                        continue
                    supports[(item.facet_id, item.evidence_id)] = item
                extra, graph_rejected, verified_candidates = _graph_supports(
                    plan.graph_decisions, candidates, visible, facet_ids
                )
                rejected += graph_rejected
                for key, item in extra.items():
                    supports.setdefault(key, item)
                status = "model"
            except Exception:
                status = "unavailable"
        entries = []
        for entry in base.entries:
            if entry.status in {CoverageStatus.INVALID_SOURCE, CoverageStatus.EXTERNAL_EXCLUDED}:
                entries.append(entry)
                continue
            partial = supports.get((entry.facet_id, entry.evidence_id))
            support = partial if entry.facet_id in sufficient_ids else None
            entries.append(
                entry.model_copy(
                    update={
                        "status": CoverageStatus.MATCHED
                        if support
                        else CoverageStatus.REVIEW_REQUIRED
                        if partial
                        else CoverageStatus.NOT_MATCHED,
                        "matched": support is not None,
                        "support_strength": partial.strength if partial else None,
                        "basis": ["semantic_model", "verified_input_source"]
                        if support
                        else ["semantic_partial"]
                        if partial
                        else ["semantic_gap"]
                        if entry.facet_id in gaps
                        else [],
                        "reason": support.reason
                        if support
                        else gaps.get(
                            entry.facet_id,
                            partial.reason if partial else "semantic_" + status + "_unsupported",
                        ),
                        "conflict": False,
                    }
                )
            )
        matrix = CoverageMatrix(
            matrix_id="matrix-"
            + stable_digest([entry.model_dump(mode="json") for entry in entries])[:16],
            rule_version="semantic-support-v7",
            facet_ids=base.facet_ids,
            evidence_ids=base.evidence_ids,
            entries=entries,
        )
        return SemanticAssessment(
            matrix,
            {
                "stage": "evidence_assessment",
                "assessment_status": status,
                "model_calls": calls,
                "input_count": input_count,
                "output_count": output_count,
                "usage_estimated": estimated,
                "rejected": rejected,
                "graph_candidates": len(candidates),
                "verified_graph_candidates": verified_candidates,
                "duration_ms": int((time.monotonic() - started) * 1000),
            },
        )

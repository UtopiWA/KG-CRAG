"""回答上下文、稳定引用编号与结构化候选解析。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import ConfigDict, Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from kg_crag.answering.config import AnswerGenerationConfig
from kg_crag.answering.packing import pack_source_text
from kg_crag.correction.identity import stable_digest
from kg_crag.models import (
    ClaimType,
    CoverageMatrix,
    Evidence,
    EvidenceRequirement,
    ExternalFacetCoverage,
    GroundedAnswerCandidate,
    GroundedCitation,
    GroundedClaim,
    TraceEvent,
)
from kg_crag.models.domain import StrictModel
from kg_crag.retrieval.context_windows import query_windows
from kg_crag.retrieval.selection import graph_quote, graph_relation, graph_set_context

_LIST_ITEM = re.compile(r"^(?:[-*•]\s+|\d+(?:\.(?!\d)|[)、]))")


class _GeneratedClaim(StrictModel):
    # Schema与最终GroundedClaim使用同一来源约束；uncertain仍允许空绑定。
    model_config = ConfigDict(
        json_schema_extra={
            "anyOf": [
                {"properties": {"claim_type": {"const": "uncertain"}}, "required": ["claim_type"]},
                {
                    "properties": {
                        "citation_ids": {"minItems": 1},
                        "facet_ids": {"minItems": 1},
                    },
                    "required": ["citation_ids", "facet_ids"],
                },
            ]
        }
    )

    text: str = Field(min_length=1, max_length=3000)
    claim_type: ClaimType = ClaimType.FACT
    citation_ids: list[str] = Field(default_factory=list, max_length=8)
    facet_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def supported_claim_has_bindings(self) -> _GeneratedClaim:
        if self.claim_type is not ClaimType.UNCERTAIN:
            if not self.citation_ids:
                raise PydanticCustomError("missing_citation_binding", "citation binding required")
            if not self.facet_ids:
                raise PydanticCustomError("missing_facet_binding", "facet binding required")
        return self


class _GeneratedAnswer(StrictModel):
    claims: list[_GeneratedClaim] = Field(min_length=1, max_length=100)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


def generated_answer_schema() -> str:
    return json.dumps(_GeneratedAnswer.model_json_schema(), ensure_ascii=False)


class AnswerResponseFailure(StrEnum):
    """可安全写入 Trace 的回答响应失败分类。"""

    RESPONSE_TOO_LARGE = "response_too_large"
    INVALID_JSON = "invalid_json"
    INVALID_SCHEMA = "invalid_schema"
    TOO_MANY_CLAIMS = "too_many_claims"
    DUPLICATE_IDENTIFIER = "duplicate_identifier"
    UNKNOWN_CITATION = "unknown_citation"
    UNKNOWN_FACET = "unknown_facet"
    UNSUPPORTED_FACET_BINDING = "unsupported_facet_binding"


class AnswerResponseError(ValueError):
    """保留有限失败类别，但不携带模型原文。"""

    def __init__(self, category: AnswerResponseFailure, schema_errors: str = "") -> None:
        self.category = category
        self.schema_errors = schema_errors
        messages = {
            AnswerResponseFailure.RESPONSE_TOO_LARGE: "answer response exceeds size limit",
            AnswerResponseFailure.INVALID_JSON: "answer response is not valid JSON",
            AnswerResponseFailure.INVALID_SCHEMA: "answer response has invalid schema",
            AnswerResponseFailure.TOO_MANY_CLAIMS: "answer contains too many claims",
            AnswerResponseFailure.DUPLICATE_IDENTIFIER: "answer identifiers must be unique",
            AnswerResponseFailure.UNKNOWN_CITATION: "answer contains an unknown citation",
            AnswerResponseFailure.UNKNOWN_FACET: "answer contains an unknown facet",
            AnswerResponseFailure.UNSUPPORTED_FACET_BINDING: (
                "claim facet is not supported by its cited Evidence"
            ),
        }
        super().__init__(messages[category])


def generation_failure_category(trace: list[TraceEvent]) -> str | None:
    allowed = {item.value for item in AnswerResponseFailure} | {
        "provider_request",
        "internal_validation",
    }
    for event in reversed(trace):
        if event.event == "answer_generation_failed":
            category = event.details.get("failure_category")
            return category if isinstance(category, str) and category in allowed else None
    return None


@dataclass(frozen=True)
class BoundEvidence:
    citation_id: str
    evidence: Evidence
    facet_ids: tuple[str, ...]
    rendered_content: str


def _facet_bindings(
    evidence_id: str,
    internal_matrix: CoverageMatrix | None,
    external_coverage: list[ExternalFacetCoverage],
) -> tuple[str, ...]:
    internal = (
        {
            item.facet_id
            for item in internal_matrix.entries
            if item.evidence_id == evidence_id and item.matched and not item.conflict
        }
        if internal_matrix is not None
        else set()
    )
    external = {
        item.facet_id
        for item in external_coverage
        if item.evidence_id == evidence_id and item.matched
    }
    return tuple(sorted(internal | external))


def build_answer_context(
    evidence: list[Evidence],
    *,
    internal_matrix: CoverageMatrix | None,
    external_coverage: list[ExternalFacetCoverage],
    config: AnswerGenerationConfig,
    citation_ids: set[str] | None = None,
    max_chars: int | None = None,
) -> tuple[str, list[BoundEvidence]]:
    """在总字符上限内选择 Evidence，并可按原编号只保留已引用条目。

    Web 搜索会返回可读但不一定回答当前 facet 的候选。只有建立覆盖绑定的
    外部证据才能交给生成模型，避免把可访问性误当语义支撑。
    """

    blocks: list[str] = []
    selected: list[BoundEvidence] = []
    seen_paragraphs: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    used = 0
    context_limit = (
        config.max_context_chars if max_chars is None else min(config.max_context_chars, max_chars)
    )
    matched_external_ids = {item.evidence_id for item in external_coverage if item.matched}
    eligible = [
        item for item in evidence if not item.external or item.evidence_id in matched_external_ids
    ]
    for index, item in enumerate(eligible[: config.max_selected_evidence], start=1):
        citation_id = f"E{index}"
        if citation_ids is not None and citation_id not in citation_ids:
            continue
        facets = _facet_bindings(item.evidence_id, internal_matrix, external_coverage)
        location = str(item.location.url) if item.external else item.paper_id or item.source_id
        title = " ".join(str(item.metadata.get("title", "")).split())[:300]
        title_field = f" title={json.dumps(title, ensure_ascii=False)}" if title else ""
        section = json.dumps(item.location.section or "", ensure_ascii=False)
        header = (
            f"[{citation_id}] source={location} external={str(item.external).lower()} "
            f"facets={','.join(facets) or 'none'}{title_field} "
            f"section={section} page={item.location.page}\n"
        )
        relation = graph_relation(item)
        if relation:
            header += "graph_relation=" + json.dumps(relation, ensure_ascii=False) + "\n"
        remaining = context_limit - used - len(header)
        if remaining <= 0:
            break
        limit = min(config.max_chars_per_evidence, remaining)
        content = (
            query_windows(item.content, "", limit, anchor=graph_quote(item))
            if graph_quote(item)
            else pack_source_text(item.content, limit)
        )
        seen = seen_paragraphs.setdefault((location, facets), set())
        paragraphs = [p for p in content.split("\n\n") if p not in seen]
        content = "\n\n".join(paragraphs)
        if not content:
            continue
        seen.update(paragraphs)
        block = header + content
        blocks.append(block)
        selected.append(BoundEvidence(citation_id, item.model_copy(deep=True), facets, content))
        used += len(block) + 2
        if used >= context_limit:
            break
    context = "\n\n".join(blocks)
    summary = graph_set_context(
        [
            (b.citation_id, b.evidence.model_copy(update={"content": b.rendered_content}))
            for b in selected
        ]
    )
    if len(summary) + len(context) <= context_limit:
        context = summary + context
    return context, selected


def _citation(binding: BoundEvidence) -> GroundedCitation:
    item = binding.evidence
    raw_excerpt = item.metadata.get("citation_excerpt")
    excerpt = " ".join(
        (raw_excerpt if isinstance(raw_excerpt, str) else binding.rendered_content).split()
    )
    if len(excerpt) > 180:
        excerpt = excerpt[:179].rstrip() + "…"
    return GroundedCitation(
        citation_id=binding.citation_id,
        evidence_id=item.evidence_id,
        source_id=item.source_id,
        source_type=item.source_type,
        external=item.external,
        excerpt=excerpt if not item.external else None,
        highlight_text=(
            str(item.metadata.get("highlight_text") or raw_excerpt or binding.rendered_content)[
                :8000
            ]
            or None
        )
        if not item.external
        else None,
        paper_id=item.paper_id,
        section=item.location.section,
        page=item.location.page,
        url=item.location.url,
    )


def _claim_id(payload: dict[str, Any]) -> str:
    return "claim-" + stable_digest(payload)[:16]


def claim_separator(
    previous_text: str, previous_facets: list[str], text: str, facets: list[str]
) -> str:
    if _LIST_ITEM.match(text) and _LIST_ITEM.match(previous_text):
        return "\n"
    # facet 是支撑约束，不是排版边界；单主题也可包含多个解释段落。
    return "\n\n"


def render_answer_claims(claims: list[GroundedClaim]) -> str:
    """按结论主题组织正文，同时将原引用留在各自支持的句子后。"""

    parts: list[str] = []
    previous: GroundedClaim | None = None
    for claim in claims:
        if previous is not None:
            parts.append(
                claim_separator(previous.text, previous.facet_ids, claim.text, claim.facet_ids)
            )
        citations = " ".join(f"[{value}]" for value in claim.citation_ids)
        # 多行块可能以公式、表格或围栏结束；引用独立成段，不能污染其语法。
        separator = "\n\n" if "\n" in claim.text else " "
        parts.append(f"{claim.text}{separator}{citations}".rstrip())
        previous = claim
    return "".join(parts)


def parse_grounded_answer(
    raw: str,
    bindings: list[BoundEvidence],
    facets: list[EvidenceRequirement],
    *,
    config: AnswerGenerationConfig,
) -> GroundedAnswerCandidate:
    """拒绝上下文外引用及 Evidence 不支持的 facet 绑定。"""

    if len(raw) > config.max_response_chars:
        raise AnswerResponseError(AnswerResponseFailure.RESPONSE_TOO_LARGE)
    normalized = raw.strip()
    # 只容忍单层 Markdown JSON 围栏，围栏内仍执行完整 Schema 与绑定校验。
    if normalized.startswith("```") and normalized.endswith("```"):
        first_newline = normalized.find("\n")
        if first_newline > 0:
            language = normalized[3:first_newline].strip().casefold()
            if language in {"", "json"}:
                normalized = normalized[first_newline + 1 : -3].strip()
    try:
        decoded = json.loads(normalized)
    except json.JSONDecodeError as error:
        raise AnswerResponseError(AnswerResponseFailure.INVALID_JSON) from error
    try:
        payload = _GeneratedAnswer.model_validate(decoded)
    except ValidationError as error:
        # 不保留 input/msg，避免模型正文或额外私密字段进入日志。
        details = ";".join(
            "/".join(str(part) for part in item["loc"]) + ":" + item["type"]
            for item in error.errors(include_input=False)[:8]
        )[:800]
        raise AnswerResponseError(AnswerResponseFailure.INVALID_SCHEMA, details) from error
    if len(payload.claims) > config.max_claims:
        raise AnswerResponseError(AnswerResponseFailure.TOO_MANY_CLAIMS)
    by_id = {item.citation_id: item for item in bindings}
    known_facets = {item.facet_id for item in facets}
    claims: list[GroundedClaim] = []
    claim_ids: set[str] = set()
    used_citations: list[str] = []
    for item in payload.claims:
        citation_ids = list(dict.fromkeys(item.citation_ids))
        facet_ids = list(dict.fromkeys(item.facet_ids))
        if citation_ids != item.citation_ids or facet_ids != item.facet_ids:
            raise AnswerResponseError(AnswerResponseFailure.DUPLICATE_IDENTIFIER)
        if set(citation_ids) - set(by_id):
            raise AnswerResponseError(AnswerResponseFailure.UNKNOWN_CITATION)
        if set(facet_ids) - known_facets:
            raise AnswerResponseError(AnswerResponseFailure.UNKNOWN_FACET)
        supported_facets = {
            facet_id for citation_id in citation_ids for facet_id in by_id[citation_id].facet_ids
        }
        if item.claim_type is not ClaimType.UNCERTAIN and not set(facet_ids) <= supported_facets:
            raise AnswerResponseError(AnswerResponseFailure.UNSUPPORTED_FACET_BINDING)
        claim_payload = {
            "text": item.text.strip(),
            "claim_type": item.claim_type.value,
            "citation_ids": citation_ids,
            "facet_ids": facet_ids,
        }
        claim_id = _claim_id(claim_payload)
        if claim_id in claim_ids:
            raise AnswerResponseError(AnswerResponseFailure.DUPLICATE_IDENTIFIER)
        claim_ids.add(claim_id)
        try:
            claims.append(GroundedClaim(claim_id=claim_id, **claim_payload))
        except ValidationError as error:
            raise AnswerResponseError(AnswerResponseFailure.INVALID_SCHEMA) from error
        used_citations.extend(value for value in citation_ids if value not in used_citations)
    citations = [_citation(by_id[item]) for item in used_citations]
    return GroundedAnswerCandidate(
        answer=render_answer_claims(claims),
        claims=claims,
        citations=citations,
        confidence=payload.confidence,
    )

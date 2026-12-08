"""独立于问答模型的科研图契约与来源验证。"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Literal

import yaml  # type: ignore[import-untyped]
from pydantic import Field, ValidationError, field_validator

from kg_crag.knowledge.source_matching import source_span
from kg_crag.models.domain import StrictModel

Kind = Literal[
    "Paper",
    "Author",
    "Method",
    "Model",
    "Dataset",
    "Task",
    "Metric",
    "Component",
    "Benchmark",
    "Experiment",
    "Result",
    "Limitation",
    "Property",
]
Relation = Literal[
    "PROPOSES",
    "USES_MODEL",
    "USES_COMPONENT",
    "EVALUATED_ON",
    "ADDRESSES_TASK",
    "REPORTS_RESULT",
    "HAS_LIMITATION",
    "HAS_PROPERTY",
    "EXTENDS",
    "COMPARES_WITH",
    "CITES",
]


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def visible_name(name: str, source: str) -> bool:
    def folded(value: str) -> str:
        return re.sub(r"\s*([/-])\s*", r"\1", normalized(value))

    needle = folded(name)
    return bool(
        needle
        and re.search(r"(?<![a-z0-9_-])" + re.escape(needle) + r"(?![a-z0-9_-])", folded(source))
    )


def stable_id(prefix: str, *parts: object) -> str:
    value = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()
    return prefix + ":" + hashlib.sha256(value).hexdigest()


class GraphQueryWeights(StrictModel):
    unverified: float = Field(default=0.8, gt=0, le=1)
    window_edge: float = Field(default=0.6, gt=0, le=1)
    lexical_seed: float = Field(default=0.2, gt=0, le=10)
    entity_seed: float = Field(default=2, gt=0, le=10)
    passage_seed: float = Field(default=1, gt=0, le=10)
    metadata_edge: float = Field(default=0.4, gt=0, le=1)


class KnowledgeConfig(StrictModel):
    schema_version: str = "research-graph-v2"
    database: str = "data/workbench/knowledge-v2.sqlite3"
    prompt_root: str = "prompts"
    campaign_limit: int = Field(default=2_000_000, ge=1000, le=2_000_000)
    target_tokens: int = Field(default=1_800_000, ge=1000, le=2_000_000)
    max_papers: int = Field(default=50, ge=1, le=50)
    core_papers: int = Field(default=10, ge=0, le=10)
    regular_windows: int = Field(default=10, ge=1, le=26)
    core_windows: int = Field(default=18, ge=1, le=32)
    max_windows: int = Field(default=1000, ge=1, le=1200)
    window_chars: int = Field(default=3400, ge=500, le=8000)
    max_window_chunks: int = Field(default=3, ge=1, le=5)
    min_chunk_chars: int = Field(default=150, ge=1, le=1000)
    min_sentence_words: int = Field(default=3, ge=3, le=30)
    max_output_tokens: int = Field(default=1800, ge=256, le=4000)
    max_attempts: int = Field(default=2, ge=1, le=3)
    timeout_seconds: float = Field(default=90, gt=0, le=120)
    batch_calls: int = Field(default=50, ge=1, le=100)
    chars_per_token: float = Field(default=2.5, ge=1, le=4)
    review_fraction: float = Field(default=0.15, ge=0, le=1)
    min_confidence: float = Field(default=0.75, ge=0, le=1)
    max_facts_per_window: int = Field(default=12, ge=1, le=24)
    max_alias_candidates: int = Field(default=30, ge=1, le=100)
    alias_similarity: float = Field(default=0.7, ge=0, le=1)
    duplicate_similarity: float = Field(default=0.85, ge=0, le=1)
    ppr_iterations: int = Field(default=30, ge=1, le=100)
    ppr_restart: float = Field(default=0.2, gt=0, lt=1)
    max_query_facts: int = Field(default=5000, ge=1, le=20000)
    max_query_evidence: int = Field(default=12, ge=1, le=30)
    max_query_seeds: int = Field(default=20, ge=1, le=50)
    query_weights: GraphQueryWeights = Field(default_factory=GraphQueryWeights)
    query_stop_words: list[str] = Field(
        default_factory=lambda: [
            "what",
            "is",
            "are",
            "the",
            "a",
            "an",
            "of",
            "to",
            "in",
            "on",
            "for",
            "and",
            "or",
            "how",
            "does",
            "do",
            "this",
            "that",
            "which",
            "with",
            "from",
            "about",
        ],
        max_length=200,
    )

    @field_validator("database", "prompt_root")
    @classmethod
    def contained(cls, value: str) -> str:
        if Path(value).is_absolute() or ".." in Path(value).parts:
            raise ValueError("knowledge paths must be contained")
        return value


def load_knowledge_config(path: Path) -> KnowledgeConfig:
    return KnowledgeConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class EntityMention(StrictModel):
    name: str = Field(min_length=1, max_length=300)
    kind: Kind
    aliases: list[str] = Field(default_factory=list, max_length=12)
    external_id: str | None = Field(default=None, max_length=300)
    referent: (
        Literal["instance", "concept", "local_component", "statement", "unspecified"] | None
    ) = None


def entity_has_identity(entity: EntityMention) -> bool:
    """陈述节点不能只有量值；带数字的科学名称仍由语义复核判断。"""
    if entity.referent in {"concept", "unspecified"} and entity.kind in {
        "Model",
        "Method",
        "Benchmark",
        "Dataset",
    }:
        return False
    name = "".join(normalized(entity.name).split())
    if not any(character.isalnum() for character in name):
        return False
    number = r"[+\u2212-]?(?:\d+(?:[.,]\d+)*|[.,]\d+)(?:e[+\u2212-]?\d+)?"
    unit = (
        r"(?:%|‰|(?:n|μ|u|m)?s|sec(?:onds)?|min(?:utes)?|hours?|hz|khz|mhz|ghz|"
        r"[kmgt]?i?b|[kmgt]?flops|tokens?|parameters?|params?)?"
    )
    quantity = r"[~≈<>≤≥]?\(?" + number + r"(?:[\u00d7*]" + number + r"(?:\^\d+)?)?\)?" + unit
    quantities = quantity + r"(?:(?:±|[-\u2013—/:,;]|and|or|to|至|到|和|、)" + quantity + r")*"
    measurement = name.strip("()[]{}").rstrip(".,;:。")
    if re.fullmatch(quantities, measurement) is None:
        return True
    # 整数可能是来源中定义的任务/数据集编号；陈述节点则必须自带上下文。
    return entity.kind not in {"Result", "Property", "Limitation"} and name.isdecimal()


class CandidateClaim(StrictModel):
    subject: EntityMention
    relation: Relation
    object: EntityMention
    quote: str = Field(min_length=12, max_length=1600)
    qualifiers: dict[str, str] = Field(default_factory=dict, max_length=16)
    confidence: float = Field(ge=0, le=1)


class ClaimResponse(StrictModel):
    claims: list[CandidateClaim] = Field(default_factory=list, max_length=24)


def parse_claim_response(payload: dict[str, object]) -> ClaimResponse:
    def scalar_qualifiers(value: object) -> object:
        if not isinstance(value, dict):
            return value
        # 只做无损表示转换，不从嵌套结构猜测事实。
        return {
            k: json.dumps(v, ensure_ascii=False, allow_nan=False)
            if isinstance(v, int | float | bool)
            else v
            for k, v in value.items()
        }

    claims = payload.get("claims")
    if not isinstance(claims, list) or len(claims) > 24:
        raise ValueError("claims must be an explicit bounded list")
    compact = "entities" in payload
    index: dict[str, EntityMention] = {}
    if compact:
        entities = payload["entities"]
        if not isinstance(entities, list) or len(entities) > 512:
            raise ValueError("invalid compact graph entities")
        ambiguous: set[str] = set()
        for item in entities:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            identifier = item["id"]
            try:
                entity = EntityMention.model_validate(
                    {key: value for key, value in item.items() if key != "id"}
                )
            except ValidationError:
                ambiguous.add(identifier)
                continue
            if identifier in index and index[identifier] != entity:
                ambiguous.add(identifier)
            index[identifier] = entity
        # 同一ID出现冲突定义时拒绝所有引用，不按返回顺序猜测身份。
        for identifier in ambiguous:
            index.pop(identifier, None)
    expanded = []
    for item in claims:
        if not isinstance(item, dict):
            continue
        candidate = item
        if compact:
            subject = index.get(str(item.get("s")))
            target = index.get(str(item.get("o")))
            if subject is None or target is None:
                continue
            candidate = {
                "subject": subject,
                "object": target,
                "relation": item.get("r"),
                "quote": item.get("q"),
                "qualifiers": item.get("c", {}),
                "confidence": item.get("p", 0),
            }
        try:
            expanded.append(
                CandidateClaim.model_validate(
                    {**candidate, "qualifiers": scalar_qualifiers(candidate.get("qualifiers", {}))}
                )
            )
        except (ValueError, TypeError):
            continue
    # 明确的空列表是合法无事实；全坏响应不能成为可复用的空结果。
    if claims and not expanded:
        raise ValueError("nonempty extraction contains no valid candidates")
    return ClaimResponse(claims=expanded)


class KnowledgeWindow(StrictModel):
    window_id: str
    paper_id: str
    processing_version: str
    title: str
    section: str
    chunk_ids: list[str]
    chunk_hashes: list[str]
    pages: list[int]
    chunk_pages: list[int | None] = Field(default_factory=list)
    chunk_ends: list[int] = Field(default_factory=list)
    text: str


def window_page(window: KnowledgeWindow, quote: str) -> int | None:
    span = source_span(window.text, quote)
    if span is not None and len(window.chunk_pages) == len(window.chunk_ends):
        position = len(normalized(window.text[: span[0]]))
        for end, page in zip(window.chunk_ends, window.chunk_pages, strict=True):
            if position < end and page is not None:
                return page
    return window.pages[0] if window.pages else None


class PublishedClaim(StrictModel):
    claim_id: str
    paper_id: str
    processing_version: str
    window_id: str
    subject_id: str
    object_id: str
    candidate: CandidateClaim
    chunk_ids: list[str]
    model: str
    recipe: str
    verified: bool = False


def entity_identity(entity: EntityMention, paper_id: str) -> str:
    # 方法/组件先按论文隔离，跨论文合并必须另有可审计依据。
    scope = (
        paper_id
        if entity.kind in {"Method", "Component", "Experiment", "Result", "Limitation", "Property"}
        else ""
    )
    return stable_id("entity", entity.kind, normalized(entity.external_id or entity.name), scope)


def materialize(
    window: KnowledgeWindow,
    response: ClaimResponse,
    *,
    model: str,
    recipe: str,
    min_confidence: float,
    diagnostics: dict[str, int] | None = None,
) -> tuple[list[PublishedClaim], int]:
    accepted = []
    rejected = 0
    for item in response.claims:
        reason = ""
        span = source_span(window.text, item.quote)
        if span is None:
            reason = "quote_rejected"
        elif item.confidence < min_confidence:
            reason = "confidence_rejected"
        elif any(
            not entity_has_identity(e)
            or not visible_name(e.name, window.text + " " + window.title)
            or (e.external_id is not None and not visible_name(e.external_id, window.text))
            or any(not visible_name(alias, window.text + " " + window.title) for alias in e.aliases)
            for e in [item.subject, item.object]
        ):
            reason = "entity_rejected"
        if reason:
            rejected += 1
            if diagnostics is not None:
                diagnostics[reason] = diagnostics.get(reason, 0) + 1
            continue
        assert span is not None
        # 回填真实来源，不把模型排版作为持久事实或PDF定位文本。
        try:
            item = CandidateClaim.model_validate(
                {**item.model_dump(), "quote": window.text[span[0] : span[1]]}
            )
        except ValidationError:
            rejected += 1
            if diagnostics is not None:
                diagnostics["quote_rejected"] = diagnostics.get("quote_rejected", 0) + 1
            continue
        subject = entity_identity(item.subject, window.paper_id)
        target = entity_identity(item.object, window.paper_id)
        if subject == target:
            rejected += 1
            if diagnostics is not None:
                diagnostics["self_rejected"] = diagnostics.get("self_rejected", 0) + 1
            continue
        identifier = stable_id(
            "claim",
            window.window_id,
            subject,
            item.relation,
            target,
            item.qualifiers,
            normalized(item.quote),
        )
        accepted.append(
            PublishedClaim(
                claim_id=identifier,
                paper_id=window.paper_id,
                processing_version=window.processing_version,
                window_id=window.window_id,
                subject_id=subject,
                object_id=target,
                candidate=item,
                chunk_ids=window.chunk_ids,
                model=model,
                recipe=recipe,
            )
        )
    return accepted, rejected


def words(text: str) -> set[str]:
    return set(re.findall(r"[\w-]{2,}", normalized(text)))

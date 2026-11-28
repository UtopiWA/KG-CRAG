"""按渠道和证据缺口生成有界查询，费用统一记入内部预算。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence

from pydantic import Field, field_validator

from kg_crag.correction.budget import BudgetManager
from kg_crag.models import BudgetUsage, Evidence, EvidenceRequirement
from kg_crag.models.domain import StrictModel
from kg_crag.providers import LLMProvider, UsageAwareLLMProvider
from kg_crag.providers.structured import json_body


class QueryPlanningConfig(StrictModel):
    enabled: bool = True
    prompt_path: str = "prompts/retrieval-query-v5.txt"
    max_query_chars: int = Field(default=600, ge=100, le=1000)
    max_input_chars: int = Field(default=6000, ge=2000, le=8000)
    max_output_tokens: int = Field(default=768, ge=256, le=1000)
    timeout_seconds: float = Field(default=12, gt=0, le=30)

    @field_validator("prompt_path")
    @classmethod
    def prompt_stays_in_repository(cls, value: str) -> str:
        from pathlib import PurePath

        path = PurePath(value)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("query prompt must stay inside the repository")
        return path.as_posix()


class RetrievalQueries(StrictModel):
    dense: str = Field(min_length=1, max_length=2000)
    sparse: str = Field(min_length=1, max_length=2000)
    web: str = Field(min_length=1, max_length=2000)
    graph_entities: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("graph_entities")
    @classmethod
    def bounded_entities(cls, values: list[str]) -> list[str]:
        cleaned = [" ".join(value.split()) for value in values]
        if any(not value or len(value) > 100 for value in cleaned):
            raise ValueError("graph entities must contain 1 to 100 characters")
        return list(dict.fromkeys(cleaned))

    @field_validator("dense", "sparse", "web")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("empty retrieval query")
        return normalized


def normalized_query(value: str) -> str:
    return " ".join(value.split()).casefold()


def query_is_grounded(query: str, question: str, evidence_text: str) -> bool:
    """阻断无来源的新专名、数字及括号答案；中性翻译仍由版本化 Prompt 约束。"""
    source = normalized_query(question + " " + evidence_text)
    specifics = re.findall(r"\b(?:[A-Z][A-Z0-9-]{1,}|[A-Za-z]*[0-9][A-Za-z0-9_.-]*)\b", query)
    if any(normalized_query(term) not in source for term in specifics):
        return False
    for group in re.findall(r"[\uff08(]([^\uff09)]+)[\uff09)]", query):
        if normalized_query(group) not in source:
            return False
    return True


class QueryPlanner:
    def __init__(self, llm: LLMProvider, config: QueryPlanningConfig, system_prompt: str) -> None:
        self.llm = llm
        self.config = config
        self.system_prompt = (
            system_prompt
            + "\nJSON Schema:\n"
            + json.dumps(RetrievalQueries.model_json_schema(), ensure_ascii=False)
        )

    async def plan(
        self,
        question: str,
        manager: BudgetManager,
        *,
        facets: Sequence[EvidenceRequirement] = (),
        evidence: Sequence[Evidence] = (),
        previous: Sequence[str] = (),
        gap_reasons: Sequence[str] = (),
    ) -> tuple[RetrievalQueries, str]:
        # 原问题完整保留，附加反馈只占剩余空间，避免长证据挤掉用户约束。
        focus = " ".join(dict.fromkeys(facet.description for facet in facets))
        if normalized_query(focus) in normalized_query(question):
            focus = ""
        # 降级时完整保留原问题，剩余空间用于缺口词，避免截掉末尾的否定或条件。
        remaining = max(0, 2000 - len(question) - 1)
        fallback = (question + " " + focus[:remaining]).strip()
        default = RetrievalQueries(dense=fallback, sparse=fallback, web=fallback)
        feedback: dict[str, list[str] | list[dict[str, str]]] = {
            "missing_requirements": [{"description": f.description} for f in facets],
            "retrieved_excerpts": [e.content[:300] for e in evidence[:6]],
            "previous_queries": list(previous)[-8:],
            "gap_reasons": list(gap_reasons)[:12],
        }
        payload = json.dumps({"question": question, "feedback": feedback}, ensure_ascii=False)
        # 超限优先缩减反馈条数，各保留一个缺口、原文和历史查询，避免补查丢失原因。
        while len(payload) > self.config.max_input_chars:
            trimmed = False
            for key in (
                "retrieved_excerpts",
                "previous_queries",
                "missing_requirements",
                "gap_reasons",
            ):
                values = feedback[key]
                if len(values) > 1:
                    values.pop(0 if key == "previous_queries" else -1)
                    trimmed = True
                    break
            if not trimmed:
                break
            payload = json.dumps({"question": question, "feedback": feedback}, ensure_ascii=False)
        if not self.config.enabled or len(payload) > self.config.max_input_chars:
            return default, "fallback"
        estimate = BudgetUsage(
            llm_calls=1,
            input_tokens=len(payload) + len(self.system_prompt),
            output_tokens=self.config.max_output_tokens,
            context_chars=len(payload) + len(self.system_prompt),
            latency_ms=int(self.config.timeout_seconds * 1000),
        )
        token = manager.reserve(estimate)
        if token is None:
            return default, "budget_fallback"
        started = time.monotonic()
        input_tokens = output_tokens = None
        try:
            if isinstance(self.llm, UsageAwareLLMProvider):
                generation = await asyncio.wait_for(
                    self.llm.generate_with_usage(
                        payload, system_prompt=self.system_prompt, temperature=0
                    ),
                    timeout=self.config.timeout_seconds,
                )
                raw = generation.content
                input_tokens = generation.input_tokens
                output_tokens = generation.output_tokens
            else:
                raw = await asyncio.wait_for(
                    self.llm.generate(payload, system_prompt=self.system_prompt, temperature=0),
                    timeout=self.config.timeout_seconds,
                )
                input_tokens = None
                output_tokens = None
            if len(raw) > self.config.max_query_chars * 3 + 1600:
                raise ValueError("query plan exceeds response limit")
            queries = RetrievalQueries.model_validate_json(json_body(raw))
            if any(
                len(q) > self.config.max_query_chars
                for q in (queries.dense, queries.sparse, queries.web)
            ):
                raise ValueError("query exceeds configured limit")
            used = {normalized_query(q) for q in previous}
            source_text = " ".join(e.content[:300] for e in evidence[:6])
            queries = RetrievalQueries(
                **{
                    channel: fallback
                    if normalized_query(query) in used
                    or not query_is_grounded(query, question, source_text)
                    else query
                    for channel, query in (
                        ("dense", queries.dense),
                        ("sparse", queries.sparse),
                        ("web", queries.web),
                    )
                },
                graph_entities=queries.graph_entities,
            )
        except Exception:
            # 结构无效也可能已有可信 usage，不把最坏预留冒充实际开销。
            if input_tokens is not None and output_tokens is not None:
                manager.settle(
                    token,
                    BudgetUsage(
                        llm_calls=1,
                        input_tokens=min(estimate.input_tokens, input_tokens),
                        output_tokens=min(estimate.output_tokens, output_tokens),
                        context_chars=estimate.context_chars,
                        latency_ms=min(
                            estimate.latency_ms, int((time.monotonic() - started) * 1000)
                        ),
                    ),
                )
            else:
                manager.settle(token, failed=True)
            return default, "failure_fallback"
        manager.settle(
            token,
            BudgetUsage(
                llm_calls=1,
                input_tokens=min(estimate.input_tokens, input_tokens or estimate.input_tokens),
                output_tokens=min(estimate.output_tokens, output_tokens or estimate.output_tokens),
                context_chars=estimate.context_chars,
                latency_ms=min(estimate.latency_ms, int((time.monotonic() - started) * 1000)),
            ),
        )
        return queries, "model"

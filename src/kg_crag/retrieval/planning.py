"""按渠道和证据缺口生成有界查询，费用统一记入内部预算。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence

from pydantic import Field, field_validator

from kg_crag.correction.budget import BudgetManager
from kg_crag.models import BudgetUsage, Evidence, EvidenceRequirement
from kg_crag.models.domain import StrictModel
from kg_crag.providers import LLMProvider, UsageAwareLLMProvider


class QueryPlanningConfig(StrictModel):
    enabled: bool = True
    prompt_path: str = "prompts/retrieval-query-v1.txt"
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

    @field_validator("dense", "sparse", "web")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("empty retrieval query")
        return normalized


class QueryPlanner:
    def __init__(self, llm: LLMProvider, config: QueryPlanningConfig, system_prompt: str) -> None:
        self.llm = llm
        self.config = config
        self.system_prompt = system_prompt

    async def plan(
        self,
        question: str,
        manager: BudgetManager,
        *,
        facets: Sequence[EvidenceRequirement] = (),
        evidence: Sequence[Evidence] = (),
        previous: Sequence[str] = (),
    ) -> tuple[RetrievalQueries, str]:
        # 原问题完整保留，附加反馈只占剩余空间，避免长证据挤掉用户约束。
        focus = " ".join(dict.fromkeys(term for facet in facets for term in facet.condition.terms))
        # 降级时完整保留原问题，剩余空间用于缺口词，避免截掉末尾的否定或条件。
        remaining = max(0, 2000 - len(question) - 1)
        fallback = (question + " " + focus[:remaining]).strip()
        default = RetrievalQueries(dense=fallback, sparse=fallback, web=fallback)
        feedback = {
            "missing_requirements": [
                {"description": f.description, "terms": f.condition.terms} for f in facets
            ],
            "retrieved_excerpts": [e.content[:300] for e in evidence[:6]],
            "previous_queries": list(previous)[-8:],
        }
        payload = json.dumps({"question": question, "feedback": feedback}, ensure_ascii=False)
        if len(payload) > self.config.max_input_chars:
            payload = json.dumps(
                {"question": question, "missing_requirements": [f.description for f in facets]},
                ensure_ascii=False,
            )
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
            if len(raw) > self.config.max_query_chars * 3 + 200:
                raise ValueError("query plan exceeds response limit")
            queries = RetrievalQueries.model_validate_json(raw)
            if any(len(q) > self.config.max_query_chars for q in queries.model_dump().values()):
                raise ValueError("query exceeds configured limit")
            used = {" ".join(q.split()).casefold() for q in previous}
            queries = RetrievalQueries(
                **{
                    channel: fallback if query.casefold() in used else query
                    for channel, query in queries.model_dump().items()
                }
            )
        except Exception:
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

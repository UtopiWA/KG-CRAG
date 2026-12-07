"""纠错动作薄适配器、统一执行器与 Evidence 入状态门禁。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Protocol

from kg_crag.correction.config import ActionBoundsConfig
from kg_crag.correction.coverage import PermissiveInternalVerifier, SourceVerifier
from kg_crag.errors import KGCRAGError
from kg_crag.models import (
    ActionEstimate,
    ActionRequest,
    ActionResult,
    ActionStatus,
    BudgetUsage,
    CorrectionAction,
    ErrorCode,
    ErrorDetail,
    Evidence,
    EvidenceSourceType,
    GraphQueryRequest,
    GraphQueryTemplate,
    GraphRelationType,
)
from kg_crag.retrieval.base import Retriever
from kg_crag.retrieval.diagnostics import query_diagnostics, query_record
from kg_crag.retrieval.graph import GraphRetriever
from kg_crag.retrieval.hybrid import HybridRetrievalService


class CorrectionTool(Protocol):
    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult: ...


def _failed(request: ActionRequest, estimate: ActionEstimate, message: str) -> ActionResult:
    return ActionResult(
        request=request,
        status=ActionStatus.FAILED,
        estimated_usage=estimate,
        actual_usage=BudgetUsage(
            **{name: getattr(estimate, name) for name in BudgetUsage.model_fields}
        ),
        error=ErrorDetail(code=ErrorCode.EXTERNAL_SERVICE, message=message, retryable=False),
    )


class RetrieverTool:
    def __init__(self, retriever: Retriever) -> None:
        self._retriever = retriever

    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult:
        channel = "sparse" if request.action is CorrectionAction.SPARSE else "dense"
        query = (
            request.sparse_query if channel == "sparse" else request.dense_query
        ) or request.query
        try:
            evidence = await self._retriever.retrieve(
                query,
                top_k=request.top_k,
                filters=request.filters,
            )
        except Exception:
            return _failed(request, estimate, "retriever action failed").model_copy(
                update={"diagnostics": query_diagnostics([query_record(channel, query, "failed")])}
            )
        evidence = evidence[: request.max_candidates]
        return ActionResult(
            request=request,
            status=ActionStatus.SUCCEEDED if evidence else ActionStatus.EMPTY,
            evidence=evidence,
            estimated_usage=estimate,
            actual_usage=BudgetUsage(retrieval_rounds=1, candidates=len(evidence)),
            diagnostics=query_diagnostics(
                [query_record(channel, query, "succeeded" if evidence else "empty", len(evidence))]
            ),
        )


class HybridTool:
    def __init__(self, service: HybridRetrievalService) -> None:
        self._service = service

    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult:
        try:
            result = await self._service.retrieve(
                request.query,
                filters=request.filters,
                dense_query=request.dense_query,
                sparse_query=request.sparse_query,
            )
        except Exception:
            return _failed(request, estimate, "hybrid action failed").model_copy(
                update={
                    "diagnostics": query_diagnostics(
                        [
                            query_record(
                                "dense", request.dense_query or request.query.strip(), "attempted"
                            ),
                            query_record(
                                "sparse", request.sparse_query or request.query.strip(), "attempted"
                            ),
                        ]
                    )
                }
            )
        evidence = result.evidence[: request.max_candidates]
        return ActionResult(
            request=request,
            status=ActionStatus.SUCCEEDED if evidence else ActionStatus.EMPTY,
            evidence=evidence,
            estimated_usage=estimate,
            actual_usage=BudgetUsage(retrieval_rounds=1, candidates=len(evidence)),
            diagnostics={
                **query_diagnostics(
                    [
                        query_record(
                            stage.stage,
                            request.dense_query or request.query.strip()
                            if stage.stage == "dense"
                            else request.sparse_query or request.query.strip(),
                            stage.status.value,
                            stage.output_candidates,
                        )
                        for stage in result.stages
                        if stage.stage in {"dense", "sparse"} and stage.call_count
                    ]
                ),
                "degraded": result.degraded,
                "degraded_stages": ",".join(result.degraded_stages),
            },
        )


class GraphTool:
    def __init__(
        self,
        retriever: GraphRetriever,
        *,
        graph_version: str,
        entity_names: Sequence[str] = (),
    ) -> None:
        self._retriever = retriever
        self._graph_version = graph_version
        self._entity_names = tuple(entity_names)

    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult:
        names = [request.query[:500]]
        if self._entity_names:
            from kg_crag.graph.schema import normalize_name

            question = " " + normalize_name(request.query) + " "
            aliases: dict[str, set[str]] = {}
            for name in self._entity_names:
                variants = {normalize_name(name)}
                if ":" in name:
                    variants.add(normalize_name(name.split(":", 1)[0]))
                for variant in variants:
                    if variant:
                        aliases.setdefault(variant, set()).add(name)
            resolved: set[str] = set()
            for alias, values in aliases.items():
                if not re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", question):
                    continue
                exact = {name for name in values if normalize_name(name) == alias}
                if exact:
                    resolved.update(exact)
                elif len(values) == 1:
                    resolved.update(values)
            names = sorted(resolved)[: request.max_candidates]
            if not names:
                return ActionResult(
                    request=request,
                    status=ActionStatus.EMPTY,
                    estimated_usage=estimate,
                    actual_usage=BudgetUsage(retrieval_rounds=1),
                    diagnostics={
                        "entity_resolution": "no_unique_known_entity",
                        **query_diagnostics([query_record("graph", None, "skipped", 0)]),
                    },
                )
        template = (
            GraphQueryTemplate.BOUNDED_PATH
            if request.max_hops > 1
            else GraphQueryTemplate.RELATION_LOOKUP
        )
        graph_request = GraphQueryRequest(
            graph_version=self._graph_version,
            template=template,
            entity_names=names,
            relation_types=(
                [
                    relation
                    for relation in GraphRelationType
                    if relation is not GraphRelationType.CONTAINS
                ]
                if self._entity_names
                else []
            ),
            top_k=request.top_k,
            max_candidates=request.max_candidates,
            max_hops=request.max_hops,
        )
        query = json.dumps(
            {
                "entities": graph_request.entity_names,
                "relations": [r.value for r in graph_request.relation_types],
                "max_hops": graph_request.max_hops,
            },
            ensure_ascii=False,
        )
        try:
            result = await self._retriever.retrieve(graph_request)
        except Exception:
            return _failed(request, estimate, "graph action failed").model_copy(
                update={"diagnostics": query_diagnostics([query_record("graph", query, "failed")])}
            )
        evidence = result.evidence[: request.max_candidates]
        return ActionResult(
            request=request,
            status=ActionStatus.SUCCEEDED if evidence else ActionStatus.EMPTY,
            evidence=evidence,
            estimated_usage=estimate,
            actual_usage=BudgetUsage(retrieval_rounds=1, candidates=len(evidence)),
            diagnostics={
                "database_calls": result.database_calls,
                "rejected_paths": result.rejected_paths,
                **query_diagnostics(
                    [
                        query_record(
                            "graph", query, "succeeded" if evidence else "empty", len(evidence)
                        )
                    ]
                ),
            },
        )


class CompoundTool:
    """重写/分解/调参只委派给创建时固定的内部 Retriever。"""

    def __init__(self, retriever: Retriever, *, channel: str = "dense") -> None:
        self._retriever = retriever
        self._channel = channel

    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult:
        queries = request.subqueries or [
            (
                request.sparse_query
                if request.action is CorrectionAction.ADJUST
                else request.dense_query
            )
            or request.query
        ]
        collected: list[Evidence] = []
        records = []
        try:
            for query in queries:
                records.append(query_record(self._channel, query, "attempted"))
                found = await self._retriever.retrieve(
                    query, top_k=request.top_k, filters=request.filters
                )
                collected.extend(found)
                records[-1] = query_record(
                    self._channel, query, "succeeded" if found else "empty", len(found)
                )
        except Exception:
            return _failed(request, estimate, "compound action failed").model_copy(
                update={"diagnostics": query_diagnostics(records)}
            )
        evidence = deduplicate_evidence(collected, limit=request.max_candidates)
        return ActionResult(
            request=request,
            status=ActionStatus.SUCCEEDED if evidence else ActionStatus.EMPTY,
            evidence=evidence,
            estimated_usage=estimate,
            actual_usage=BudgetUsage(
                retrieval_rounds=1,
                subquestions=len(request.subqueries),
                candidates=len(evidence),
            ),
            diagnostics=query_diagnostics(records),
        )


def deduplicate_evidence(
    evidence: Sequence[Evidence],
    *,
    limit: int,
    verifier: SourceVerifier | None = None,
    max_content_chars: int = 10_000,
    preserve_order: bool = False,
) -> list[Evidence]:
    selected_verifier = verifier or PermissiveInternalVerifier()
    selected: dict[str, Evidence] = {}
    ordered = evidence if preserve_order else sorted(evidence, key=lambda value: value.evidence_id)
    for item in ordered:
        valid, _reason = selected_verifier.verify(item)
        if not valid or item.external or item.source_type is EvidenceSourceType.WEB:
            continue
        if len(item.content) > max_content_chars:
            continue
        selected.setdefault(item.evidence_id, item.model_copy(deep=True))
        if len(selected) >= limit:
            break
    return list(selected.values())


class ActionExecutor:
    def __init__(
        self,
        tools: Mapping[CorrectionAction, CorrectionTool],
        *,
        max_candidates: int,
        bounds: ActionBoundsConfig | None = None,
        source_verifier: SourceVerifier | None = None,
        max_evidence_chars: int = 10_000,
    ) -> None:
        self._tools = dict(tools)
        self._max_candidates = max_candidates
        self._bounds = bounds or ActionBoundsConfig(max_candidates_per_action=max_candidates)
        self._source_verifier = source_verifier or PermissiveInternalVerifier()
        self._max_evidence_chars = max_evidence_chars

    def with_graph(self, tool: GraphTool) -> ActionExecutor:
        return ActionExecutor(
            {**self._tools, CorrectionAction.GRAPH: tool},
            max_candidates=self._max_candidates,
            bounds=self._bounds,
            source_verifier=self._source_verifier,
            max_evidence_chars=self._max_evidence_chars,
        )

    async def execute(self, request: ActionRequest, estimate: ActionEstimate) -> ActionResult:
        # model_copy 可绕过 Pydantic 校验，因此在任何后端调用前重新建立严格对象。
        request = ActionRequest.model_validate(request.model_dump(mode="json"))
        if request.action not in self._bounds.enabled:
            raise ValueError("correction action is disabled")
        if (
            request.top_k > self._bounds.max_top_k
            or request.max_candidates > self._bounds.max_candidates_per_action
            or request.max_hops > self._bounds.max_graph_hops
            or len(request.subqueries) > self._bounds.max_subquestions
        ):
            raise ValueError("action exceeds configured executor boundary")
        tool = self._tools.get(request.action)
        if tool is None:
            raise KGCRAGError(
                ErrorDetail(
                    code=ErrorCode.CONFIGURATION,
                    message="correction action has no bound tool",
                    retryable=False,
                    context={"action": request.action.value},
                )
            )
        if request.max_candidates > self._max_candidates:
            raise ValueError("action exceeds executor candidate boundary")
        result = await tool.execute(request, estimate)
        validated = ActionResult.model_validate(result.model_dump(mode="json"))
        if validated.status is ActionStatus.SUCCEEDED:
            clean = deduplicate_evidence(
                validated.evidence,
                limit=self._max_candidates,
                verifier=self._source_verifier,
                max_content_chars=self._max_evidence_chars,
            )
            status = ActionStatus.SUCCEEDED if clean else ActionStatus.EMPTY
            return ActionResult.model_validate(
                validated.model_copy(update={"evidence": clean, "status": status}).model_dump(
                    mode="json"
                )
            )
        return validated

"""框架无关的纠错工作流节点；每个节点返回重新校验的新状态。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.config import CorrectiveWorkflowConfig
from kg_crag.correction.coverage import FacetMatcher, SourceVerifier, build_coverage_matrix
from kg_crag.correction.executor import ActionExecutor, deduplicate_evidence
from kg_crag.correction.identity import stable_digest
from kg_crag.correction.policy import choose_action
from kg_crag.correction.requirements import (
    RequirementCache,
    RequirementProvider,
    generate_budgeted_requirements,
)
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.correction.sufficiency import assess_sufficiency
from kg_crag.models import (
    ActionResult,
    ActionStatus,
    BudgetUsage,
    CorrectionDecision,
    CorrectionState,
    CoverageMatrix,
    ErrorCode,
    ErrorDetail,
    Evidence,
    StopReason,
    StopResult,
    TraceEvent,
)
from kg_crag.retrieval.diagnostics import execution_queries
from kg_crag.retrieval.planning import QueryPlanner
from kg_crag.workflow.artifacts import ContentAddressedCache
from kg_crag.workflow.edges.corrective import stop_reason_from_state
from kg_crag.workflow.state import (
    AgentState,
    agent_state_from_correction,
    correction_state_from_agent,
)
from kg_crag.workflow.trace import append_query_trace, append_trace


@dataclass(frozen=True)
class WorkflowDependencies:
    config: CorrectiveWorkflowConfig
    executor: ActionExecutor
    initial_evidence: tuple[Evidence, ...] = ()
    requirement_provider: RequirementProvider | None = None
    requirement_prompt: str = ""
    requirement_cache: RequirementCache | None = None
    artifact_cache: ContentAddressedCache | None = None
    matcher: FacetMatcher | None = None
    source_verifier: SourceVerifier | None = None
    semantic_assessor: SemanticEvidenceAssessor | None = None
    query_planner: QueryPlanner | None = None
    initial_queries: tuple[str, ...] = ()
    initial_subquestions: int = 0
    evidence_refiner: (
        Callable[[str, list[Evidence]], Awaitable[tuple[list[Evidence], dict[str, object]]]] | None
    ) = None


def _validated_update(state: CorrectionState, **updates: object) -> AgentState:
    payload = state.model_dump(mode="python")
    payload.update(updates)
    return agent_state_from_correction(CorrectionState.model_validate(payload))


def _trace(
    state: CorrectionState, node: str, event: str, details: dict[str, object]
) -> list[TraceEvent]:
    return append_trace(
        state.trace,
        trace_id=state.identity.run_id,
        node=node,
        event=event,
        details=details,
        max_events=100,
    )


async def requirements_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    current = correction_state_from_agent(state)
    if current.facets:
        # 实时应用会在首轮检索前冻结 facet；工作流复用它们，避免重复调用模型。
        facet_sources = sorted({item.source.value for item in current.facets})
        return _validated_update(
            current,
            trace=_trace(
                current,
                "requirements",
                "requirements_generated",
                {
                    "count": len(current.facets),
                    "source": "+".join(facet_sources) + "_precomputed",
                    "llm_calls": current.budget.used.llm_calls,
                    "llm_input_count": current.budget.used.input_tokens,
                    "llm_output_count": current.budget.used.output_tokens,
                },
            ),
        )
    facets, budget, source = await generate_budgeted_requirements(
        current.question_id,
        current.question,
        deps.config.facets,
        current.budget,
        provider=deps.requirement_provider,
        system_prompt=deps.requirement_prompt,
        cache=deps.requirement_cache,
    )
    return _validated_update(
        current,
        facets=facets,
        budget=budget,
        trace=_trace(
            current,
            "requirements",
            "requirements_generated",
            {
                "count": len(facets),
                "source": source,
                "llm_calls": budget.used.llm_calls,
                "llm_input_count": budget.used.input_tokens,
                "llm_output_count": budget.used.output_tokens,
            },
        ),
    )


async def initial_retrieve_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    current = correction_state_from_agent(state)
    # 离线 fixture 是冻结输入，不调用数据库；逻辑上仍记为首次内部检索轮次。
    evidence = deduplicate_evidence(
        deps.initial_evidence,
        limit=deps.config.max_total_evidence,
        max_content_chars=deps.config.coverage.max_evidence_chars,
        preserve_order=deps.query_planner is not None,
    )
    manager = BudgetManager(current.budget)
    usage = BudgetUsage(
        retrieval_rounds=1, subquestions=deps.initial_subquestions, candidates=len(evidence)
    )
    reservation = manager.reserve(usage)
    if reservation is None:
        return finalize_invalid(current, "initial retrieval exceeds remaining budget")
    manager.settle(reservation, usage)
    return _validated_update(
        current,
        candidates=evidence,
        retrieval_round=1,
        budget=manager.ledger,
        trace=_trace(
            current,
            "initial_retrieve",
            "retrieval_completed",
            {"candidates": len(evidence), "offline": True},
        ),
    )


def assess_node(
    state: AgentState,
    deps: WorkflowDependencies,
    *,
    semantic_matrix: CoverageMatrix | None = None,
) -> AgentState:
    current = correction_state_from_agent(state)
    cache_key = stable_digest(
        {
            "identity": current.identity.model_dump(mode="json"),
            "facets": [item.model_dump(mode="json") for item in current.facets],
            "evidence": [item.model_dump(mode="json") for item in current.candidates],
            "coverage": deps.config.coverage.model_dump(mode="json"),
        }
    )
    matrix = semantic_matrix or (
        deps.artifact_cache.load("coverage", cache_key, CoverageMatrix)
        if deps.artifact_cache
        else None
    )
    cache_hit = semantic_matrix is None and matrix is not None
    if matrix is None:
        matrix = build_coverage_matrix(
            current.facets,
            current.candidates,
            rule_version=deps.config.coverage.version,
            matcher=deps.matcher,
            verifier=deps.source_verifier,
        )
        if deps.artifact_cache:
            deps.artifact_cache.save("coverage", cache_key, matrix)
    assessment = assess_sufficiency(
        current.facets,
        current.candidates,
        matrix,
        min_support=deps.config.coverage.min_support,
        min_sources=deps.config.coverage.min_sources,
        max_selected=deps.config.coverage.max_selected_evidence,
    )
    by_id = {item.evidence_id: item for item in current.candidates}
    selected = [by_id[item] for item in assessment.selected_evidence_ids]
    fingerprint = stable_digest(
        {
            "matrix": matrix.matrix_id,
            "evidence": sorted(matrix.evidence_ids),
            "actions": [item.request.action_id for item in current.action_history],
        }
    )
    old_supports = (
        {
            (entry.facet_id, entry.evidence_id): entry.support_strength or 0
            for entry in current.coverage_matrix.entries
        }
        if current.coverage_matrix
        else {}
    )
    new_supports = sum(
        (entry.support_strength or 0) > old_supports.get((entry.facet_id, entry.evidence_id), 0)
        for entry in matrix.entries
        if entry.matched or "semantic_partial" in entry.basis
    )
    return _validated_update(
        current,
        coverage_matrix=matrix,
        sufficiency=assessment,
        selected_evidence=selected,
        state_fingerprint=fingerprint,
        trace=_trace(
            current,
            "assess",
            "coverage_assessed",
            {
                "covered": len(assessment.covered_facet_ids),
                "missing": len(assessment.missing_required_facet_ids),
                "sufficient": assessment.sufficient,
                "cache_hit": cache_hit,
                "newly_covered": len(
                    set(assessment.covered_facet_ids)
                    - set(current.sufficiency.covered_facet_ids if current.sufficiency else [])
                ),
                "partial_supports": sum("semantic_partial" in e.basis for e in matrix.entries),
                "new_supports": new_supports,
            },
        ),
    )


async def assess_semantic_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    if deps.semantic_assessor is None:
        return assess_node(state, deps)
    current = correction_state_from_agent(state)
    assessment = await deps.semantic_assessor.assess(
        current.question,
        current.facets,
        current.candidates,
        verifier=deps.source_verifier,
    )
    updated = _validated_update(
        current,
        trace=_trace(
            current,
            "assess",
            "semantic_assessed",
            assessment.details,
        ),
    )
    assessed = assess_node(updated, deps, semantic_matrix=assessment.matrix)
    if assessment.details.get("assessment_status") not in {"model", "no_sources"}:
        failed = correction_state_from_agent(assessed)
        return _validated_update(
            failed,
            decision=CorrectionDecision(
                decision_id="decision-"
                + stable_digest({"run": failed.identity.run_id, "stage": "assessment_unavailable"})[
                    :16
                ],
                selected=None,
                utility=0,
                reason_code="assessment_unavailable",
                stop_reason=StopReason.EXECUTION_FAILED,
            ),
            errors=[
                *failed.errors,
                ErrorDetail(
                    code=ErrorCode.EXTERNAL_SERVICE,
                    message="semantic evidence assessment unavailable",
                    retryable=True,
                ),
            ],
        )
    return assessed


def decide_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    current = correction_state_from_agent(state)
    if current.sufficiency is None:
        return finalize_invalid(current, "decision requires sufficiency assessment")
    history_ids = {item.request.action_id for item in current.action_history}
    cache_key = stable_digest(
        {
            "identity": current.identity.model_dump(mode="json"),
            "assessment": current.sufficiency.model_dump(mode="json"),
            "budget": current.budget.model_dump(mode="json"),
            "history": sorted(history_ids),
            "policy": deps.config.policy_version,
            "costs": deps.config.costs.model_dump(mode="json"),
            "actions": deps.config.actions.model_dump(mode="json"),
        }
    )
    decision = (
        deps.artifact_cache.load("decisions", cache_key, CorrectionDecision)
        if deps.artifact_cache
        else None
    )
    cache_hit = decision is not None
    if decision is None:
        decision = choose_action(
            current.question,
            current.facets,
            current.sufficiency,
            current.budget,
            history_ids,
            deps.config,
            state_improved=True,
        )
        if deps.artifact_cache:
            deps.artifact_cache.save("decisions", cache_key, decision)
    candidates = [] if decision.selected is None else [decision.selected]
    return _validated_update(
        current,
        candidate_actions=candidates,
        decision=decision,
        trace=_trace(
            current,
            "decide",
            "action_decided",
            {
                "selected": decision.selected.action.value if decision.selected else "stop",
                "utility": decision.utility,
                "cache_hit": cache_hit,
            },
        ),
    )


async def execute_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    current = correction_state_from_agent(state)
    if (
        current.decision is None
        or current.decision.selected is None
        or current.decision.estimate is None
    ):
        return finalize_invalid(current, "execution requires a selected action")
    manager = BudgetManager(current.budget)
    token = manager.reserve(current.decision.estimate)
    if token is None:
        decision = current.decision.model_copy(
            update={
                "selected": None,
                "estimate": None,
                "utility": 0.0,
                "reason_code": "budget_exhausted",
                "stop_reason": "budget_exhausted",
            }
        )
        return _validated_update(current, decision=decision)
    request = current.decision.selected
    planning_source = "disabled"
    if deps.query_planner is not None:
        targets = [f for f in current.facets if f.facet_id in request.target_facet_ids]
        previous = [
            *deps.initial_queries,
            *[
                q
                for item in current.action_history
                for q in (
                    item.request.dense_query or item.request.query,
                    item.request.sparse_query or item.request.query,
                )
            ],
        ]
        queries, planning_source = await deps.query_planner.plan(
            current.question,
            manager,
            facets=targets,
            evidence=current.candidates,
            previous=previous,
            gap_reasons=[
                f"{entry.facet_id}: {entry.reason}"
                for entry in current.sufficiency.facets
                if entry.facet_id in request.target_facet_ids
            ]
            if current.sufficiency
            else [],
        )
        request = request.model_copy(
            update={
                "query": current.question,
                "dense_query": queries.tasks[0].dense if queries.tasks else queries.dense,
                "sparse_query": queries.tasks[0].sparse if queries.tasks else queries.sparse,
                "graph_entities": queries.graph_entities,
                "graph_relations": queries.graph_relations,
                "graph_path": queries.graph_path,
                "graph_operation": queries.graph_operation,
                "graph_direction": queries.graph_direction,
                "subqueries": list(dict.fromkeys(t.dense for t in queries.tasks))[
                    : deps.config.actions.max_subquestions
                ]
                or request.subqueries
                if request.action.value == "decompose"
                else [],
            }
        )
    used = {" ".join(q.split()).casefold() for q in deps.initial_queries}
    used.update(
        " ".join(q.split()).casefold()
        for item in current.action_history
        for q in (
            item.request.dense_query or item.request.query,
            item.request.sparse_query or item.request.query,
        )
    )
    planned_by_action: dict[str, list[str | None]] = {
        "sparse": [request.sparse_query],
        "adjust": [request.sparse_query],
        "dense": [request.dense_query],
        "rewrite": [request.dense_query],
        "decompose": [*request.subqueries] or [request.dense_query],
    }
    planned = planned_by_action.get(
        request.action.value, [request.dense_query, request.sparse_query]
    )
    if (
        deps.query_planner is not None
        and request.action.value != "graph"
        and all(q and " ".join(q.split()).casefold() in used for q in planned)
    ):
        result = ActionResult(
            request=request,
            status=ActionStatus.EMPTY,
            estimated_usage=current.decision.estimate,
            actual_usage=BudgetUsage(),
            diagnostics={"duplicate_query_skipped": True},
        )
    else:
        result = await deps.executor.execute(request, current.decision.estimate)
    manager.settle(token, result.actual_usage, failed=result.status is ActionStatus.FAILED)
    previous_ids = {e.evidence_id for e in current.candidates}
    fresh = [e for e in result.evidence if e.evidence_id not in previous_ids]
    trace = current.trace
    if fresh and deps.evidence_refiner is not None:
        # 只整理新增来源，避免再次裁剪、重命名或丢弃上一轮已验证的窗口。
        fresh, details = await deps.evidence_refiner(current.question, fresh)
        trace = append_trace(
            trace,
            trace_id=current.identity.run_id,
            node="research",
            event="research_refined",
            details=details,
            max_events=100,
        )
    protected_ids: set[str] = set()
    if current.coverage_matrix is not None:
        for facet in current.facets:
            supports = [
                e
                for e in current.coverage_matrix.entries
                if e.facet_id == facet.facet_id and (e.matched or "semantic_partial" in e.basis)
            ]
            if supports:
                best = max(supports, key=lambda e: (e.support_strength or 0, e.source_quality))
                protected_ids.add(best.evidence_id)
    protected = [e for e in current.candidates if e.evidence_id in protected_ids]
    merged = deduplicate_evidence(
        [*protected, *fresh, *current.candidates],
        limit=deps.config.max_total_evidence,
        max_content_chars=deps.config.coverage.max_evidence_chars,
        preserve_order=deps.query_planner is not None or deps.semantic_assessor is not None,
    )
    errors = list(current.errors)
    if result.error is not None:
        errors.append(result.error)
    return _validated_update(
        current,
        candidates=merged,
        action_history=[*current.action_history, result],
        retrieval_round=current.retrieval_round + 1,
        budget=manager.ledger,
        errors=errors,
        trace=append_trace(
            append_query_trace(
                trace,
                trace_id=current.identity.run_id,
                node="execute",
                phase="supplemental",
                records=execution_queries(result.diagnostics),
            ),
            trace_id=current.identity.run_id,
            node="execute",
            event="action_executed",
            details={
                "action": result.request.action.value,
                "query_planning": planning_source,
                "dense_query": (result.request.dense_query or "")[:300],
                "sparse_query": (result.request.sparse_query or "")[:300],
                "status": result.status.value,
                "new_evidence": len({e.evidence_id for e in result.evidence} - previous_ids),
                "retrieval_rounds": manager.ledger.used.retrieval_rounds,
                "candidates": manager.ledger.used.candidates,
                "error_code": result.error.code.value if result.error else "none",
            },
        ),
    )


def reassess_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    return assess_node(state, deps)


def finalize_invalid(state: CorrectionState, message: str) -> AgentState:
    error = ErrorDetail(code=ErrorCode.VALIDATION, message=message, retryable=False)
    stop = StopResult(
        reason="invalid_input",
        message=message,
        missing_facet_ids=[],
        selected_evidence_ids=[item.evidence_id for item in state.selected_evidence],
        budget=state.budget,
    )
    return _validated_update(
        state,
        errors=[*state.errors, error],
        stop=stop,
        trace=_trace(
            state,
            "finalize",
            "workflow_failed",
            {"reason": "invalid_input", "error_code": error.code.value},
        ),
    )


def finalize_node(state: AgentState, deps: WorkflowDependencies) -> AgentState:
    current = correction_state_from_agent(state)
    reason = stop_reason_from_state(state)
    missing = (
        current.sufficiency.missing_required_facet_ids if current.sufficiency is not None else []
    )
    stop = StopResult(
        reason=reason,
        message=f"corrective workflow stopped: {reason.value}",
        missing_facet_ids=missing,
        selected_evidence_ids=[item.evidence_id for item in current.selected_evidence],
        budget=current.budget,
    )
    return _validated_update(
        current,
        stop=stop,
        trace=_trace(
            current,
            "finalize",
            "workflow_stopped",
            {"reason": reason.value, "missing": len(missing)},
        ),
    )

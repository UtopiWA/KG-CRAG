"""可恢复、单轮补救的回答反思与受控 Web 工作流。"""

from __future__ import annotations

from datetime import UTC, datetime

from kg_crag.answering import build_answer_identity
from kg_crag.answering.budget import AnswerBudgetManager
from kg_crag.answering.checker import blocking_findings
from kg_crag.answering.config import grounded_answer_config_hash
from kg_crag.answering.context import AnswerResponseFailure
from kg_crag.correction.actions import action_catalog, build_action_request
from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.coverage import build_coverage_matrix
from kg_crag.correction.executor import deduplicate_evidence
from kg_crag.correction.sufficiency import assess_sufficiency
from kg_crag.errors import KGCRAGError
from kg_crag.models import (
    ActionStatus,
    AnswerCheckCode,
    AnswerWorkflowStage,
    AnswerWorkflowState,
    CorrectionAction,
    CorrectionRunResult,
    ErrorCode,
    ErrorDetail,
    ExternalFacetCoverage,
    GroundedAnswerResult,
    ReflectionAction,
    StopReason,
    StopResult,
)
from kg_crag.retrieval.diagnostics import execution_queries, restore_query
from kg_crag.web import (
    TrustedSourcePolicy,
    build_external_coverage,
    build_web_query,
    convert_web_results,
)
from kg_crag.workflow.answer_artifacts import AnswerCheckpointStore
from kg_crag.workflow.nodes.answer import (
    GENERATION_BUDGET_EXHAUSTED,
    AnswerWorkflowDependencies,
    check_answer_node,
    decide_answer_node,
    finalize_answer_node,
    generate_answer_node,
    prepare_answer_node,
)
from kg_crag.workflow.trace import append_query_trace, append_trace

_STRUCTURE_RETRY_CONSTRAINTS = (
    "上次输出未通过结构或引用校验。只返回一个简短且合法的 JSON 对象，"
    "按需合并重复结论，严格复制支持每个结论的 Evidence 编号和 facet_id。"
    "外层不要 Markdown 围栏、额外解释或推理过程；text 内可保留合法 Markdown。"
)


def _structure_retry_constraints(state: AnswerWorkflowState) -> str:
    for event in reversed(state.trace):
        if event.event == "answer_generation_failed":
            details = event.details.get("schema_errors")
            # 诊断只包含解析器记录的字段路径/类型，不把模型正文带回提示词。
            if isinstance(details, str) and details:
                return _STRUCTURE_RETRY_CONSTRAINTS + " 上次字段错误: " + details[:800]
            break
    return _STRUCTURE_RETRY_CONSTRAINTS


def _update(state: AnswerWorkflowState, **updates: object) -> AnswerWorkflowState:
    payload = state.model_dump(mode="python")
    payload.update(updates)
    return AnswerWorkflowState.model_validate(payload)


def _can_retry_provider_generation(state: AnswerWorkflowState) -> bool:
    """只重试一次快速、可重试的 Provider 故障；超时不重复占用整段请求窗口。"""

    generation_events = [
        item
        for item in state.trace
        if item.event in {"answer_generated", "answer_generation_failed"}
    ]
    if not generation_events or generation_events[-1].event != "answer_generation_failed":
        return False
    latest = generation_events[-1]
    if latest.details.get("failure_category") != "provider_request":
        return False
    if not state.errors or not state.errors[-1].retryable:
        return False
    if state.errors[-1].code is ErrorCode.TIMEOUT:
        return False
    return state.budget.used.answer_calls < state.budget.limit.answer_calls


def _can_retry_structured_generation(state: AnswerWorkflowState) -> bool:
    """首次结构失败可以就地修复一次，仍须预留下一次调用的预算。"""

    if state.candidate is not None or state.budget.used.answer_calls != 1:
        return False
    failures = [item for item in state.trace if item.event == "answer_generation_failed"]
    if not failures:
        return False
    category = failures[-1].details.get("failure_category")
    retryable_categories = {failure.value for failure in AnswerResponseFailure}
    return bool(
        category in retryable_categories
        and state.budget.used.answer_calls < state.budget.limit.answer_calls
    )


def _trace(
    state: AnswerWorkflowState,
    deps: AnswerWorkflowDependencies,
    node: str,
    event: str,
    **details: object,
) -> AnswerWorkflowState:
    return _update(
        state,
        trace=append_trace(
            state.trace,
            trace_id=state.identity.run_id,
            node=node,
            event=event,
            details=details,
            max_events=deps.config.max_trace_events,
        ),
    )


def _error(state: AnswerWorkflowState, detail: ErrorDetail) -> AnswerWorkflowState:
    return _update(state, errors=[*state.errors, detail])


def _checkpoint(
    store: AnswerCheckpointStore | None,
    state: AnswerWorkflowState,
    sequence: int,
) -> int:
    if store is not None:
        store.save(state, sequence)
    return sequence + 1


def _can_reretrieve(state: AnswerWorkflowState, deps: AnswerWorkflowDependencies) -> bool:
    config = deps.correction_config
    return bool(
        config is not None
        and deps.action_executor is not None
        and CorrectionAction.HYBRID in config.actions.enabled
        and state.correction.state.budget.used.retrieval_rounds
        < state.correction.state.budget.limit.retrieval_rounds
        and state.correction.stop.missing_facet_ids
    )


def _charge_reflection(
    state: AnswerWorkflowState,
) -> AnswerWorkflowState | None:
    if state.decision is None:
        return None
    manager = AnswerBudgetManager(state.budget)
    token = manager.reserve(state.decision.estimated_usage)
    if token is None:
        return None
    manager.settle(token, state.decision.estimated_usage)
    return _update(state, budget=manager.ledger, remediation_used=True)


def _planning_feedback(state: AnswerWorkflowState) -> tuple[list[str], list[str]]:
    internal = state.correction.state
    previous = [
        value
        for event in internal.trace
        if event.event == "retrieval_query_executed"
        and event.details.get("channel") in {"dense", "sparse"}
        if (value := restore_query(event.details)) is not None
    ]
    previous.extend(
        query
        for action in internal.action_history
        for query in (
            action.request.dense_query or action.request.query,
            action.request.sparse_query or action.request.query,
        )
    )
    reasons = (
        [f"{facet.facet_id}: {facet.reason}" for facet in internal.sufficiency.facets]
        if internal.sufficiency
        else []
    )
    reasons.extend(
        "final_validation:" + finding.code.value for finding in blocking_findings(state.evaluation)
    )
    return list(dict.fromkeys(previous)), reasons


async def _web_remediation(
    state: AnswerWorkflowState,
    deps: AnswerWorkflowDependencies,
) -> AnswerWorkflowState:
    decision = state.decision
    charged = _charge_reflection(state)
    if decision is None or charged is None or deps.search_provider is None:
        return _error(
            state,
            ErrorDetail(
                code=ErrorCode.VALIDATION,
                message="Web remediation exceeds budget or lacks a provider",
                retryable=False,
            ),
        )
    state = charged
    by_id = {item.facet_id: item for item in state.correction.state.facets}
    targets = [by_id[item] for item in decision.target_facet_ids if item in by_id]
    query = build_web_query(state.correction.state.question, targets)
    if deps.query_planner is not None:
        internal = state.correction.state
        manager = BudgetManager(internal.budget)
        previous, reasons = _planning_feedback(state)
        queries, source = await deps.query_planner.plan(
            internal.question,
            manager,
            facets=targets,
            evidence=internal.candidates,
            previous=previous,
            gap_reasons=reasons,
        )
        query = queries.web
        stop = state.correction.stop.model_copy(update={"budget": manager.ledger})
        updated = internal.model_copy(update={"budget": manager.ledger, "stop": stop})
        state = _update(
            state,
            correction=state.correction.model_copy(
                update={"state": updated, "stop": stop},
            ),
        )
    else:
        source = "deterministic"
    # Trace 仍只存最多 300 字符的标量；长查询分段，投影时还原实际搜索文本。
    state = _trace(
        state,
        deps,
        "remediate",
        "web_query_planned",
        source=source,
        query=query[:300],
        **{f"query_{i // 300}": query[i : i + 300] for i in range(300, len(query), 300)},
        **{f"target_facet_{i}": value for i, value in enumerate(decision.target_facet_ids)},
    )
    try:
        results = await deps.search_provider.search(query, max_results=deps.config.web.max_results)
        trusted = TrustedSourcePolicy(deps.config.web).select(results)
        evidence = convert_web_results(
            trusted,
            provider=deps.config.web.provider,
            converter_version=deps.external_coverage_version,
            config=deps.config.web,
        )
        coverage = build_external_coverage(
            targets,
            evidence,
            rule_version=deps.external_coverage_version,
        )
        if deps.semantic_assessor is not None:
            semantic = await deps.semantic_assessor.assess(
                state.correction.state.question,
                targets,
                evidence,
                external=True,
            )
            threshold = (
                deps.correction_config.coverage.min_support if deps.correction_config else 0.45
            )
            coverage = [
                ExternalFacetCoverage(
                    coverage_id="external-coverage-" + entry.coverage_id.removeprefix("coverage-"),
                    facet_id=entry.facet_id,
                    evidence_id=entry.evidence_id,
                    matched=entry.matched and (entry.support_strength or 0) >= threshold,
                    support_strength=entry.support_strength or 0,
                    basis=entry.basis,
                )
                for entry in semantic.matrix.entries
            ]
            state = _trace(state, deps, "assess", "semantic_assessed", **semantic.details)
            if semantic.details.get("assessment_status") in {"unavailable", "input_limit"}:
                return _trace(
                    _error(
                        state,
                        ErrorDetail(
                            code=ErrorCode.EXTERNAL_SERVICE,
                            message="Web evidence assessment unavailable",
                            retryable=False,
                        ),
                    ),
                    deps,
                    "remediate",
                    "web_failed",
                    failure_category="evidence_assessment_failed",
                    trusted_results=len(evidence),
                )
    except Exception as error:
        detail = (
            error.detail
            if isinstance(error, KGCRAGError)
            else ErrorDetail(
                code=ErrorCode.EXTERNAL_SERVICE,
                message="Web search or validation failed",
                retryable=False,
            )
        )
        failed = _error(state, detail)
        return _trace(
            _update(failed, stage=AnswerWorkflowStage.REMEDIATE),
            deps,
            "remediate",
            "web_failed",
            search_calls=state.budget.used.web_calls,
        )
    remediated = _update(
        state,
        stage=AnswerWorkflowStage.REMEDIATE,
        external_evidence=evidence,
        external_coverage=coverage,
    )
    return _trace(
        remediated,
        deps,
        "remediate",
        "web_completed",
        search_calls=remediated.budget.used.web_calls,
        trusted_results=len(evidence),
        matched_facets=len({item.facet_id for item in coverage if item.matched}),
    )


async def _reretrieve(
    state: AnswerWorkflowState,
    deps: AnswerWorkflowDependencies,
) -> AnswerWorkflowState:
    decision = state.decision
    charged = _charge_reflection(state)
    config = deps.correction_config
    executor = deps.action_executor
    if decision is None or charged is None or config is None or executor is None:
        return _error(
            state,
            ErrorDetail(
                code=ErrorCode.CONFIGURATION,
                message="internal re-retrieval is unavailable",
                retryable=False,
            ),
        )
    state = charged
    by_id = {item.facet_id: item for item in state.correction.state.facets}
    targets = [by_id[item] for item in decision.target_facet_ids if item in by_id]
    action = (
        CorrectionAction.DECOMPOSE
        if deps.query_planner is not None
        and len(targets) > 1
        and CorrectionAction.DECOMPOSE in config.actions.enabled
        and state.correction.state.budget.limit.subquestions
        - state.correction.state.budget.used.subquestions
        - state.correction.state.budget.reserved.subquestions
        >= config.actions.max_subquestions
        else CorrectionAction.HYBRID
    )
    request = build_action_request(
        action,
        state.correction.state.question,
        targets,
        config.actions,
    )
    estimate = action_catalog(config.actions)[action].worst_case
    manager = BudgetManager(state.correction.state.budget)
    token = manager.reserve(estimate)
    if token is None:
        return _error(
            state,
            ErrorDetail(
                code=ErrorCode.VALIDATION,
                message="internal re-retrieval exceeds remaining budget",
                retryable=False,
            ),
        )
    if deps.query_planner is not None:
        current = state.correction.state
        previous, reasons = _planning_feedback(state)
        queries, _source = await deps.query_planner.plan(
            current.question,
            manager,
            facets=targets,
            evidence=current.candidates,
            previous=previous,
            gap_reasons=reasons,
        )
        request = request.model_copy(
            update={
                "dense_query": queries.tasks[0].dense if queries.tasks else queries.dense,
                "sparse_query": queries.tasks[0].sparse if queries.tasks else queries.sparse,
                "subqueries": list(dict.fromkeys(t.dense for t in queries.tasks))[
                    : config.actions.max_subquestions
                ]
                or request.subqueries
                if action is CorrectionAction.DECOMPOSE
                else [],
            }
        )
    result = await executor.execute(request, estimate)
    state = _update(
        state,
        trace=append_query_trace(
            state.trace,
            trace_id=state.identity.run_id,
            node="remediate",
            phase="supplemental",
            records=execution_queries(result.diagnostics),
            max_events=deps.config.max_trace_events,
        ),
    )
    manager.settle(token, result.actual_usage, failed=result.status is ActionStatus.FAILED)
    current = state.correction.state
    errors = list(current.errors)
    if result.error is not None:
        errors.append(result.error)
    candidates = deduplicate_evidence(
        [*current.selected_evidence, *result.evidence, *current.candidates],
        limit=config.max_total_evidence,
        max_content_chars=config.coverage.max_evidence_chars,
        preserve_order=deps.query_planner is not None,
    )
    if result.status is ActionStatus.FAILED:
        new_stop = StopResult(
            reason=StopReason.EXECUTION_FAILED,
            message="answer-stage internal re-retrieval failed",
            missing_facet_ids=decision.target_facet_ids,
            selected_evidence_ids=[item.evidence_id for item in current.selected_evidence],
            budget=manager.ledger,
        )
        new_state = current.model_copy(
            update={
                "budget": manager.ledger,
                "errors": errors,
                "action_history": [*current.action_history, result],
                "retrieval_round": current.retrieval_round + 1,
                "stop": new_stop,
            }
        )
    else:
        matrix = build_coverage_matrix(
            current.facets,
            candidates,
            rule_version=config.coverage.version,
        )
        if deps.semantic_assessor is not None:
            semantic = await deps.semantic_assessor.assess(
                current.question, current.facets, candidates
            )
            matrix = semantic.matrix
            state = _trace(state, deps, "assess", "semantic_assessed", **semantic.details)
        assessment = assess_sufficiency(
            current.facets,
            candidates,
            matrix,
            min_support=config.coverage.min_support,
            min_sources=config.coverage.min_sources,
            max_selected=config.coverage.max_selected_evidence,
        )
        evidence_by_id = {item.evidence_id: item for item in candidates}
        selected = [evidence_by_id[item] for item in assessment.selected_evidence_ids]
        reason = (
            StopReason.SUFFICIENT
            if assessment.sufficient
            else StopReason.INTERNAL_KNOWLEDGE_MISSING
        )
        new_stop = StopResult(
            reason=reason,
            message=f"answer-stage re-retrieval stopped: {reason.value}",
            missing_facet_ids=assessment.missing_required_facet_ids,
            selected_evidence_ids=assessment.selected_evidence_ids,
            budget=manager.ledger,
        )
        new_state = current.model_copy(
            update={
                "candidates": candidates,
                "selected_evidence": selected,
                "coverage_matrix": matrix,
                "sufficiency": assessment,
                "budget": manager.ledger,
                "errors": errors,
                "action_history": [*current.action_history, result],
                "retrieval_round": current.retrieval_round + 1,
                "stop": new_stop,
            }
        )
    now = datetime.now(UTC)
    correction = CorrectionRunResult(
        identity=state.correction.identity,
        state=new_state,
        stop=new_stop,
        started_at=state.correction.started_at,
        finished_at=now,
    )
    remediated = _update(
        state,
        stage=AnswerWorkflowStage.REMEDIATE,
        correction=correction,
        errors=[*state.errors, *([result.error] if result.error else [])],
    )
    return _trace(
        remediated,
        deps,
        "remediate",
        "internal_reretrieval_completed",
        status=result.status.value,
        retrieval_rounds=manager.ledger.used.retrieval_rounds,
        new_evidence=len(
            {e.evidence_id for e in result.evidence} - {e.evidence_id for e in current.candidates}
        ),
    )


def _can_rewrite_remediation_answer(state: AnswerWorkflowState) -> bool:
    """补证后只允许用第二次生成修复拒答或遗漏，不再调用工具。"""

    return bool(
        state.remediation_used
        and state.candidate is not None
        and state.evaluation is not None
        and any(
            item.code in {AnswerCheckCode.ABSTENTION, AnswerCheckCode.INCOMPLETE}
            for item in state.evaluation.findings
        )
        and state.budget.used.answer_calls < state.budget.limit.answer_calls
    )


def _generation_budget_exhausted(state: AnswerWorkflowState) -> bool:
    return state.decision is not None and state.decision.reason_code == GENERATION_BUDGET_EXHAUSTED


async def _generate_remediation_answer(
    state: AnswerWorkflowState,
    deps: AnswerWorkflowDependencies,
    store: AnswerCheckpointStore | None,
    sequence: int,
    *,
    constraints: str | None = None,
    preserve_checked_draft: bool = False,
) -> tuple[AnswerWorkflowState, int]:
    # 调用前检查点须清除上一版候选，避免恢复时将它当作本次重写的结果。
    prepared = _update(state, stage=AnswerWorkflowStage.GENERATE, candidate=None, evaluation=None)
    sequence = _checkpoint(store, prepared, sequence)
    generated = await generate_answer_node(
        state, deps, constraints=constraints, stage=AnswerWorkflowStage.REMEDIATE
    )
    if (
        preserve_checked_draft
        and generated.candidate is None
        and state.candidate is not None
        and state.evaluation is not None
    ):
        # 同一证据重写失败后只供最终保守回退，不能重新检查首稿或用它作完整回答。
        generated = _update(
            generated,
            stage=AnswerWorkflowStage.DECIDE,
            candidate=state.candidate,
            evaluation=state.evaluation,
        )
        generated = _trace(generated, deps, "remediate", "checked_draft_restored_for_fallback")
    return generated, sequence


async def _complete_decision(
    state: AnswerWorkflowState,
    deps: AnswerWorkflowDependencies,
    *,
    allow_web: bool,
    checkpoint_store: AnswerCheckpointStore | None,
    sequence: int,
) -> tuple[AnswerWorkflowState, int]:
    if state.decision is None:
        return state, sequence
    action = state.decision.action
    if action in {ReflectionAction.ACCEPT, ReflectionAction.CONSERVATIVE_STOP}:
        return state, sequence
    constraints = None
    if action is ReflectionAction.WEB_SEARCH:
        state = await _web_remediation(state, deps)
        sequence = _checkpoint(checkpoint_store, state, sequence)
        if any(item.event == "web_failed" for item in state.trace):
            return state, sequence
        internal = state.correction.state
        internal_ids = {item.evidence_id for item in internal.selected_evidence}
        threshold = deps.correction_config.coverage.min_support if deps.correction_config else 0.45
        internal_support = bool(
            internal.coverage_matrix
            and any(
                entry.matched
                and not entry.conflict
                and entry.evidence_id in internal_ids
                and (entry.support_strength or 0) >= threshold
                for entry in internal.coverage_matrix.entries
            )
        )
        # 候选网页不代表可用证据；全无支持时生成只会浪费预算并误报引用错误。
        if not internal_support and not any(item.matched for item in state.external_coverage):
            state = decide_answer_node(
                state,
                deps,
                allow_web=allow_web,
                internal_can_retrieve=False,
            )
            sequence = _checkpoint(checkpoint_store, state, sequence)
            return state, sequence
    elif action is ReflectionAction.RERETRIEVE:
        state = await _reretrieve(state, deps)
        sequence = _checkpoint(checkpoint_store, state, sequence)
        if state.correction.stop.reason is StopReason.EXECUTION_FAILED:
            return state, sequence
        if state.correction.stop.reason is not StopReason.SUFFICIENT:
            # 二次检索仍不足时不再浪费一次必然无法通过完整性检查的生成调用。
            state = decide_answer_node(
                state,
                deps,
                allow_web=allow_web,
                internal_can_retrieve=False,
            )
            sequence = _checkpoint(checkpoint_store, state, sequence)
            return state, sequence
    else:
        charged = _charge_reflection(state)
        if charged is None:
            return _error(
                state,
                ErrorDetail(
                    code=ErrorCode.VALIDATION,
                    message="regeneration exceeds remaining budget",
                    retryable=False,
                ),
            ), sequence
        state = charged
        constraints = (
            "只能使用当前上下文已经绑定的 Evidence 和 facet；可以把复合句拆成原子句，"
            "但不得引入新的来源、facet 或 Evidence 中不存在的事实。"
        )
    state, sequence = await _generate_remediation_answer(
        state,
        deps,
        checkpoint_store,
        sequence,
        constraints=constraints,
        preserve_checked_draft=action is ReflectionAction.REGENERATE,
    )
    if state.stage is AnswerWorkflowStage.DECIDE:
        return state, _checkpoint(checkpoint_store, state, sequence)
    if action in {
        ReflectionAction.WEB_SEARCH,
        ReflectionAction.RERETRIEVE,
    } and _can_retry_structured_generation(state):
        failure = next(
            item for item in reversed(state.trace) if item.event == "answer_generation_failed"
        )
        state = _trace(
            state,
            deps,
            "remediate",
            "answer_generation_retry_scheduled",
            retry_number=1,
            retry_reason=failure.details.get("failure_category"),
        )
        sequence = _checkpoint(checkpoint_store, state, sequence)
        state = await generate_answer_node(
            state,
            deps,
            constraints=_structure_retry_constraints(state),
            stage=AnswerWorkflowStage.REMEDIATE,
        )
    sequence = _checkpoint(checkpoint_store, state, sequence)
    if state.candidate is None:
        return state, sequence
    state = _update(state, stage=AnswerWorkflowStage.CHECK)
    sequence = _checkpoint(checkpoint_store, state, sequence)
    state = await check_answer_node(
        state,
        deps,
        # 若首轮 Critic 已消费唯一语义检查预算，Web 后只执行确定性检查；
        # 初始内部不足直接走 Web 时，仍把 Critic 留给最终外部回答。
        use_critic=(action is ReflectionAction.WEB_SEARCH and state.budget.used.critic_calls == 0),
    )
    sequence = _checkpoint(checkpoint_store, state, sequence)
    if _can_rewrite_remediation_answer(state):
        state = _trace(
            state,
            deps,
            "remediate",
            "answer_generation_retry_scheduled",
            retry_number=1,
            retry_reason="abstention_or_incomplete",
        )
        state, sequence = await _generate_remediation_answer(
            state,
            deps,
            checkpoint_store,
            sequence,
            constraints=(
                "上次回答遗漏了已有 Evidence 能支持的内容或错误拒答。必须直接提取"
                "当前 Evidence 中能够回答问题的事实；只能使用现有 Evidence 与 facet，"
                "不得增加外部知识。"
            ),
            preserve_checked_draft=True,
        )
        sequence = _checkpoint(checkpoint_store, state, sequence)
        if state.stage is AnswerWorkflowStage.DECIDE:
            return state, sequence
        if state.candidate is not None:
            state = _update(state, stage=AnswerWorkflowStage.CHECK)
            state = await check_answer_node(
                state,
                deps,
                use_critic=(
                    action is ReflectionAction.WEB_SEARCH and state.budget.used.critic_calls == 0
                ),
            )
            sequence = _checkpoint(checkpoint_store, state, sequence)
    state = decide_answer_node(
        state,
        deps,
        allow_web=allow_web,
        internal_can_retrieve=False,
    )
    sequence = _checkpoint(checkpoint_store, state, sequence)
    return state, sequence


async def run_grounded_answer_workflow(
    correction: CorrectionRunResult,
    deps: AnswerWorkflowDependencies,
    *,
    allow_web: bool = False,
    checkpoint_store: AnswerCheckpointStore | None = None,
) -> GroundedAnswerResult:
    """运行固定回答状态机；任何补救之后只允许接受或保守终止。"""

    started_at = datetime.now(UTC)
    identity = build_answer_identity(
        correction,
        config_hash=grounded_answer_config_hash(deps.config),
        answer_prompt_version=deps.answer_prompt.version,
        critic_prompt_version=(deps.critic.prompt.version if deps.critic else "0" * 64),
        checker_version=deps.config.prompts.checker_version,
        policy_version=deps.config.prompts.policy_version,
        model_revision=deps.model_revision,
        search_provider=deps.config.web.provider,
        search_provider_version=deps.config.web.provider_version,
    )
    if checkpoint_store is not None:
        cached = checkpoint_store.load_result(identity)
        if cached is not None:
            return cached
        latest = checkpoint_store.load_latest(identity)
    else:
        latest = None

    # 只恢复已经完整落盘的纯计算阶段；调用前检查点无法证明外部调用未发生，必须保守停止。
    if latest is None:
        state = prepare_answer_node(identity, correction, deps)
        sequence = _checkpoint(checkpoint_store, state, 0)
        if not deps.config.enabled:
            state = finalize_answer_node(
                state,
                deps,
                started_at=started_at,
                forced_reason="grounded_answer_disabled",
            )
            if state.result is None:
                raise RuntimeError("disabled grounded answer workflow has no result")
            if checkpoint_store is not None:
                checkpoint_store.save(state, sequence)
                checkpoint_store.save_result(state.result)
                checkpoint_store.save_manifest(identity)
            return state.result
        if correction.stop.reason is StopReason.SUFFICIENT:
            state = await generate_answer_node(state, deps)
            sequence = _checkpoint(checkpoint_store, state, sequence)
            retry_structure = _can_retry_structured_generation(state)
            if retry_structure or (
                state.candidate is None and _can_retry_provider_generation(state)
            ):
                failure = next(
                    item
                    for item in reversed(state.trace)
                    if item.event == "answer_generation_failed"
                )
                state = _trace(
                    state,
                    deps,
                    "generate",
                    "answer_generation_retry_scheduled",
                    retry_number=1,
                    retry_reason=failure.details.get("failure_category"),
                )
                state, sequence = await _generate_remediation_answer(
                    state,
                    deps,
                    checkpoint_store,
                    sequence,
                    constraints=_structure_retry_constraints(state) if retry_structure else None,
                )
                sequence = _checkpoint(checkpoint_store, state, sequence)
            if state.candidate is not None:
                state = _update(state, stage=AnswerWorkflowStage.CHECK)
                sequence = _checkpoint(checkpoint_store, state, sequence)
                state = await check_answer_node(state, deps, use_critic=True)
                sequence = _checkpoint(checkpoint_store, state, sequence)
        if not _generation_budget_exhausted(state):
            state = decide_answer_node(
                state,
                deps,
                allow_web=allow_web,
                internal_can_retrieve=_can_reretrieve(state, deps),
            )
            sequence = _checkpoint(checkpoint_store, state, sequence)
            state, sequence = await _complete_decision(
                state,
                deps,
                allow_web=allow_web,
                checkpoint_store=checkpoint_store,
                sequence=sequence,
            )
        forced_reason = None
    else:
        state = latest.state
        sequence = latest.sequence + 1
        forced_reason = "recovery_uncertain_external_call"
        if (
            state.stage
            in {
                AnswerWorkflowStage.GENERATE,
                AnswerWorkflowStage.REMEDIATE,
            }
            and state.candidate is not None
        ):
            use_critic = bool(
                state.decision is None or state.decision.action is ReflectionAction.WEB_SEARCH
            )
            state = _update(state, stage=AnswerWorkflowStage.CHECK)
            sequence = _checkpoint(checkpoint_store, state, sequence)
            state = await check_answer_node(state, deps, use_critic=use_critic)
            sequence = _checkpoint(checkpoint_store, state, sequence)
            state = decide_answer_node(
                state,
                deps,
                allow_web=allow_web,
                internal_can_retrieve=_can_reretrieve(state, deps),
            )
            sequence = _checkpoint(checkpoint_store, state, sequence)
            decision = state.decision
            if decision is not None and decision.action in {
                ReflectionAction.ACCEPT,
                ReflectionAction.CONSERVATIVE_STOP,
            }:
                forced_reason = None
        elif state.stage is AnswerWorkflowStage.CHECK:
            state = decide_answer_node(
                state,
                deps,
                allow_web=allow_web,
                internal_can_retrieve=_can_reretrieve(state, deps),
            )
            sequence = _checkpoint(checkpoint_store, state, sequence)
            decision = state.decision
            if decision is not None and decision.action in {
                ReflectionAction.ACCEPT,
                ReflectionAction.CONSERVATIVE_STOP,
            }:
                forced_reason = None
        elif (
            state.stage is AnswerWorkflowStage.DECIDE
            and state.decision is not None
            and state.decision.action
            in {ReflectionAction.ACCEPT, ReflectionAction.CONSERVATIVE_STOP}
        ):
            forced_reason = None

    generation_events = [
        item
        for item in state.trace
        if item.event in {"answer_generated", "answer_generation_failed"}
    ]
    generation_failed = bool(
        generation_events and generation_events[-1].event == "answer_generation_failed"
    )
    if generation_failed:
        forced_reason = "answer_generation_failed"
    elif any(
        item.event == "web_failed"
        and item.details.get("failure_category") == "evidence_assessment_failed"
        for item in state.trace
    ):
        forced_reason = "evidence_assessment_failed"
    elif any(item.event == "web_failed" for item in state.trace):
        forced_reason = "web_search_failed"
    elif state.decision is None:
        forced_reason = "workflow_has_no_decision"
    elif state.decision.action not in {
        ReflectionAction.ACCEPT,
        ReflectionAction.CONSERVATIVE_STOP,
    }:
        forced_reason = "remediation_failed"
    state = finalize_answer_node(
        state,
        deps,
        started_at=started_at,
        forced_reason=forced_reason,
    )
    if state.result is None:
        raise RuntimeError("grounded answer workflow completed without a result")
    if checkpoint_store is not None:
        checkpoint_store.save(state, sequence)
        checkpoint_store.save_result(state.result)
        checkpoint_store.save_manifest(identity)
    return state.result

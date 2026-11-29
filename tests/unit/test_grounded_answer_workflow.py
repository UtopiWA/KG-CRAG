"""回答反思工作流的离线分支、预算与恢复测试。"""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kg_crag.answering import build_answer_identity
from kg_crag.answering.config import (
    GroundedAnswerConfig,
    WebSearchConfig,
    grounded_answer_config_hash,
)
from kg_crag.answering.prompt import load_structured_prompt
from kg_crag.application.services import GroundedAnswerQueryAdapter
from kg_crag.correction.config import CorrectiveWorkflowConfig
from kg_crag.correction.coverage import build_coverage_matrix
from kg_crag.correction.executor import ActionExecutor, RetrieverTool
from kg_crag.correction.identity import build_run_identity
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.correction.sufficiency import assess_sufficiency
from kg_crag.errors import KGCRAGError
from kg_crag.models import (
    AnswerCheckCode,
    AnswerFinding,
    AnswerStopReason,
    ApplicationMode,
    BudgetLedger,
    BudgetUsage,
    ConditionKind,
    CorrectionAction,
    CorrectionRunResult,
    CorrectionState,
    ErrorCode,
    ErrorDetail,
    Evidence,
    EvidenceRequirement,
    EvidenceSourceType,
    FacetKind,
    GroundedAnswerResult,
    QueryRequest,
    SatisfactionCondition,
    SearchResult,
    StopReason,
    StopResult,
    WebSourceType,
)
from kg_crag.models.research import SemanticAssessmentConfig
from kg_crag.providers import LLMGeneration, MockLLMProvider, MockSearchProvider
from kg_crag.retrieval.mock import MockRetriever
from kg_crag.retrieval.planning import QueryPlanner, QueryPlanningConfig
from kg_crag.workflow.answer import run_grounded_answer_workflow
from kg_crag.workflow.answer_artifacts import AnswerCheckpointStore
from kg_crag.workflow.nodes import AnswerWorkflowDependencies, prepare_answer_node


class QueueLLM:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        del system_prompt, temperature
        self.calls.append(prompt)
        if not self.responses:
            raise AssertionError("unexpected LLM call")
        return self.responses.pop(0)


class UsageQueueLLM(QueueLLM):
    async def generate_with_usage(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> LLMGeneration:
        content = await self.generate(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
        )
        return LLMGeneration(content=content, input_tokens=120, output_tokens=40)


@pytest.mark.parametrize("repair_succeeds", [True, False])
async def test_invalid_schema_retry_does_not_replay_visible_stream(repair_succeeds: bool) -> None:
    from kg_crag.workflow.progress import observe_answer_drafts

    class StreamingQueue(UsageQueueLLM):
        stream_calls = 0

        async def generate_stream(
            self,
            prompt: str,
            *,
            on_text: Callable[[str], None],
            system_prompt: str | None = None,
            temperature: float = 0,
        ) -> LLMGeneration:
            self.stream_calls += 1
            response = await self.generate_with_usage(prompt)
            on_text(response.content)
            return replace(response, streamed=True)

    malformed = json.loads(_answer_json())
    malformed["unexpected"] = "not a supported field"
    bad = json.dumps(malformed)
    llm = StreamingQueue([bad, _answer_json() if repair_succeeds else bad])
    drafts: list[str] = []
    with observe_answer_drafts(drafts.append):
        result = await run_grounded_answer_workflow(
            _correction(StopReason.SUFFICIENT, evidence=[_evidence()]), _deps(llm)
        )
    assert llm.stream_calls == 1 and len(llm.calls) == 2
    assert "unexpected:extra_forbidden" in llm.calls[1]
    assert drafts.count("") == 1
    assert result.stop_reason is (
        AnswerStopReason.ACCEPTED if repair_succeeds else AnswerStopReason.GENERATION_FAILED
    )
    if not repair_succeeds:
        assert "格式" in result.answer


class RetryableQueueLLM(QueueLLM):
    def __init__(self, responses: list[str]) -> None:
        super().__init__(responses)
        self.failed_once = False
        # 与实时 GLM Provider 的单次输出上限一致，防止测试绕过真实预算约束。
        self.max_output_tokens = 1600

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        if not self.failed_once:
            self.failed_once = True
            self.calls.append(prompt)
            raise KGCRAGError(
                ErrorDetail(
                    code=ErrorCode.EXTERNAL_SERVICE,
                    message="temporary provider failure",
                    retryable=True,
                    context={"status": 503, "error_type": "ServiceUnavailable"},
                )
            )
        return await super().generate(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
        )


class StubCritic:
    def __init__(self, *, localized: bool = True) -> None:
        self.prompt = load_structured_prompt(
            Path("prompts/answer-critic-v2.txt"),
            placeholders={"question", "claims", "evidence_context", "facets", "conflicts"},
        )
        self.calls = 0
        self.localized = localized

    async def evaluate(self, **values: object) -> list[AnswerFinding]:
        self.calls += 1
        candidate = values["candidate"]
        claim = candidate.claims[0]  # type: ignore[union-attr]
        return [
            AnswerFinding(
                code=AnswerCheckCode.UNSUPPORTED,
                reason="claim is broader than excerpt",
                claim_ids=[claim.claim_id] if self.localized else [],
                citation_ids=claim.citation_ids,
                facet_ids=claim.facet_ids,
            )
        ]


class FailingSearch:
    def __init__(self) -> None:
        self.calls = 0

    async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
        del query, max_results
        self.calls += 1
        raise TimeoutError("bounded timeout")


def _facet() -> EvidenceRequirement:
    return EvidenceRequirement(
        facet_id="facet-" + "a" * 16,
        question_id="q1",
        kind=FacetKind.CONTENT,
        description="skill library architecture",
        expected_evidence_types=[EvidenceSourceType.CHUNK],
        condition=SatisfactionCondition(
            kind=ConditionKind.TERMS,
            terms=["skill", "library"],
            min_term_matches=2,
        ),
    )


def _evidence() -> Evidence:
    return Evidence(
        evidence_id="ev-1",
        content="The architecture uses a skill library.",
        source_type=EvidenceSourceType.CHUNK,
        source_id="chunk-1",
        paper_id="paper-1",
    )


def _correction(
    reason: StopReason,
    *,
    evidence: list[Evidence] | None = None,
    retrieval_round: int = 1,
    facets: list[EvidenceRequirement] | None = None,
) -> CorrectionRunResult:
    facets = facets if facets is not None else [_facet()]
    candidates = evidence or []
    matrix = build_coverage_matrix(facets, candidates, rule_version="coverage-v1")
    sufficiency = assess_sufficiency(
        facets,
        candidates,
        matrix,
        min_support=0.1,
        min_sources=1,
        max_selected=8,
    )
    by_id = {item.evidence_id: item for item in candidates}
    selected = [by_id[item] for item in sufficiency.selected_evidence_ids]
    identity = build_run_identity(
        "What architecture is used?",
        facets,
        candidates,
        config_hash="a" * 64,
        prompt_version="prompt-v1",
        model_revision="model-v1",
        corpus_snapshot="corpus-v1",
        dense_version="dense-v1",
        sparse_version="sparse-v1",
        graph_version="graph-v1",
        rules_version="rules-v1",
        coverage_version="coverage-v1",
        policy_version="policy-v1",
    )
    budget = BudgetLedger(used=BudgetUsage(retrieval_rounds=retrieval_round))
    stop = StopResult(
        reason=reason,
        message=reason.value,
        missing_facet_ids=sufficiency.missing_required_facet_ids,
        selected_evidence_ids=sufficiency.selected_evidence_ids,
        budget=budget,
    )
    state = CorrectionState(
        identity=identity,
        question_id="q1",
        question="What architecture is used?",
        facets=facets,
        candidates=candidates,
        selected_evidence=selected,
        coverage_matrix=matrix,
        sufficiency=sufficiency,
        retrieval_round=retrieval_round,
        budget=budget,
        stop=stop,
    )
    now = datetime.now(UTC)
    return CorrectionRunResult(
        identity=identity,
        state=state,
        stop=stop,
        started_at=now,
        finished_at=now,
    )


def _answer_json(text: str = "It uses a skill library.") -> str:
    return json.dumps(
        {
            "claims": [
                {
                    "text": text,
                    "claim_type": "fact",
                    "citation_ids": ["E1"],
                    "facet_ids": [_facet().facet_id],
                }
            ],
            "confidence": 0.8,
        }
    )


def _two_claim_answer_json() -> str:
    payload = json.loads(_answer_json("Broad unsupported claim."))
    payload["claims"].append(
        {
            "text": "It uses a skill library.",
            "claim_type": "fact",
            "citation_ids": ["E1"],
            "facet_ids": [_facet().facet_id],
        }
    )
    return json.dumps(payload)


def _deps(
    llm: QueueLLM,
    *,
    config: GroundedAnswerConfig | None = None,
    search: object | None = None,
    critic: object | None = None,
    corrective: CorrectiveWorkflowConfig | None = None,
    executor: ActionExecutor | None = None,
) -> AnswerWorkflowDependencies:
    selected = config or GroundedAnswerConfig(
        enabled=True,
        critic={"enabled": False},
        web={"enabled": False, "provider": "disabled"},
    )
    return AnswerWorkflowDependencies(
        config=selected,
        llm=llm,
        answer_prompt=load_structured_prompt(
            Path(selected.prompts.answer_path),
            placeholders={"question", "facets", "evidence_context", "constraints"},
        ),
        critic=critic,  # type: ignore[arg-type]
        search_provider=search,  # type: ignore[arg-type]
        correction_config=corrective,
        action_executor=executor,
        model_revision="mock-v1",
    )


@pytest.mark.asyncio
async def test_internal_sufficient_answers_without_web_and_nodes_do_not_mutate() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([_answer_json()])
    search = MockSearchProvider([])
    deps = _deps(llm, search=search)
    identity = __import__("kg_crag.answering", fromlist=["build_answer_identity"])
    answer_identity = identity.build_answer_identity(
        correction,
        config_hash="b" * 64,
        answer_prompt_version=deps.answer_prompt.version,
        critic_prompt_version="0" * 64,
        checker_version=deps.config.prompts.checker_version,
        policy_version=deps.config.prompts.policy_version,
        model_revision="mock-v1",
        search_provider="disabled",
        search_provider_version="disabled-v1",
    )
    prepared = prepare_answer_node(answer_identity, correction, deps)
    before = prepared.model_dump(mode="json")
    result = await run_grounded_answer_workflow(correction, deps, allow_web=True)
    assert prepared.model_dump(mode="json") == before
    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert result.used_external is False
    assert search.calls == []
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_disabled_workflow_returns_conservative_result_without_calls() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([])
    result = await run_grounded_answer_workflow(
        correction,
        _deps(
            llm,
            config=GroundedAnswerConfig(
                enabled=False,
                critic={"enabled": False},
                web={"enabled": False, "provider": "disabled"},
            ),
        ),
    )
    assert result.stop_reason is AnswerStopReason.CONSERVATIVE
    assert not llm.calls


@pytest.mark.asyncio
async def test_generation_failure_is_classified_without_exposing_raw_response() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM(["not-json", "still-not-json"])
    result = await run_grounded_answer_workflow(correction, _deps(llm))

    assert result.stop_reason is AnswerStopReason.GENERATION_FAILED
    assert result.errors[-1].context == {"failure_category": "invalid_json"}
    failure = next(item for item in result.trace if item.event == "answer_generation_failed")
    assert failure.details["failure_category"] == "invalid_json"
    assert failure.details["usage_estimated"] is True
    assert len(llm.calls) == 2
    assert result.budget.answer.used.answer_calls == 2
    assert "not-json" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid_json", "invalid_schema", "duplicate_identifier"])
async def test_sufficient_evidence_gets_one_structured_repair(failure: str) -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    malformed = json.loads(_answer_json())
    if failure == "invalid_schema":
        malformed["claims"][0]["citation_ids"] = []
        malformed["claims"][0]["facet_ids"] = []
    elif failure == "duplicate_identifier":
        malformed["claims"].append(malformed["claims"][0])
    raw = "{incomplete" if failure == "invalid_json" else json.dumps(malformed)
    llm = QueueLLM([raw, _answer_json()])
    search = MockSearchProvider([])
    result = await run_grounded_answer_workflow(correction, _deps(llm, search=search))
    retry = next(item for item in result.trace if item.event == "answer_generation_retry_scheduled")
    assert retry.details["retry_reason"] == failure
    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert result.citations[0].evidence_id == "ev-1"
    assert result.budget.internal.used.retrieval_rounds == 1
    assert search.calls == []
    assert len(llm.calls) == 2
    assert "简短且合法的 JSON" in llm.calls[1]


@pytest.mark.asyncio
async def test_structured_repair_obeys_generation_budget() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM(["{incomplete"])
    deps = _deps(llm)
    budget = deps.config.budget.model_copy(update={"answer_calls": 1})
    result = await run_grounded_answer_workflow(
        correction, replace(deps, config=deps.config.model_copy(update={"budget": budget}))
    )
    assert result.stop_reason is AnswerStopReason.GENERATION_FAILED
    assert len(llm.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("localized", [True, False])
async def test_failed_rewrite_only_recovers_verifiable_checked_claims(localized: bool) -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([_two_claim_answer_json(), "{invalid rewrite"])
    critic = StubCritic(localized=localized)
    deps = _deps(llm, critic=critic)
    config = deps.config.model_copy(
        update={"critic": deps.config.critic.model_copy(update={"enabled": True})}
    )
    result = await run_grounded_answer_workflow(correction, replace(deps, config=config))

    assert result.stop_reason is AnswerStopReason.GENERATION_FAILED
    assert result.evaluation is not None and result.evaluation.critic_used
    assert not result.evaluation.acceptable
    assert "Broad unsupported claim." not in result.answer
    assert [item.text for item in result.claims] == (
        ["It uses a skill library."] if localized else []
    )
    assert [item.evidence_id for item in result.citations] == (["ev-1"] if localized else [])
    assert len(llm.calls) == 2
    assert critic.calls == 1
    assert any(item.event == "checked_draft_restored_for_fallback" for item in result.trace)


@pytest.mark.asyncio
async def test_retryable_provider_failure_gets_one_traceable_retry() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = RetryableQueueLLM([_answer_json()])

    result = await run_grounded_answer_workflow(correction, _deps(llm))

    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert len(llm.calls) == 2
    assert any(item.event == "answer_generation_retry_scheduled" for item in result.trace)
    failures = [item for item in result.trace if item.event == "answer_generation_failed"]
    assert failures[0].details["provider_status"] == 503
    assert failures[0].details["retryable"] is True


@pytest.mark.asyncio
async def test_abstention_claim_is_regenerated_instead_of_accepted() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    refusal = _answer_json("暂无可安全陈述的结论。")
    llm = QueueLLM([refusal, _answer_json()])

    result = await run_grounded_answer_workflow(correction, _deps(llm))

    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert "skill library" in result.answer
    assert len(llm.calls) == 2
    decisions = [
        item.details.get("action") for item in result.trace if item.event == "reflection_decided"
    ]
    assert decisions == ["regenerate", "accept"]


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_rewrite", [False, True])
async def test_regeneration_with_long_context(tmp_path: Path, allow_rewrite: bool) -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    supported_text = "The architecture uses a skill library."
    response = json.loads(_answer_json(supported_text))
    response["claims"].extend(json.loads(_answer_json("暂无可安全陈述的结论。"))["claims"])
    llm = QueueLLM([json.dumps(response, ensure_ascii=False), _answer_json(supported_text)])
    deps = _deps(llm)
    if not allow_rewrite:
        budget = deps.config.budget.model_copy(update={"context_chars": 16_000})
        deps = replace(deps, config=deps.config.model_copy(update={"budget": budget}))
    prompt_path = tmp_path / "long-prompt.txt"
    prompt_path.write_text(deps.answer_prompt.template + "\n" + "x" * 8100, encoding="utf-8")
    deps = replace(
        deps,
        answer_prompt=load_structured_prompt(
            prompt_path, placeholders=set(deps.answer_prompt.placeholders)
        ),
    )

    result = await run_grounded_answer_workflow(correction, deps)

    if allow_rewrite:
        assert len(llm.calls) == 2
        assert all(len(prompt) <= 16_000 for prompt in llm.calls)
        assert result.budget.answer.used.context_chars == sum(map(len, llm.calls))
        assert result.budget.answer.used.context_chars > 16_000
        assert result.stop_reason is AnswerStopReason.ACCEPTED
        assert result.claims[0].text == supported_text
        return
    assert len(llm.calls) == 1
    assert len(llm.calls[0]) > deps.config.budget.context_chars // 2
    assert result.stop_reason is AnswerStopReason.BUDGET_EXHAUSTED
    assert len(result.claims) == len(result.citations) == 1
    assert result.claims[0].text == supported_text
    assert result.answer == f"{supported_text} [E1]\n以上为本轮可确认的部分结论。"
    assert result.budget.answer.used.answer_calls == 1
    assert result.budget.answer.reserved.answer_calls == 0
    skipped = next(item for item in result.trace if item.event == "answer_generation_skipped")
    assert skipped.details == {
        "reason": "answer_generation_budget_exhausted",
        "budget_dimensions": "context_chars",
    }


@pytest.mark.asyncio
async def test_configured_generation_budget_is_applied_before_first_call() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([])
    deps = _deps(llm)
    budget = deps.config.budget.model_copy(update={"answer_calls": 0})
    deps = replace(deps, config=deps.config.model_copy(update={"budget": budget}))

    result = await run_grounded_answer_workflow(correction, deps)

    assert llm.calls == []
    assert result.stop_reason is AnswerStopReason.BUDGET_EXHAUSTED
    assert result.budget.answer.limit.answer_calls == 0
    assert result.budget.answer.used.answer_calls == 0
    skipped = next(item for item in result.trace if item.event == "answer_generation_skipped")
    assert skipped.details["budget_dimensions"] == "answer_calls"


@pytest.mark.asyncio
async def test_regeneration_accepts_supported_fact_with_unbound_uncertainty_boundary() -> None:
    """重写可保留无引用的不确定性边界，事实部分仍须通过逐条绑定校验。"""

    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    rewritten = json.loads(_answer_json())
    rewritten["claims"].append(
        {
            "text": "Other implementation details remain uncertain.",
            "claim_type": "uncertain",
            "citation_ids": [],
            "facet_ids": [],
        }
    )
    llm = QueueLLM(
        [
            _answer_json("提供的 Evidence 未包含回答所需的具体信息。"),
            json.dumps(rewritten),
        ]
    )

    result = await run_grounded_answer_workflow(correction, _deps(llm))

    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert len(result.claims) == 2
    assert result.claims[1].citation_ids == []


@pytest.mark.asyncio
async def test_provider_actual_usage_replaces_character_estimate() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    result = await run_grounded_answer_workflow(
        correction,
        _deps(UsageQueueLLM([_answer_json()])),
    )

    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert result.budget.answer.used.input_tokens == 120
    assert result.budget.answer.used.output_tokens == 40
    generated = next(item for item in result.trace if item.event == "answer_generated")
    assert generated.details["usage_estimated"] is False


@pytest.mark.asyncio
async def test_web_only_triggers_for_internal_knowledge_missing() -> None:
    correction = _correction(StopReason.INTERNAL_KNOWLEDGE_MISSING)
    llm = QueueLLM([_answer_json()])
    result = SearchResult(
        provider_result_id="r1",
        title="Paper",
        url="https://arxiv.org/abs/1234.5678",
        accessed_at=datetime.now(UTC),
        excerpt="The architecture uses a skill library.",
        source_type=WebSourceType.ARXIV,
        score=0.9,
    )
    search = MockSearchProvider([result])
    config = GroundedAnswerConfig(
        enabled=True,
        critic={"enabled": False},
        web=WebSearchConfig(enabled=True, provider="mock"),
    )
    planner_llm = QueueLLM(
        [
            json.dumps(
                {
                    "dense": "skill library architecture",
                    "sparse": "skill library",
                    "web": "architecture skill library paper",
                }
            )
        ]
    )
    dependencies = replace(
        _deps(llm, config=config, search=search),
        query_planner=QueryPlanner(planner_llm, QueryPlanningConfig(), "query-prompt-v1"),
    )
    answer = await run_grounded_answer_workflow(correction, dependencies, allow_web=True)
    assert answer.stop_reason is AnswerStopReason.ACCEPTED
    assert answer.used_external is True
    assert answer.external_evidence[0].external is True
    assert len(search.calls) == 1
    assert answer.budget.answer.used.web_calls == 1
    assert search.calls[0]["query"] == "architecture skill library paper"
    assert answer.budget.internal.used.llm_calls == correction.state.budget.used.llm_calls + 1


@pytest.mark.asyncio
async def test_web_precedes_retrieval_when_internal_search_has_no_positive_gain() -> None:
    """内部纠错已经无正向收益时，显式允许的 Web 不应被重复内部检索吞掉。"""

    correction = _correction(StopReason.NO_POSITIVE_GAIN, retrieval_round=1)
    internal = MockRetriever([])
    corrective = CorrectiveWorkflowConfig()
    executor = ActionExecutor(
        {CorrectionAction.HYBRID: RetrieverTool(internal)},
        max_candidates=20,
        bounds=corrective.actions,
    )
    web_result = SearchResult(
        provider_result_id="r-no-gain",
        title="Paper",
        url="https://arxiv.org/abs/1234.5678",
        accessed_at=datetime.now(UTC),
        excerpt="The architecture uses a skill library.",
        source_type=WebSourceType.ARXIV,
        score=0.9,
    )
    search = MockSearchProvider([web_result])
    config = GroundedAnswerConfig(
        enabled=True,
        critic={"enabled": False},
        web=WebSearchConfig(enabled=True, provider="mock"),
    )

    answer = await run_grounded_answer_workflow(
        correction,
        _deps(
            QueueLLM([_answer_json()]),
            config=config,
            search=search,
            corrective=corrective,
            executor=executor,
        ),
        allow_web=True,
    )

    assert answer.stop_reason is AnswerStopReason.ACCEPTED
    assert answer.used_external is True
    assert len(search.calls) == 1
    assert internal.calls == []


@pytest.mark.asyncio
async def test_web_generation_gets_one_structured_output_retry() -> None:
    """Web 已消费补救轮次后，格式错误仍可使用剩余生成预算重写一次。"""

    correction = _correction(StopReason.INTERNAL_KNOWLEDGE_MISSING)
    result = SearchResult(
        provider_result_id="structured-retry",
        title="Skill library architecture",
        url="https://arxiv.org/abs/1234.5678",
        accessed_at=datetime.now(UTC),
        excerpt="The architecture uses a reusable skill library for unfamiliar tasks.",
        source_type=WebSourceType.ARXIV,
        score=0.9,
    )
    search = MockSearchProvider([result])
    llm = QueueLLM(["not-json", _answer_json()])
    config = GroundedAnswerConfig(
        enabled=True,
        critic={"enabled": False},
        web=WebSearchConfig(enabled=True, provider="mock"),
    )

    answer = await run_grounded_answer_workflow(
        correction,
        _deps(llm, config=config, search=search),
        allow_web=True,
    )

    assert answer.stop_reason is AnswerStopReason.ACCEPTED
    assert len(llm.calls) == 2
    retry = next(item for item in answer.trace if item.event == "answer_generation_retry_scheduled")
    assert retry.details["retry_reason"] == "invalid_json"


@pytest.mark.asyncio
async def test_web_answer_refusal_gets_one_evidence_bounded_rewrite() -> None:
    """Web 结果已绑定 facet 时，模型错误拒答可重写但不得再次搜索。"""

    correction = _correction(StopReason.INTERNAL_KNOWLEDGE_MISSING)
    result = SearchResult(
        provider_result_id="refusal-rewrite",
        title="Skill library architecture",
        url="https://arxiv.org/abs/1234.5678",
        accessed_at=datetime.now(UTC),
        excerpt="The architecture uses a reusable skill library for unfamiliar tasks.",
        source_type=WebSourceType.ARXIV,
        score=0.9,
    )
    search = MockSearchProvider([result])
    llm = QueueLLM(
        [
            _answer_json("提供的 Evidence 未包含回答所需的具体信息。"),
            _answer_json("The architecture uses a reusable skill library."),
        ]
    )
    config = GroundedAnswerConfig(
        enabled=True,
        critic={"enabled": False},
        web=WebSearchConfig(enabled=True, provider="mock"),
    )

    answer = await run_grounded_answer_workflow(
        correction,
        _deps(llm, config=config, search=search),
        allow_web=True,
    )

    assert answer.stop_reason is AnswerStopReason.ACCEPTED
    assert len(llm.calls) == 2
    assert len(search.calls) == 1
    retry = [item for item in answer.trace if item.event == "answer_generation_retry_scheduled"]
    assert retry[-1].details["retry_reason"] == "abstention_or_incomplete"


@pytest.mark.asyncio
async def test_web_disabled_and_failed_return_explicit_conservative_boundary() -> None:
    correction = _correction(StopReason.INTERNAL_KNOWLEDGE_MISSING)
    disabled_llm = QueueLLM([])
    disabled = await run_grounded_answer_workflow(correction, _deps(disabled_llm), allow_web=False)
    assert disabled.stop_reason is AnswerStopReason.CONSERVATIVE
    assert disabled.missing_required_facet_ids == [_facet().facet_id]
    assert not disabled_llm.calls

    failing = FailingSearch()
    config = GroundedAnswerConfig(
        enabled=True,
        critic={"enabled": False},
        web=WebSearchConfig(enabled=True, provider="mock"),
    )
    failed = await run_grounded_answer_workflow(
        correction,
        _deps(QueueLLM([]), config=config, search=failing),
        allow_web=True,
    )
    assert failed.stop_reason in {AnswerStopReason.CONSERVATIVE, AnswerStopReason.SEARCH_FAILED}
    assert failing.calls == 1
    assert failed.errors


@pytest.mark.parametrize(
    "mode", ["empty", "unsupported", "assessment_failed", "supported", "long_query"]
)
async def test_web_support_gate_and_public_process(mode: str) -> None:
    source = SearchResult(
        provider_result_id="web-fixture",
        title="Research paper",
        url="https://arxiv.org/abs/1234.5678",
        accessed_at=datetime.now(UTC),
        excerpt="The architecture uses a skill library.",
        source_type=WebSourceType.ARXIV,
        score=0.9,
    )
    search = MockSearchProvider([] if mode == "empty" else [source])
    has_support = mode in {"supported", "long_query"}
    llm = QueueLLM([_answer_json()] if has_support else [])
    config = GroundedAnswerConfig(
        enabled=True, critic={"enabled": False}, web=WebSearchConfig(enabled=True, provider="mock")
    )
    deps = _deps(llm, config=config, search=search)
    if mode == "long_query":
        query = "skill library architecture " + "detailed evidence " * 20
        planner = QueueLLM([json.dumps({"dense": query, "sparse": query, "web": query})])
        deps = replace(deps, query_planner=QueryPlanner(planner, QueryPlanningConfig(), "p"))
    elif not has_support:
        deps = replace(
            deps,
            semantic_assessor=SemanticEvidenceAssessor(
                MockLLMProvider("invalid" if mode == "assessment_failed" else '{"supports":[]}'),
                SemanticAssessmentConfig(),
                "p",
            ),
        )
    result = await run_grounded_answer_workflow(
        _correction(StopReason.INTERNAL_KNOWLEDGE_MISSING), deps, allow_web=True
    )
    assert len(llm.calls) == (1 if has_support else 0)
    expected = {
        "empty": AnswerStopReason.CONSERVATIVE,
        "unsupported": AnswerStopReason.CONSERVATIVE,
        "assessment_failed": AnswerStopReason.EXECUTION_FAILED,
        "supported": AnswerStopReason.ACCEPTED,
        "long_query": AnswerStopReason.ACCEPTED,
    }
    assert result.stop_reason is expected[mode]
    if mode == "unsupported":
        assert "证据不足" in result.answer
        assert not any(e.event == "answer_generation_failed" for e in result.trace)

    async def execute(request: QueryRequest) -> GroundedAnswerResult:
        return result

    response = await GroundedAnswerQueryAdapter(execute).query(
        QueryRequest(question="What architecture is used?", mode=ApplicationMode.LIVE),
        request_id="fixture-web-process",
    )
    assert len(response.actions) == 1
    action = response.actions[0]
    assert action.action == "web_search"
    assert action.web_query == search.calls[0]["query"]
    if mode == "long_query":
        assert len(action.web_query or "") > 300
        feedback = json.loads(planner.calls[0])["feedback"]
        assert feedback["missing_requirements"]
        assert feedback["gap_reasons"]
    assert action.result_count == (0 if mode == "empty" else 1)
    assert action.status == (
        "failed" if mode == "assessment_failed" else "succeeded" if has_support else "empty"
    )
    assert action.target_facet_ids == [_facet().facet_id]
    step = response.retrieval_steps[-1]
    assert step.phase == "supplemental" and step.action == "web_search"
    assert step.queries[0].query == search.calls[0]["query"]
    assert step.queries[0].status == action.status


async def test_unsupported_web_does_not_discard_existing_internal_partial_answer() -> None:
    extra = _facet().model_copy(
        update={
            "facet_id": "facet-" + "b" * 16,
            "description": "limitations",
            "condition": SatisfactionCondition(kind=ConditionKind.TERMS, terms=["limitations"]),
        }
    )
    correction = _correction(
        StopReason.INTERNAL_KNOWLEDGE_MISSING, evidence=[_evidence()], facets=[_facet(), extra]
    )
    llm = QueueLLM([_answer_json(), _answer_json()])
    config = GroundedAnswerConfig(
        enabled=True, critic={"enabled": False}, web=WebSearchConfig(enabled=True, provider="mock")
    )
    deps = replace(
        _deps(llm, config=config, search=MockSearchProvider([])),
        semantic_assessor=SemanticEvidenceAssessor(
            MockLLMProvider('{"supports":[]}'), SemanticAssessmentConfig(), "p"
        ),
    )
    result = await run_grounded_answer_workflow(correction, deps, allow_web=True)
    assert llm.calls
    assert "skill library" in result.answer
    assert result.citations
    assert result.stop_reason is AnswerStopReason.CONSERVATIVE


@pytest.mark.parametrize(
    "code",
    [
        AnswerCheckCode.SOURCE_MISMATCH,
        AnswerCheckCode.UNSUPPORTED,
        AnswerCheckCode.WRONG_ATTRIBUTION,
        AnswerCheckCode.FACET_MISMATCH,
    ],
)
async def test_final_web_validation_gap_survives_earlier_coverage(code: AnswerCheckCode) -> None:
    class RejectingCritic(StubCritic):
        async def evaluate(self, **values: object) -> list[AnswerFinding]:
            self.calls += 1
            candidate = values["candidate"]
            return [
                AnswerFinding(
                    code=code,
                    reason="fixture mismatch",
                    citation_ids=candidate.claims[0].citation_ids,  # type: ignore[union-attr]
                )
            ]

    search = MockSearchProvider(
        [
            SearchResult(
                provider_result_id="web-supported",
                title="Architecture paper",
                url="https://arxiv.org/abs/1234.5678",
                accessed_at=datetime.now(UTC),
                excerpt="The architecture uses a skill library.",
                source_type=WebSourceType.ARXIV,
                score=0.9,
            )
        ]
    )
    llm = QueueLLM([_answer_json()])
    critic = RejectingCritic()
    config = GroundedAnswerConfig(enabled=True, web=WebSearchConfig(enabled=True, provider="mock"))
    result = await run_grounded_answer_workflow(
        _correction(StopReason.INTERNAL_KNOWLEDGE_MISSING),
        _deps(llm, config=config, search=search, critic=critic),
        allow_web=True,
    )
    assert any(item.matched for item in result.external_coverage)
    assert result.stop_reason is AnswerStopReason.CONSERVATIVE
    assert result.missing_required_facet_ids == [_facet().facet_id]
    assert "核查" in result.answer
    assert len(llm.calls) == 1 and critic.calls == 1 and len(search.calls) == 1
    final_decision = [e for e in result.trace if e.event == "reflection_decided"][-1]
    assert final_decision.details["missing_facets"] == 1

    async def execute(request: QueryRequest) -> GroundedAnswerResult:
        return result

    response = await GroundedAnswerQueryAdapter(execute).query(
        QueryRequest(question="What architecture?", mode=ApplicationMode.LIVE),
        request_id="check-gap",
    )
    assert response.validation_codes == [code.value]
    assert response.facets[0].status.value == "missing"
    assert response.facets[0].reason == "answer_validation_failed"
    assert response.actions[-1].matched_facet_count == 1


@pytest.mark.asyncio
async def test_critic_can_trigger_exactly_one_bounded_regeneration() -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([_two_claim_answer_json(), _answer_json("Skill library.")])
    critic = StubCritic()
    config = GroundedAnswerConfig(enabled=True, web={"enabled": False, "provider": "disabled"})
    result = await run_grounded_answer_workflow(
        correction, _deps(llm, config=config, critic=critic)
    )
    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert len(llm.calls) == 2
    assert critic.calls == 1
    assert result.budget.answer.used.answer_calls == 2
    assert result.budget.answer.used.critic_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_remediation", [True, False])
async def test_critic_evidence_gap_can_trigger_web_without_second_critic_call(
    valid_remediation: bool,
) -> None:
    """Critic 指出的来源缺口应进入 Web，最终检查不得因重复 Critic 超预算。"""

    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    critic = StubCritic()
    search = MockSearchProvider(
        [
            SearchResult(
                provider_result_id="critic-web",
                title="Skill library architecture",
                url="https://arxiv.org/abs/1234.5678",
                accessed_at=datetime.now(UTC),
                excerpt=(
                    "The agent architecture uses a reusable skill library for planning "
                    "and execution across unfamiliar tasks."
                ),
                source_type=WebSourceType.ARXIV,
                score=0.9,
            )
        ]
    )
    config = GroundedAnswerConfig(
        enabled=True,
        web=WebSearchConfig(enabled=True, provider="mock"),
    )
    replacement = _answer_json("Skill library.") if valid_remediation else "{invalid"

    result = await run_grounded_answer_workflow(
        correction,
        _deps(
            QueueLLM([_two_claim_answer_json(), replacement]),
            config=config,
            search=search,
            critic=critic,
        ),
        allow_web=True,
    )

    expected = (
        AnswerStopReason.ACCEPTED if valid_remediation else AnswerStopReason.GENERATION_FAILED
    )
    assert result.stop_reason is expected
    if not valid_remediation:
        assert not result.claims
        assert not result.citations
        assert not any(item.event == "checked_draft_restored_for_fallback" for item in result.trace)
    assert result.used_external is True
    assert critic.calls == 1
    assert len(search.calls) == 1
    assert any(
        item.event == "reflection_decided" and item.details.get("action") == "web_search"
        for item in result.trace
    )
    assert result.budget.answer.used.reflection_rounds == 1


@pytest.mark.asyncio
async def test_reretrieval_reuses_internal_executor_and_original_budget() -> None:
    correction = _correction(StopReason.NO_POSITIVE_GAIN, retrieval_round=1)
    retriever = MockRetriever([_evidence()])
    corrective = CorrectiveWorkflowConfig()
    executor = ActionExecutor(
        {CorrectionAction.HYBRID: RetrieverTool(retriever)},
        max_candidates=20,
        bounds=corrective.actions,
    )
    result = await run_grounded_answer_workflow(
        correction,
        _deps(
            QueueLLM([_answer_json()]),
            corrective=corrective,
            executor=executor,
        ),
    )
    assert result.stop_reason is AnswerStopReason.ACCEPTED
    assert result.budget.internal.used.retrieval_rounds == 2
    assert len(retriever.calls) == 1


@pytest.mark.asyncio
async def test_unsuccessful_reretrieval_does_not_spend_answer_generation_call() -> None:
    correction = _correction(StopReason.NO_POSITIVE_GAIN, retrieval_round=1)
    irrelevant = _evidence().model_copy(
        update={"evidence_id": "ev-irrelevant", "content": "Unrelated content."}
    )
    retriever = MockRetriever([irrelevant])
    corrective = CorrectiveWorkflowConfig()
    executor = ActionExecutor(
        {CorrectionAction.HYBRID: RetrieverTool(retriever)},
        max_candidates=20,
        bounds=corrective.actions,
    )
    llm = QueueLLM([])

    result = await run_grounded_answer_workflow(
        correction,
        _deps(llm, corrective=corrective, executor=executor),
    )

    assert result.stop_reason is AnswerStopReason.CONSERVATIVE
    assert result.budget.answer.used.answer_calls == 0
    assert not llm.calls


@pytest.mark.asyncio
async def test_checkpointed_final_result_prevents_repeated_provider_calls(
    tmp_path: Path,
) -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([_answer_json()])
    deps = _deps(llm)
    store = AnswerCheckpointStore(tmp_path / "answer-runs", workspace_root=tmp_path)
    first = await run_grounded_answer_workflow(correction, deps, checkpoint_store=store)
    second = await run_grounded_answer_workflow(correction, deps, checkpoint_store=store)
    assert second == first
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_recovery_from_call_boundary_never_replays_llm(tmp_path: Path) -> None:
    correction = _correction(StopReason.SUFFICIENT, evidence=[_evidence()])
    llm = QueueLLM([])
    deps = _deps(llm)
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
    store = AnswerCheckpointStore(tmp_path / "answer-runs", workspace_root=tmp_path)
    store.save(prepare_answer_node(identity, correction, deps), 0)

    result = await run_grounded_answer_workflow(correction, deps, checkpoint_store=store)

    assert result.stop_reason is AnswerStopReason.CONSERVATIVE
    assert not llm.calls

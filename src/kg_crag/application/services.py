"""公共传输模型与既有领域工作流之间的应用适配层。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import anyio

from kg_crag import __version__
from kg_crag.answering.checker import blocking_findings
from kg_crag.answering.context import generation_failure_category
from kg_crag.application.retrieval_process import project_retrieval_steps
from kg_crag.ingestion.config import load_ingestion_config
from kg_crag.ingestion.pdf import PyMuPDFParser
from kg_crag.ingestion.pipeline import IngestionPipeline
from kg_crag.ingestion.raw import RawPaperInput, discover_raw_inputs
from kg_crag.ingestion.storage import ArtifactStore, paper_key
from kg_crag.models import (
    ActionSummary,
    ApplicationBudgetSummary,
    ApplicationErrorCode,
    ApplicationMode,
    CitationSummary,
    ComponentReadiness,
    ComponentStatus,
    CorrectionRunResult,
    DocumentSummary,
    FacetStatus,
    FacetSummary,
    GroundedAnswerResult,
    IngestionItemSummary,
    IngestionRunRequest,
    IngestionRunResponse,
    Paper,
    PublicSourceType,
    QueryRequest,
    QueryResponse,
    ReadinessResponse,
    RuntimeIdentitySummary,
    TokenUsageSource,
    TraceEventSummary,
    TraceSummary,
)
from kg_crag.models.domain import Evidence, EvidenceSourceType
from kg_crag.providers.usage import ProviderUsage
from kg_crag.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[3]
REPLAY_NOTICE = "固定脱敏回放: 非实时结果，不得作为正式实验结论。"


class ApplicationServiceError(Exception):
    """应用边界可安全映射为 HTTP 错误的失败。"""

    def __init__(
        self,
        code: ApplicationErrorCode,
        message: str,
        *,
        status_code: int,
        retryable: bool = False,
        fields: dict[str, str] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.fields = fields or {}
        super().__init__(f"{code.value}: {message}")


class ApplicationService(Protocol):
    """API 唯一依赖的窄应用能力集合。"""

    async def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse: ...

    async def get_document(self, paper_id: str) -> DocumentSummary: ...

    async def run_ingestion(
        self,
        request: IngestionRunRequest,
        *,
        request_id: str,
    ) -> IngestionRunResponse: ...

    async def get_trace(self, trace_id: str, *, max_events: int) -> TraceSummary: ...

    async def readiness(self) -> ReadinessResponse: ...


class LiveQueryService(Protocol):
    async def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse: ...

    def trace(self, trace_id: str, *, max_events: int) -> TraceSummary | None: ...

    def start_preload(self) -> None: ...

    async def shutdown(self) -> None: ...

    def readiness(self) -> ComponentReadiness: ...


@dataclass(frozen=True)
class LiveQueryExecution:
    """保留领域结果与纠错状态，供公共层做无损摘要投影。"""

    answer: GroundedAnswerResult
    correction: CorrectionRunResult
    runtime_identity: RuntimeIdentitySummary
    elapsed_ms: int | None = None
    provider_usage: tuple[ProviderUsage, ...] = ()


def _source_channels(evidence: Evidence | None, *, external: bool) -> list[PublicSourceType]:
    """依据已有 Evidence 排名字段投影来源，不重新判断检索结果。"""

    if external or (evidence is not None and evidence.source_type is EvidenceSourceType.WEB):
        return [PublicSourceType.WEB]
    if evidence is not None and evidence.source_type is EvidenceSourceType.GRAPH:
        return [PublicSourceType.GRAPH]
    channels: list[PublicSourceType] = []
    if evidence is not None and evidence.ranks.dense is not None:
        channels.append(PublicSourceType.DENSE)
    if evidence is not None and evidence.ranks.sparse is not None:
        channels.append(PublicSourceType.SPARSE)
    return channels or [PublicSourceType.INTERNAL]


def _citation_excerpt(evidence: Evidence | None) -> str | None:
    if evidence is None or evidence.external:
        return None
    normalized = " ".join(evidence.content.split())
    if len(normalized) > 180:
        return normalized[:179].rstrip() + "…"
    return normalized or None


class GroundedAnswerQueryAdapter:
    """把现有 GroundedAnswerResult 工作流投影为公共查询响应。"""

    def __init__(
        self,
        run: Callable[[QueryRequest], Awaitable[GroundedAnswerResult | LiveQueryExecution]],
    ) -> None:
        self._run = run
        self._traces: dict[str, TraceSummary] = {}

    async def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse:
        execution = await self._run(request)
        result = execution.answer if isinstance(execution, LiveQueryExecution) else execution
        correction = execution.correction if isinstance(execution, LiveQueryExecution) else None
        runtime_identity = (
            execution.runtime_identity if isinstance(execution, LiveQueryExecution) else None
        )
        evidence_by_id = {
            item.evidence_id: item
            for item in [*result.internal_evidence, *result.external_evidence]
        }
        citations = [
            CitationSummary(
                citation_id=item.citation_id,
                evidence_id=item.evidence_id,
                title=(
                    str(evidence_by_id[item.evidence_id].metadata.get("title"))[:300]
                    if item.evidence_id in evidence_by_id
                    and evidence_by_id[item.evidence_id].metadata.get("title")
                    else item.paper_id or item.source_id
                ),
                source_channels=_source_channels(
                    evidence_by_id.get(item.evidence_id),
                    external=item.external,
                ),
                paper_id=item.paper_id,
                section=item.section,
                page=item.page,
                excerpt=item.excerpt or _citation_excerpt(evidence_by_id.get(item.evidence_id)),
                highlight_text=item.highlight_text,
                url=item.url,
                external=item.external,
            )
            for item in result.citations
        ]
        missing = set(result.missing_required_facet_ids)
        facets = self._project_facets(result, correction, missing)
        actions = self._project_actions(result, correction)
        internal = result.budget.internal.used
        research_events = [
            e
            for e in (correction.state.trace if correction else result.trace)
            if e.event in {"initial_query_planned", "research_refined"}
        ]
        research_calls = sum(int(e.details.get("research_calls") or 0) for e in research_events)
        research_input = sum(
            int(e.details.get("research_input_count") or 0) for e in research_events
        )
        research_output = sum(
            int(e.details.get("research_output_count") or 0) for e in research_events
        )
        semantic_events = [
            e
            for e in (result.trace if correction is None else result.trace + correction.state.trace)
            if e.event == "semantic_assessed"
        ]
        semantic_events = list(
            {(e.trace_id, e.sequence, e.event): e for e in semantic_events}.values()
        )
        research_calls += sum(int(e.details.get("model_calls") or 0) for e in semantic_events)
        research_input += sum(int(e.details.get("input_count") or 0) for e in semantic_events)
        research_output += sum(int(e.details.get("output_count") or 0) for e in semantic_events)
        answer = result.budget.answer.used
        model_usage_events = [
            item
            for item in result.trace
            if item.event in {"answer_generated", "answer_generation_failed"}
            and "usage_estimated" in item.details
        ]
        estimated_flags = [bool(item.details["usage_estimated"]) for item in model_usage_events]
        estimated_flags.extend([True] * (internal.llm_calls + answer.critic_calls))
        estimated_flags.extend(
            bool(e.details.get("research_estimated", True))
            for e in research_events
            if e.details.get("research_calls")
        )
        estimated_flags.extend(
            bool(e.details.get("usage_estimated", True))
            for e in semantic_events
            if e.details.get("model_calls")
        )
        if not estimated_flags:
            token_usage_source = TokenUsageSource.NONE
        elif all(estimated_flags):
            token_usage_source = TokenUsageSource.ESTIMATED
        elif any(estimated_flags):
            token_usage_source = TokenUsageSource.MIXED
        else:
            token_usage_source = TokenUsageSource.ACTUAL
        exhausted_dimensions: list[str] = []
        if result.stop_reason.value == "budget_exhausted":
            for event in reversed(result.trace):
                if event.event == "answer_generation_skipped":
                    exhausted_dimensions = [
                        name
                        for name in str(event.details.get("budget_dimensions", "")).split(",")
                        if name in type(result.budget.answer.used).model_fields
                        or name == "combined_tokens"
                    ]
                    break
        budget = ApplicationBudgetSummary(
            tool_calls=internal.retrieval_rounds,
            model_calls=internal.llm_calls
            + answer.answer_calls
            + answer.critic_calls
            + research_calls,
            web_calls=answer.web_calls,
            input_tokens=internal.input_tokens + answer.input_tokens + research_input,
            output_tokens=internal.output_tokens + answer.output_tokens + research_output,
            token_usage_source=token_usage_source,
            elapsed_ms=(
                execution.elapsed_ms
                if isinstance(execution, LiveQueryExecution) and execution.elapsed_ms is not None
                else internal.latency_ms
                + answer.latency_ms
                + sum(int(e.details.get("research_duration") or 0) for e in research_events)
                + sum(int(e.details.get("duration_ms") or 0) for e in semantic_events)
            ),
            stopped=result.stop_reason.value != "accepted",
            stop_reason=result.stop_reason.value,
            exhausted_dimensions=exhausted_dimensions,
        )
        if isinstance(execution, LiveQueryExecution) and execution.provider_usage:
            calls = execution.provider_usage
            flags = [call.estimated for call in calls]
            budget = budget.model_copy(
                update={
                    "model_calls": len(calls),
                    "input_tokens": sum(call.input_tokens for call in calls),
                    "output_tokens": sum(call.output_tokens for call in calls),
                    "token_usage_source": TokenUsageSource.ESTIMATED
                    if all(flags)
                    else TokenUsageSource.MIXED
                    if any(flags)
                    else TokenUsageSource.ACTUAL,
                }
            )
        response = QueryResponse(
            mode=ApplicationMode.LIVE,
            request_id=request_id,
            trace_id=result.trace_id,
            answer=result.answer,
            citations=citations,
            facets=facets,
            actions=actions,
            retrieval_path=list(dict.fromkeys(item.value for item in result.retrieval_path)),
            retrieval_steps=project_retrieval_steps(result, correction),
            budget=budget,
            stop_reason=result.stop_reason.value,
            failure_category=generation_failure_category(result.trace)
            if result.stop_reason.value == "generation_failed"
            else None,
            validation_codes=list(
                dict.fromkeys(item.code.value for item in blocking_findings(result.evaluation))
            ),
            runtime_identity=runtime_identity,
        )
        self._traces[result.trace_id] = TraceSummary(
            trace_id=result.trace_id,
            mode=ApplicationMode.LIVE,
            events=[
                TraceEventSummary(
                    sequence=sequence,
                    phase=item.node,
                    event=item.event,
                    occurred_at=item.occurred_at,
                    details=dict(item.details),
                )
                for sequence, item in enumerate(
                    (correction.state.trace if correction else []) + result.trace
                )
            ],
        )
        return response

    @staticmethod
    def _project_facets(
        result: GroundedAnswerResult,
        correction: CorrectionRunResult | None,
        missing: set[str],
    ) -> list[FacetSummary]:
        if result.requirements:
            assessments = {item.facet_id: item for item in result.facet_assessments}
            external_evidence_by_facet = {
                requirement.facet_id: [
                    item.evidence_id
                    for item in result.external_coverage
                    if item.facet_id == requirement.facet_id and item.matched
                ]
                for requirement in result.requirements
            }
            conflicts_by_facet = {
                requirement.facet_id: [
                    item
                    for item in result.conflicts
                    if item.facet_id == requirement.facet_id and item.blocking
                ]
                for requirement in result.requirements
            }
            return [
                FacetSummary(
                    facet_id=requirement.facet_id,
                    label=requirement.description,
                    status=(
                        FacetStatus.CONFLICTING
                        if conflicts_by_facet[requirement.facet_id]
                        else FacetStatus.MISSING
                        if requirement.facet_id in missing
                        else FacetStatus.COVERED
                    ),
                    evidence_ids=list(
                        dict.fromkeys(
                            [
                                *(
                                    assessments[requirement.facet_id].evidence_ids
                                    if requirement.facet_id in assessments
                                    else []
                                ),
                                *external_evidence_by_facet[requirement.facet_id],
                            ]
                        )
                    )[:20],
                    reason=(
                        "blocking_conflict"
                        if conflicts_by_facet[requirement.facet_id]
                        else "answer_validation_failed"
                        if requirement.facet_id in missing and blocking_findings(result.evaluation)
                        else "external_coverage"
                        if external_evidence_by_facet[requirement.facet_id]
                        and requirement.facet_id not in missing
                        else assessments[requirement.facet_id].reason
                        if requirement.facet_id in assessments
                        else None
                    ),
                    conflict_ids=[
                        item.conflict_id for item in conflicts_by_facet[requirement.facet_id]
                    ],
                )
                for requirement in result.requirements
            ]
        if correction is None:
            covered = {
                facet_id
                for claim in result.claims
                for facet_id in claim.facet_ids
                if facet_id not in missing
            }
            return [
                FacetSummary(
                    facet_id=facet_id,
                    label="工作流返回的证据 facet",
                    status=FacetStatus.COVERED,
                )
                for facet_id in sorted(covered)
            ] + [
                FacetSummary(
                    facet_id=facet_id,
                    label="工作流报告的缺失 facet",
                    status=FacetStatus.MISSING,
                )
                for facet_id in sorted(missing)
            ]
        matrix = correction.state.coverage_matrix
        evidence_by_facet = {
            facet.facet_id: [
                item.evidence_id
                for item in (matrix.entries if matrix else [])
                if item.facet_id == facet.facet_id and item.matched
            ][:20]
            for facet in correction.state.facets
        }
        return [
            FacetSummary(
                facet_id=facet.facet_id,
                label=facet.description,
                status=(FacetStatus.MISSING if facet.facet_id in missing else FacetStatus.COVERED),
                evidence_ids=evidence_by_facet[facet.facet_id],
            )
            for facet in correction.state.facets
        ]

    @staticmethod
    def _project_actions(
        result: GroundedAnswerResult,
        correction: CorrectionRunResult | None,
    ) -> list[ActionSummary]:
        history = result.internal_actions or (
            correction.state.action_history if correction is not None else []
        )
        actions = [
            ActionSummary(
                sequence=index,
                action=item.request.action.value,
                reason="duplicate_query_skipped"
                if item.diagnostics.get("duplicate_query_skipped")
                else "工作流选择的有界纠错动作",
                target_facet_ids=item.request.target_facet_ids,
                dense_query=item.request.dense_query
                or (
                    item.request.query
                    if item.request.action.value in {"dense", "rewrite", "decompose", "hybrid"}
                    else None
                ),
                sparse_query=item.request.sparse_query
                or (
                    item.request.query
                    if item.request.action.value in {"sparse", "adjust", "hybrid"}
                    else None
                ),
                status="skipped"
                if item.diagnostics.get("duplicate_query_skipped")
                else item.status.value,
            )
            for index, item in enumerate(history, start=1)
        ]
        # Web 位于回答补证阶段，不属于内部 ActionResult，按终结事件单独汇总。
        planned: dict[str, Any] = {}
        for event in result.trace:
            if event.event == "web_query_planned":
                planned = event.details
            elif event.event in {"web_completed", "web_failed"}:
                count = event.details.get("trusted_results")
                matched = event.details.get("matched_facets")
                failed = event.event == "web_failed"
                actions.append(
                    ActionSummary(
                        sequence=len(actions) + 1,
                        action="web_search",
                        reason="web_evidence_assessment_failed"
                        if event.details.get("failure_category") == "evidence_assessment_failed"
                        else "web_search_failed"
                        if failed
                        else "web_supported"
                        if matched
                        else "web_no_support",
                        status="failed" if failed else "succeeded" if matched else "empty",
                        target_facet_ids=[
                            planned[f"target_facet_{i}"]
                            for i in range(20)
                            if f"target_facet_{i}" in planned
                        ],
                        web_query="".join(
                            str(planned.get("query" if i == 0 else f"query_{i}", ""))
                            for i in range(7)
                        )
                        or None,
                        result_count=count if isinstance(count, int) else None,
                        matched_facet_count=matched if isinstance(matched, int) else None,
                    )
                )
                planned = {}
        return actions[:20]

    def trace(self, trace_id: str, *, max_events: int) -> TraceSummary | None:
        trace = self._traces.get(trace_id)
        if trace is None:
            return None
        events = trace.events[:max_events]
        return trace.model_copy(
            update={"events": events, "truncated": len(events) < len(trace.events)}
        )


class ReplayCatalog:
    """一次加载并严格校验版本化回放文件。"""

    def __init__(self, path: Path) -> None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("replay fixture cannot be loaded") from exc
        if not isinstance(payload, dict) or payload.get("schema_version") != "v1":
            raise ValueError("unsupported replay fixture schema")
        version = payload.get("fixture_version")
        cases = payload.get("cases")
        if not isinstance(version, str) or not version or not isinstance(cases, list):
            raise ValueError("replay fixture is incomplete")
        parsed: dict[str, dict[str, Any]] = {}
        traces: dict[str, TraceSummary] = {}
        for case in cases:
            if not isinstance(case, dict) or not isinstance(case.get("case_id"), str):
                raise ValueError("replay case is invalid")
            case_id = case["case_id"]
            if case_id in parsed:
                raise ValueError("replay case IDs must be unique")
            response = dict(case.get("response", {}))
            response.update(
                {
                    "mode": ApplicationMode.REPLAY,
                    "request_id": "fixture-validation",
                    "replay_fixture_version": version,
                    "replay_notice": REPLAY_NOTICE,
                }
            )
            validated = QueryResponse.model_validate(response)
            trace = TraceSummary.model_validate(
                {
                    **dict(case.get("trace", {})),
                    "mode": ApplicationMode.REPLAY,
                    "replay_fixture_version": version,
                }
            )
            if trace.trace_id != validated.trace_id or trace.trace_id in traces:
                raise ValueError("replay trace identity is invalid")
            parsed[case_id] = {"question": str(case.get("question", "")), "response": validated}
            traces[trace.trace_id] = trace
        if set(parsed) != {"sufficient", "corrected-gap", "conservative-stop"}:
            raise ValueError("replay fixture must contain the three required cases")
        self.version = version
        self.cases = parsed
        self.traces = traces

    def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse:
        case_id = request.replay_case_id or "sufficient"
        case = self.cases.get(case_id)
        if case is None:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND,
                "未找到指定回放案例。",
                status_code=404,
                fields={"replay_case_id": case_id},
            )
        response: QueryResponse = case["response"]
        return response.model_copy(update={"request_id": request_id})

    def trace(self, trace_id: str, *, max_events: int) -> TraceSummary:
        trace = self.traces.get(trace_id)
        if trace is None:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND,
                "未找到指定 Trace。",
                status_code=404,
            )
        events = trace.events[:max_events]
        return trace.model_copy(
            update={"events": events, "truncated": len(events) < len(trace.events)}
        )


class LocalDocumentService:
    """只读取已发布论文元数据和 Chunk ID，不返回 Chunk 正文。"""

    def __init__(self, processed_root: Path) -> None:
        self.processed_root = processed_root

    async def get(self, paper_id: str) -> DocumentSummary:
        return await anyio.to_thread.run_sync(self._get_sync, paper_id)

    def _get_sync(self, paper_id: str) -> DocumentSummary:
        root = self.processed_root / paper_key(paper_id)
        versions = (
            sorted(
                (path for path in root.iterdir() if path.is_dir() and not path.is_symlink()),
                key=lambda path: path.name,
                reverse=True,
            )
            if root.is_dir()
            else []
        )
        for version in versions:
            try:
                paper = Paper.model_validate_json(
                    (version / "paper.json").read_text(encoding="utf-8")
                )
                quality = json.loads((version / "quality_report.json").read_text(encoding="utf-8"))
                chunk_ids: list[str] = []
                with (version / "chunks.jsonl").open("r", encoding="utf-8") as handle:
                    for line in handle:
                        if len(chunk_ids) >= 100:
                            break
                        payload = json.loads(line)
                        chunk_id = payload.get("chunk_id")
                        if isinstance(chunk_id, str):
                            chunk_ids.append(chunk_id)
                if paper.paper_id != paper_id or quality.get("paper_id") != paper_id:
                    continue
                return DocumentSummary(
                    paper_id=paper.paper_id,
                    title=paper.title,
                    abstract=paper.abstract[:2000],
                    year=paper.year,
                    authors=[item.name for item in paper.authors],
                    processing_version=version.name,
                    chunk_ids=chunk_ids,
                    quality_passed=bool(quality.get("passed")),
                )
            except (OSError, ValueError, json.JSONDecodeError):
                continue
        raise ApplicationServiceError(
            ApplicationErrorCode.NOT_FOUND,
            "未找到已发布且可校验的论文产物。",
            status_code=404,
            fields={"paper_id": paper_id},
        )


class LocalIngestionService:
    """复用既有摄取管线的 API 适配器，硬限制为最多五篇。"""

    def __init__(self, workspace_root: Path, settings: Settings) -> None:
        self.workspace_root = workspace_root
        self.settings = settings

    def _select(self, inputs: list[RawPaperInput], ids: list[str]) -> list[RawPaperInput]:
        by_id = {item.paper_id: item for item in inputs}
        unknown = [paper_id for paper_id in ids if paper_id not in by_id]
        if unknown:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND,
                "部分论文 ID 不存在于已校验 raw 语料。",
                status_code=404,
                fields={"paper_ids": ",".join(unknown)[:200]},
            )
        return [by_id[paper_id] for paper_id in ids]

    def _run_sync(
        self,
        request: IngestionRunRequest,
        request_id: str,
    ) -> IngestionRunResponse:
        config = load_ingestion_config(self.workspace_root / "configs" / "default.yaml")
        raw_root = self.workspace_root / config.paths.raw_root
        inputs = discover_raw_inputs(
            raw_root,
            max_pdf_bytes=min(config.limits.max_pdf_bytes, self.settings.api_max_pdf_bytes),
            max_papers=config.limits.max_papers,
        )
        selected = self._select(inputs, request.paper_ids)
        store = ArtifactStore(
            self.workspace_root / config.paths.interim_root,
            self.workspace_root / config.paths.processed_root,
        )
        pipeline = IngestionPipeline(config, PyMuPDFParser(config.parsing), store)
        if request.dry_run:
            items = [
                IngestionItemSummary(
                    paper_id=item.paper_id,
                    status="planned",
                    processing_version=pipeline.version_for(item),
                    reason="dry-run: 仅完成输入与版本校验",
                )
                for item in selected
            ]
            return IngestionRunResponse(
                request_id=request_id,
                run_id=f"dry-run-{uuid.uuid4().hex[:16]}",
                dry_run=True,
                complete=True,
                items=items,
            )
        manifest = pipeline.run_batch(selected, mode="selected", force=request.force)
        items = [
            IngestionItemSummary(
                paper_id=item.paper_id,
                status=item.status.value,
                processing_version=item.processing_version,
                artifact_names=sorted(item.artifacts),
                warning_count=item.warning_count,
                reason=item.reason or (item.error.message if item.error else None),
            )
            for item in manifest.items
        ]
        return IngestionRunResponse(
            request_id=request_id,
            run_id=manifest.run_id,
            dry_run=False,
            complete=all(item.status in {"succeeded", "skipped"} for item in items),
            items=items,
        )

    async def run(
        self,
        request: IngestionRunRequest,
        *,
        request_id: str,
    ) -> IngestionRunResponse:
        return await anyio.to_thread.run_sync(self._run_sync, request, request_id)


class DefaultApplicationService:
    """组合回放、本地产物和可选真实回答适配器。"""

    def __init__(
        self,
        *,
        replay: ReplayCatalog,
        documents: LocalDocumentService,
        ingestion: LocalIngestionService,
        live_query: LiveQueryService | None = None,
    ) -> None:
        self.replay = replay
        self.documents = documents
        self.ingestion = ingestion
        self.live_query = live_query
        self._previous_live_query: LiveQueryService | None = None
        self.active_queries = 0

    def replace_live_query(self, prepared: LiveQueryService) -> None:
        """让新请求进入已验证运行时，保留旧适配器的 Trace。"""

        self._previous_live_query = self.live_query
        self.live_query = prepared

    def startup(self) -> None:
        """API 启动时只触发显式配置的后台模型预热。"""

        if self.live_query is not None:
            self.live_query.start_preload()

    async def shutdown(self) -> None:
        """关闭应用时取消仍在排队的预热任务。"""

        if self.live_query is not None:
            await self.live_query.shutdown()

    async def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse:
        if request.mode is ApplicationMode.REPLAY:
            return self.replay.query(request, request_id=request_id)
        if self.live_query is None:
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "实时查询工作流尚未在当前进程装配；可显式选择回放模式。",
                status_code=503,
                retryable=True,
            )
        self.active_queries += 1
        try:
            result = await self.live_query.query(request, request_id=request_id)
        finally:
            self.active_queries -= 1
        titles: dict[str, str] = {}
        unresolved = {
            citation.paper_id
            for citation in result.citations
            if not citation.external and citation.paper_id and citation.title == citation.paper_id
        }
        for paper_id in sorted(unresolved):
            try:
                document = await self.documents.get(paper_id)
            except (ApplicationServiceError, OSError):
                continue
            titles[paper_id] = document.title[:300]
        if not titles:
            return result
        return result.model_copy(
            update={
                "citations": [
                    citation.model_copy(update={"title": titles[citation.paper_id]})
                    if citation.paper_id is not None
                    and citation.paper_id in titles
                    and citation.title == citation.paper_id
                    else citation
                    for citation in result.citations
                ]
            }
        )

    async def get_document(self, paper_id: str) -> DocumentSummary:
        return await self.documents.get(paper_id)

    async def run_ingestion(
        self,
        request: IngestionRunRequest,
        *,
        request_id: str,
    ) -> IngestionRunResponse:
        return await self.ingestion.run(request, request_id=request_id)

    async def get_trace(self, trace_id: str, *, max_events: int) -> TraceSummary:
        if trace_id in self.replay.traces:
            return self.replay.trace(trace_id, max_events=max_events)
        for live in (self.live_query, self._previous_live_query):
            if live is not None:
                trace = live.trace(trace_id, max_events=max_events)
                if trace is not None:
                    return trace
        raise ApplicationServiceError(
            ApplicationErrorCode.NOT_FOUND,
            "未找到指定 Trace。",
            status_code=404,
        )

    async def readiness(self) -> ReadinessResponse:
        live = self.live_query is not None
        live_component = (
            self.live_query.readiness()
            if self.live_query is not None
            else ComponentReadiness(
                component="live_query",
                status=ComponentStatus.READY if live else ComponentStatus.DEGRADED,
                required=False,
                message="实时工作流已装配。" if live else "当前仅提供回放和本地产物能力。",
            )
        )
        components = [
            ComponentReadiness(
                component="api",
                status=ComponentStatus.READY,
                required=True,
                message="API 进程可响应。",
            ),
            ComponentReadiness(
                component="replay",
                status=ComponentStatus.READY,
                required=True,
                message=f"固定回放已加载: {self.replay.version}",
            ),
            live_component,
            ComponentReadiness(
                component="graph",
                status=ComponentStatus.DISABLED,
                required=False,
                message="Graph 是可选工具，由实时工作流 profile 决定是否启用。",
            ),
        ]
        live_ready = live_component.status is ComponentStatus.READY
        overall_status = (
            ComponentStatus.WARMING
            if live_component.status is ComponentStatus.WARMING
            else ComponentStatus.READY
            if live_ready
            else ComponentStatus.DEGRADED
        )
        return ReadinessResponse(
            status=overall_status,
            version=__version__,
            available_modes=(
                [ApplicationMode.REPLAY, ApplicationMode.LIVE]
                if live_ready
                else [ApplicationMode.REPLAY]
            ),
            components=components,
        )


def build_default_application_service(
    settings: Settings,
    *,
    workspace_root: Path = PROJECT_ROOT,
    live_query: LiveQueryService | None = None,
) -> DefaultApplicationService:
    """只装配轻量本地服务；真实模型和数据库保持惰性、显式注入。"""

    replay_path = workspace_root / settings.replay_fixture_path
    if live_query is None and settings.enable_live_query:
        # 局部导入打破服务投影与实时装配之间的依赖环；工厂本身仍不加载模型。
        from kg_crag.application.live import build_live_query_service

        live_query = build_live_query_service(settings, workspace_root=workspace_root)
    return DefaultApplicationService(
        replay=ReplayCatalog(replay_path),
        documents=LocalDocumentService(workspace_root / "data" / "processed"),
        ingestion=LocalIngestionService(workspace_root, settings),
        live_query=live_query,
    )

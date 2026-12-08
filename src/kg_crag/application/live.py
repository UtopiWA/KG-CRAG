"""任意问题实时链路的惰性装配；应用层只连接既有领域能力。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Awaitable, Callable
from contextlib import closing, suppress
from dataclasses import replace
from pathlib import Path

from kg_crag.answering import SemanticCritic
from kg_crag.answering.config import load_grounded_answer_config
from kg_crag.answering.prompt import load_structured_prompt
from kg_crag.application.research import ResearchAssistant, ResearchResult
from kg_crag.application.services import (
    ApplicationServiceError,
    GroundedAnswerQueryAdapter,
    LiveQueryExecution,
)
from kg_crag.correction.actions import action_catalog, build_action_request
from kg_crag.correction.budget import BudgetManager
from kg_crag.correction.config import (
    CorrectiveWorkflowConfig,
    corrective_config_hash,
    load_corrective_workflow_config,
)
from kg_crag.correction.executor import (
    ActionExecutor,
    CompoundTool,
    CorrectionTool,
    GraphTool,
    HybridTool,
    RetrieverTool,
)
from kg_crag.correction.identity import build_run_identity
from kg_crag.correction.requirements import (
    LLMRequirementProvider,
    RequirementCache,
    RequirementProvider,
    analyze_question,
    generate_budgeted_requirements,
)
from kg_crag.correction.semantic import SemanticEvidenceAssessor
from kg_crag.errors import KGCRAGError
from kg_crag.models import (
    ApplicationErrorCode,
    BudgetLedger,
    ComponentReadiness,
    ComponentStatus,
    CorrectionAction,
    CorrectionState,
    Evidence,
    QueryRequest,
    QueryResponse,
    RuntimeIdentitySummary,
    SparseIndexIdentity,
    TraceSummary,
)
from kg_crag.models.foundation import ScalarValue
from kg_crag.models.research import ResearchConfig
from kg_crag.providers import (
    EmbeddingService,
    LLMProvider,
    MockLLMProvider,
    MockSearchProvider,
    OpenAICompatibleLLMProvider,
    RecordedSearchProvider,
    SearchProvider,
)
from kg_crag.providers.usage import observe_provider_usage
from kg_crag.retrieval import (
    CrossEncoderReranker,
    GraphRetriever,
    HybridRetrievalService,
    ProcessedSourceResolver,
    SparseRetriever,
    load_hybrid_retrieval_config,
)
from kg_crag.retrieval.dense import DenseRetriever
from kg_crag.retrieval.diagnostics import execution_queries, query_record
from kg_crag.retrieval.planning import QueryPlanner
from kg_crag.retrieval.tasks import balanced_evidence, task_requirements
from kg_crag.runtime import build_embedding_service, build_vector_store
from kg_crag.settings import Settings
from kg_crag.sparse_store import SparseStore, SQLiteSparseStore, load_sqlite_index_identity
from kg_crag.web import TavilySearchProvider
from kg_crag.workflow.answer import run_grounded_answer_workflow
from kg_crag.workflow.corrective import run_corrective_workflow
from kg_crag.workflow.nodes.answer import AnswerWorkflowDependencies
from kg_crag.workflow.nodes.corrective import WorkflowDependencies
from kg_crag.workflow.progress import report_query_stage
from kg_crag.workflow.trace import append_query_trace, append_trace


class LiveQueryRuntime:
    """单进程复用已校验的索引客户端，并按单请求执行现有工作流。"""

    def __init__(
        self,
        *,
        hybrid: HybridRetrievalService,
        correction_config: CorrectiveWorkflowConfig,
        correction_dependencies: WorkflowDependencies,
        answer_dependencies: AnswerWorkflowDependencies,
        identity: RuntimeIdentitySummary,
        embedding: EmbeddingService,
        reranker: CrossEncoderReranker | None,
        paper_context_store: SparseStore | None = None,
        paper_context_limit: int = 5,
        requirement_provider: RequirementProvider | None = None,
        requirement_prompt: str = "",
        requirement_cache: RequirementCache | None = None,
        paper_titles: dict[str, str] | None = None,
        research_assistant: ResearchAssistant | None = None,
        initial_graph_tool: GraphTool | None = None,
        refresh_graph: Callable[[], Awaitable[tuple[GraphTool | None, str | None]]] | None = None,
    ) -> None:
        self.hybrid = hybrid
        self.correction_config = correction_config
        self.correction_dependencies = correction_dependencies
        self.answer_dependencies = answer_dependencies
        self.identity = identity
        self.embedding = embedding
        self.reranker = reranker
        self.paper_context_store = paper_context_store
        self.paper_context_limit = paper_context_limit
        self.requirement_provider = requirement_provider
        self.requirement_prompt = requirement_prompt
        self.requirement_cache = requirement_cache
        self.paper_titles = paper_titles or {}
        self.research_assistant = research_assistant
        self.initial_graph_tool = initial_graph_tool
        self.refresh_graph = refresh_graph

    async def warmup_models(self) -> None:
        """提前完成本地模型加载和最小推理，不访问 Qdrant、LLM 或 Web。"""

        await self.embedding.embed(
            ["scientific literature retrieval"],
            input_type="query",
            use_cache=False,
        )
        if self.reranker is not None:
            await self.reranker.warmup()

    async def refine_evidence(
        self,
        question: str,
        evidence: list[Evidence],
        *,
        config: ResearchConfig | None = None,
    ) -> tuple[list[Evidence], dict[str, object]]:
        started = time.monotonic()
        assistant = (
            self.research_assistant.configured(config)
            if self.research_assistant is not None and config is not None
            else self.research_assistant
        )
        research = (
            await assistant.refine(question, evidence)
            if assistant is not None
            else ResearchResult(evidence=evidence)
        )
        return research.evidence, {
            "research_calls": research.calls,
            "research_input_count": research.input_tokens,
            "research_output_count": research.output_tokens,
            "research_estimated": research.estimated,
            "research_status": research.status,
            "research_duration": int((time.monotonic() - started) * 1000),
            "source_tables": research.tables,
            "rejected_selections": research.rejected,
        }

    async def run(self, request: QueryRequest) -> LiveQueryExecution:
        with observe_provider_usage() as usage:
            execution = await self._run(request)
        trace = execution.answer.trace
        for call in usage:
            trace = append_trace(
                trace,
                trace_id=execution.answer.trace_id,
                node="provider",
                event="provider_call",
                details={
                    "stage": call.stage,
                    "input_tokens": call.input_tokens,
                    "output_tokens": call.output_tokens,
                    "usage_estimated": call.estimated,
                    "finish_reason": call.finish_reason,
                },
                max_events=self.answer_dependencies.config.max_trace_events,
            )
        return replace(
            execution,
            answer=execution.answer.model_copy(update={"trace": trace}),
            provider_usage=tuple(usage),
        )

    async def _run(self, request: QueryRequest) -> LiveQueryExecution:
        run_started = time.monotonic()
        graph_tool = self.initial_graph_tool
        runtime_identity = self.identity
        executor = self.correction_dependencies.executor
        if self.refresh_graph is not None:
            graph_tool, graph_version = await self.refresh_graph()
            runtime_identity = self.identity.model_copy(update={"graph_version": graph_version})
            if graph_tool is not None:
                executor = executor.with_graph(graph_tool)
        question = " ".join(request.question.split())
        question_id = f"live-{__import__('hashlib').sha256(question.encode()).hexdigest()[:24]}"
        base = self.correction_dependencies.config
        profile = getattr(base.depths, request.research_depth)
        analysis = analyze_question(question_id, question, neutral=True)
        complex_intent = (
            len(analysis.facets) > 1
            or any(
                f.kind.value in {"multi_hop", "relationship", "comparison"} for f in analysis.facets
            )
            or len(question) > 200
        )
        config = base.model_copy(
            update={
                "facets": base.facets.model_copy(
                    update={
                        "allow_llm": base.facets.allow_llm
                        and (profile.force_facets or complex_intent)
                    }
                ),
                "budget": base.budget.model_copy(
                    update={
                        "retrieval_rounds": min(
                            base.budget.retrieval_rounds, profile.retrieval_rounds
                        )
                    }
                ),
            }
        )
        research_config = base.research.model_copy(
            update={
                "max_sources": min(base.research.max_sources, profile.sources),
                "simple_max_sources": min(base.research.max_sources, profile.sources),
                "max_input_chars": min(base.research.max_input_chars, profile.context_chars),
                "simple_input_chars": min(base.research.max_input_chars, profile.context_chars),
                "source_window_chars": min(base.research.source_window_chars, profile.source_chars),
                "max_pages": min(base.research.max_pages, profile.pages),
                "max_tables": min(base.research.max_tables, profile.tables),
                "model_selection": profile.model_selection,
                "max_output_tokens": profile.selection_tokens,
            }
        )

        async def refine(
            scoped_question: str, sources: list[Evidence]
        ) -> tuple[list[Evidence], dict[str, object]]:
            return await self.refine_evidence(scoped_question, sources, config=research_config)

        semantic = self.correction_dependencies.semantic_assessor
        if semantic is not None:
            semantic_config = semantic.config.model_copy(
                update={
                    "max_sources": min(semantic.config.max_sources, profile.sources),
                    "max_input_chars": min(semantic.config.max_input_chars, profile.context_chars),
                    "source_window_chars": min(
                        semantic.config.source_window_chars, profile.source_chars
                    ),
                    "max_output_tokens": min(
                        semantic.config.max_output_tokens, profile.assessment_tokens
                    ),
                }
            )
            provider = (
                semantic.provider.configured(max_output_tokens=semantic_config.max_output_tokens)
                if isinstance(semantic.provider, OpenAICompatibleLLMProvider)
                else semantic.provider
            )
            semantic = SemanticEvidenceAssessor(provider, semantic_config, semantic.prompt)
        answer_config = self.answer_dependencies.config.model_copy(
            update={
                "generation": self.answer_dependencies.config.generation.model_copy(
                    update={
                        "max_selected_evidence": min(
                            profile.sources,
                            self.answer_dependencies.config.generation.max_selected_evidence,
                        ),
                        "max_context_chars": min(
                            profile.answer_chars,
                            self.answer_dependencies.config.generation.max_context_chars,
                        ),
                        "adaptive_budget": True,
                    }
                ),
            }
        )
        planner = self.correction_dependencies.query_planner
        plan_manager = BudgetManager(BudgetLedger(limit=config.budget))
        preplanned = None
        preplanned_source = "disabled"
        if planner is not None:
            preplanned, preplanned_source = await planner.plan(question, plan_manager)
            if len(preplanned.tasks) > min(
                config.actions.max_subquestions, config.budget.subquestions
            ):
                preplanned = preplanned.model_copy(update={"tasks": []})
        if preplanned is not None and preplanned.tasks:
            facets = task_requirements(
                question_id,
                preplanned.tasks,
                whole_question=question,
                operation=preplanned.graph_operation,
            )
            facet_budget = plan_manager.ledger
        else:
            facets, facet_budget, _source = await generate_budgeted_requirements(
                question_id,
                question,
                config.facets,
                plan_manager.ledger,
                provider=self.requirement_provider,
                system_prompt=self.requirement_prompt,
                cache=self.requirement_cache,
            )
        report_query_stage("retrieving")
        manager = BudgetManager(facet_budget)
        planner = self.correction_dependencies.query_planner
        initial_queries: tuple[str, ...] = ()
        planning_source = "disabled"
        graph_question = question
        queries = None
        task_records: list[dict[str, ScalarValue]] = []
        if planner is None:
            retrieval = await self.hybrid.retrieve(question)
        else:
            assert preplanned is not None
            queries, planning_source = preplanned, preplanned_source
            initial_queries = (queries.dense, queries.sparse)
            if queries.tasks:
                tasks = queries.tasks[: config.actions.max_subquestions]
                facets = task_requirements(
                    question_id, tasks, whole_question=question, operation=queries.graph_operation
                )
                batches = []
                for task in tasks:
                    batch = await self.hybrid.retrieve(
                        task.question, dense_query=task.dense, sparse_query=task.sparse
                    )
                    batches.append(batch)
                    task_records.extend(
                        query_record(
                            stage.stage,
                            task.dense if stage.stage == "dense" else task.sparse,
                            stage.status.value,
                            stage.output_candidates,
                        )
                        for stage in batch.stages
                        if stage.stage in {"dense", "sparse"} and stage.call_count
                    )
                retrieval = batches[0].model_copy(
                    update={
                        "query": question,
                        "evidence": balanced_evidence(
                            [b.evidence for b in batches], config.actions.max_candidates_per_action
                        ),
                    }
                )
                initial_queries = tuple(q for t in tasks for q in (t.dense, t.sparse))
            else:
                retrieval = await self.hybrid.retrieve(
                    question, dense_query=queries.dense, sparse_query=queries.sparse
                )
        facet_budget = manager.ledger
        initial_evidence = [
            item.model_copy(
                update={
                    "metadata": {
                        **item.metadata,
                        "title": self.paper_titles.get(
                            item.paper_id or "", item.metadata.get("title", "")
                        ),
                    }
                }
            )
            for item in retrieval.evidence
        ]
        graph_count = 0
        initial_records = [
            query_record(
                stage.stage,
                (initial_queries[0] if initial_queries else question)
                if stage.stage == "dense"
                else (initial_queries[1] if initial_queries else question),
                stage.status.value,
                stage.output_candidates,
            )
            for stage in retrieval.stages
            if stage.stage in {"dense", "sparse"} and stage.call_count
        ]
        initial_records = task_records or initial_records
        if graph_tool is not None and facets:
            graph_request = build_action_request(
                CorrectionAction.GRAPH,
                graph_question,
                facets,
                config.actions,
            )
            if queries is not None:
                graph_request = graph_request.model_copy(
                    update={
                        "graph_entities": queries.graph_entities,
                        "graph_relations": queries.graph_relations,
                        "graph_path": queries.graph_path,
                        "graph_operation": queries.graph_operation,
                        "graph_direction": queries.graph_direction,
                    }
                )
            from kg_crag.knowledge.retrieval import evidence_seeds

            with evidence_seeds(initial_evidence):
                graph_result = await graph_tool.execute(
                    graph_request,
                    action_catalog(config.actions)[CorrectionAction.GRAPH].worst_case,
                )
            known_ids = {e.evidence_id for e in initial_evidence}
            graph_evidence = [e for e in graph_result.evidence if e.evidence_id not in known_ids]
            graph_count = len(graph_evidence)
            initial_evidence = balanced_evidence(
                [initial_evidence, graph_evidence], config.actions.max_candidates_per_action
            )
            initial_records.extend(execution_queries(graph_result.diagnostics))
        initial_evidence, research_details = await refine(question, initial_evidence)
        identity = build_run_identity(
            question,
            facets,
            initial_evidence,
            config_hash=corrective_config_hash(config),
            prompt_version=config.facets.prompt_version,
            model_revision=self.answer_dependencies.model_revision,
            corpus_snapshot=self.identity.corpus_snapshot,
            dense_version=self.identity.dense_version,
            sparse_version=self.identity.sparse_version,
            graph_version=runtime_identity.graph_version or "disabled",
            rules_version=config.facets.version,
            coverage_version=config.coverage.version,
            policy_version=config.policy_version,
        )
        initial = CorrectionState(
            identity=identity,
            question_id=question_id,
            question=question,
            facets=facets,
            budget=facet_budget,
            trace=append_trace(
                [],
                trace_id=identity.run_id,
                node="query_plan",
                event="initial_query_planned",
                details={
                    "source": planning_source,
                    "research_depth": request.research_depth,
                    "dense_query": (initial_queries[0] if initial_queries else question)[:300],
                    "sparse_query": (initial_queries[1] if initial_queries else question)[:300],
                    "graph_evidence": graph_count,
                    "atomic_tasks": len(queries.tasks) if queries else 0,
                    **research_details,
                },
            ),
        )
        dependencies = replace(
            self.correction_dependencies,
            initial_evidence=tuple(initial_evidence),
            initial_queries=initial_queries,
            initial_subquestions=len(queries.tasks) if queries else 0,
            executor=executor,
            evidence_refiner=refine if self.research_assistant is not None else None,
            semantic_assessor=semantic,
            config=config,
        )
        initial = initial.model_copy(
            update={
                "trace": append_query_trace(
                    initial.trace,
                    trace_id=identity.run_id,
                    node="initial_retrieve",
                    phase="initial",
                    records=initial_records,
                )
            }
        )
        from kg_crag.knowledge.retrieval import evidence_seeds

        with evidence_seeds(initial_evidence):
            correction = await run_corrective_workflow(initial, dependencies)
            report_query_stage("answering")
            answer = await run_grounded_answer_workflow(
                correction,
                replace(
                    self.answer_dependencies,
                    action_executor=executor,
                    semantic_assessor=semantic,
                    config=answer_config,
                ),
                allow_web=request.allow_web,
            )
        return LiveQueryExecution(
            answer=answer,
            correction=correction,
            runtime_identity=runtime_identity,
            elapsed_ms=int((time.monotonic() - run_started) * 1000),
        )


class LiveQueryApplicationService:
    """按配置后台预热或在首次请求装配依赖的并发安全门面。"""

    def __init__(
        self,
        factory: Callable[[], Awaitable[LiveQueryRuntime]],
        *,
        preload_on_start: bool = False,
    ) -> None:
        self._factory = factory
        self._runtime: LiveQueryRuntime | None = None
        self._adapter: GroundedAnswerQueryAdapter | None = None
        self._lock = asyncio.Lock()
        self._failure: str | None = None
        self._preload_on_start = preload_on_start
        self._preload_task: asyncio.Task[None] | None = None
        self._prewarmed = False

    def start_preload(self) -> None:
        """在 API 事件循环中启动一次后台预热；重复调用保持幂等。"""

        if not self._preload_on_start or self._preload_task is not None:
            return
        self._preload_task = asyncio.create_task(self._preload_models())

    async def shutdown(self) -> None:
        """停止尚未完成的预热协程；线程中的当前本地加载由进程退出回收。"""

        if self._preload_task is None or self._preload_task.done():
            return
        self._preload_task.cancel()
        with suppress(asyncio.CancelledError):
            await self._preload_task

    async def prepare(self) -> None:
        """在发布候选快照前校验索引并完成运行时装配。"""

        await self._get_adapter()

    async def _preload_models(self) -> None:
        try:
            await self._get_adapter()
            if self._runtime is None:  # pragma: no cover - 防御不完整工厂
                raise RuntimeError("live runtime was not initialized")
            await self._runtime.warmup_models()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # 就绪端点只暴露安全类别，不泄漏模型仓库地址或本地路径。
            self._failure = type(exc).__name__
        else:
            self._failure = None
            self._prewarmed = True

    async def _get_adapter(self) -> GroundedAnswerQueryAdapter:
        if self._adapter is not None:
            return self._adapter
        async with self._lock:
            if self._adapter is not None:
                return self._adapter
            try:
                self._runtime = await self._factory()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._failure = type(exc).__name__
                raise ApplicationServiceError(
                    ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                    "实时查询依赖未就绪，请检查索引、Qdrant 与模型配置。",
                    status_code=503,
                    retryable=True,
                ) from exc
            self._adapter = GroundedAnswerQueryAdapter(self._runtime.run)
            self._failure = None
            return self._adapter

    async def query(self, request: QueryRequest, *, request_id: str) -> QueryResponse:
        if self._preload_task is not None and not self._preload_task.done():
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "实时模型正在预热，请稍后重试。",
                status_code=503,
                retryable=True,
            )
        if self._preload_task is not None and self._failure is not None:
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "实时工作流预热失败，请检查索引、存储与本地模型配置。",
                status_code=503,
                retryable=True,
            )
        adapter = await self._get_adapter()
        try:
            return await adapter.query(request, request_id=request_id)
        except asyncio.CancelledError:
            raise
        except ApplicationServiceError:
            raise
        except KGCRAGError as exc:
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "实时查询依赖调用失败，未使用回放结果替代。",
                status_code=503,
                retryable=exc.detail.retryable,
            ) from exc

    def trace(self, trace_id: str, *, max_events: int) -> TraceSummary | None:
        return self._adapter.trace(trace_id, max_events=max_events) if self._adapter else None

    def readiness(self) -> ComponentReadiness:
        if self._preload_task is not None and not self._preload_task.done():
            status, message = ComponentStatus.WARMING, "实时模型正在后台预热。"
        elif self._failure is not None:
            status = ComponentStatus.DEGRADED
            message = "实时工作流预热失败；请检查索引、存储与本地模型配置。"
        elif self._prewarmed:
            status, message = ComponentStatus.READY, "实时工作流与本地模型已预热。"
        elif self._adapter is not None:
            status, message = ComponentStatus.READY, "实时工作流已惰性装配。"
        else:
            status, message = ComponentStatus.READY, "实时工作流已配置，将在首次请求时加载。"
        return ComponentReadiness(
            component="live_query",
            status=status,
            required=False,
            message=message,
        )


def _select_sparse_identity(
    workspace_root: Path, settings: Settings, index_root: str
) -> tuple[Path, SparseIndexIdentity]:
    root = workspace_root / (settings.live_sparse_index_root or index_root)
    if settings.live_sparse_index_version:
        versions = [settings.live_sparse_index_version]
    else:
        versions = (
            sorted(path.name for path in root.iterdir() if path.is_dir()) if root.is_dir() else []
        )
        if len(versions) != 1:
            raise ValueError(
                "live_sparse_index_version is required when zero or multiple indices exist"
            )
    db_path = root / versions[0] / "index.sqlite3"
    return db_path, load_sqlite_index_identity(db_path)


def _dense_manifest_identity(
    workspace_root: Path,
    dense_version: str,
    corpus_snapshot: str,
    *,
    collection_name: str | None = None,
    manifest_root: str = "data/processed/index-runs",
) -> None:
    manifests = sorted((workspace_root / manifest_root).glob("*/manifest.json"))
    for path in reversed(manifests):
        payload = json.loads(path.read_text(encoding="utf-8"))
        collection = payload.get("collection", {})
        if (
            collection.get("collection_version") == dense_version
            and payload.get("corpus_snapshot_hash") == corpus_snapshot
            and payload.get("dry_run") is False
            and (collection_name is None or collection.get("collection_name") == collection_name)
            and all(item.get("status") in {"succeeded", "skipped"} for item in payload["items"])
        ):
            return
    raise ValueError("no completed Dense manifest matches the Sparse corpus identity")


async def build_live_query_runtime(
    settings: Settings,
    *,
    workspace_root: Path,
) -> LiveQueryRuntime:
    """校验冻结身份后组装既有 Retriever、纠错和回答工作流。"""

    retrieval_config = load_hybrid_retrieval_config(
        workspace_root / settings.live_retrieval_config_path
    )
    if settings.live_dense_collection_prefix:
        dense_config = retrieval_config.dense
        collection = dense_config.collection.model_copy(
            update={"prefix": settings.live_dense_collection_prefix}
        )
        retrieval_config = retrieval_config.model_copy(
            update={"dense": dense_config.model_copy(update={"collection": collection})}
        )
    if (
        not settings.live_enable_reranker
        or retrieval_config.reranker.cache_root != settings.model_cache_root
        or retrieval_config.reranker.device != settings.reranker_device
    ):
        payload = retrieval_config.model_dump(mode="python")
        payload["reranker"].update(
            {
                "enabled": settings.live_enable_reranker,
                "cache_root": settings.model_cache_root,
                "device": settings.reranker_device,
            }
        )
        retrieval_config = type(retrieval_config).model_validate(payload)
    db_path, sparse_identity = _select_sparse_identity(
        workspace_root,
        settings,
        retrieval_config.sparse.index_root,
    )
    corpus_snapshot = sparse_identity.corpus_snapshot_hash
    if settings.live_corpus_snapshot and settings.live_corpus_snapshot != corpus_snapshot:
        raise ValueError("configured corpus snapshot does not match the Sparse index")

    sparse_store = SQLiteSparseStore(
        db_path,
        sparse_identity,
        max_top_k=retrieval_config.sparse.max_top_k,
        max_candidates=retrieval_config.sparse.max_candidates,
        max_query_chars=retrieval_config.sparse.max_query_chars,
        max_query_tokens=retrieval_config.sparse.max_query_tokens,
    )
    await sparse_store.ensure_index(sparse_identity)
    vector_store = build_vector_store(retrieval_config.dense, settings)
    await vector_store.ensure_existing_collection()
    _dense_manifest_identity(
        workspace_root,
        vector_store.collection_version,
        corpus_snapshot,
        collection_name=vector_store.collection_name,
        manifest_root=retrieval_config.dense.indexing.manifest_root,
    )
    embedding = build_embedding_service(
        retrieval_config.dense,
        workspace_root=workspace_root,
        settings=settings,
    )
    dense = DenseRetriever(embedding, vector_store, retrieval_config.dense)
    sparse = SparseRetriever(sparse_store, retrieval_config.sparse)
    reranker = (
        CrossEncoderReranker(
            retrieval_config.reranker,
            workspace_root=workspace_root,
            local_files_only=settings.model_local_files_only,
        )
        if retrieval_config.reranker.enabled
        else None
    )
    hybrid = HybridRetrievalService(
        dense,
        sparse,
        retrieval_config,
        collection_version=vector_store.collection_version,
        sparse_index_version=sparse_identity.index_version,
        corpus_snapshot_hash=corpus_snapshot,
        reranker=reranker,
        workspace_root=workspace_root,
    )

    correction_config = load_corrective_workflow_config(
        workspace_root / settings.live_workflow_config_path
    )
    llm = _build_llm(settings)
    requirement_prompt = load_structured_prompt(
        workspace_root / correction_config.facets.prompt_path,
        placeholders=set(),
    ).template
    requirement_provider = (
        LLMRequirementProvider(
            llm.configured(purpose="requirements")
            if isinstance(llm, OpenAICompatibleLLMProvider)
            else llm,
            revision=f"{settings.llm_model}@{correction_config.facets.prompt_version}",
        )
        if correction_config.facets.allow_llm
        else None
    )
    requirement_cache = RequirementCache(
        workspace_root / correction_config.artifacts.cache_root / "requirements"
    )
    enabled_actions: list[CorrectionAction] = [
        item for item in correction_config.actions.enabled if item is not CorrectionAction.GRAPH
    ]
    graph_tool = None
    graph_version: str | None = None
    if settings.live_enable_graph:
        graph_tool, graph_version = await _build_graph_tool(
            workspace_root,
            db_path,
            model=settings.llm_model,
            config_path=settings.live_retrieval_config_path,
        )
        if graph_tool is not None:
            enabled_actions.append(CorrectionAction.GRAPH)
    correction_payload = correction_config.model_dump(mode="python")
    correction_payload["actions"]["enabled"] = enabled_actions
    correction_config = type(correction_config).model_validate(correction_payload)
    tools: dict[CorrectionAction, CorrectionTool] = {
        CorrectionAction.DENSE: RetrieverTool(dense),
        CorrectionAction.SPARSE: RetrieverTool(sparse),
        CorrectionAction.HYBRID: HybridTool(hybrid),
        CorrectionAction.REWRITE: CompoundTool(dense),
        CorrectionAction.DECOMPOSE: CompoundTool(dense),
        CorrectionAction.ADJUST: CompoundTool(sparse, channel="sparse"),
    }
    if graph_tool is not None:
        tools[CorrectionAction.GRAPH] = graph_tool
    executor = ActionExecutor(
        tools,
        max_candidates=correction_config.actions.max_candidates_per_action,
        bounds=correction_config.actions,
        max_evidence_chars=correction_config.coverage.max_evidence_chars,
    )
    planning_llm = (
        OpenAICompatibleLLMProvider(
            settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout_seconds=correction_config.queries.timeout_seconds,
            max_output_tokens=correction_config.queries.max_output_tokens,
            purpose="query_planning",
            reasoning_effort="low",
            structured_output=settings.llm_json_mode,
        )
        if settings.llm_provider == "openai-compatible"
        else llm
    )
    planner = (
        QueryPlanner(
            planning_llm,
            correction_config.queries,
            load_structured_prompt(
                workspace_root / correction_config.queries.prompt_path,
                placeholders=set(),
            ).template,
        )
        if correction_config.queries.enabled
        else None
    )
    semantic_llm = (
        OpenAICompatibleLLMProvider(
            settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout_seconds=correction_config.semantic_assessment.timeout_seconds,
            max_output_tokens=correction_config.semantic_assessment.max_output_tokens,
            purpose="sufficiency",
            reasoning_effort="low",
            structured_output=settings.llm_json_mode,
        )
        if settings.llm_provider == "openai-compatible"
        else llm
    )
    semantic_assessor = (
        SemanticEvidenceAssessor(
            semantic_llm,
            correction_config.semantic_assessment,
            load_structured_prompt(
                workspace_root / correction_config.semantic_assessment.prompt_path,
                placeholders=set(),
            ).template,
        )
        if correction_config.semantic_assessment.enabled
        else None
    )
    correction_dependencies = WorkflowDependencies(
        config=correction_config,
        executor=executor,
        query_planner=planner,
        semantic_assessor=semantic_assessor,
    )

    answer_config = load_grounded_answer_config(workspace_root / settings.live_workflow_config_path)
    answer_payload = answer_config.model_dump(mode="python")
    answer_payload["enabled"] = True
    answer_payload["critic"]["enabled"] = settings.live_enable_answer_critic
    web_enabled = settings.enable_web_fallback and settings.web_search_provider != "disabled"
    answer_payload["web"].update(
        {
            "enabled": web_enabled,
            "provider": settings.web_search_provider if web_enabled else "disabled",
            "provider_version": (
                TavilySearchProvider.provider_version
                if web_enabled and settings.web_search_provider == "tavily"
                else (f"{settings.web_search_provider}-v1" if web_enabled else "disabled-v1")
            ),
        }
    )
    answer_config = type(answer_config).model_validate(answer_payload)
    answer_prompt = load_structured_prompt(
        workspace_root / answer_config.prompts.answer_path,
        placeholders={"question", "facets", "evidence_context", "constraints"},
    )
    critic_prompt = load_structured_prompt(
        workspace_root / answer_config.prompts.critic_path,
        placeholders={"question", "claims", "evidence_context", "facets", "conflicts"},
    )
    critic = (
        SemanticCritic(
            llm.configured(purpose="critic")
            if isinstance(llm, OpenAICompatibleLLMProvider)
            else llm,
            critic_prompt,
            max_prompt_chars=answer_config.critic.max_context_chars,
            max_response_chars=answer_config.critic.max_response_chars,
        )
        if answer_config.critic.enabled
        else None
    )
    answer_dependencies = AnswerWorkflowDependencies(
        config=answer_config,
        llm=llm,
        answer_prompt=answer_prompt,
        critic=critic,
        search_provider=_build_search(
            settings,
            answer_config.web.recorded_fixture_path,
            workspace_root,
            allowed_domains=answer_config.web.allowed_domains,
        ),
        correction_config=correction_config,
        action_executor=executor,
        query_planner=planner,
        model_revision=settings.llm_model,
        semantic_assessor=semantic_assessor,
    )
    public_identity = RuntimeIdentitySummary(
        corpus_snapshot=corpus_snapshot,
        dense_version=vector_store.collection_version,
        sparse_version=sparse_identity.index_version,
        graph_version=graph_version,
    )
    from kg_crag.indexing.processed import discover_processed

    try:
        processed_papers = discover_processed(
            workspace_root / "data/processed",
            versions=indexed_paper_versions(db_path),
        )
        paper_titles = {p.paper_id: p.paper.title for p in processed_papers if p.paper}
    except (OSError, ValueError):
        paper_titles = {}
        processed_papers = []
    research_llm = (
        OpenAICompatibleLLMProvider(
            settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout_seconds=correction_config.research.timeout_seconds,
            max_output_tokens=correction_config.research.max_output_tokens,
            purpose="source_selection",
            reasoning_effort="low",
            structured_output=settings.llm_json_mode,
        )
        if settings.llm_provider == "openai-compatible"
        else llm
    )
    from kg_crag.application.library import UploadRecord

    pdf_paths: dict[str, Path] = {}
    for record_path in (workspace_root / settings.library_data_root / "documents").glob("*.json"):
        try:
            record = UploadRecord.model_validate_json(record_path.read_bytes())
        except (OSError, ValueError):
            continue
        pdf_paths[record.document.paper_id] = (
            workspace_root / settings.library_data_root / "pdf" / f"{record.sha256}.pdf"
        )
    research_assistant = (
        ResearchAssistant(
            research_llm,
            correction_config.research,
            load_structured_prompt(
                workspace_root / correction_config.research.prompt_path,
                placeholders=set(),
            ).template,
            processed_papers,
            workspace_root,
            pdf_paths=pdf_paths,
        )
        if correction_config.research.enabled
        else None
    )
    graph_lock = asyncio.Lock()
    cache_fingerprint: tuple[tuple[str, int, int], ...] = ()
    from kg_crag.graph.config import load_graph_config

    graph_cache_root = (
        workspace_root
        / load_graph_config(workspace_root / settings.live_retrieval_config_path).paths.cache_root
        if settings.live_enable_graph
        else None
    )

    async def refresh_graph() -> tuple[GraphTool | None, str | None]:
        nonlocal graph_tool, graph_version, cache_fingerprint
        if graph_cache_root is None:
            return graph_tool, graph_version
        async with graph_lock:
            root = graph_cache_root
            from kg_crag.knowledge.models import KnowledgeConfig, load_knowledge_config

            knowledge_path = workspace_root / "configs/knowledge.yaml"
            knowledge_config = (
                load_knowledge_config(knowledge_path)
                if knowledge_path.is_file()
                else KnowledgeConfig()
            )
            graph_database = workspace_root / knowledge_config.database
            paths = list(root.glob("*/*.json"))
            if knowledge_path.is_file():
                paths.append(knowledge_path)
            ranking_path = workspace_root / "configs/knowledge-ranking.yaml"
            if ranking_path.is_file():
                paths.append(ranking_path)
            fingerprint = tuple(
                sorted(
                    (str(path), path.stat().st_mtime_ns, path.stat().st_size)
                    for path in paths
                    if path.is_file()
                )
            )
            if graph_database.is_file():
                from kg_crag.knowledge.store import KnowledgeStore

                # 调用记账不改变运行图；只有整篇发布或归一变更才触发重新装配。
                revision = await asyncio.to_thread(KnowledgeStore(graph_database).revision)
                fingerprint += ((str(graph_database), revision, 0),)
            if fingerprint != cache_fingerprint:
                graph_tool, graph_version = await _build_graph_tool(
                    workspace_root,
                    db_path,
                    model=settings.llm_model,
                    config_path=settings.live_retrieval_config_path,
                )
                cache_fingerprint = fingerprint
            return graph_tool, graph_version

    return LiveQueryRuntime(
        hybrid=hybrid,
        correction_config=correction_config,
        correction_dependencies=correction_dependencies,
        answer_dependencies=answer_dependencies,
        identity=public_identity,
        embedding=embedding,
        reranker=reranker,
        paper_context_store=sparse_store,
        paper_context_limit=settings.live_paper_context_limit,
        requirement_provider=requirement_provider,
        requirement_prompt=requirement_prompt,
        requirement_cache=requirement_cache,
        paper_titles=paper_titles,
        research_assistant=research_assistant,
        initial_graph_tool=graph_tool,
        refresh_graph=refresh_graph if settings.live_enable_graph else None,
    )


def _build_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "mock":
        return MockLLMProvider(
            '{"claims":[{"text":"离线 Mock 回答","claim_type":"uncertain",'
            '"citation_ids":[],"facet_ids":[]}],"confidence":0.1}'
        )
    if settings.llm_provider == "openai-compatible":
        return OpenAICompatibleLLMProvider(
            settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout_seconds=settings.llm_timeout_seconds,
            max_output_tokens=settings.llm_max_output_tokens,
            purpose="answer",
            reasoning_effort=settings.llm_reasoning_effort,
            structured_output=settings.llm_json_mode,
        )
    raise ValueError("unsupported LLM provider")


def _build_search(
    settings: Settings,
    fixture_path: str,
    workspace_root: Path,
    *,
    allowed_domains: list[str],
) -> SearchProvider | None:
    if not settings.enable_web_fallback or settings.web_search_provider == "disabled":
        return None
    if settings.web_search_provider == "tavily":
        return TavilySearchProvider(
            settings.web_search_api_key,
            timeout_seconds=settings.web_search_timeout_seconds,
            include_domains=allowed_domains,
        )
    if settings.web_search_provider == "recorded":
        return RecordedSearchProvider(workspace_root / fixture_path)
    if settings.web_search_provider == "mock":
        return MockSearchProvider()
    raise ValueError("unsupported Web search provider")


def indexed_paper_versions(db_path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        records = conn.execute(
            "SELECT DISTINCT paper_id, processing_version FROM chunks ORDER BY paper_id LIMIT 201"
        ).fetchall()
    versions: dict[str, str] = dict(records)
    if not records or len(records) > 200 or len(versions) != len(records):
        raise ValueError("invalid indexed paper versions")
    return versions


async def _build_graph_tool(
    workspace_root: Path,
    db_path: Path,
    *,
    model: str = "offline-metadata",
    config_path: str = "configs/retrieval.yaml",
) -> tuple[GraphTool | None, str | None]:
    """可选图在首次实时请求时从已发布小语料构建，不影响默认 Hybrid。"""

    from kg_crag.graph.cached import load_cached_graph
    from kg_crag.graph.config import load_graph_config
    from kg_crag.graph_store import InMemoryGraphStore
    from kg_crag.indexing.processed import discover_processed

    config = load_graph_config(workspace_root / config_path)
    indexed = indexed_paper_versions(db_path)
    versions = indexed
    if not versions:
        return None, None
    papers = discover_processed(workspace_root / "data/processed", versions=versions)
    if len(papers) != len(versions):
        raise ValueError("indexed graph sources are unavailable")
    papers = papers[: config.selection.max_papers]
    # 维护重置后旧元数据/抽取缓存不能再作为空图的后备。
    from kg_crag.knowledge.models import KnowledgeConfig, load_knowledge_config
    from kg_crag.knowledge.ranking import load_ranking_config
    from kg_crag.knowledge.retrieval import ResearchGraphTool
    from kg_crag.knowledge.store import KnowledgeStore

    knowledge_path = workspace_root / "configs/knowledge.yaml"
    knowledge_config = (
        load_knowledge_config(knowledge_path) if knowledge_path.is_file() else KnowledgeConfig()
    )
    database = workspace_root / knowledge_config.database
    if database.is_file() and KnowledgeStore(database).reset_time():
        research = await asyncio.to_thread(
            ResearchGraphTool,
            KnowledgeStore(database),
            papers,
            knowledge_config,
            None,
            load_ranking_config(workspace_root / "configs/knowledge-ranking.yaml"),
        )
        return research, research.version
    plan = load_cached_graph(papers, config, workspace_root=workspace_root, model=model)
    store = InMemoryGraphStore()
    await store.ensure_graph(plan.identity)
    for bundle in plan.bundles:
        await store.sync_paper(bundle)
    retriever = GraphRetriever(store, ProcessedSourceResolver(papers))
    fallback = GraphTool(
        retriever,
        graph_version=plan.identity.graph_version,
        entity_names=sorted(
            {
                entity.name
                for bundle in plan.bundles
                for entity in bundle.entities
                if entity.node_type.value != "Chunk"
            }
        ),
    )
    if database.is_file():
        # 新图按来源版本而非当前回答模型筛选，避免切换模型后图谱失效。
        research = await asyncio.to_thread(
            ResearchGraphTool,
            KnowledgeStore(database),
            papers,
            knowledge_config,
            fallback,
            load_ranking_config(workspace_root / "configs/knowledge-ranking.yaml"),
        )
        if research.facts:
            return research, research.version
    return fallback, plan.identity.graph_version


def build_live_query_service(
    settings: Settings,
    *,
    workspace_root: Path,
) -> LiveQueryApplicationService:
    return LiveQueryApplicationService(
        lambda: build_live_query_runtime(settings, workspace_root=workspace_root),
        preload_on_start=settings.live_preload_models,
    )

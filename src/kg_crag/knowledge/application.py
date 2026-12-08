"""科研图的覆盖投影、来源浏览和显式活动控制。"""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from contextlib import suppress
from typing import Any
from urllib.parse import urlencode

from kg_crag.application.library import LibraryService
from kg_crag.application.services import ApplicationServiceError
from kg_crag.indexing.processed import ProcessedPaper, discover_processed
from kg_crag.ingestion.config import load_ingestion_config
from kg_crag.knowledge.builds import (
    BuildRepository,
    BuildRequest,
    BuildRunningError,
    PreviewProvider,
    UserGraphBuilder,
    load_build_config,
)
from kg_crag.knowledge.campaign import CampaignPaused, GraphCampaign
from kg_crag.knowledge.construction import GraphConstruction
from kg_crag.knowledge.construction_plan import ConstructionOptions
from kg_crag.knowledge.models import (
    KnowledgeConfig,
    load_knowledge_config,
    normalized,
    stable_id,
    window_page,
)
from kg_crag.knowledge.preparation import processed_sources
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import ApplicationErrorCode
from kg_crag.providers.base import UsageAwareLLMProvider
from kg_crag.providers.openai_compatible import OpenAICompatibleLLMProvider


class KnowledgeApplication:
    def __init__(self, library: LibraryService) -> None:
        self.library = library
        self.workspace = library.workspace
        self.task: asyncio.Task[None] | None = None
        self.message = ""

    def config(self) -> KnowledgeConfig:
        path = self.workspace / "configs/knowledge.yaml"
        return load_knowledge_config(path) if path.is_file() else KnowledgeConfig()

    def store(self) -> KnowledgeStore:
        return KnowledgeStore(self.workspace / self.config().database)

    def versions(self) -> dict[str, str]:
        snapshot = self.library._current()
        return dict(snapshot.versions) if snapshot else {}

    def sources(self, versions: dict[str, str] | None = None) -> list[ProcessedPaper]:
        versions = self.versions() if versions is None else versions
        if not versions:
            return []
        config = load_ingestion_config(
            self.workspace / self.library.settings.live_workflow_config_path
        )
        papers = discover_processed(self.workspace / config.paths.processed_root, versions=versions)
        if {p.paper_id: p.processing_version for p in papers} != versions:
            raise ValueError("部分已索引论文的文本来源不可用。")
        return papers

    def construction_sources(self) -> list[dict[str, Any]]:
        sources = self.sources()
        versions = {p.paper_id: p.processing_version for p in sources}
        covered = self.store().covered_papers(versions)
        return [
            {
                "paper_id": p.paper_id,
                "title": p.paper.title if p.paper else p.paper_id,
                "in_graph": p.paper_id in covered,
            }
            for p in sorted(
                sources,
                key=lambda p: ((p.paper.title if p.paper else p.paper_id).casefold(), p.paper_id),
            )
        ]

    def builder(self) -> UserGraphBuilder:
        settings, config = self.library.settings, self.config()
        provider: UsageAwareLLMProvider = PreviewProvider()
        if settings.llm_provider == "openai-compatible" and settings.llm_api_key:
            provider = OpenAICompatibleLLMProvider(
                settings.llm_model,
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                max_output_tokens=config.max_output_tokens,
                timeout_seconds=config.timeout_seconds,
                structured_output=True,
                purpose="knowledge_campaign",
            )
        return UserGraphBuilder(
            GraphCampaign(
                self.store(), config, provider, workspace=self.workspace, model=settings.llm_model
            ),
            load_build_config(self.workspace),
        )

    def preview_build(self, request: BuildRequest) -> dict[str, Any]:
        try:
            result = self.builder().plan(self.sources(), request)
        except (ValueError, OSError) as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.VALIDATION,
                "无法预览，请检查已索引来源、深度和预算范围。",
                status_code=422,
            ) from error
        return {key: value for key, value in result.items() if key != "manifest"}

    def construction(self) -> GraphConstruction:
        settings = self.library.settings
        origin = stable_id("cost-origin", settings.llm_provider, settings.llm_base_url)
        return GraphConstruction(self.builder(), cost_origin=origin)

    async def clear_graph(self) -> dict[str, Any]:
        # 与索引发布/删除串行，图谱事务还会检查跨进程租约。
        async with self.library._changes:
            self._idle()
            jobs = await asyncio.to_thread(self.library._jobs)
            if self.library.application.active_queries or any(
                job.stage not in {"ready", "failed", "cancelled", "interrupted"} for job in jobs
            ):
                raise ApplicationServiceError(
                    ApplicationErrorCode.CONFLICT, "请先完成问答与文献处理任务。", status_code=409
                )
            try:
                removed = await asyncio.to_thread(self.store().reset_graph)
            except ValueError as error:
                raise ApplicationServiceError(
                    ApplicationErrorCode.CONFLICT, "图谱正在处理，请停止后重试。", status_code=409
                ) from error
        return {"cleared": True, "removed": removed}

    def estimate_construction(self, options: ConstructionOptions) -> dict[str, Any]:
        plan = self.construction().plan(self.sources(), options)
        return {key: value for key, value in plan.items() if key != "manifest"}

    async def create_construction(
        self, options: ConstructionOptions, preview_id: str
    ) -> dict[str, Any]:
        construction = self.construction()
        plan = await asyncio.to_thread(construction.plan, self.sources(), options)
        if plan["preview_id"] != preview_id:
            raise ValueError("plan changed; estimate again")
        self._idle()
        identifier = construction.create(plan)
        return construction.detail(identifier)

    async def start_construction(
        self, identifier: str, *, feedback: str | None = None, revision: int | None = None
    ) -> dict[str, Any]:
        self._idle()
        self._model_ready()
        construction = self.construction()
        papers = await asyncio.to_thread(self.sources)
        construction._windows(identifier, papers, self.versions)
        self._idle()
        draft = construction.get(identifier)
        if revision is not None:
            if draft["revision"] != revision or (
                not draft["approved"] and draft["phase"] != "review"
            ):
                raise ValueError("latest sample approval required")
            if not draft["approved"] and not (draft.get("sampling_summary") or {}).get(
                "can_approve"
            ):
                raise ValueError("sample coverage is insufficient; adjust extraction requirements")
            cost = construction.detail(identifier)
            if (
                cost["remaining_estimate"].get("safety_high", cost["remaining_estimate"]["high"])
                + cost["budget"]["accounted_tokens"]
                > cost["budget"]["limit_tokens"]
            ):
                raise ValueError("estimated scope exceeds remaining safety budget")
            draft.update(approved=True, phase="building", error="")
        store = construction.runner.store
        store.lease(
            "knowledge-build", identifier, construction.runner.config.timeout_seconds * 3 + 30
        )
        try:
            construction.repo.assert_current(identifier)
            if revision is None:
                construction.prepare_sample(identifier, feedback)
            else:
                construction.save(identifier, draft)
            store.stop(identifier, False)
            self.task = asyncio.create_task(
                construction.execute(identifier, papers, self.versions, sample=revision is None)
            )
        except Exception:
            store.release("knowledge-build", identifier)
            raise
        return construction.detail(identifier)

    def _idle(self) -> None:
        with self.store().connect() as db:
            running = db.execute(
                "SELECT COUNT(*) FROM leases WHERE expires>?", (time.time(),)
            ).fetchone()[0]
        if running or (self.task and not self.task.done()):
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT, "已有图谱任务正在处理。", status_code=409
            )

    def _model_ready(self) -> None:
        if (
            self.library.settings.llm_provider != "openai-compatible"
            or not self.library.settings.llm_api_key
        ):
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "请先配置可用的模型服务。",
                status_code=503,
            )

    async def create_build(self, request: BuildRequest) -> dict[str, Any]:
        self._idle()
        builder = self.builder()
        try:
            papers = await asyncio.to_thread(self.sources)
            plan = await asyncio.to_thread(builder.plan, papers, request)
        except (ValueError, OSError) as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.VALIDATION, "构建计划不可用，请重新预览。", status_code=422
            ) from error
        if request.preview_id != plan["preview_id"] or self.versions() != {
            p.paper_id: p.processing_version for p in papers
        }:
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT, "文献或计划已变化，请重新预览。", status_code=409
            )
        if not plan["new_windows"]:
            return {"no_work": True, "preview": {k: v for k, v in plan.items() if k != "manifest"}}
        self._model_ready()
        self._idle()
        identifier = builder.create(plan)
        try:
            builder.runner.store.lease(
                "knowledge-build", identifier, builder.runner.config.timeout_seconds * 3 + 30
            )
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT, "已有图谱任务正在处理。", status_code=409
            ) from error
        self.task = asyncio.create_task(self._run_user(builder, identifier, papers))
        return builder.repo.public(identifier)

    async def _run_user(
        self, builder: UserGraphBuilder, identifier: str, papers: list[ProcessedPaper]
    ) -> None:
        try:
            await builder.run(identifier, self.versions, papers)
        except CampaignPaused:
            pass
        except (ValueError, OSError):
            row = builder.repo.get(identifier)
            for item in row["report"]:
                if item["status"] in {"running", "pending"}:
                    item.update(status="paused", reason="来源或配置已变化，请重新预览。")
            builder.repo.save(identifier, "paused", row["manifest"], row["report"])
        finally:
            builder.runner.store.release("knowledge-build", identifier)

    def build_history(self, offset: int, limit: int) -> dict[str, Any]:
        return BuildRepository(self.store()).history(offset, limit)

    def build_detail(self, identifier: str) -> dict[str, Any]:
        try:
            return BuildRepository(self.store()).public(identifier)
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "构建记录不存在。", status_code=404
            ) from error

    def delete_build(self, identifier: str) -> None:
        try:
            BuildRepository(self.store()).delete(identifier)
        except BuildRunningError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT,
                "请先停止任务，待保存完成后删除记录。",
                status_code=409,
            ) from error
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "构建记录不存在。", status_code=404
            ) from error

    async def resume_build(self, identifier: str) -> dict[str, Any]:
        repository = BuildRepository(self.store())
        try:
            repository.get(identifier)
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "构建记录不存在。", status_code=404
            ) from error
        try:
            repository.assert_current(identifier)
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT,
                "图谱已清空或记录不存在，请重新创建。",
                status_code=409,
            ) from error
        if repository.get(identifier)["manifest"].get("kind") == "user-graph-v2":
            draft = self.construction().get(identifier)
            return await self.start_construction(
                identifier, revision=draft["revision"] if draft["approved"] else None
            )
        self._idle()
        self._model_ready()
        builder = self.builder()
        try:
            row = builder.repo.get(identifier)
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "构建记录不存在。", status_code=404
            ) from error
        if row["state"] == "completed":
            return builder.repo.public(identifier)
        manifest = row["manifest"]
        if (
            manifest["semantics"] != builder.semantics
            or manifest["model"] != builder.runner.model
            or manifest["recipe"] != builder.runner.recipe
        ):
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT, "模型或配置已变化，请重新预览。", status_code=409
            )
        active = self.versions()
        versions = {
            p["paper_id"]: p["version"]
            for p in manifest["papers"]
            if active.get(p["paper_id"]) == p["version"]
        }
        try:
            papers = await asyncio.to_thread(self.sources, versions)
        except (ValueError, OSError) as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.VALIDATION,
                "冻结的文本来源无法读取，请重新预览。",
                status_code=422,
            ) from error
        self._idle()
        builder.runner.store.lease(
            "knowledge-build", identifier, builder.runner.config.timeout_seconds * 3 + 30
        )
        try:
            builder.repo.get(identifier)
        except ValueError as error:
            builder.runner.store.release("knowledge-build", identifier)
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "构建记录已删除。", status_code=404
            ) from error
        builder.runner.store.stop(identifier, False)
        self.task = asyncio.create_task(self._run_user(builder, identifier, papers))
        return builder.repo.public(identifier)

    def overview(self) -> dict[str, Any]:
        store = self.store()
        versions = self.versions()
        with store.connect() as db:
            papers = []
            total_claims = total_windows = 0
            records = db.execute(
                "SELECT id,version,title,profile FROM papers ORDER BY title"
            ).fetchall()
            from kg_crag.knowledge.identity import identity_view

            counts = Counter(
                c.paper_id
                for c in identity_view(
                    store, store.claims({row["id"]: row["version"] for row in records}, limit=20000)
                ).facts
            )
            for row in records:
                active = versions.get(row["id"]) == row["version"]
                claims = counts[row["id"]]
                windows = db.execute(
                    "SELECT COUNT(*) FROM windows WHERE paper=?", (row["id"],)
                ).fetchone()[0]
                if active:
                    total_claims += claims
                    total_windows += windows
                papers.append(
                    {
                        "paper_id": row["id"],
                        "title": row["title"],
                        "active": active,
                        "claims": claims,
                        "windows": windows,
                        "overview": str(json.loads(row["profile"]).get("overview", ""))[:2000],
                    }
                )
            campaigns = []
            for row in db.execute(
                "SELECT id,manifest FROM campaigns ORDER BY created DESC LIMIT 5"
            ):
                manifest = json.loads(row["manifest"])
                if (
                    manifest.get("kind", "").startswith("user-graph-")
                    or manifest.get("kind") == "entity-quality-v1"
                ):
                    continue
                status = store.status(row["id"])
                # 仅计算当前冻结计划的窗口，不把试点修订前的废弃工作算进进度。
                plans = {
                    p[0]: json.loads(p[1])
                    for p in db.execute(
                        "SELECT paper,result FROM tasks WHERE campaign=? "
                        "AND phase='plan' AND status='done'",
                        (row["id"],),
                    )
                }
                planned_ids = {key for plan in plans.values() for key in plan["windows"]}
                done = sum(
                    t[0] in planned_ids
                    for t in db.execute(
                        "SELECT key FROM tasks WHERE campaign=? "
                        "AND phase='extract' AND status='done'",
                        (row["id"],),
                    )
                )
                status.update(
                    {
                        "planned_papers": len(manifest["papers"]),
                        "planned_windows": sum(
                            len(plans[p["paper_id"]]["windows"])
                            if p["paper_id"] in plans
                            else p["windows"]
                            for p in manifest["papers"]
                        ),
                        "completed_windows": done,
                        "published_papers": db.execute(
                            "SELECT COUNT(*) FROM tasks WHERE campaign=? "
                            "AND phase='publication' AND status='done'",
                            (row["id"],),
                        ).fetchone()[0],
                    }
                )
                campaigns.append(status)
        return {
            "revision": stable_id(
                "graph-view", "research-identities-v1", store.revision(), versions
            ),
            "indexed_papers": len(versions),
            "covered_papers": sum(p["active"] and p["claims"] > 0 for p in papers),
            "claims": total_claims,
            "windows": total_windows,
            "papers": papers,
            "campaigns": campaigns,
            "message": self.message,
        }

    def relations(
        self,
        query: str,
        paper_id: str,
        limit: int,
        offset: int = 0,
        relation: str = "",
        node_id: str = "",
    ) -> dict[str, Any]:
        store = self.store()
        facts = store.claims(self.versions(), limit=20000)
        from kg_crag.knowledge.identity import identity_view

        view = identity_view(store, facts)
        facts = view.facts
        canonical = view.canonical

        selected = []
        needle = normalized(query)
        for fact in facts:
            candidate = fact.candidate
            subject_id, object_id = canonical(fact.subject_id), canonical(fact.object_id)
            if (relation and candidate.relation != relation) or (
                node_id and node_id not in {subject_id, object_id}
            ):
                continue
            haystack = normalized(
                " ".join(
                    [
                        candidate.subject.name,
                        candidate.object.name,
                        candidate.quote,
                        *candidate.subject.aliases,
                        *candidate.object.aliases,
                    ]
                )
            )
            if (paper_id and fact.paper_id != paper_id) or (needle and needle not in haystack):
                continue
            selected.append((fact, subject_id, object_id))
        total = len(selected)
        rows = []
        for fact, subject_id, object_id in selected[offset : offset + limit]:
            candidate = fact.candidate
            window = store.window(fact.window_id)
            if window is None:
                continue
            page = window_page(window, candidate.quote)
            rows.append(
                {
                    "claim_id": fact.claim_id,
                    "paper_id": fact.paper_id,
                    "title": window.title,
                    "subject": candidate.subject.name,
                    "subject_id": subject_id,
                    "subject_kind": candidate.subject.kind,
                    "relation": candidate.relation,
                    "object": candidate.object.name,
                    "object_id": object_id,
                    "object_kind": candidate.object.kind,
                    "quote": candidate.quote,
                    "qualifiers": candidate.qualifiers,
                    "verified": fact.verified,
                    "page": page,
                    "url": "/#pdf?"
                    + urlencode(
                        {
                            "paper_id": fact.paper_id,
                            "citation": "1",
                            "quote": candidate.quote,
                            **({"page": page} if page else {}),
                        }
                    ),
                }
            )
        return {"relations": rows, "limit": limit, "offset": offset, "total": total}

    def neighborhood(
        self, query: str, paper_id: str, relation: str, node_id: str
    ) -> dict[str, Any]:
        result = self.relations(query, paper_id, 150, relation=relation, node_id=node_id)
        candidates = result["relations"]
        if not query and not node_id and candidates:
            degrees: Counter[str] = Counter()
            for item in candidates:
                degrees.update([item["subject_id"], item["object_id"]])
            center = degrees.most_common(1)[0][0]
            candidates = [
                item for item in candidates if center in {item["subject_id"], item["object_id"]}
            ]
        nodes: dict[str, dict[str, str]] = {}
        edges = []
        for item in candidates:
            identifiers = {item["subject_id"], item["object_id"]}
            if len(set(nodes) | identifiers) > (60 if node_id else 30):
                continue
            for prefix in ("subject", "object"):
                nodes.setdefault(
                    item[prefix + "_id"],
                    {
                        "id": item[prefix + "_id"],
                        "name": item[prefix],
                        "kind": item[prefix + "_kind"],
                    },
                )
            edges.append(item)
        return {
            "nodes": list(nodes.values()),
            "relations": edges,
            "truncated": len(edges) < result["total"],
        }

    async def resume(self, identifier: str) -> dict[str, Any]:
        store = self.store()
        try:
            store.assert_campaign_current(identifier)
            status = store.status(identifier)
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "抽取活动不存在。", status_code=404
            ) from error
        if status["running"] or (self.task and not self.task.done()):
            raise ApplicationServiceError(
                ApplicationErrorCode.CONFLICT, "已有图谱抽取正在进行。", status_code=409
            )
        settings = self.library.settings
        if settings.llm_provider != "openai-compatible" or not settings.llm_api_key:
            raise ApplicationServiceError(
                ApplicationErrorCode.DEPENDENCY_UNAVAILABLE,
                "请先配置可用的模型服务。",
                status_code=503,
            )
        store.stop(identifier, False)
        self.message = "正在恢复抽取。"
        self.task = asyncio.create_task(self._run(identifier))
        return store.status(identifier)

    async def _run(self, identifier: str) -> None:
        store, config = self.store(), self.config()
        settings = self.library.settings
        with store.connect() as db:
            row = db.execute("SELECT manifest FROM campaigns WHERE id=?", (identifier,)).fetchone()
        manifest = json.loads(row[0])
        provider = OpenAICompatibleLLMProvider(
            settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            max_output_tokens=config.max_output_tokens,
            timeout_seconds=config.timeout_seconds,
            structured_output=True,
            purpose="knowledge_campaign",
        )
        try:
            papers = await asyncio.to_thread(processed_sources, self.workspace, manifest["papers"])
            runner = GraphCampaign(
                store, config, provider, workspace=self.workspace, model=settings.llm_model
            )
            # 批次只是单次调度上限，整个活动始终受同一份持久预算和冻结清单约束。
            for _ in range(config.max_windows * config.max_attempts):
                try:
                    await runner.run(identifier, manifest, papers)
                    self.message = "抽取已完成。"
                    return
                except CampaignPaused as error:
                    if str(error) != "batch call limit reached":
                        reason = str(error)
                        self.message = (
                            "本次抽取预算已用完，已保留完成结果。"
                            if "budget" in reason
                            else "已停止抽取。"
                            if "stopped" in reason
                            else "部分论文的文本来源尚未准备好。"
                            if "text index" in reason
                            else "部分内容连续处理失败，已暂停并保留检查点。"
                        )
                        return
                await asyncio.sleep(0)
            self.message = "已达到调度上限。"
        except (OSError, ValueError):
            self.message = "活动配置或来源已变化，需检查后恢复。"

    def stop(self, identifier: str) -> dict[str, Any]:
        store = self.store()
        try:
            store.status(identifier)
        except ValueError as error:
            raise ApplicationServiceError(
                ApplicationErrorCode.NOT_FOUND, "抽取活动不存在。", status_code=404
            ) from error
        store.stop(identifier)
        self.message = "已请求停止，当前调用结束后保存检查点。"
        return store.status(identifier)

    async def shutdown(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

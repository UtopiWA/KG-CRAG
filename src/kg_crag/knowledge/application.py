"""科研图的覆盖投影、来源浏览和显式活动控制。"""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any
from urllib.parse import urlencode

from kg_crag.application.library import LibraryService
from kg_crag.application.services import ApplicationServiceError
from kg_crag.knowledge.campaign import CampaignPaused, GraphCampaign
from kg_crag.knowledge.models import KnowledgeConfig, load_knowledge_config, normalized, window_page
from kg_crag.knowledge.preparation import processed_sources
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.models import ApplicationErrorCode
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

    def overview(self) -> dict[str, Any]:
        store = self.store()
        versions = self.versions()
        with store.connect() as db:
            papers = []
            total_claims = total_windows = 0
            for row in db.execute("SELECT id,version,title,profile FROM papers ORDER BY title"):
                active = versions.get(row["id"]) == row["version"]
                claims = db.execute(
                    "SELECT COUNT(*) FROM claims WHERE paper=? AND subject<>object", (row["id"],)
                ).fetchone()[0]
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
            "indexed_papers": len(versions),
            "covered_papers": sum(p["active"] for p in papers),
            "claims": total_claims,
            "windows": total_windows,
            "papers": papers,
            "campaigns": campaigns,
            "message": self.message,
        }

    def relations(self, query: str, paper_id: str, limit: int) -> dict[str, Any]:
        store = self.store()
        facts = store.claims(self.versions(), limit=self.config().max_query_facts)
        selected = []
        needle = normalized(query)
        for fact in facts:
            candidate = fact.candidate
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
            window = store.window(fact.window_id)
            if window is None:
                continue
            page = window_page(window, candidate.quote)
            selected.append(
                {
                    "claim_id": fact.claim_id,
                    "paper_id": fact.paper_id,
                    "title": window.title,
                    "subject": candidate.subject.name,
                    "subject_kind": candidate.subject.kind,
                    "relation": candidate.relation,
                    "object": candidate.object.name,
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
            if len(selected) >= limit:
                break
        return {"relations": selected, "limit": limit}

    async def resume(self, identifier: str) -> dict[str, Any]:
        store = self.store()
        try:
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

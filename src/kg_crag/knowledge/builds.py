"""用户活动的免费增量规划、共享窗口检查点和持久报告。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, get_args

import yaml  # type: ignore[import-untyped]
from pydantic import Field, model_validator

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.campaign import CampaignPaused, GraphCampaign
from kg_crag.knowledge.models import (
    ClaimResponse,
    KnowledgeWindow,
    PublishedClaim,
    Relation,
    materialize,
    stable_id,
)
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.knowledge.windows import select_windows
from kg_crag.models.domain import StrictModel
from kg_crag.providers.base import LLMGeneration

Depth = Literal["quick", "standard", "deep"]


def default_depths() -> dict[Depth, int]:
    return {"quick": 6, "standard": 10, "deep": 18}


class PreviewProvider:
    async def generate_with_usage(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> LLMGeneration:
        raise ValueError("model service is not configured")


class BuildConfig(StrictModel):
    max_papers: int = Field(default=200, ge=1, le=1000)
    max_windows: int = Field(default=3600, ge=1, le=18000)
    default_budget: int = Field(default=500000, ge=10000, le=2000000)
    min_budget: int = Field(default=10000, ge=1000, le=2000000)
    max_budget: int = Field(default=2000000, ge=1000, le=2000000)
    sample_windows: int = Field(default=6, ge=1, le=12)
    sample_attempts_per_paper: int = Field(default=2, ge=1, le=3)
    sample_min_success_ratio: float = Field(default=0.5, gt=0, le=1)
    sample_min_success_papers: int = Field(default=2, ge=1, le=12)
    schema_paper_chars: int = Field(default=400, ge=100, le=2000)
    estimate_output_fraction: float = Field(default=0.5, gt=0, le=1)
    estimate_margin: float = Field(default=0.25, ge=0.1, le=0.75)
    estimate_consistency_fraction: float = Field(default=0.2, ge=0, le=1)
    estimate_history_limit: int = Field(default=10, ge=1, le=50)
    estimate_history_min_windows: int = Field(default=8, ge=1, le=128)
    estimate_factor_min: float = Field(default=0.5, gt=0, le=1)
    estimate_factor_max: float = Field(default=1.5, ge=1, le=3)
    test_target: int = Field(default=1000000, ge=10000, le=2000000)
    # 兼容旧部署配置；报告不再按数量自动回收。
    history_limit: int | None = Field(default=None, ge=1, le=100, exclude=True, deprecated=True)
    depths: dict[Depth, int] = Field(default_factory=default_depths)

    @model_validator(mode="after")
    def consistent_limits(self) -> BuildConfig:
        if set(self.depths) != {"quick", "standard", "deep"} or not all(
            1 <= n <= 32 for n in self.depths.values()
        ):
            raise ValueError("all three bounded extraction depths are required")
        if not self.min_budget <= self.default_budget <= self.max_budget:
            raise ValueError("default budget must be within configured bounds")
        return self


class BuildRequest(StrictModel):
    depth: Depth = "standard"
    budget_tokens: int | None = Field(default=None, ge=1000, le=2000000)
    preview_id: str | None = Field(default=None, max_length=100)


def load_build_config(workspace: Path) -> BuildConfig:
    path = workspace / "configs/knowledge-builds.yaml"
    return (
        BuildConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if path.is_file()
        else BuildConfig()
    )


class BuildRepository:
    def __init__(self, store: KnowledgeStore) -> None:
        self.store = store
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS graph_builds(
                    id TEXT PRIMARY KEY,created REAL NOT NULL,updated REAL NOT NULL,
                    state TEXT NOT NULL,manifest TEXT NOT NULL,report TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS graph_units(
                    window TEXT NOT NULL,semantics TEXT NOT NULL,payload TEXT NOT NULL,
                    PRIMARY KEY(window,semantics));
                CREATE INDEX IF NOT EXISTS graph_builds_created ON graph_builds(created DESC,id);
            """)

    def save(
        self, identifier: str, state: str, manifest: dict[str, Any], report: list[dict[str, Any]]
    ) -> None:
        with self.store.connect() as db:
            db.execute(
                "INSERT INTO graph_builds VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "updated=excluded.updated,state=excluded.state,report=excluded.report",
                (
                    identifier,
                    time.time(),
                    time.time(),
                    state,
                    json.dumps(manifest),
                    json.dumps(report),
                ),
            )

    def get(self, identifier: str) -> dict[str, Any]:
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM graph_builds WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("build not found")
        return {
            **dict(row),
            "manifest": json.loads(row["manifest"]),
            "report": json.loads(row["report"]),
        }

    def unit(self, window: KnowledgeWindow, semantics: str) -> dict[str, Any] | None:
        with self.store.connect() as db:
            row = db.execute(
                "SELECT payload FROM graph_units WHERE window=? AND semantics=?",
                (window.window_id, semantics),
            ).fetchone()
        if row is None:
            return None
        data: dict[str, Any] = json.loads(row[0])
        if data["window"] != window.model_dump(mode="json"):
            return None
        # 复用也验证支持文本，不能让损坏缓存成为来源旁路。
        for value in data["claims"]:
            claim = PublishedClaim.model_validate(value)
            if (
                claim.window_id != window.window_id
                or claim.paper_id != window.paper_id
                or claim.processing_version != window.processing_version
                or not set(claim.chunk_ids) <= set(window.chunk_ids)
            ):
                return None
            if not materialize(
                window,
                ClaimResponse(claims=[claim.candidate]),
                model=claim.model,
                recipe=claim.recipe,
                min_confidence=0,
            )[0]:
                return None
        return data

    def cache(
        self,
        window: KnowledgeWindow,
        semantics: str,
        claims: list[PublishedClaim],
        relations: list[str],
        diagnostics: dict[str, int] | None = None,
    ) -> None:
        data = {
            "window": window.model_dump(mode="json"),
            "claims": [c.model_dump(mode="json") for c in {c.claim_id: c for c in claims}.values()],
            "relations": relations,
            "diagnostics": diagnostics,
        }
        with self.store.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO graph_units VALUES(?,?,?)",
                (window.window_id, semantics, json.dumps(data)),
            )

    def history(self, offset: int, limit: int) -> dict[str, Any]:
        with self.store.connect() as db:
            total = db.execute("SELECT COUNT(*) FROM graph_builds").fetchone()[0]
            rows = db.execute(
                "SELECT * FROM graph_builds ORDER BY created DESC,id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return {
            "items": [
                self._public({**dict(r), "manifest": json.loads(r["manifest"])}) for r in rows
            ],
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    def public(self, identifier: str) -> dict[str, Any]:
        return self._public(self.get(identifier))

    def assert_current(self, identifier: str) -> None:
        row = self.get(identifier)
        if row["created"] < self.store.reset_time():
            raise ValueError("graph has been reset; create a new construction")

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        identifier = row["id"]
        manifest = row["manifest"]
        status = self.store.status(identifier)
        with self.store.connect() as db:
            active = db.execute(
                "SELECT COUNT(*) FROM leases WHERE campaign='knowledge-build' "
                "AND owner=? AND expires>?",
                (identifier, time.time()),
            ).fetchone()[0]
        state = "paused" if row["state"] == "running" and not active else row["state"]
        if row["created"] < self.store.reset_time():
            state = "reset"
        status["running"] = bool(active)
        return {
            "id": identifier,
            "kind": manifest.get("kind", "user-graph-v1"),
            "created": row["created"],
            "state": state,
            "depth": manifest["depth"],
            "report": json.loads(row["report"])
            if isinstance(row["report"], str)
            else row["report"],
            "planned_windows": manifest["planned_windows"],
            "planned_papers": len(manifest["papers"]),
            "budget": status,
        }

    def delete(self, identifier: str) -> None:
        # 与恢复租约竞争时只有一方能先取得写事务；事实、检查点和账本不删除。
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (
                db.execute("SELECT 1 FROM graph_builds WHERE id=?", (identifier,)).fetchone()
                is None
            ):
                raise ValueError("build not found")
            if db.execute(
                "SELECT 1 FROM leases WHERE (owner=? OR campaign=?) AND expires>?",
                (identifier, identifier, time.time()),
            ).fetchone():
                raise BuildRunningError("build is running")
            db.execute("DELETE FROM graph_builds WHERE id=?", (identifier,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='graph_designs'").fetchone():
                db.execute("DELETE FROM graph_designs WHERE id=?", (identifier,))


class BuildRunningError(ValueError):
    """当前任务尚未停止结算，不能删除恢复清单。"""


class UserGraphBuilder:
    def __init__(self, runner: GraphCampaign, config: BuildConfig) -> None:
        self.runner, self.config = runner, config
        self.repo = BuildRepository(runner.store)
        self.relations = list(get_args(Relation))
        # 与任务预算、深度及回答模型配置分离；语义Prompt变化才使窗口失效。
        self.semantics = stable_id(
            "unit-semantics",
            "source-grounded-v1",
            runner.config.min_confidence,
            runner.config.review_fraction,
            [
                (
                    name,
                    (runner.workspace / runner.config.prompt_root / name).read_text(
                        encoding="utf-8"
                    ),
                )
                for name in (
                    "research-graph-extract-v1.txt",
                    "research-graph-review-v1.txt",
                    "user-graph-extract-scope-v1.txt",
                )
            ],
        )

        # 用户补抽提示词也进入生产身份，旧研究活动的配方保持原定义。
        baseline = GraphCampaign(
            runner.store,
            runner.config,
            runner.provider,
            workspace=runner.workspace,
            model=runner.model,
        ).recipe
        runner.recipe = stable_id("user-graph-recipe", baseline, self.semantics, self.relations)
        self.recipe = runner.recipe

    def bootstrap(self, papers: list[ProcessedPaper]) -> None:
        """迁移兼容的已发布窗口，不重用已被审计剔除的原始响应。"""
        store = self.runner.store
        facts = store.claims({p.paper_id: p.processing_version for p in papers}, limit=20000)
        by_window: dict[str, list[PublishedClaim]] = {}
        by_paper: dict[str, list[PublishedClaim]] = {}
        for fact in facts:
            by_window.setdefault(fact.window_id, []).append(fact)
            by_paper.setdefault(fact.paper_id, []).append(fact)
        for paper in papers:
            own = by_paper.get(paper.paper_id, [])
            if not own:
                continue
            # 旧活动的生产配方必须仍匹配，不能把任意历史图当成新语义缓存。
            recipes = {c.recipe for c in own}
            compatible = {
                GraphCampaign(
                    store,
                    self.runner.config,
                    self.runner.provider,
                    workspace=self.runner.workspace,
                    model=model,
                ).recipe
                for model in {c.model for c in own}
            }
            if not recipes <= compatible:
                continue
            chunks = {c.chunk_id: c.content_hash for c in paper.chunks}
            with store.connect() as db:
                rows = db.execute(
                    "SELECT payload FROM windows WHERE paper=?", (paper.paper_id,)
                ).fetchall()
            for row in rows:
                window = KnowledgeWindow.model_validate_json(row[0])
                if window.processing_version != paper.processing_version or any(
                    chunks.get(i) != h
                    for i, h in zip(window.chunk_ids, window.chunk_hashes, strict=True)
                ):
                    continue
                if self.repo.unit(window, self.semantics) is None:
                    self.repo.cache(
                        window, self.semantics, by_window.get(window.window_id, []), self.relations
                    )

    def plan(self, papers: list[ProcessedPaper], request: BuildRequest) -> dict[str, Any]:
        if not 1 <= len(papers) <= self.config.max_papers:
            raise ValueError("已索引论文数量超出构建范围。")
        budget = (
            request.budget_tokens
            if request.budget_tokens is not None
            else self.config.default_budget
        )
        if not self.config.min_budget <= budget <= self.config.max_budget:
            raise ValueError("Token上限超出允许范围。")
        self.bootstrap(papers)
        records = []
        total = reused = chars = 0
        quota = self.config.depths[request.depth]
        if not 1 <= quota <= 32:
            raise ValueError("抽取深度配置无效。")
        for paper in papers:
            windows = select_windows(paper, self.runner.config, quota)
            cached = [self.repo.unit(w, self.semantics) for w in windows]
            count = sum(
                c is not None and set(self.relations) <= set(c["relations"]) for c in cached
            )
            total += len(windows)
            reused += count
            chars += sum(
                len(w.text)
                for w, c in zip(windows, cached, strict=True)
                if c is None or not set(self.relations) <= set(c["relations"])
            )
            records.append(
                {
                    "paper_id": paper.paper_id,
                    "version": paper.processing_version,
                    "title": paper.paper.title if paper.paper else paper.paper_id,
                    "windows": [w.window_id for w in windows],
                    "reused": count,
                }
            )
        if total > self.config.max_windows:
            raise ValueError("窗口数量超出构建上限，请选择较低深度。")
        manifest = {
            "kind": "user-graph-v1",
            "depth": request.depth,
            "budget_tokens": budget,
            "semantics": self.semantics,
            "model": self.runner.model,
            "recipe": self.runner.recipe,
            "papers": records,
            "planned_windows": total,
        }
        identifier = stable_id("preview", manifest)
        return {
            "preview_id": identifier,
            "papers": len(records),
            "windows": total,
            "reused_windows": reused,
            "new_windows": total - reused,
            "estimated_tokens": round(
                chars / self.runner.config.chars_per_token + (total - reused) * 1800
            ),
            "budget_tokens": budget,
            "manifest": manifest,
        }

    def create(self, plan: dict[str, Any]) -> str:
        identifier = "graph-" + uuid.uuid4().hex
        manifest = plan["manifest"]
        self.runner.store.create_campaign(identifier, manifest, manifest["budget_tokens"])
        report = [
            {
                "paper_id": p["paper_id"],
                "title": p["title"],
                "status": "pending",
                "windows": len(p["windows"]),
                "completed_windows": 0,
                "reused_windows": 0,
                "claims": 0,
                "reason": "",
            }
            for p in manifest["papers"]
        ]
        self.repo.save(identifier, "pending", manifest, report)
        return identifier

    async def run(
        self, identifier: str, versions: Callable[[], dict[str, str]], papers: list[ProcessedPaper]
    ) -> None:
        self.repo.assert_current(identifier)
        row = self.repo.get(identifier)
        manifest, report = row["manifest"], row["report"]
        if (
            manifest["semantics"] != self.semantics
            or manifest["model"] != self.runner.model
            or manifest["recipe"] != self.runner.recipe
        ):
            raise ValueError("模型或抽取配置已变化，请重新预览。")
        owner = identifier
        store = self.runner.store
        store.lease("knowledge-build", owner, self.runner.config.timeout_seconds * 3 + 30)
        self.runner.owner = owner
        self.runner.lease_key = "knowledge-build"
        self.runner.retry_failed = row["state"] != "pending"
        by_id = {p.paper_id: p for p in papers}
        self.repo.save(identifier, "running", manifest, report)
        try:
            for record, summary in zip(manifest["papers"], report, strict=True):
                if summary["status"] in {"completed", "empty", "skipped"}:
                    continue
                if store.status(identifier)["stop_requested"]:
                    raise CampaignPaused("campaign stopped")
                paper_id = record["paper_id"]
                paper = by_id.get(paper_id)
                if paper is None or versions().get(paper_id) != record["version"]:
                    summary.update(status="skipped", reason="文献索引已变化或移除。")
                    self.repo.save(identifier, "running", manifest, report)
                    continue
                summary.update(status="running", reason="", completed_windows=0, reused_windows=0)
                self.repo.save(identifier, "running", manifest, report)
                try:
                    await self._paper(
                        identifier, record, summary, paper, manifest, report, versions
                    )
                except CampaignPaused as error:
                    if "budget" in str(error) or "stopped" in str(error):
                        summary.update(
                            status="paused",
                            reason="本次预算不足，已保存进度。"
                            if "budget" in str(error)
                            else "已停止。",
                        )
                        raise
                    summary.update(status="failed", reason="部分内容处理失败，可继续重试。")
                except (ValueError, OSError):
                    summary.update(status="failed", reason="来源或结构校验失败。")
                self.repo.save(identifier, "running", manifest, report)
            state = (
                "completed_with_errors"
                if any(p["status"] == "failed" for p in report)
                else "completed"
            )
            self.repo.save(identifier, state, manifest, report)
        except (CampaignPaused, asyncio.CancelledError):
            for item in report:
                if item["status"] == "running":
                    item.update(status="paused", reason="已暂停，进度已保存。")
            self.repo.save(identifier, "paused", manifest, report)
            raise
        finally:
            store.release("knowledge-build", owner)
            store.release(identifier, owner)
            self.runner.owner = None

    async def _paper(
        self,
        identifier: str,
        record: dict[str, Any],
        summary: dict[str, Any],
        paper: ProcessedPaper,
        manifest: dict[str, Any],
        report: list[dict[str, Any]],
        versions: Callable[[], dict[str, str]],
    ) -> None:
        store = self.runner.store
        windows = select_windows(paper, self.runner.config, self.config.depths[manifest["depth"]])
        if [w.window_id for w in windows] != record["windows"]:
            raise ValueError("frozen windows changed")
        accepted: dict[str, PublishedClaim] = {}
        for window in windows:
            if store.status(identifier)["stop_requested"]:
                raise CampaignPaused("campaign stopped")
            unit = self.repo.unit(window, self.semantics)
            missing = set(self.relations) - set(unit["relations"] if unit else [])
            claims = [PublishedClaim.model_validate(c) for c in unit["claims"]] if unit else []
            if missing:
                self.runner.calls = 0  # 每个窗口仍受调用/重试上限，整个活动共享持久预算。
                # 显式恢复才给失败阶段新的有限尝试机会，原调用费用继续保留。
                key = stable_id("extract-unit", window.window_id, self.semantics, sorted(missing))
                result = await self.runner.request(
                    identifier,
                    key,
                    "extract",
                    paper.paper_id,
                    {
                        "title": window.title,
                        "section": window.section,
                        "text": window.text,
                        "relations": sorted(missing),
                    },
                )
                new, _ = materialize(
                    window,
                    ClaimResponse.model_validate({"claims": result["claims"]}),
                    model=self.runner.model,
                    recipe=self.runner.recipe,
                    min_confidence=self.runner.config.min_confidence,
                )
                new = [c for c in new if c.candidate.relation in missing]
                sampled = (
                    int(window.window_id.rsplit(":", 1)[-1][:8], 16) / 0xFFFFFFFF
                    < self.runner.config.review_fraction
                )
                review = [
                    c
                    for c in new
                    if sampled
                    or c.candidate.relation in {"REPORTS_RESULT", "HAS_LIMITATION", "COMPARES_WITH"}
                ]
                if review:
                    valid = await self.runner.review(identifier, window, review)
                    reviewed = {c.claim_id for c in review}
                    new = [c for c in new if c.claim_id not in reviewed] + valid
                claims.extend(new)
                self.repo.cache(window, self.semantics, claims, self.relations)
            else:
                summary["reused_windows"] += 1
            accepted.update((c.claim_id, c) for c in claims)
            summary["completed_windows"] += 1
            self.repo.save(identifier, "running", manifest, report)
            await asyncio.sleep(0)
        if versions().get(paper.paper_id) != paper.processing_version:
            summary.update(status="skipped", reason="文献索引已变化或移除。")
            return
        # 降档不能覆盖掉旧的深入结果。旧窗口也必须与当前原文哈希一致。
        current_chunks = {c.chunk_id: c.content_hash for c in paper.chunks}
        with store.connect() as db:
            old = [
                KnowledgeWindow.model_validate_json(r[0])
                for r in db.execute("SELECT payload FROM windows WHERE paper=?", (paper.paper_id,))
            ]
        all_windows = {w.window_id: w for w in windows}
        for w in old:
            if w.processing_version == paper.processing_version and all(
                current_chunks.get(i) == h for i, h in zip(w.chunk_ids, w.chunk_hashes, strict=True)
            ):
                all_windows[w.window_id] = w
        selected_ids = {w.window_id for w in windows}
        for c in store.claims({paper.paper_id: paper.processing_version}, limit=20000):
            if c.window_id in all_windows and c.window_id not in selected_ids:
                accepted.setdefault(c.claim_id, c)
        if store.status(identifier)["stop_requested"]:
            raise CampaignPaused("campaign stopped")
        store.publish(
            paper.paper_id,
            paper.processing_version,
            record["title"],
            paper.paper.model_dump(mode="json") if paper.paper else {},
            list(all_windows.values()),
            list(accepted.values()),
        )
        # 仅新发布实体需要归一；全部复用时不能重复支付归一费用。
        with store.connect() as db:
            unfinished_resolve = db.execute(
                "SELECT COUNT(*) FROM tasks WHERE campaign=? AND paper=? "
                "AND phase='resolve' AND status<>'done'",
                (identifier, paper.paper_id),
            ).fetchone()[0]
        if (summary["reused_windows"] < len(windows) or unfinished_resolve) and accepted:
            await self.runner.resolve(identifier, paper.paper_id, list(accepted.values()))
        summary.update(status="completed" if accepted else "empty", claims=len(accepted))

"""免费计划、付费样本预审与正式抽取共享一次持久预算。"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.builds import UserGraphBuilder
from kg_crag.knowledge.campaign import CampaignPaused
from kg_crag.knowledge.construction_plan import (
    ConstructionOptions,
    cost_basis,
    estimate_cost,
    remaining_cost,
    selected_windows,
)
from kg_crag.knowledge.cost_history import historical_cost_profile
from kg_crag.knowledge.models import (
    ClaimResponse,
    KnowledgeWindow,
    PublishedClaim,
    materialize,
    normalized,
    stable_id,
    window_page,
)
from kg_crag.knowledge.preflight import representative_windows, sample_reason, sampling_summary
from kg_crag.knowledge.quality import GraphContract, reviewed_claims, vocabulary


class GraphConstruction:
    def __init__(self, builder: UserGraphBuilder, *, cost_origin: str | None = None) -> None:
        self.builder, self.runner, self.repo = builder, builder.runner, builder.repo
        self.cost_origin = cost_origin
        self.runner.prompt_names = {
            "extract": "research-graph-extract-v5.txt",
            "review": "research-graph-review-v5.txt",
            "schema": "research-graph-schema-v4.txt",
            "resolve": "research-graph-resolve-v2.txt",
        }
        self.recipe = stable_id(
            "reviewed-construction-v2-source-span",
            builder.recipe,
            [
                (
                    name,
                    (self.runner.workspace / self.runner.config.prompt_root / name).read_text(
                        encoding="utf-8"
                    ),
                )
                for name in self.runner.prompt_names.values()
            ],
        )
        self.runner.recipe = self.recipe
        with self.runner.store.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS graph_designs("
                "id TEXT PRIMARY KEY,payload TEXT NOT NULL)"
            )

    def plan(self, papers: list[ProcessedPaper], options: ConstructionOptions) -> dict[str, Any]:
        sources, windows = selected_windows(
            papers,
            options,
            self.runner.config,
            self.builder.config.max_papers,
            self.builder.config.max_windows,
        )
        prompt_chars = len(
            self.runner.build_prompt(
                "extract",
                {
                    "contract": vocabulary(),
                    "focus": options.focus,
                    "feedback": "",
                },
                context={},
            )
        )
        manifest: dict[str, Any] = {
            "kind": "user-graph-v2",
            "depth": "custom",
            "recipe": self.recipe,
            "model": self.runner.model,
            "cost_origin": self.cost_origin,
            "preflight": self._preflight_settings(),
            "budget_tokens": self.builder.config.max_budget,
            "options": options.model_dump(mode="json"),
            "papers": [
                {
                    "paper_id": p.paper_id,
                    "version": p.processing_version,
                    "title": p.paper.title if p.paper else p.paper_id,
                    "windows": [w.window_id for w in windows[p.paper_id]],
                }
                for p in sources
            ],
            "planned_windows": sum(map(len, windows.values())),
            "estimate": estimate_cost(
                windows,
                options,
                self.runner.config,
                prompt_chars,
                len(
                    self.runner.build_prompt(
                        "schema",
                        self._schema_payload(windows),
                        context={"focus": options.focus, "feedback": ""},
                    )
                ),
                review_prompt_chars=len(self.runner.build_prompt("review", {}, context={})),
                normalize_prompt_chars=len(self.runner.build_prompt("resolve", {}, context={})),
                build_config=self.builder.config,
                history=historical_cost_profile(
                    self.runner.store,
                    model=self.runner.model,
                    recipe=self.recipe,
                    options=options,
                    config=self.builder.config,
                    profile=cost_basis(self.runner.config),
                    origin=self.cost_origin,
                ),
            ),
        }
        return {
            "preview_id": stable_id("construction-plan", manifest),
            "manifest": manifest,
            "estimate": manifest["estimate"],
            "windows": manifest["planned_windows"],
            "papers": [
                {"paper_id": p["paper_id"], "title": p["title"], "windows": len(p["windows"])}
                for p in manifest["papers"]
            ],
            "hard_limit": manifest["budget_tokens"],
            "test_target": self.builder.config.test_target,
        }

    def create(self, plan: dict[str, Any]) -> str:
        if plan["estimate"].get("safety_high", plan["estimate"]["high"]) > plan["hard_limit"]:
            raise ValueError("estimated scope exceeds safety limit")
        identifier = self.builder.create(plan)
        self.save(
            identifier,
            {
                "revision": 0,
                "phase": "draft",
                "feedback": "",
                "schema": None,
                "samples": [],
                "approved": False,
                "sampling_summary": None,
                "error": "",
            },
        )
        self._state(identifier, "awaiting_sample")
        return identifier

    def get(self, identifier: str) -> dict[str, Any]:
        with self.runner.store.connect() as db:
            row = db.execute(
                "SELECT payload FROM graph_designs WHERE id=?", (identifier,)
            ).fetchone()
        if row is None:
            raise ValueError("construction not found")
        value: dict[str, Any] = json.loads(row[0])
        return value

    def save(self, identifier: str, value: dict[str, Any]) -> None:
        with self.runner.store.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO graph_designs VALUES(?,?)", (identifier, json.dumps(value))
            )

    def detail(self, identifier: str) -> dict[str, Any]:
        self.repo.assert_current(identifier)
        row = self.repo.get(identifier)
        draft = self.get(identifier)
        public = self.repo.public(identifier)
        if draft["phase"] in {"sampling", "building"} and not public["budget"]["running"]:
            draft = {**draft, "phase": "paused", "error": "处理已中断，已保存进度，可继续处理。"}
        completed = (
            sum(p["completed_windows"] for p in row["report"])
            if draft["approved"]
            else sum(s.get("reason") != "processing_failed" for s in draft["samples"])
        )
        total = max(1, row["manifest"]["planned_windows"])
        original = row["manifest"]["estimate"]
        remaining = {
            key: round(original[key] * max(0, total - completed) / total) for key in ("low", "high")
        }
        if original.get("version") in {
            "stage-cost-v2",
            "stage-cost-v3-history",
            "stage-cost-v4-units",
        }:
            remaining = remaining_cost(row["manifest"], draft, row["report"])
        return {
            **public,
            **draft,
            "can_approve": bool(draft.get("sampling_summary", {}).get("can_approve"))
            if draft.get("sampling_summary")
            else False,
            "options": row["manifest"]["options"],
            "estimate": row["manifest"]["estimate"],
            "remaining_estimate": remaining,
            "test_target": self.builder.config.test_target,
            "papers": [
                {"paper_id": p["paper_id"], "title": p["title"], "windows": len(p["windows"])}
                for p in row["manifest"]["papers"]
            ],
        }

    def _state(self, identifier: str, state: str) -> None:
        row = self.repo.get(identifier)
        self.repo.save(identifier, state, row["manifest"], row["report"])

    def prepare_sample(self, identifier: str, feedback: str | None) -> None:
        self.repo.assert_current(identifier)
        draft = self.get(identifier)
        if draft["approved"]:
            raise ValueError("approved construction cannot change its rules")
        if feedback is not None or draft["revision"] == 0:
            draft.update(
                revision=draft["revision"] + 1,
                feedback=feedback or "",
                schema=None,
                samples=[],
                sampling_summary=None,
                error="",
            )
        draft.update(phase="sampling", error="")
        self.save(identifier, draft)

    def _windows(
        self, identifier: str, papers: list[ProcessedPaper], versions: Callable[[], dict[str, str]]
    ) -> tuple[dict[str, Any], dict[str, list[KnowledgeWindow]]]:
        self.repo.assert_current(identifier)
        manifest = self.repo.get(identifier)["manifest"]
        if manifest["recipe"] != self.recipe or manifest["model"] != self.runner.model:
            raise ValueError("model or extraction configuration changed")
        if manifest.get("preflight") != self._preflight_settings():
            raise ValueError("model or extraction configuration changed")
        expected = {p["paper_id"]: p["version"] for p in manifest["papers"]}
        if any(versions().get(key) != version for key, version in expected.items()):
            raise ValueError("selected indexed sources changed")
        _, windows = selected_windows(
            [p for p in papers if p.paper_id in expected],
            ConstructionOptions.model_validate(manifest["options"]),
            self.runner.config,
            self.builder.config.max_papers,
            self.builder.config.max_windows,
        )
        if {key: [w.window_id for w in value] for key, value in windows.items()} != {
            p["paper_id"]: p["windows"] for p in manifest["papers"]
        }:
            raise ValueError("frozen windows changed")
        return manifest, windows

    def _preflight_settings(self) -> dict[str, Any]:
        return self.builder.config.model_dump(
            include={
                "sample_windows",
                "sample_attempts_per_paper",
                "sample_min_success_ratio",
                "sample_min_success_papers",
                "schema_paper_chars",
            }
        )

    def _schema_payload(self, windows: dict[str, list[KnowledgeWindow]]) -> dict[str, Any]:
        return {
            "vocabulary": vocabulary(),
            "corpus": [
                {
                    "paper_id": key,
                    "title": pool[0].title,
                    "section": pool[0].section,
                    "text": pool[0].text[: self.builder.config.schema_paper_chars],
                }
                for key, pool in windows.items()
            ],
            "windows": [
                {"title": w.title, "section": w.section, "text": w.text}
                for w in self._samples(windows)
            ],
        }

    async def execute(
        self,
        identifier: str,
        papers: list[ProcessedPaper],
        versions: Callable[[], dict[str, str]],
        *,
        sample: bool,
    ) -> None:
        store, draft = self.runner.store, self.get(identifier)
        step = "sources"
        try:
            store.lease("knowledge-build", identifier, self.runner.config.timeout_seconds * 3 + 30)
            self.runner.owner, self.runner.lease_key = identifier, "knowledge-build"
            self.runner.retry_failed = True
            manifest, windows = self._windows(identifier, papers, versions)
            self._state(identifier, "running")
            options = ConstructionOptions.model_validate(manifest["options"])
            self.runner.request_context = {"focus": options.focus, "feedback": draft["feedback"]}
            if sample and draft["schema"] is None:
                step = "schema"
                self.runner.calls = 0
                result = await self.runner.request(
                    identifier,
                    stable_id("construction-schema", self.recipe, draft["revision"]),
                    "schema",
                    "",
                    self._schema_payload(windows),
                )
                draft["schema"] = GraphContract.model_validate(result).model_dump(mode="json")
                self.save(identifier, draft)
            step = "extraction"
            contract = GraphContract.model_validate(draft["schema"])
            self.runner.request_context["contract"] = contract.model_dump(mode="json")
            semantics = stable_id(
                "reviewed-units",
                self.recipe,
                {
                    "focus": options.focus,
                    "review": options.review,
                    "extra_passes": options.extra_passes,
                },
                draft["feedback"],
                contract.model_dump(),
            )
            self.runner.recipe = semantics
            if sample:
                samples = []
                representatives = self._samples(windows)
                for primary in representatives:
                    rest = [
                        w for w in windows[primary.paper_id] if w.window_id != primary.window_id
                    ]
                    rest.sort(key=lambda w: w.section == primary.section)
                    attempts = [primary, *rest][: self.builder.config.sample_attempts_per_paper]
                    for window in attempts:
                        reason = ""
                        try:
                            claims = await self._extract(
                                identifier, window, contract, semantics, options
                            )
                        except CampaignPaused as error:
                            if "budget" in str(error) or "stopped" in str(error):
                                raise
                            claims, reason = [], "processing_failed"
                        cached = self.repo.unit(window, semantics)
                        diagnostics = (cached or {}).get("diagnostics") or {"accepted": len(claims)}
                        samples.append(
                            {
                                "title": window.title,
                                "paper_id": window.paper_id,
                                "window_id": window.window_id,
                                "section": window.section,
                                "page": window.pages[0] if window.pages else None,
                                "claims": [self._claim(c, window) for c in claims],
                                "diagnostics": diagnostics,
                                "usage": (cached or {}).get("usage"),
                                "reason": reason or sample_reason(diagnostics),
                            }
                        )
                        draft["samples"] = samples
                        self.save(identifier, draft)
                        if claims:
                            break
                draft["sampling_summary"] = sampling_summary(
                    samples, representatives, len(manifest["papers"]), self.builder.config
                )
                self._windows(identifier, papers, versions)
                draft.update(phase="review", error="")
                self.save(identifier, draft)
                self._state(identifier, "awaiting_approval")
            else:
                if not draft["approved"]:
                    raise ValueError("latest sample must be approved")
                await self._build(
                    identifier, manifest, windows, contract, semantics, options, versions
                )
                draft.update(phase=self.repo.get(identifier)["state"], error="")
                self.save(identifier, draft)
        except (CampaignPaused, ValueError, OSError, asyncio.CancelledError) as error:
            reason = (
                "已停止，进度已保存。"
                if "stopped" in str(error)
                else (
                    "已达到安全上限，进度已保存。"
                    if "budget" in str(error)
                    else "处理未完成，请检查来源或调整抽取要求后重试。"
                )
            )
            if step == "schema" and not any(word in str(error) for word in ("budget", "stopped")):
                reason = "抽取规则生成未完成，请重新试抽取或调整抽取重点。"
            draft.update(phase="paused", error=reason)
            self.save(identifier, draft)
            row = self.repo.get(identifier)
            for summary in row["report"]:
                if summary["status"] == "running":
                    summary.update(status="paused", reason=reason)
            self.repo.save(identifier, "paused", row["manifest"], row["report"])
            self._state(identifier, "paused")
            if isinstance(error, asyncio.CancelledError):
                raise
        finally:
            store.release("knowledge-build", identifier)
            store.release(identifier, identifier)
            self.runner.owner = None

    def _samples(self, windows: dict[str, list[KnowledgeWindow]]) -> list[KnowledgeWindow]:
        return representative_windows(windows, self.builder.config)

    async def _extract(
        self,
        identifier: str,
        window: KnowledgeWindow,
        contract: GraphContract,
        semantics: str,
        options: ConstructionOptions,
    ) -> list[PublishedClaim]:
        if self.runner.store.status(identifier)["stop_requested"]:
            raise CampaignPaused("campaign stopped")
        cached = self.repo.unit(window, semantics)
        if cached is not None:
            return [PublishedClaim.model_validate(c) for c in cached["claims"]]
        claims: dict[str, PublishedClaim] = {}
        diagnostics: dict[str, int] = {
            "candidates": 0,
            "format_rejected": 0,
            "contract_rejected": 0,
        }
        for number in range(1 + options.extra_passes):
            self.runner.calls = 0
            key = stable_id("reviewed-extract", semantics, window.window_id, number)
            result = await self.runner.request(
                identifier,
                key,
                "extract",
                window.paper_id,
                {
                    "title": window.title,
                    "section": window.section,
                    "text": window.text,
                    "existing": [c.candidate.model_dump() for c in claims.values()],
                    "instruction": "Only additional independent facts"
                    if number
                    else "Extract useful facts",
                },
            )
            diagnostics["candidates"] += len(result["claims"])
            diagnostics["format_rejected"] += int(result.get("format_rejected", 0))
            accepted, _ = materialize(
                window,
                ClaimResponse.model_validate({"claims": result["claims"]}),
                model=self.runner.model,
                recipe=semantics,
                min_confidence=self.runner.config.min_confidence,
                diagnostics=diagnostics,
            )
            for claim in accepted:
                if contract.accepts(claim):
                    claims[claim.claim_id] = claim
                else:
                    diagnostics["contract_rejected"] += 1
        candidates = list(claims.values())
        if candidates:
            candidates = await self._review(identifier, window, candidates, semantics)
        diagnostics["semantic_rejected"] = len(claims) - len(candidates)
        diagnostics["accepted"] = len(candidates)
        self.repo.cache(
            window,
            semantics,
            candidates,
            [r.relation for r in contract.relations],
            diagnostics,
        )
        return candidates

    async def _review(
        self,
        identifier: str,
        window: KnowledgeWindow,
        claims: list[PublishedClaim],
        semantics: str,
    ) -> list[PublishedClaim]:
        # 补抽可能累积两轮候选，分批避免判定数组被模型输出上限截断。
        size = self.runner.config.max_facts_per_window
        accepted = []
        for offset in range(0, len(claims), size):
            accepted.extend(
                await self._review_batch(
                    identifier, window, claims[offset : offset + size], semantics
                )
            )
        return accepted

    async def _review_batch(
        self,
        identifier: str,
        window: KnowledgeWindow,
        claims: list[PublishedClaim],
        semantics: str,
    ) -> list[PublishedClaim]:
        # 局部短编号控制重复引用哈希的输出开销；仍保留完整原文归属。
        local = {f"c{i}": c for i, c in enumerate(claims, 1)}
        self.runner.calls = 0
        result = await self.runner.request(
            identifier,
            stable_id("reviewed-review", semantics, [c.claim_id for c in claims]),
            "review",
            window.paper_id,
            {
                "title": window.title,
                "text": window.text,
                "claims": [
                    {"claim_id": key, **c.candidate.model_dump()} for key, c in local.items()
                ],
            },
        )
        for decision in result.get("decisions", []):
            if (
                isinstance(decision, dict)
                and isinstance(decision.get("claim_id"), str)
                and decision["claim_id"] in local
            ):
                decision["claim_id"] = local[decision["claim_id"]].claim_id
        return reviewed_claims(claims, result)

    async def _build(
        self,
        identifier: str,
        manifest: dict[str, Any],
        windows: dict[str, list[KnowledgeWindow]],
        contract: GraphContract,
        semantics: str,
        options: ConstructionOptions,
        versions: Callable[[], dict[str, str]],
    ) -> None:
        row = self.repo.get(identifier)
        report = row["report"]
        for record, summary in zip(manifest["papers"], report, strict=True):
            if summary["status"] in {"completed", "empty"}:
                continue
            try:
                summary.update(status="running", reason="")
                reused = 0
                accepted: dict[str, PublishedClaim] = {}
                for index, window in enumerate(windows[record["paper_id"]]):
                    cached = self.repo.unit(window, semantics)
                    claims = await self._extract(identifier, window, contract, semantics, options)
                    accepted.update((c.claim_id, c) for c in claims)
                    summary["completed_windows"] = max(summary["completed_windows"], index + 1)
                    reused += cached is not None
                    summary["reused_windows"] = max(summary["reused_windows"], reused)
                    self.repo.save(identifier, "running", manifest, report)
                    await asyncio.sleep(0)
                claims = (
                    await self._reconcile(identifier, list(accepted.values()), semantics)
                    if options.review == "full"
                    else list(accepted.values())
                )
                publication_windows = {w.window_id: w for w in windows[record["paper_id"]]}
                # 相同语义下加深/减少范围均保留先前通过的其它窗口，不混入旧配方事实。
                selected_ids = set(publication_windows)
                for old in self.runner.store.claims(
                    {record["paper_id"]: record["version"]}, limit=20000
                ):
                    if old.recipe != semantics or old.window_id in selected_ids:
                        continue
                    source = self.runner.store.window(old.window_id)
                    if source is not None:
                        publication_windows[source.window_id] = source
                        claims.append(old)
                self.runner.calls = 0
                merges = (
                    await self.runner.resolve(identifier, record["paper_id"], claims, apply=False)
                    if claims
                    else []
                )
                if versions().get(record["paper_id"]) != record["version"]:
                    raise ValueError("source changed before publication")
                if self.runner.store.status(identifier)["stop_requested"]:
                    raise CampaignPaused("campaign stopped")
                self.runner.store.publish(
                    record["paper_id"],
                    record["version"],
                    record["title"],
                    {},
                    list(publication_windows.values()),
                    claims,
                    semantic_metadata=False,
                )
                for source_id, target_id, basis, task in merges:
                    self.runner.store.merge_entities(
                        source_id, target_id, basis, campaign=identifier, task=task
                    )
                summary.update(status="completed" if claims else "empty", claims=len(claims))
                self.repo.save(identifier, "running", manifest, report)
            except CampaignPaused as error:
                if "budget" in str(error) or "stopped" in str(error):
                    raise
                summary.update(status="failed", reason="模型处理未完成，可继续重试。")
            except (ValueError, OSError):
                summary.update(status="failed", reason="来源或结构校验未通过。")
            self.repo.save(identifier, "running", manifest, report)
        state = (
            "completed_with_errors" if any(p["status"] == "failed" for p in report) else "completed"
        )
        self.repo.save(identifier, state, manifest, report)

    async def _reconcile(
        self,
        identifier: str,
        claims: list[PublishedClaim],
        semantics: str,
    ) -> list[PublishedClaim]:
        groups: dict[tuple[str, str], list[PublishedClaim]] = defaultdict(list)
        for claim in claims:
            groups[
                (normalized(claim.candidate.subject.name), normalized(claim.candidate.object.name))
            ].append(claim)
        retained = {c.claim_id: c for c in claims}
        for group in groups.values():
            if (
                len(group) < 2
                or len(
                    {
                        (c.candidate.relation, c.candidate.subject.kind, c.candidate.object.kind)
                        for c in group
                    }
                )
                < 2
            ):
                continue
            for start in range(0, len(group), 12):
                batch = group[start : start + 12]
                window = KnowledgeWindow(
                    window_id="conflict",
                    paper_id=batch[0].paper_id,
                    processing_version=batch[0].processing_version,
                    title="Source-grounded consistency",
                    section="",
                    chunk_ids=[],
                    chunk_hashes=[],
                    pages=[],
                    text="\n".join(dict.fromkeys(c.candidate.quote for c in batch)),
                )
                valid = {
                    c.claim_id for c in await self._review(identifier, window, batch, semantics)
                }
                for c in batch:
                    if c.claim_id not in valid:
                        retained.pop(c.claim_id, None)
        return list(retained.values())

    @staticmethod
    def _claim(claim: PublishedClaim, window: KnowledgeWindow) -> dict[str, Any]:
        return {
            "subject": claim.candidate.subject.model_dump(),
            "relation": claim.candidate.relation,
            "object": claim.candidate.object.model_dump(),
            "quote": claim.candidate.quote,
            "page": window_page(window, claim.candidate.quote),
            "qualifiers": claim.candidate.qualifiers,
            "verified": claim.verified,
        }

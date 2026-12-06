"""可恢复的窗口抽取、语义复核与论文概况活动。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from kg_crag.indexing.processed import ProcessedPaper
from kg_crag.knowledge.models import (
    ClaimResponse,
    KnowledgeConfig,
    KnowledgeWindow,
    PublishedClaim,
    materialize,
    parse_claim_response,
    stable_id,
)
from kg_crag.knowledge.store import KnowledgeStore
from kg_crag.knowledge.windows import select_windows
from kg_crag.providers.base import UsageAwareLLMProvider


class CampaignPaused(ValueError):
    """保留完成项，等待恢复或资源条件改变。"""


def validate_auxiliary_response(phase: str, data: dict[str, Any]) -> None:
    if phase == "profile":
        if not isinstance(data.get("overview"), str) or not isinstance(data.get("claim_ids"), list):
            raise ValueError("invalid paper profile")
    elif phase in {"review", "resolve"}:
        key, flag = ("decisions", "supported") if phase == "review" else ("merges", "same")
        rows = data.get(key)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get(flag), bool) for row in rows
        ):
            raise ValueError("invalid graph review/normalization response")


class GraphCampaign:
    def __init__(
        self,
        store: KnowledgeStore,
        config: KnowledgeConfig,
        provider: UsageAwareLLMProvider,
        *,
        workspace: Path,
        model: str,
    ) -> None:
        self.store, self.config, self.provider = store, config, provider
        self.workspace, self.model = workspace, model
        self.calls = 0
        self.owner: str | None = None
        self.lease_key: str | None = None
        self.retry_failed = False
        self.prompt_names: dict[str, str] = {}
        self.request_context: dict[str, Any] = {}
        self.recipe = stable_id(
            "recipe",
            "section-first-v2-compact-profile-v1",
            config.model_dump(exclude={"query_weights", "query_stop_words"}),
            model,
            [
                (p.name, p.read_text(encoding="utf-8"))
                for p in sorted((workspace / config.prompt_root).glob("research-graph-*-v1.txt"))
                if p.name
                in {
                    "research-graph-extract-v1.txt",
                    "research-graph-review-v1.txt",
                    "research-graph-resolve-v1.txt",
                    "research-graph-profile-v1.txt",
                }
            ],
        )

    async def request(
        self, campaign: str, key: str, phase: str, paper: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self.store.assert_campaign_current(campaign)
        self.store.add_task(campaign, key, phase, paper)
        self.store.record_producer(campaign, key, self.model, self.recipe)
        previous = self.store.task(campaign, key)
        # 已结算的响应仅格式不兼容时，本地重验即可，不能再收取一次模型费用。
        if phase in {"extract", "schema"} and previous and previous["status"] == "failed":
            try:
                raw = json.loads(previous["result"]).get("response")
                if isinstance(raw, str):
                    if raw.strip().startswith("```"):
                        raw = raw.strip().partition("\n")[2].rsplit("```", 1)[0].strip()
                    parsed = json.loads(raw)
                    if not isinstance(parsed, dict):
                        raise ValueError("graph response must be an object")
                    if phase == "schema":
                        from kg_crag.knowledge.quality import normalize_contract

                        recovered = normalize_contract(parsed).model_dump(mode="json")
                    else:
                        recovered = parse_claim_response(parsed).model_dump(mode="json")
                    self.store.finish_task(campaign, key, result=recovered)
                    return recovered
            except (ValueError, TypeError, KeyError):
                pass
        if previous and previous["status"] == "done":
            result = json.loads(previous["result"])
            if not isinstance(result, dict):
                raise ValueError("invalid cached task result")
            validate_auxiliary_response(phase, result)
            return result
        if self.store.status(campaign)["stop_requested"]:
            raise CampaignPaused("campaign stopped")
        with self.store.connect() as db:
            attempts = db.execute(
                "SELECT COUNT(*) FROM calls WHERE campaign=? AND task=?", (campaign, key)
            ).fetchone()[0]
        prompt = self.build_prompt(phase, payload)
        attempt_limit = (
            attempts + self.config.max_attempts
            if self.retry_failed and previous and previous["status"] != "done"
            else self.config.max_attempts
        )
        return await self._request_attempts(campaign, key, phase, prompt, attempts, attempt_limit)

    def build_prompt(self, phase: str, payload: dict[str, Any]) -> str:
        name = self.prompt_names.get(phase, f"research-graph-{phase}-v1.txt")
        prompt = (self.workspace / self.config.prompt_root / name).read_text(encoding="utf-8")
        if phase == "extract" and "relations" in payload:
            prompt += "\n" + (
                self.workspace / self.config.prompt_root / "user-graph-extract-scope-v1.txt"
            ).read_text(encoding="utf-8")
        return (
            prompt
            + "\nSOURCE JSON:\n"
            + json.dumps({**self.request_context, **payload}, ensure_ascii=False)
        )

    async def _request_attempts(
        self, campaign: str, key: str, phase: str, prompt: str, attempts: int, attempt_limit: int
    ) -> dict[str, Any]:
        for _ in range(attempts, attempt_limit):
            if self.calls >= self.config.batch_calls:
                raise CampaignPaused("batch call limit reached")
            # 按 UTF-8 字节保守预留输入，附加输出硬限和消息包装；实际 usage 到达后释放差额。
            reservation = len(prompt.encode("utf-8")) + self.config.max_output_tokens + 256
            try:
                if self.owner:
                    self.store.lease(
                        self.lease_key or campaign, self.owner, self.config.timeout_seconds * 3 + 30
                    )
                    self.store.lease(campaign, self.owner, self.config.timeout_seconds * 3 + 30)
                    self.store.lease(
                        "knowledge-build", self.owner, self.config.timeout_seconds * 3 + 30
                    )
                call = self.store.reserve(campaign, key, phase, reservation)
            except ValueError as error:
                raise CampaignPaused(str(error)) from error
            self.calls += 1
            settled = False
            try:
                async with asyncio.timeout(self.config.timeout_seconds):
                    response = await self.provider.generate_with_usage(prompt, temperature=0)
                self.store.settle(call, response.input_tokens, response.output_tokens)
                settled = True
                body = response.content.strip()
                if body.startswith("```"):
                    body = body.partition("\n")[2].rsplit("```", 1)[0].strip()
                parsed = json.loads(body)
                if not isinstance(parsed, dict):
                    raise ValueError("graph response must be an object")
                data: dict[str, Any] = parsed
                if phase == "extract":
                    data = dict(parse_claim_response(data).model_dump(mode="json"))
                    data["format_rejected"] = max(
                        0, len(parsed.get("claims", [])) - len(data["claims"])
                    )
                else:
                    validate_auxiliary_response(phase, data)
                    if phase == "schema":
                        from kg_crag.knowledge.quality import normalize_contract

                        data = normalize_contract(data).model_dump(mode="json")
                self.store.finish_task(campaign, key, result=data)
                return data
            except asyncio.CancelledError:
                if not settled:
                    self.store.settle(call, None, None)
                raise
            except Exception as error:
                if not settled:
                    # 格式截断仍可能带有实际 usage，不把已知计量扩大成整份预留。
                    context = getattr(getattr(error, "detail", None), "context", {})
                    input_tokens = context.get("input_tokens")
                    output_tokens = context.get("output_tokens")
                    self.store.settle(
                        call,
                        input_tokens if isinstance(input_tokens, int) else None,
                        output_tokens if isinstance(output_tokens, int) else None,
                    )
                details = {"error_type": type(error).__name__}
                cause = getattr(error, "__cause__", None)
                if cause is not None:
                    details["cause_type"] = type(cause).__name__
                if settled:
                    details["response"] = response.content[:24000]
                    details["error"] = str(error)[:1500]
                self.store.finish_task(
                    campaign, key, result=details, error="provider or structured response failed"
                )
        raise CampaignPaused("task retry limit reached; inspect failed task before retry")

    async def run(
        self,
        campaign: str,
        manifest: dict[str, Any],
        papers: list[ProcessedPaper],
        *,
        paper_limit: int | None = None,
        pilot_windows: int | None = None,
    ) -> dict[str, Any]:
        owner = uuid.uuid4().hex
        try:
            self.store.lease("knowledge-build", owner, self.config.timeout_seconds * 3 + 30)
            self.store.lease(campaign, owner, self.config.timeout_seconds * 3 + 30)
        except ValueError as error:
            self.store.release("knowledge-build", owner)
            raise CampaignPaused(str(error)) from error
        self.owner = owner
        try:
            return await self._run(
                campaign, manifest, papers, paper_limit=paper_limit, pilot_windows=pilot_windows
            )
        finally:
            self.store.release(campaign, owner)
            self.store.release("knowledge-build", owner)
            self.owner = None

    async def _run(
        self,
        campaign: str,
        manifest: dict[str, Any],
        papers: list[ProcessedPaper],
        *,
        paper_limit: int | None = None,
        pilot_windows: int | None = None,
    ) -> dict[str, Any]:
        self.calls = 0
        if manifest.get("recipe") != self.recipe or manifest.get("model") != self.model:
            raise ValueError("frozen producer/configuration changed")
        records = manifest.get("papers", [])
        if not isinstance(records, list) or not 1 <= len(records) <= self.config.max_papers:
            raise ValueError("campaign corpus outside approved size")
        if (
            any(not 1 <= int(r.get("windows", 0)) <= 32 for r in records)
            or sum(int(r["windows"]) for r in records) > self.config.max_windows
        ):
            raise ValueError("campaign window count outside approved bounds")
        self.store.create_campaign(campaign, manifest, self.config.campaign_limit)
        by_id = {p.paper_id: p for p in papers}
        planned: dict[str, list[KnowledgeWindow]] = {}
        # 在任何新调用之前冻结已就绪来源；后续论文变化不能等付费到该篇才发现。
        for record in records:
            paper_id = str(record["paper_id"])
            paper = by_id.get(paper_id)
            if paper is None:
                continue
            quota = int(record.get("windows", self.config.regular_windows))
            windows = select_windows(paper, self.config, quota)
            plan_key = "plan:" + paper_id
            frozen = {
                "version": paper.processing_version,
                "windows": [w.window_id for w in windows],
                "recipe": self.recipe,
            }
            self.store.add_task(campaign, plan_key, "plan", paper_id)
            previous = self.store.task(campaign, plan_key)
            if (
                previous
                and previous["status"] == "done"
                and json.loads(previous["result"]) != frozen
            ):
                raise CampaignPaused(
                    "source processing version changed; explicit migration required"
                )
            self.store.finish_task(campaign, plan_key, result=frozen)
            planned[paper_id] = windows
        processed = 0
        for record in records[: paper_limit or len(records)]:
            paper_id = str(record["paper_id"])
            paper = by_id.get(paper_id)
            if paper is None:
                raise CampaignPaused("selected paper has no valid text index yet: " + paper_id)
            windows = planned[paper_id]
            selected = windows[:pilot_windows] if pilot_windows else windows
            completed = self.store.task(campaign, "publication:" + paper_id)
            if (
                completed
                and completed["status"] == "done"
                and json.loads(completed["result"])["windows"] >= len(selected)
            ):
                processed += 1
                continue
            claims = []
            rejected = 0
            for window in selected:
                if self.store.status(campaign)["stop_requested"]:
                    raise CampaignPaused("campaign stopped")
                result = await self.request(
                    campaign,
                    window.window_id,
                    "extract",
                    paper_id,
                    {"title": window.title, "section": window.section, "text": window.text},
                )
                accepted, invalid = materialize(
                    window,
                    ClaimResponse.model_validate(
                        {"claims": result["claims"][: self.config.max_facts_per_window]}
                    ),
                    model=self.model,
                    recipe=self.store.producer(campaign, window.window_id)[1],
                    min_confidence=self.config.min_confidence,
                )
                rejected += (
                    invalid
                    + int(result.get("format_rejected", 0))
                    + max(0, len(result["claims"]) - self.config.max_facts_per_window)
                )
                high_risk = any(
                    c.candidate.relation in {"REPORTS_RESULT", "HAS_LIMITATION", "COMPARES_WITH"}
                    for c in accepted
                )
                sampled = (
                    int(window.window_id.rsplit(":", 1)[-1][:8], 16) / 0xFFFFFFFF
                    < self.config.review_fraction
                )
                if accepted and (high_risk or sampled):
                    to_review = (
                        accepted
                        if sampled
                        else [
                            c
                            for c in accepted
                            if c.candidate.relation
                            in {"REPORTS_RESULT", "HAS_LIMITATION", "COMPARES_WITH"}
                        ]
                    )
                    reviewed = await self.review(campaign, window, to_review)
                    rejected += len(to_review) - len(reviewed)
                    reviewed_ids = {c.claim_id for c in to_review}
                    accepted = [c for c in accepted if c.claim_id not in reviewed_ids] + reviewed
                claims.extend(accepted)
            # 只在选定整篇工作单元结束后发布；失败不会用半篇覆盖旧版本。
            if not claims:
                raise CampaignPaused(
                    "paper has no source-grounded claims; inspect extraction quality"
                )
            if self.store.status(campaign)["stop_requested"]:
                raise CampaignPaused("campaign stopped")
            self.store.publish(
                paper_id,
                paper.processing_version,
                selected[0].title if selected else paper_id,
                paper.paper.model_dump(mode="json") if paper.paper else {},
                selected,
                claims,
            )
            await self.resolve(campaign, paper_id, claims)
            # 用短局部编号传递代表性事实，避免输出 64 位哈希列表挤掉概况正文。
            representatives = sorted(
                claims,
                key=lambda c: (not c.verified, -c.candidate.confidence, c.claim_id),
            )[:24]
            local_ids = {f"c{i}": c.claim_id for i, c in enumerate(representatives, 1)}
            profile = await self.request(
                campaign,
                stable_id("profile", paper_id, "compact-v1", [c.claim_id for c in claims]),
                "profile",
                paper_id,
                {
                    "title": selected[0].title if selected else paper_id,
                    "claims": [
                        {
                            "id": f"c{i}",
                            "subject": c.candidate.subject.name,
                            "relation": c.candidate.relation,
                            "object": c.candidate.object.name,
                            "qualifiers": c.candidate.qualifiers,
                        }
                        for i, c in enumerate(representatives, 1)
                    ],
                },
            )
            profile["claim_ids"] = [
                local_ids[key]
                for key in profile.get("claim_ids", [])
                if isinstance(key, str) and key in local_ids
            ]
            with self.store.connect() as db:
                db.execute(
                    "UPDATE papers SET profile=? WHERE id=?",
                    (json.dumps(profile, ensure_ascii=False), paper_id),
                )
                db.execute(
                    "UPDATE tasks SET status='done',error=NULL,result=? "
                    "WHERE campaign=? AND paper=? AND phase='profile' AND status='failed'",
                    (json.dumps({"superseded": "compact-v1"}), campaign, paper_id),
                )
            processed += 1
            self.store.add_task(campaign, "publication:" + paper_id, "publication", paper_id)
            self.store.finish_task(
                campaign,
                "publication:" + paper_id,
                result={
                    "windows": len(selected),
                    "planned_windows": len(windows),
                    "claims": len(claims),
                    "rejected": rejected,
                    "partial": len(selected) < len(windows),
                },
            )
        return {**self.store.status(campaign), "processed_papers": processed}

    async def review(
        self, campaign: str, window: KnowledgeWindow, claims: list[PublishedClaim]
    ) -> list[PublishedClaim]:
        text = " ".join(window.text.split())
        contexts = []
        for claim in claims:
            quote = " ".join(claim.candidate.quote.split())
            position = text.casefold().find(quote.casefold())
            contexts.append(
                text[max(0, position - 200) : position + len(quote) + 200]
                if position >= 0
                else quote
            )
        result = await self.request(
            campaign,
            stable_id("review", window.window_id, [c.claim_id for c in claims]),
            "review",
            window.paper_id,
            {
                "title": window.title,
                "text": "\n".join(dict.fromkeys(contexts)),
                "claims": [{"claim_id": c.claim_id, **c.candidate.model_dump()} for c in claims],
            },
        )
        decisions = result.get("decisions", [])
        supported = {
            d.get("claim_id")
            for d in decisions
            if isinstance(d, dict) and d.get("supported") is True
        }
        return [c.model_copy(update={"verified": True}) for c in claims if c.claim_id in supported]

    async def resolve(self, campaign: str, paper: str, claims: list[PublishedClaim]) -> None:
        from difflib import SequenceMatcher

        own = {c.subject_id: c.candidate.subject for c in claims}
        own.update({c.object_id: c.candidate.object for c in claims})
        with self.store.connect() as db:
            others = [
                dict(row) for row in db.execute("SELECT * FROM entities ORDER BY id LIMIT 20000")
            ]
        pairs = []
        for identifier, entity in own.items():
            candidates = []
            for other in others:
                if other["id"] == identifier or other["kind"] != entity.kind:
                    continue
                score = SequenceMatcher(
                    None, entity.name.casefold(), other["name"].casefold()
                ).ratio()
                aliases = json.loads(other["aliases"])
                if (
                    score >= self.config.alias_similarity
                    or entity.name in aliases
                    or other["name"] in entity.aliases
                ):
                    candidates.append((score, other))
            for _, other in sorted(candidates, key=lambda pair: (-pair[0], pair[1]["id"]))[:3]:
                with self.store.connect() as db:
                    rows = db.execute(
                        "SELECT payload FROM claims WHERE subject=? OR object=? LIMIT 2",
                        (other["id"], other["id"]),
                    ).fetchall()
                pairs.append(
                    {
                        "source": identifier,
                        "target": other["id"],
                        "left": entity.model_dump(),
                        "right": other,
                        "source_quotes": [
                            c.candidate.quote
                            for c in claims
                            if c.subject_id == identifier or c.object_id == identifier
                        ][:2],
                        "target_quotes": [
                            PublishedClaim.model_validate_json(row[0]).candidate.quote
                            for row in rows
                        ],
                    }
                )
        pairs = pairs[: self.config.max_alias_candidates]
        if not pairs:
            return
        for offset in range(0, len(pairs), 10):
            batch = pairs[offset : offset + 10]
            identifiers = list(
                dict.fromkeys(str(p[k]) for p in batch for k in ["source", "target"])
            )
            short = {identifier: f"e{i}" for i, identifier in enumerate(identifiers, 1)}
            reverse = {value: key for key, value in short.items()}
            compact = [
                {
                    "source": short[str(p["source"])],
                    "target": short[str(p["target"])],
                    "left": p["left"],
                    "right": {k: v for k, v in p["right"].items() if k != "id"},
                    "source_quotes": p["source_quotes"],
                    "target_quotes": p["target_quotes"],
                }
                for p in batch
            ]
            result = await self.request(
                campaign,
                stable_id("resolve-compact-v1", paper, batch),
                "resolve",
                paper,
                {"pairs": compact},
            )
            # 局部编号只用于压缩模型输入；持久记录实际映射及当时的支持原文以便审计。
            result["entity_ids"] = reverse
            result["pair_sources"] = compact
            self.store.finish_task(
                campaign, stable_id("resolve-compact-v1", paper, batch), result=result
            )
            allowed = {(p["source"], p["target"]) for p in batch}
            for merge in result.get("merges", []):
                if not isinstance(merge, dict) or merge.get("same") is not True:
                    continue
                source = reverse.get(str(merge.get("source")))
                target = reverse.get(str(merge.get("target")))
                if (source, target) not in allowed:
                    continue
                self.store.merge_entities(
                    str(source),
                    str(target),
                    str(merge.get("basis", "")),
                    campaign=campaign,
                    task=stable_id("resolve-compact-v1", paper, batch),
                )
        with self.store.connect() as db:
            db.execute(
                "UPDATE tasks SET status='done',error=NULL,result=? "
                "WHERE campaign=? AND paper=? AND phase='resolve' AND status='failed'",
                (json.dumps({"superseded": "compact-v1"}), campaign, paper),
            )

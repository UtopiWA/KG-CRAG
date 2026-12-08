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


def validate_auxiliary_response(
    phase: str,
    data: dict[str, Any],
    *,
    review_flags: tuple[str, ...] = ("supported",),
) -> None:
    if phase == "identity":
        rows = data.get("decisions")
        if not isinstance(rows, list) or not any(
            isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and isinstance(row.get("identifiable"), bool)
            for row in rows
        ):
            raise ValueError("invalid entity quality response")
        return
    if phase == "profile":
        if not isinstance(data.get("overview"), str) or not isinstance(data.get("claim_ids"), list):
            raise ValueError("invalid paper profile")
    elif phase in {"review", "resolve"}:
        key = "decisions" if phase == "review" else "merges"
        flags = review_flags if phase == "review" else ("same",)
        identifiers = ("claim_id",) if phase == "review" else ("source", "target")
        rows = data.get(key)
        if not isinstance(rows, list):
            raise ValueError("invalid graph review/normalization response")
        valid = [
            row
            for row in rows
            if isinstance(row, dict)
            and all(isinstance(row.get(flag), bool) for flag in flags)
            and all(
                isinstance(row.get(identifier), str) and row[identifier]
                for identifier in identifiers
            )
            and (phase != "resolve" or isinstance(row.get("basis", ""), str))
        ]
        if rows and not valid:
            raise ValueError("nonempty graph review/normalization has no valid rows")
        data[key] = valid
        if len(valid) != len(rows):
            data["format_rejected"] = len(rows) - len(valid)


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
        if previous and previous["status"] == "failed":
            try:
                raw = json.loads(previous["result"]).get("response")
                if isinstance(raw, str):
                    recovered = self._parse_response(phase, raw)
                    self.store.finish_task(campaign, key, result=recovered)
                    return recovered
            except (ValueError, TypeError, KeyError):
                pass
        if previous and previous["status"] == "done":
            result = json.loads(previous["result"])
            if not isinstance(result, dict):
                raise ValueError("invalid cached task result")
            try:
                self._validate_auxiliary(phase, result)
            except ValueError:
                # 旧版本漏验的判定不能永久卡在done，也不能本地补造缺失判断。
                self.store.finish_task(
                    campaign,
                    key,
                    result={"response": json.dumps(result, ensure_ascii=False)},
                    error="cached structured response failed",
                )
                previous = self.store.task(campaign, key)
            else:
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

    def _validate_auxiliary(self, phase: str, data: dict[str, Any]) -> None:
        flags: tuple[str, ...] = ("supported",)
        if self.prompt_names.get("review") in {
            "research-graph-review-v2.txt",
            "research-graph-review-v3.txt",
            "research-graph-review-v4.txt",
            "research-graph-review-v5.txt",
        }:
            flags = ("supported", "identifiable", "types_correct", "direction_correct")
        validate_auxiliary_response(phase, data, review_flags=flags)

    def _parse_response(self, phase: str, body: str) -> dict[str, Any]:
        body = body.strip()
        if body.startswith("```"):
            body = body.partition("\n")[2].rsplit("```", 1)[0].strip()
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            raise ValueError("graph response must be an object")
        data: dict[str, Any] = parsed
        if phase == "extract":
            data = parse_claim_response(parsed).model_dump(mode="json")
            data["format_rejected"] = len(parsed["claims"]) - len(data["claims"])
        else:
            self._validate_auxiliary(phase, data)
            if phase == "schema":
                from kg_crag.knowledge.quality import (
                    compile_contract,
                    normalize_contract,
                    preflight_contract,
                )

                validator = {
                    "research-graph-schema-v3.txt": preflight_contract,
                    "research-graph-schema-v4.txt": compile_contract,
                }.get(self.prompt_names.get("schema", ""), normalize_contract)
                data = validator(data).model_dump(mode="json")
        return data

    def build_prompt(
        self, phase: str, payload: dict[str, Any], *, context: dict[str, Any] | None = None
    ) -> str:
        name = self.prompt_names.get(phase, f"research-graph-{phase}-v1.txt")
        prompt = (self.workspace / self.config.prompt_root / name).read_text(encoding="utf-8")
        if phase == "extract" and "relations" in payload:
            prompt += "\n" + (
                self.workspace / self.config.prompt_root / "user-graph-extract-scope-v1.txt"
            ).read_text(encoding="utf-8")
        return (
            prompt
            + "\nSOURCE JSON:\n"
            + json.dumps(
                {**(self.request_context if context is None else context), **payload},
                ensure_ascii=False,
            )
        )

    async def _request_attempts(
        self, campaign: str, key: str, phase: str, prompt: str, attempts: int, attempt_limit: int
    ) -> dict[str, Any]:
        attempt_prompt = prompt
        for _ in range(attempts, attempt_limit):
            if self.calls >= self.config.batch_calls:
                raise CampaignPaused("batch call limit reached")
            # 按 UTF-8 字节保守预留输入，附加输出硬限和消息包装；实际 usage 到达后释放差额。
            reservation = len(attempt_prompt.encode("utf-8")) + self.config.max_output_tokens + 256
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
                    response = await self.provider.generate_with_usage(
                        attempt_prompt, temperature=0
                    )
                self.store.settle(call, response.input_tokens, response.output_tokens)
                settled = True
                data = self._parse_response(phase, response.content)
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
                if settled:
                    # 不重复拼接失败长响应，也不增加重试次数；仅强调原有格式契约。
                    attempt_prompt = (
                        (
                            "FORMAT CORRECTION: The previous response failed JSON or stage schema "
                            "validation. Return one JSON object using the requested fields, "
                            "supported types and explicit boolean judgments. Empty lists are valid "
                            "only when there are genuinely no candidates; do not replace malformed "
                            "candidates with an empty list. Do not add prose or invent facts.\n"
                        )
                        + (str(error).splitlines()[0][:300] + "\n" if phase == "schema" else "")
                        + prompt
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

    async def resolve(
        self,
        campaign: str,
        paper: str,
        claims: list[PublishedClaim],
        *,
        apply: bool = True,
    ) -> list[tuple[str, str, str, str]]:
        from difflib import SequenceMatcher

        from kg_crag.knowledge.identity import compatible
        from kg_crag.knowledge.models import EntityMention

        own = {c.subject_id: c.candidate.subject for c in claims}
        own.update({c.object_id: c.candidate.object for c in claims})
        with self.store.connect() as db:
            others = [
                dict(row) for row in db.execute("SELECT * FROM entities ORDER BY id LIMIT 20000")
            ]
        stored_ids = {other["id"] for other in others}
        # 发布前也能比较同篇别名，无需先写入实时实体和事实。
        others.extend(
            {
                "id": identifier,
                "name": entity.name,
                "kind": entity.kind,
                "aliases": json.dumps(entity.aliases, ensure_ascii=False),
            }
            for identifier, entity in own.items()
            if identifier not in stored_ids
        )
        pairs = []
        for identifier, entity in own.items():
            candidates = []
            for other in others:
                if other["id"] == identifier:
                    continue
                if not compatible(entity, EntityMention(kind=other["kind"], name=other["name"])):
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
                        "target_quotes": list(
                            dict.fromkeys(
                                [
                                    PublishedClaim.model_validate_json(row[0]).candidate.quote
                                    for row in rows
                                ]
                                + [
                                    c.candidate.quote
                                    for c in claims
                                    if c.subject_id == other["id"] or c.object_id == other["id"]
                                ]
                            )
                        )[:2],
                    }
                )
        pairs = pairs[: self.config.max_alias_candidates]
        planned: list[tuple[str, str, str, str]] = []
        if not pairs:
            return planned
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
                planned.append(
                    (
                        str(source),
                        str(target),
                        str(merge.get("basis", "")),
                        stable_id("resolve-compact-v1", paper, batch),
                    )
                )
        with self.store.connect() as db:
            db.execute(
                "UPDATE tasks SET status='done',error=NULL,result=? "
                "WHERE campaign=? AND paper=? AND phase='resolve' AND status='failed'",
                (json.dumps({"superseded": "compact-v1"}), campaign, paper),
            )
        if apply:
            for source, target, basis, task in planned:
                self.store.merge_entities(source, target, basis, campaign=campaign, task=task)
        return planned

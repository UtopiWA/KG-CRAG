"""在现有查询路径前解析有限的会话指代。"""

import asyncio
import re
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from kg_crag.application.conversation_memory import (
    ConversationMemoryService,
    MemoryUsage,
    PreparedMemory,
    dialogue,
)
from kg_crag.application.conversation_rewrite import ConversationRewriter, RewriteAttempt
from kg_crag.application.conversation_store import ConversationStore, conversation_not_found
from kg_crag.application.services import ApplicationService, ApplicationServiceError
from kg_crag.correction.coverage import explicit_entity_names
from kg_crag.models.application import (
    ApplicationErrorCode,
    ApplicationMode,
    QueryRequest,
    QueryResponse,
    TokenUsageSource,
    TraceEventSummary,
    TraceSummary,
)
from kg_crag.models.conversation import ConversationTurn

_REFERENCE = re.compile(
    r"^(?:(?:那么?|另外|所以)[\s，,]*)?"
    r"(它们?|两者|这篇论文|这项研究|该论文|该方法|该模型|该系统|这种方法|这个模型|这个系统)"
)
_IMPLICIT_REFERENCE = re.compile(r"^(?:那么?|还有)[\s，,]*(?:局限|优缺点|实验|性能|贡献|评估)")
_ENGLISH_REFERENCE = re.compile(
    r"^(?:what|how|why|when|where|which)\s+\w+\s+(?:it|its|this paper)\b", re.IGNORECASE
)
_NAMED_TOPIC = re.compile(r"《([^《》\n]{1,120})》")
_TITLE_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9_.+-]{2,}")
_COMPARISON = re.compile(r"比较|对比|区别|差异|分别|\b(?:compare|versus|vs)\b", re.IGNORECASE)
_LIMITATION = re.compile(r"局限|不足|缺点|\b(?:limitations?|shortcomings?)\b", re.IGNORECASE)
_UNUSABLE = {"generation_failed", "critic_failed", "execution_failed", "search_failed"}
_TRACE_PREFIX = "conversation-"


@dataclass(frozen=True)
class ContextResolution:
    kind: Literal["standalone", "resolved", "clarification"]
    question: str
    turns: int = 0


def _is_followup(question: str) -> bool:
    return any(
        pattern.match(question) for pattern in (_REFERENCE, _IMPLICIT_REFERENCE, _ENGLISH_REFERENCE)
    )


def _mentions(question: str, title: str) -> bool:
    return (
        re.search(
            rf"(?<![A-Za-z0-9]){re.escape(title)}(?![A-Za-z0-9])",
            question,
            re.IGNORECASE,
        )
        is not None
    )


def _topic_from_question(question: str, titles: list[str]) -> str | None:
    # 比较题里的来源排序不代表用户选定了其中一篇作为下轮主体。
    if _COMPARISON.search(question):
        return None
    named = list(dict.fromkeys(_NAMED_TOPIC.findall(question)))
    if named:
        return named[0] if len(named) == 1 else None
    explicit = [title for title in titles if title and _mentions(question, title)]
    if not explicit:
        for title in titles:
            prefix = _TITLE_PREFIX.match(title)
            if prefix:
                alias = prefix[0]
                if (title[prefix.end() :].startswith(":") or not alias[1:].islower()) and _mentions(
                    question, alias
                ):
                    explicit.append(title)
    # 用户直接写出的名称优先于单篇辅助来源。只在缺少主题线索时回退到引用。
    candidates = explicit or list(explicit_entity_names(question)) or titles
    return candidates[0] if len(candidates) == 1 else None


def resolve_question(
    question: str, recent: list[ConversationTurn], *, max_chars: int
) -> ContextResolution:
    reference = _REFERENCE.match(question)
    english = _ENGLISH_REFERENCE.match(question) is not None
    if not _is_followup(question):
        return ContextResolution("standalone", question)
    if reference and reference[1] in {
        "它们",
        "两者",
        "该方法",
        "该模型",
        "该系统",
        "这种方法",
        "这个模型",
        "这个系统",
    }:
        return ContextResolution("clarification", question)
    for examined, turn in enumerate(recent, start=1):
        result = turn.result
        if result is None or result.stop_reason in _UNUSABLE:
            continue
        # 连续追问沿用窗口内的独立问题，避免将辅助引用当作新的主体。
        if _is_followup(turn.question):
            continue
        papers = {
            item.paper_id: item.title.strip()
            for item in result.citations
            if item.paper_id and not item.external
        }
        topic = _topic_from_question(turn.question, list(papers.values()))
        # 缺少唯一主体的最近一轮不能继承更早、可能已经切换的主题。
        if not topic or len(topic) > max_chars:
            return ContextResolution("clarification", question, examined)
        limitation = _LIMITATION.search(question) and not _COMPARISON.search(question)
        if reference:
            subject = f"《{topic}》本身" if limitation else f"《{topic}》"
            rewritten = f"{subject}{question[reference.end() :]}"
        elif english:
            focus = " itself" if limitation else ""
            rewritten = f"Regarding {topic}{focus}, {question}"
        else:
            focus = "本身" if limitation else ""
            rewritten = f"关于《{topic}》{focus}，{question}"
        if len(rewritten) > 2000:
            return ContextResolution("clarification", question, examined)
        return ContextResolution("resolved", rewritten, examined)
    return ContextResolution("clarification", question, len(recent))


def _compact_older_questions(
    question: str, older: list[str], recent: list[str], max_chars: int
) -> list[str]:
    # 明确提到的旧主题优先。对同主题只留一个用户原问，作为线索而非事实。
    def topics(text: str) -> tuple[str, ...]:
        return tuple(
            value.casefold()
            for value in (*_NAMED_TOPIC.findall(text), *explicit_entity_names(text))
        )

    ranked = sorted(
        (item for item in older if not _is_followup(item)),
        key=lambda item: not any(_mentions(question, name) for name in topics(item)),
    )
    seen = {topics(item) or (item.casefold(),) for item in recent}
    clues: list[str] = []
    remaining = max_chars
    for item in ranked:
        text = " ".join(item.split())
        key = topics(text) or (text.casefold(),)
        if not text or key in seen:
            continue
        clue = text[: min(180, remaining)]
        clues.append(clue)
        seen.add(key)
        remaining -= len(clue)
        if len(clues) == 4 or remaining == 0:
            break
    return clues


async def _rewrite_question(
    question: str,
    recent: list[ConversationTurn],
    older: list[str],
    max_chars: int,
    memory_chars: int,
    rewriter: ConversationRewriter | None,
    prepared_memory: PreparedMemory | None = None,
    dialogue_chars: int = 8000,
) -> tuple[ContextResolution, RewriteAttempt | None]:
    attempt = None
    if rewriter is not None:
        clues: list[str] = []
        remaining = max_chars
        for turn in recent:
            if turn.result is None or turn.result.stop_reason in _UNUSABLE:
                continue
            clue = " ".join(turn.question.split())[:remaining]
            if clue:
                clues.append(clue)
                remaining -= len(clue)
            if remaining == 0:
                break
        earlier = _compact_older_questions(question, older, clues, memory_chars)
        if clues or earlier:
            attempt = await rewriter.rewrite(
                question,
                clues,
                earlier_clues=earlier,
                recent_dialogue=dialogue(recent, dialogue_chars),
                memory=prepared_memory.summary if prepared_memory else None,
                recalled_dialogue=prepared_memory.recalled if prepared_memory else None,
            )
            decision = attempt.decision
            if decision is not None:
                return ContextResolution(
                    decision.kind, decision.question or question, len(clues) + len(earlier)
                ), attempt
    return resolve_question(question, recent, max_chars=max_chars), attempt


def _include_rewrite_usage(
    result: QueryResponse, attempt: RewriteAttempt | MemoryUsage
) -> QueryResponse:
    budget = result.budget
    source = TokenUsageSource.ESTIMATED if attempt.estimated else TokenUsageSource.ACTUAL
    if budget.token_usage_source not in {TokenUsageSource.NONE, source}:
        source = TokenUsageSource.MIXED
    return result.model_copy(
        update={
            "budget": budget.model_copy(
                update={
                    "model_calls": budget.model_calls + 1,
                    "input_tokens": budget.input_tokens + attempt.input_tokens,
                    "output_tokens": budget.output_tokens + attempt.output_tokens,
                    "token_usage_source": source,
                }
            )
        }
    )


async def query_conversation(
    store: ConversationStore,
    service: ApplicationService,
    payload: QueryRequest,
    *,
    request_id: str,
    rewriter: ConversationRewriter | None = None,
    memory: ConversationMemoryService | None = None,
) -> QueryResponse:
    conversation_id = payload.conversation_id
    assert conversation_id is not None
    question = payload.question.strip()
    if not question:
        raise ApplicationServiceError(
            ApplicationErrorCode.VALIDATION, "请输入问题。", status_code=422
        )
    reservation = asyncio.create_task(asyncio.to_thread(store.begin, conversation_id, question))
    try:
        turn_id, recent, older = await asyncio.shield(reservation)
    except asyncio.CancelledError:
        with suppress(ApplicationServiceError):
            turn_id, _, _ = await reservation
            await asyncio.to_thread(store.finish, turn_id, "cancelled")
        raise

    try:
        deadline = asyncio.get_running_loop().time() + store.settings.api_request_timeout_seconds
        prepared_memory = await memory.prepare(store, conversation_id, question) if memory else None
        resolution, attempt = await _rewrite_question(
            question,
            recent,
            older,
            store.settings.conversation_context_chars,
            store.settings.conversation_memory_chars,
            rewriter,
            prepared_memory,
            store.settings.conversation_dialogue_chars,
        )
        trace_id = _TRACE_PREFIX + turn_id
        source_trace_id = None
        if resolution.kind == "clarification":
            result = QueryResponse(
                mode=ApplicationMode.LIVE,
                request_id=request_id,
                trace_id=trace_id,
                answer="请在问题中写明论文或方法名称，再提问。",
                stop_reason="clarification_needed",
            )
        else:
            scoped_query = payload.model_copy(
                update={"question": resolution.question, "conversation_id": None}
            )
            async with asyncio.timeout_at(deadline):
                result = await service.query(scoped_query, request_id=request_id)
            source_trace_id = result.trace_id
            result = result.model_copy(update={"trace_id": trace_id})
        if attempt is not None:
            result = _include_rewrite_usage(result, attempt)
        if prepared_memory is not None and prepared_memory.usage is not None:
            result = _include_rewrite_usage(result, prepared_memory.usage)
        persisted_trace = None
        if source_trace_id is not None:
            try:
                persisted_trace = await service.get_trace(source_trace_id, max_events=200)
            except ApplicationServiceError:
                pass
        context_events: list[TraceEventSummary] = []
        for stage, usage, status in (
            ("question_rewrite", attempt, resolution.kind),
            (
                "conversation_summary",
                prepared_memory.usage if prepared_memory else None,
                prepared_memory.status if prepared_memory else "disabled",
            ),
        ):
            context_events.append(
                TraceEventSummary(
                    sequence=0,
                    phase="conversation",
                    event=stage,
                    occurred_at=datetime.now(UTC),
                    details={
                        "status": status,
                        "model_calls": int(usage is not None),
                        "input_count": usage.input_tokens if usage else 0,
                        "output_count": usage.output_tokens if usage else 0,
                        "usage_estimated": usage.estimated if usage else False,
                    },
                )
            )
        source_events = persisted_trace.events if persisted_trace else []
        trace_truncated = (persisted_trace.truncated if persisted_trace else False) or len(
            source_events
        ) > 198
        if len(source_events) > 198:
            source_events = source_events[:98] + source_events[-100:]
        persisted_trace = TraceSummary(
            trace_id=source_trace_id or trace_id,
            mode=ApplicationMode.LIVE,
            events=[
                event.model_copy(update={"sequence": index})
                for index, event in enumerate(context_events + source_events)
            ],
            truncated=trace_truncated,
        )
        elapsed = int(
            (
                asyncio.get_running_loop().time()
                - (deadline - store.settings.api_request_timeout_seconds)
            )
            * 1000
        )
        result = result.model_copy(
            update={"budget": result.budget.model_copy(update={"elapsed_ms": elapsed})}
        )
        saved = await asyncio.to_thread(
            store.finish,
            turn_id,
            "clarification" if resolution.kind == "clarification" else "completed",
            response=result,
            context_mode=resolution.kind,
            context_turns=resolution.turns,
            source_trace_id=source_trace_id,
            trace=persisted_trace,
        )
        if not saved:
            raise conversation_not_found()
        return result
    except asyncio.CancelledError:
        await asyncio.to_thread(store.finish, turn_id, "cancelled")
        raise
    except TimeoutError as exc:
        error = ApplicationServiceError(
            ApplicationErrorCode.TIMEOUT, "问答请求已超时。", status_code=504, retryable=True
        )
        await asyncio.to_thread(store.finish, turn_id, "failed", error=error)
        raise error from exc
    except ApplicationServiceError as error:
        await asyncio.to_thread(store.finish, turn_id, "failed", error=error)
        raise
    except Exception:
        await asyncio.to_thread(store.finish, turn_id, "failed")
        raise


async def get_conversation_trace(
    store: ConversationStore, service: ApplicationService, trace_id: str, *, limit: int
) -> TraceSummary | None:
    if not trace_id.startswith(_TRACE_PREFIX):
        return None
    origin = await asyncio.to_thread(store.trace_origin, trace_id.removeprefix(_TRACE_PREFIX))
    if origin is None:
        raise conversation_not_found()
    occurred_at, mode, turns, source_id = origin
    events = [
        TraceEventSummary(
            sequence=0,
            phase="conversation",
            event="context_resolved",
            occurred_at=occurred_at,
            details={"context_mode": mode, "history_turns": turns},
        )
    ]
    truncated = source_id is not None
    source = await asyncio.to_thread(store.saved_trace, trace_id.removeprefix(_TRACE_PREFIX))
    if (source_id is not None or source is not None) and limit > 1:
        try:
            if source is None and source_id is not None:
                source = await service.get_trace(source_id, max_events=limit - 1)
        except ApplicationServiceError as error:
            if error.code is not ApplicationErrorCode.NOT_FOUND:
                raise
        else:
            assert source is not None
            events.extend(
                event.model_copy(update={"sequence": sequence})
                for sequence, event in enumerate(source.events[: limit - 1], start=1)
            )
            truncated = source.truncated or len(source.events) > limit - 1
    return TraceSummary(
        trace_id=trace_id, mode=ApplicationMode.LIVE, events=events, truncated=truncated
    )

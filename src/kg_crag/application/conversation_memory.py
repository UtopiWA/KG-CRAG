"""基于现有 SQLite 历史增量压缩较早轮次，保留近期完整问答。"""

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from kg_crag.application.conversation_store import ConversationStore
from kg_crag.models.conversation import ConversationTurn
from kg_crag.models.memory import ConversationMemory
from kg_crag.providers import (
    LLMGeneration,
    LLMProvider,
    OpenAICompatibleLLMProvider,
    UsageAwareLLMProvider,
)
from kg_crag.providers.structured import json_body
from kg_crag.settings import Settings

_UNUSABLE = {
    "generation_failed",
    "critic_failed",
    "execution_failed",
    "search_failed",
    "budget_exhausted",
}


@dataclass(frozen=True)
class MemoryUsage:
    input_tokens: int
    output_tokens: int
    estimated: bool


@dataclass(frozen=True)
class PreparedMemory:
    summary: dict[str, object]
    recalled: list[dict[str, str]]
    usage: MemoryUsage | None = None
    status: str = "unchanged"


def dialogue(turns: list[ConversationTurn], limit: int) -> list[dict[str, str]]:
    selected: list[dict[str, str]] = []
    for turn in turns:
        if turn.result is None or turn.result.stop_reason in _UNUSABLE:
            continue
        question = turn.question[: min(2000, limit)]
        limit -= len(question)
        if limit <= 0:
            break
        answer = turn.result.answer[: min(4000, limit)]
        selected.append({"turn_id": turn.turn_id, "question": question, "answer": answer})
        limit -= len(answer)
        if limit <= 0:
            break
    return selected


class ConversationMemoryService:
    def __init__(self, provider: LLMProvider, settings: Settings, prompt: str) -> None:
        self.provider, self.settings, self.prompt = provider, settings, prompt

    async def prepare(
        self, store: ConversationStore, conversation_id: str, question: str
    ) -> PreparedMemory:
        memory, through, known = await asyncio.to_thread(store.load_memory, conversation_id)
        recent_and_older = await asyncio.to_thread(
            store.memory_turns, conversation_id, limit=self.settings.conversation_max_turns
        )
        older = recent_and_older[: -self.settings.conversation_context_turns]
        unsummarized = [
            (seq, turn)
            for seq, turn in older
            if seq > through and turn.result and turn.result.stop_reason not in _UNUSABLE
        ]
        usage = None
        status = "cached" if memory.source_ids() else "empty"
        if len(unsummarized) >= self.settings.conversation_summary_trigger_turns:
            batch = unsummarized[:24]
            turns = dialogue(
                [turn for _, turn in batch], self.settings.conversation_summary_input_chars
            )
            included = {item["turn_id"] for item in turns}
            batch = [(seq, turn) for seq, turn in batch if turn.turn_id in included]
            payload = json.dumps(
                {"previous_memory": memory.model_dump(), "turns": turns}, ensure_ascii=False
            )
            system = (
                self.prompt
                + "\nJSON Schema:\n"
                + json.dumps(ConversationMemory.model_json_schema())
            )
            usage = MemoryUsage(
                len(payload + system), self.settings.conversation_summary_max_output_tokens, True
            )
            try:
                async with asyncio.timeout(self.settings.conversation_summary_timeout_seconds):
                    if isinstance(self.provider, UsageAwareLLMProvider):
                        generation = await self.provider.generate_with_usage(
                            payload, system_prompt=system, temperature=0
                        )
                    else:
                        generation = LLMGeneration(
                            content=await self.provider.generate(
                                payload, system_prompt=system, temperature=0
                            )
                        )
                usage = MemoryUsage(
                    generation.input_tokens
                    if generation.input_tokens is not None
                    else len(payload + system),
                    generation.output_tokens
                    if generation.output_tokens is not None
                    else len(generation.content),
                    not generation.has_actual_usage,
                )
                candidate = ConversationMemory.model_validate_json(json_body(generation.content))
                allowed = known | included
                if (
                    not candidate.source_ids()
                    or not candidate.source_ids() <= allowed
                    or len(candidate.model_dump_json())
                    > self.settings.conversation_summary_max_chars
                ):
                    raise ValueError("invalid memory provenance or size")
                if batch:
                    saved = await asyncio.to_thread(
                        store.save_memory, conversation_id, candidate, batch[-1][0], allowed
                    )
                    if saved:
                        memory = candidate
                        status = "updated"
            except Exception:
                # 摘要失败不覆盖旧记忆，原轮次仍可供下次更新或当前回读。
                status = "fallback"
        terms = set(
            re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,6}", question.casefold())
        )
        ranked = sorted(
            older,
            key=lambda pair: (
                -sum(
                    t
                    in (
                        pair[1].question + (pair[1].result.answer if pair[1].result else "")
                    ).casefold()
                    for t in terms
                ),
                -pair[0],
            ),
        )
        recalled = dialogue(
            [turn for _, turn in ranked[:3]], self.settings.conversation_dialogue_chars // 2
        )
        return PreparedMemory(memory.model_dump(), recalled, usage, status)


def build_conversation_memory(settings: Settings, root: Path) -> ConversationMemoryService | None:
    if not (
        settings.enable_live_query
        and settings.conversation_summary_enabled
        and settings.llm_provider == "openai-compatible"
        and settings.llm_api_key
    ):
        return None
    provider = OpenAICompatibleLLMProvider(
        settings.conversation_rewrite_model or settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout_seconds=settings.conversation_summary_timeout_seconds,
        max_output_tokens=settings.conversation_summary_max_output_tokens,
        reasoning_effort="low",
        structured_output=settings.llm_json_mode,
    )
    return ConversationMemoryService(
        provider,
        settings,
        (root / "prompts/conversation-memory-v1.txt").read_text(encoding="utf-8"),
    )

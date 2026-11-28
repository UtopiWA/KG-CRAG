"""单次、有界的会话意图判定和问题改写。"""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field

from kg_crag.errors import KGCRAGError
from kg_crag.models.domain import StrictModel
from kg_crag.providers import LLMProvider, OpenAICompatibleLLMProvider, UsageAwareLLMProvider
from kg_crag.providers.structured import json_body
from kg_crag.settings import Settings


class RewriteDecision(StrictModel):
    kind: Literal["standalone", "resolved", "clarification"]
    question: str | None = Field(default=None, min_length=1, max_length=2000)


@dataclass(frozen=True)
class RewriteAttempt:
    decision: RewriteDecision | None
    input_tokens: int
    output_tokens: int
    estimated: bool


@dataclass(frozen=True)
class ConversationRewriter:
    provider: LLMProvider
    system_prompt: str
    timeout_seconds: float

    async def rewrite(
        self,
        question: str,
        recent_questions: list[str],
        *,
        earlier_clues: list[str] | None = None,
        recent_dialogue: list[dict[str, str]] | None = None,
        memory: dict[str, object] | None = None,
        recalled_dialogue: list[dict[str, str]] | None = None,
    ) -> RewriteAttempt:
        prompt = json.dumps(
            {
                "question": question,
                "recent_user_questions": recent_questions,
                "earlier_user_clues": earlier_clues or [],
                "recent_dialogue": recent_dialogue or [],
                "conversation_memory": memory or {},
                "recalled_dialogue": recalled_dialogue or [],
            },
            ensure_ascii=False,
        )
        # Unicode 字符数是失败或 Provider 缺少 usage 时的保守估计。
        input_tokens = len(self.system_prompt) + len(prompt)
        output_tokens = 0
        estimated = True
        decision = None
        try:
            async with asyncio.timeout(self.timeout_seconds):
                if isinstance(self.provider, UsageAwareLLMProvider):
                    result = await self.provider.generate_with_usage(
                        prompt, system_prompt=self.system_prompt
                    )
                    raw = result.content
                    if result.input_tokens is not None and result.output_tokens is not None:
                        input_tokens, output_tokens = result.input_tokens, result.output_tokens
                        estimated = False
                else:
                    raw = await self.provider.generate(prompt, system_prompt=self.system_prompt)
            if estimated:
                output_tokens = min(len(raw), 2400)
            if len(raw) <= 2400:
                candidate = RewriteDecision.model_validate_json(json_body(raw))
                if (
                    candidate.kind == "resolved"
                    and candidate.question
                    and candidate.question.strip()
                ):
                    decision = candidate.model_copy(update={"question": candidate.question.strip()})
                elif candidate.kind != "resolved" and candidate.question is None:
                    decision = candidate
        except (KGCRAGError, TimeoutError, ValueError):
            pass
        return RewriteAttempt(decision, input_tokens, output_tokens, estimated)


def build_conversation_rewriter(settings: Settings, root: Path) -> ConversationRewriter | None:
    if not (
        settings.enable_live_query
        and settings.conversation_rewrite_enabled
        and settings.llm_provider == "openai-compatible"
        and settings.llm_api_key
    ):
        return None
    timeout = min(
        settings.conversation_rewrite_timeout_seconds, settings.api_request_timeout_seconds / 2
    )
    provider = OpenAICompatibleLLMProvider(
        settings.conversation_rewrite_model or settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout_seconds=timeout,
        max_output_tokens=settings.conversation_rewrite_max_output_tokens,
        reasoning_effort=settings.conversation_rewrite_reasoning_effort,
        structured_output=settings.llm_json_mode,
    )
    return ConversationRewriter(
        provider,
        (root / "prompts/conversation-rewrite-v2.txt").read_text(encoding="utf-8"),
        timeout,
    )

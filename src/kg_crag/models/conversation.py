"""本地工作台会话与轮次的公开表示。"""

from datetime import datetime
from typing import Literal

from pydantic import Field

from kg_crag.models.application import ApplicationErrorCode, QueryResponse
from kg_crag.models.domain import StrictModel

TurnStatus = Literal["running", "completed", "clarification", "failed", "cancelled"]


class ConversationSummary(StrictModel):
    conversation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    title: str = Field(min_length=1, max_length=80)
    updated_at: datetime
    running: bool = False


class ConversationList(StrictModel):
    items: list[ConversationSummary] = Field(max_length=50)


class ConversationTurn(StrictModel):
    turn_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    question: str = Field(min_length=1, max_length=2000)
    status: TurnStatus
    started_at: datetime | None = None
    result: QueryResponse | None = None
    error_code: ApplicationErrorCode | None = None
    retryable: bool = False


class ConversationDetail(ConversationSummary):
    turns: list[ConversationTurn] = Field(max_length=300)

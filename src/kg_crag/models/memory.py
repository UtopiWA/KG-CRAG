"""带真实轮次来源的会话记忆，不作为本轮事实证据。"""

from pydantic import Field

from kg_crag.models.domain import StrictModel


class MemoryItem(StrictModel):
    text: str = Field(min_length=1, max_length=800)
    turn_ids: list[str] = Field(min_length=1, max_length=30)


class ConversationMemory(StrictModel):
    topics: list[MemoryItem] = Field(default_factory=list, max_length=10)
    user_constraints: list[MemoryItem] = Field(default_factory=list, max_length=10)
    answer_points: list[MemoryItem] = Field(default_factory=list, max_length=16)
    open_questions: list[MemoryItem] = Field(default_factory=list, max_length=10)

    def source_ids(self) -> set[str]:
        return {
            turn
            for group in (
                self.topics,
                self.user_constraints,
                self.answer_points,
                self.open_questions,
            )
            for item in group
            for turn in item.turn_ids
        }

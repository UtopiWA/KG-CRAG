import json
from pathlib import Path

from kg_crag.application.conversation_memory import ConversationMemoryService, dialogue
from kg_crag.application.conversation_store import ConversationStore
from kg_crag.models import QueryResponse
from kg_crag.models.application import TraceSummary
from kg_crag.providers import MockLLMProvider
from kg_crag.settings import Settings


class Summarizer(MockLLMProvider):
    async def generate(
        self, prompt: str, *, system_prompt: str | None = None, temperature: float = 0
    ) -> str:
        self.calls.append({"prompt": prompt})
        payload = json.loads(prompt)
        return json.dumps(
            {
                "topics": [
                    {"text": "HippoRAG discussion", "turn_ids": [payload["turns"][0]["turn_id"]]}
                ]
            }
        )


def add_turn(store: ConversationStore, owner: str, question: str = "What is HippoRAG?") -> None:
    turn, _, _ = store.begin(owner, question)
    store.finish(
        turn,
        "completed",
        response=QueryResponse(
            mode="live",
            request_id="request",
            trace_id="trace",
            answer="1. Retrieval. 2. Knowledge graph.",
            stop_reason="accepted",
        ),
    )


async def test_memory_is_incremental_persistent_and_session_scoped(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, conversation_summary_trigger_turns=2)
    path = tmp_path / "history.sqlite3"
    store = ConversationStore(path, settings)
    owner, other = store.create().conversation_id, store.create().conversation_id
    for _ in range(5):
        add_turn(store, owner)
    provider = Summarizer("")
    service = ConversationMemoryService(provider, settings, "summary")
    prepared = await service.prepare(store, owner, "Back to HippoRAG")
    assert prepared.summary["topics"]
    assert len(provider.calls) == 1
    resumed = ConversationStore(path, settings)
    assert resumed.load_memory(owner)[0].topics[0].text == "HippoRAG discussion"
    await service.prepare(resumed, owner, "Back to HippoRAG")
    assert len(provider.calls) == 1
    assert not (await service.prepare(resumed, other, "Anything")).summary["topics"]
    add_turn(resumed, owner)
    add_turn(resumed, owner)
    await service.prepare(resumed, owner, "HippoRAG")
    assert len(provider.calls) == 2
    resumed.delete(owner)
    assert not resumed.load_memory(owner)[0].topics


async def test_invalid_memory_sources_leave_history_and_summary_unchanged(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, conversation_summary_trigger_turns=2)
    store = ConversationStore(tmp_path / "history.sqlite3", settings)
    owner = store.create().conversation_id
    for _ in range(5):
        add_turn(store, owner)
    model = MockLLMProvider('{"topics":[{"text":"invented","turn_ids":["other-session"]}]}')
    memory = await ConversationMemoryService(model, settings, "summary").prepare(
        store, owner, "HippoRAG"
    )
    assert not memory.summary["topics"]
    assert len(store.detail(owner).turns) == 5
    recent = dialogue(list(reversed(store.detail(owner).turns)), 8000)
    assert "Knowledge graph" in recent[0]["answer"]


def test_diagnostics_survive_restart_and_delete_with_session(tmp_path: Path) -> None:
    settings = Settings(_env_file=None)
    path = tmp_path / "traces.sqlite3"
    store = ConversationStore(path, settings)
    owner = store.create().conversation_id
    turn, _, _ = store.begin(owner, "question")
    trace = TraceSummary(trace_id="trace", mode="live")
    assert store.finish(turn, "completed", trace=trace)
    resumed = ConversationStore(path, settings)
    assert resumed.saved_trace(turn) == trace
    resumed.delete(owner)
    assert resumed.saved_trace(turn) is None

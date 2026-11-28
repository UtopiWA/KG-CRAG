"""文献过滤、会话正文搜索及旧数据库重命名回归。"""

import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from kg_crag.application.conversation_store import ConversationStore
from kg_crag.application.library import LibraryOverview, LibraryService
from kg_crag.application.services import ApplicationServiceError, build_default_application_service
from kg_crag.models import QueryResponse
from kg_crag.models.library import LibraryDocument
from kg_crag.settings import Settings


def test_conversation_search_and_custom_title_survive_first_turn(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE conversations(conversation_id TEXT PRIMARY KEY, "
            "title TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
    store = ConversationStore(path, Settings(_env_file=None))
    item = store.create()
    store.rename(item.conversation_id, "  新对话  ")
    turn, _, _ = store.begin(item.conversation_id, "QuestionOnlyMarker")
    assert store.detail(item.conversation_id).title == "新对话"
    response = QueryResponse(
        mode="live",
        request_id="fixture",
        trace_id="trace",
        answer="AnswerOnlyMarker 中文",
        stop_reason="accepted",
    )
    store.finish(turn, "completed", response=response)
    full_width = "".join(chr(ord(char) + 0xFEE0) for char in "AnswerOnlyMarker")
    for query in ["questiononlymarker", full_width, "中文"]:
        assert store.list_conversations(query).items[0].conversation_id == item.conversation_id
    for query in ["accepted", "%", "' OR 1=1 --"]:
        assert not store.list_conversations(query).items
    store.rename(item.conversation_id, "My custom title")
    assert (
        ConversationStore(path, store.settings).detail(item.conversation_id).title
        == "My custom title"
    )
    for invalid in ["   ", "x" * 81]:
        with pytest.raises(ValidationError):
            store.rename(item.conversation_id, invalid)
    with pytest.raises(ApplicationServiceError):
        store.rename("f" * 32, "Missing")


def test_filtered_history_preserves_global_running_session(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path / "sessions.sqlite3", Settings(_env_file=None))
    item = store.create()
    store.begin(item.conversation_id, "A running question")
    result = store.list_conversations("does not match")
    assert not result.items
    assert result.running_conversation_id == item.conversation_id
    store.rename(item.conversation_id, "Running title")
    assert store.list_conversations("running title").items[0].running


async def test_library_search_filters_before_pagination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(_env_file=None)
    service = LibraryService(tmp_path, settings, build_default_application_service(settings))
    documents = [
        LibraryDocument(
            paper_id=f"paper-{i}", title=f"Paper {i}", source="corpus", pdf_available=True
        )
        for i in range(25)
    ]

    async def overview() -> LibraryOverview:
        return LibraryOverview(documents, None, None, "missing")

    monkeypatch.setattr(service, "_catalog_overview", overview)
    result = await service.list(0, 10, "PAPER 24")
    assert result.total == 1 and result.items[0].paper_id == "paper-24"
    assert (await service.list(0, 10, "%")).total == 0
    assert len((await service.list(10, 10)).items) == 10

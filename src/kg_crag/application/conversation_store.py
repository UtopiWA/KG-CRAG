"""本地会话持久化。事务只覆盖有界的 SQLite 读写。"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from kg_crag.application.search import search_terms, search_text
from kg_crag.application.services import ApplicationServiceError
from kg_crag.models.application import ApplicationErrorCode, QueryResponse, TraceSummary
from kg_crag.models.conversation import (
    ConversationDetail,
    ConversationList,
    ConversationRenameRequest,
    ConversationSummary,
    ConversationTurn,
    TurnStatus,
)
from kg_crag.models.memory import ConversationMemory
from kg_crag.settings import Settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '新对话',
    title_customized INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversation_turns (
    sequence INTEGER PRIMARY KEY,
    turn_id TEXT NOT NULL UNIQUE,
    conversation_id TEXT NOT NULL REFERENCES conversations ON DELETE CASCADE,
    question TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    response TEXT,
    error_code TEXT,
    retryable INTEGER NOT NULL DEFAULT 0,
    context_mode TEXT,
    context_turns INTEGER NOT NULL DEFAULT 0,
    source_trace_id TEXT
);
CREATE INDEX IF NOT EXISTS turns_by_conversation
    ON conversation_turns (conversation_id, sequence);
CREATE UNIQUE INDEX IF NOT EXISTS one_running_turn
    ON conversation_turns (conversation_id) WHERE status = 'running';
CREATE TABLE IF NOT EXISTS conversation_memories (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations ON DELETE CASCADE,
    through_sequence INTEGER NOT NULL,
    source_ids TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversation_traces (
    turn_id TEXT PRIMARY KEY REFERENCES conversation_turns(turn_id) ON DELETE CASCADE,
    body TEXT NOT NULL
);
"""


def conversation_not_found() -> ApplicationServiceError:
    return ApplicationServiceError(
        ApplicationErrorCode.NOT_FOUND, "找不到此会话。", status_code=404
    )


def _limit(message: str) -> ApplicationServiceError:
    return ApplicationServiceError(ApplicationErrorCode.BUDGET_STOPPED, message, status_code=409)


def _summary(row: sqlite3.Row) -> ConversationSummary:
    return ConversationSummary(
        conversation_id=row["conversation_id"],
        title=row["title"],
        running=bool(row["running"]) if "running" in row.keys() else False,
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _turn(row: sqlite3.Row) -> ConversationTurn:
    response = row["response"]
    error = row["error_code"]
    try:
        started_at = datetime.fromisoformat(row["started_at"])
    except (TypeError, ValueError):
        started_at = None
    return ConversationTurn(
        turn_id=row["turn_id"],
        question=row["question"],
        status=row["status"],
        started_at=started_at,
        result=QueryResponse.model_validate_json(response) if response else None,
        error_code=ApplicationErrorCode(error) if error else None,
        retryable=bool(row["retryable"]),
    )


class ConversationStore:
    def __init__(self, path: Path, settings: Settings) -> None:
        self.path = path
        self.settings = settings

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.create_function("search_text", 1, search_text, deterministic=True)
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript(_SCHEMA)
            if "title_customized" not in {
                row["name"] for row in db.execute("PRAGMA table_info(conversations)")
            }:
                # 旧数据库迁移在写锁内复核，避免并发首读重复添加列。
                db.execute("BEGIN IMMEDIATE")
                if "title_customized" not in {
                    row["name"] for row in db.execute("PRAGMA table_info(conversations)")
                }:
                    db.execute(
                        "ALTER TABLE conversations ADD COLUMN "
                        "title_customized INTEGER NOT NULL DEFAULT 0"
                    )
                db.commit()
            yield db

    def _expire(self, db: sqlite3.Connection, conversation_id: str | None = None) -> None:
        # 进程中断留下的轮次在请求上限过后可恢复，新轮次不会误占同一运行位置。
        cutoff = datetime.now(UTC) - timedelta(
            seconds=self.settings.api_request_timeout_seconds + 5
        )
        db.execute(
            "UPDATE conversation_turns SET status = 'cancelled' "
            "WHERE (? IS NULL OR conversation_id = ?) AND status = 'running' AND started_at < ?",
            (conversation_id, conversation_id, cutoff.isoformat()),
        )

    def list_conversations(self, query: str = "") -> ConversationList:
        with self._connect() as db:
            self._expire(db)
            rows = db.execute(
                "SELECT c.*, EXISTS(SELECT 1 FROM conversation_turns t "
                "WHERE t.conversation_id = c.conversation_id AND t.status = 'running') "
                "AS running FROM conversations c WHERE NOT EXISTS ("
                "SELECT 1 FROM json_each(?) needle "
                "WHERE instr(search_text(c.title), needle.value)=0 "
                "AND NOT EXISTS (SELECT 1 FROM conversation_turns t "
                "WHERE t.conversation_id=c.conversation_id AND ("
                "instr(search_text(t.question), needle.value)>0 OR "
                "instr(search_text(CASE WHEN json_valid(t.response) "
                "THEN json_extract(t.response, '$.answer') ELSE '' END), needle.value)>0))) "
                "ORDER BY updated_at DESC, conversation_id LIMIT 50",
                (json.dumps(search_terms(query)),),
            )
            items = [_summary(row) for row in rows]
            running = db.execute(
                "SELECT conversation_id FROM conversation_turns "
                "WHERE status='running' ORDER BY sequence LIMIT 1"
            ).fetchone()
            return ConversationList(
                items=items, running_conversation_id=running[0] if running else None
            )

    def rename(self, conversation_id: str, title: str) -> ConversationSummary:
        title = ConversationRenameRequest(title=title).title
        with self._connect() as db:
            changed = db.execute(
                "UPDATE conversations SET title=?, title_customized=1 WHERE conversation_id=?",
                (title, conversation_id),
            )
            if not changed.rowcount:
                raise conversation_not_found()
            row = db.execute(
                "SELECT c.*, EXISTS(SELECT 1 FROM conversation_turns t "
                "WHERE t.conversation_id=c.conversation_id AND t.status='running') AS running "
                "FROM conversations c WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            return _summary(row)

    def create(self) -> ConversationSummary:
        item = ConversationSummary(
            conversation_id=uuid4().hex, title="新对话", updated_at=datetime.now(UTC)
        )
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if count >= self.settings.conversation_max_sessions:
                raise _limit("已达到会话数量上限，请删除不再需要的会话。")
            db.execute(
                "INSERT INTO conversations (conversation_id, title, updated_at) VALUES (?, ?, ?)",
                (item.conversation_id, item.title, item.updated_at.isoformat()),
            )
        return item

    def detail(self, conversation_id: str) -> ConversationDetail:
        with self._connect() as db:
            self._expire(db, conversation_id)
            record = db.execute(
                "SELECT c.*, EXISTS(SELECT 1 FROM conversation_turns t "
                "WHERE t.conversation_id = c.conversation_id AND t.status = 'running') "
                "AS running FROM conversations c WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if record is None:
                raise conversation_not_found()
            turns = db.execute(
                "SELECT * FROM conversation_turns WHERE conversation_id = ? ORDER BY sequence",
                (conversation_id,),
            )
            return ConversationDetail(
                **_summary(record).model_dump(), turns=[_turn(row) for row in turns]
            )

    def delete(self, conversation_id: str) -> None:
        with self._connect() as db:
            removed = db.execute(
                "DELETE FROM conversations WHERE conversation_id = ?", (conversation_id,)
            )
            if not removed.rowcount:
                raise conversation_not_found()

    def begin(
        self, conversation_id: str, question: str
    ) -> tuple[str, list[ConversationTurn], list[str]]:
        turn_id = uuid4().hex
        now = datetime.now(UTC).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            record = db.execute(
                "SELECT 1 FROM conversations WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()
            if record is None:
                raise conversation_not_found()
            total = db.execute(
                "SELECT COUNT(*) FROM conversation_turns WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()[0]
            running = db.execute(
                "SELECT COUNT(*) FROM conversation_turns WHERE status = 'running'"
            ).fetchone()[0]
            if running:
                raise ApplicationServiceError(
                    ApplicationErrorCode.CONFLICT,
                    "已有会话正在处理问题，请等待完成或停止后重试。",
                    status_code=409,
                    retryable=True,
                )
            if total >= self.settings.conversation_max_turns:
                raise _limit("此会话已达到轮次上限，请开始新对话。")
            recent = db.execute(
                "SELECT * FROM conversation_turns WHERE conversation_id = ? "
                "AND status = 'completed' ORDER BY sequence DESC LIMIT ?",
                (conversation_id, self.settings.conversation_context_turns),
            ).fetchall()
            # 旧轮次只取原问。复用旧数据库，避免读取与主题解析无关的大段答复。
            older = db.execute(
                "SELECT question FROM conversation_turns WHERE conversation_id = ? "
                "AND status = 'completed' ORDER BY sequence DESC LIMIT ? OFFSET ?",
                (
                    conversation_id,
                    self.settings.conversation_max_turns,
                    self.settings.conversation_context_turns,
                ),
            ).fetchall()
            db.execute(
                "INSERT INTO conversation_turns "
                "(turn_id, conversation_id, question, status, started_at) "
                "VALUES (?, ?, ?, 'running', ?)",
                (turn_id, conversation_id, question, now),
            )
            db.execute(
                "UPDATE conversations SET title = CASE "
                "WHEN ? = 0 AND title_customized=0 THEN ? ELSE title END, "
                "updated_at = ? WHERE conversation_id = ?",
                (total, " ".join(question.split())[:80], now, conversation_id),
            )
            return turn_id, [_turn(row) for row in recent], [row["question"] for row in older]

    def finish(
        self,
        turn_id: str,
        status: TurnStatus,
        *,
        response: QueryResponse | None = None,
        error: ApplicationServiceError | None = None,
        context_mode: str | None = None,
        context_turns: int = 0,
        source_trace_id: str | None = None,
        trace: TraceSummary | None = None,
    ) -> bool:
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE conversation_turns SET status = ?, response = ?, error_code = ?, "
                "retryable = ?, context_mode = ?, context_turns = ?, source_trace_id = ? "
                "WHERE turn_id = ? AND status = 'running'",
                (
                    status,
                    response.model_dump_json() if response else None,
                    error.code.value if error else None,
                    bool(error and error.retryable),
                    context_mode,
                    context_turns,
                    source_trace_id,
                    turn_id,
                ),
            )
            if cursor.rowcount == 1 and trace is not None:
                db.execute(
                    "INSERT OR REPLACE INTO conversation_traces (turn_id, body) VALUES (?, ?)",
                    (turn_id, trace.model_dump_json()),
                )
            return cursor.rowcount == 1

    def load_memory(self, conversation_id: str) -> tuple[ConversationMemory, int, set[str]]:
        import json

        with self._connect() as db:
            row = db.execute(
                "SELECT body, through_sequence, source_ids FROM conversation_memories "
                "WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        if row is not None:
            try:
                return (
                    ConversationMemory.model_validate_json(row[0]),
                    int(row[1]),
                    set(json.loads(row[2])),
                )
            except (ValueError, TypeError):
                pass
        return ConversationMemory(), 0, set()

    def memory_turns(
        self, conversation_id: str, *, after: int = 0, limit: int = 40
    ) -> list[tuple[int, ConversationTurn]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM conversation_turns WHERE conversation_id = ? "
                "AND status = 'completed' "
                "AND sequence > ? ORDER BY sequence DESC LIMIT ?",
                (conversation_id, after, limit),
            ).fetchall()
        return [(row["sequence"], _turn(row)) for row in reversed(rows)]

    def save_memory(
        self, conversation_id: str, memory: ConversationMemory, through: int, source_ids: set[str]
    ) -> bool:
        import json

        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO conversation_memories "
                "(conversation_id, through_sequence, source_ids, body) "
                "SELECT ?, ?, ?, ? WHERE EXISTS "
                "(SELECT 1 FROM conversations WHERE conversation_id = ?) "
                "ON CONFLICT(conversation_id) DO UPDATE SET "
                "through_sequence = excluded.through_sequence, "
                "source_ids = excluded.source_ids, body = excluded.body "
                "WHERE excluded.through_sequence > conversation_memories.through_sequence",
                (
                    conversation_id,
                    through,
                    json.dumps(sorted(source_ids)),
                    memory.model_dump_json(),
                    conversation_id,
                ),
            )
            return cursor.rowcount == 1

    def saved_trace(self, turn_id: str) -> TraceSummary | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT body FROM conversation_traces WHERE turn_id = ?", (turn_id,)
            ).fetchone()
        if row:
            try:
                return TraceSummary.model_validate_json(row[0])
            except ValueError:
                return None
        return None

    def trace_origin(self, turn_id: str) -> tuple[datetime, str, int, str | None] | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT started_at, context_mode, context_turns, source_trace_id "
                "FROM conversation_turns WHERE turn_id = ? AND response IS NOT NULL",
                (turn_id,),
            ).fetchone()
            if row is None:
                return None
            return (
                datetime.fromisoformat(row["started_at"]),
                row["context_mode"],
                row["context_turns"],
                row["source_trace_id"],
            )

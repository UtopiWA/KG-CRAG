"""SQLite 科研图和有界、可恢复的调用账本。"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from kg_crag.knowledge.models import (
    KnowledgeWindow,
    PublishedClaim,
    entity_has_identity,
    normalized,
    stable_id,
)
from kg_crag.models import Author


class KnowledgeStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        if path.is_file():
            with self.connect() as existing:
                if existing.execute("PRAGMA user_version").fetchone()[0] >= 3:
                    return
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS papers(id TEXT PRIMARY KEY,
                version TEXT NOT NULL,
                title TEXT NOT NULL,
                metadata TEXT NOT NULL,
                profile TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS windows(id TEXT PRIMARY KEY,
                paper TEXT NOT NULL,
                payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS entities(id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                aliases TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS claims(id TEXT PRIMARY KEY,
                paper TEXT NOT NULL,
                version TEXT NOT NULL,
                window TEXT NOT NULL,
                subject TEXT NOT NULL,
                object TEXT NOT NULL,
                payload TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS claim_paper ON claims(paper,version);
            CREATE INDEX IF NOT EXISTS claim_subject ON claims(subject);
            CREATE INDEX IF NOT EXISTS claim_object ON claims(object);
            CREATE TABLE IF NOT EXISTS merges(source TEXT PRIMARY KEY,
                target TEXT NOT NULL,
                basis TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS campaigns(id TEXT PRIMARY KEY,
                manifest TEXT NOT NULL,
                limit_tokens INTEGER NOT NULL,
                stop INTEGER NOT NULL DEFAULT 0,
                created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks(campaign TEXT NOT NULL,
                key TEXT NOT NULL,
                phase TEXT NOT NULL,
                paper TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                result TEXT,
                error TEXT,
                PRIMARY KEY(campaign,
                key));
            CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY,
                campaign TEXT NOT NULL,
                task TEXT NOT NULL,
                phase TEXT NOT NULL,
                reserved INTEGER NOT NULL,
                input INTEGER NOT NULL DEFAULT 0,
                output INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'reserved',
                created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS leases(campaign TEXT PRIMARY KEY,
                owner TEXT NOT NULL,expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS task_producers(campaign TEXT NOT NULL,
                task TEXT NOT NULL,model TEXT NOT NULL,recipe TEXT NOT NULL,
                PRIMARY KEY(campaign,task));
            CREATE TABLE IF NOT EXISTS campaign_revisions(id INTEGER PRIMARY KEY,
                campaign TEXT NOT NULL,old_manifest TEXT NOT NULL,
                new_manifest TEXT NOT NULL,reason TEXT NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS graph_metadata(key TEXT PRIMARY KEY,value INTEGER NOT NULL);
            INSERT OR IGNORE INTO graph_metadata VALUES('revision',0);
            CREATE TABLE IF NOT EXISTS metadata_edges(paper TEXT NOT NULL,
                subject TEXT NOT NULL,relation TEXT NOT NULL,target TEXT NOT NULL,
                PRIMARY KEY(paper,subject,relation,target));
            CREATE TABLE IF NOT EXISTS merge_audit(id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,target TEXT NOT NULL,basis TEXT NOT NULL,
                campaign TEXT NOT NULL,task TEXT NOT NULL,created REAL NOT NULL);
            INSERT INTO merge_audit(source,target,basis,campaign,task,created)
                SELECT source,target,basis,'legacy-migration','',0 FROM merges
                WHERE NOT EXISTS(SELECT 1 FROM merge_audit);
            PRAGMA user_version=3;
            """)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def publish(
        self,
        paper_id: str,
        version: str,
        title: str,
        metadata: dict[str, Any],
        windows: list[KnowledgeWindow],
        claims: list[PublishedClaim],
        *,
        semantic_metadata: bool = True,
    ) -> None:
        metadata = dict(metadata)
        metadata["authors"] = [
            Author.model_validate(author).model_dump(mode="json")
            for author in metadata.get("authors", [])
            if isinstance(author, dict)
        ]
        indexed = {w.window_id: w for w in windows}
        if any(w.paper_id != paper_id or w.processing_version != version for w in windows):
            raise ValueError("window publication sources do not match")
        if any(
            c.paper_id != paper_id or c.processing_version != version or c.window_id not in indexed
            for c in claims
        ):
            raise ValueError("publication sources do not match")
        if any(
            normalized(c.candidate.quote) not in normalized(indexed[c.window_id].text)
            or not set(c.chunk_ids).issubset(indexed[c.window_id].chunk_ids)
            for c in claims
        ):
            raise ValueError("claim support does not match its source window")
        if any(
            not entity_has_identity(entity)
            for claim in claims
            for entity in (claim.candidate.subject, claim.candidate.object)
        ):
            raise ValueError("statement entity is only a measurement without context")
        with self.connect() as db:
            db.execute("DELETE FROM claims WHERE paper=?", (paper_id,))
            db.execute("DELETE FROM windows WHERE paper=?", (paper_id,))
            db.execute("DELETE FROM metadata_edges WHERE paper=?", (paper_id,))
            db.execute(
                "INSERT INTO papers(id,version,title,metadata) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET title=excluded.title,metadata=excluded.metadata,"
                "profile=CASE WHEN papers.version=excluded.version "
                "THEN papers.profile ELSE '{}' END,"
                "version=excluded.version",
                (paper_id, version, title, json.dumps(metadata, ensure_ascii=False)),
            )
            paper_entity = stable_id("entity", "Paper", paper_id)
            db.execute(
                "INSERT OR IGNORE INTO entities VALUES(?,?,?,?)",
                (paper_entity, "Paper", title, "[]"),
            )
            for author in metadata.get("authors", []) if semantic_metadata else []:
                if not isinstance(author, dict) or not author.get("name"):
                    continue
                # 没有可靠作者 ID 时按论文隔离同名作者，不凭姓名推断身份。
                identifier = stable_id(
                    "entity",
                    "Author",
                    author.get("author_id") or (paper_id, normalized(author["name"])),
                )
                db.execute(
                    "INSERT OR IGNORE INTO entities VALUES(?,?,?,?)",
                    (identifier, "Author", author["name"], "[]"),
                )
                db.execute(
                    "INSERT OR IGNORE INTO metadata_edges VALUES(?,?,?,?)",
                    (paper_id, paper_entity, "AUTHORED_BY", identifier),
                )
            for window in windows:
                db.execute(
                    "INSERT INTO windows VALUES(?,?,?)",
                    (window.window_id, paper_id, window.model_dump_json()),
                )
                db.execute(
                    "INSERT OR IGNORE INTO metadata_edges VALUES(?,?,?,?)",
                    (paper_id, paper_entity, "CONTAINS", window.window_id),
                )
            for claim in claims:
                for identifier, entity in (
                    (claim.subject_id, claim.candidate.subject),
                    (claim.object_id, claim.candidate.object),
                ):
                    db.execute(
                        "INSERT OR IGNORE INTO entities VALUES(?,?,?,?)",
                        (
                            identifier,
                            entity.kind,
                            entity.name,
                            json.dumps(entity.aliases, ensure_ascii=False),
                        ),
                    )
                db.execute(
                    "INSERT OR REPLACE INTO claims VALUES(?,?,?,?,?,?,?)",
                    (
                        claim.claim_id,
                        paper_id,
                        version,
                        claim.window_id,
                        claim.subject_id,
                        claim.object_id,
                        claim.model_dump_json(),
                    ),
                )
            db.execute("UPDATE graph_metadata SET value=value+1 WHERE key='revision'")

    def revision(self) -> int:
        with self.connect() as db:
            return int(
                db.execute("SELECT value FROM graph_metadata WHERE key='revision'").fetchone()[0]
            )

    def reset_time(self) -> float:
        with self.connect() as db:
            row = db.execute("SELECT value FROM graph_metadata WHERE key='reset_time'").fetchone()
        return float(row[0]) / 1000000 if row else 0

    def reset_graph(self) -> dict[str, int]:
        """仅空闲维护清空事实和复用结果；费用审计及历史报告保留。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM leases WHERE expires>?", (time.time(),)).fetchone():
                raise ValueError("graph construction is running")
            tables = (
                "claims",
                "windows",
                "entities",
                "papers",
                "merges",
                "metadata_edges",
                "graph_units",
            )
            existing = {
                r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            removed = {}
            for table in tables:
                if table in existing:
                    removed[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed internal table names
                    db.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed internal table names
            db.execute("UPDATE graph_metadata SET value=value+1 WHERE key='revision'")
            db.execute(
                "INSERT OR REPLACE INTO graph_metadata VALUES('reset_time',?)",
                (int(time.time() * 1000000),),
            )
            return removed

    def merge_entities(
        self, source: str, target: str, basis: str, *, campaign: str = "", task: str = ""
    ) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO merge_audit(source,target,basis,campaign,task,created) "
                "VALUES(?,?,?,?,?,?)",
                (source, target, basis[:1000], campaign, task, time.time()),
            )
            mapping = {r[0]: r[1] for r in db.execute("SELECT source,target FROM merges")}

            def root(identifier: str) -> tuple[str, set[str]]:
                visited: set[str] = set()
                while identifier in mapping and identifier not in visited:
                    visited.add(identifier)
                    identifier = mapping[identifier]
                return (
                    min(visited | {identifier}) if identifier in visited else identifier,
                    visited,
                )

            left, left_path = root(source)
            right, right_path = root(target)
            canonical = min(left, right)
            for identifier in sorted(left_path | right_path | {source, target, left, right}):
                if identifier == canonical:
                    db.execute("DELETE FROM merges WHERE source=?", (identifier,))
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO merges VALUES(?,?,?)",
                        (identifier, canonical, basis[:1000]),
                    )
            db.execute("UPDATE graph_metadata SET value=value+1 WHERE key='revision'")

    def claims(self, versions: dict[str, str], *, limit: int = 5000) -> list[PublishedClaim]:
        if not 1 <= limit <= 20_000:
            raise ValueError("fact candidate limit outside bounds")
        if not versions:
            return []
        with self.connect() as db:
            conditions = " OR ".join("(paper=? AND version=?)" for _ in versions)
            parameters = [value for pair in versions.items() for value in pair]
            rows = db.execute(
                "SELECT payload FROM claims WHERE ("  # noqa: S608 — 固定占位符，数据参数化
                + conditions
                + ") AND subject<>object ORDER BY id LIMIT ?",
                (*parameters, limit),
            ).fetchall()
        return [
            c
            for row in rows
            if versions.get((c := PublishedClaim.model_validate_json(row[0])).paper_id)
            == c.processing_version
            and all(entity_has_identity(e) for e in (c.candidate.subject, c.candidate.object))
        ]

    def window(self, window_id: str) -> KnowledgeWindow | None:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM windows WHERE id=?", (window_id,)).fetchone()
        return KnowledgeWindow.model_validate_json(row[0]) if row else None

    def covered_papers(self, versions: dict[str, str]) -> set[str]:
        if not versions:
            return set()
        with self.connect() as db:
            covered = set()
            for paper_id, version in versions.items():
                rows = db.execute(
                    "SELECT payload FROM claims WHERE paper=? AND version=? AND subject<>object",
                    (paper_id, version),
                )
                for row in rows:
                    claim = PublishedClaim.model_validate_json(row[0])
                    if all(
                        entity_has_identity(e)
                        for e in (claim.candidate.subject, claim.candidate.object)
                    ):
                        covered.add(paper_id)
                        break
        return covered

    def task_usage(self, campaign: str, keys: list[str]) -> dict[str, int] | None:
        if not keys:
            return None
        with self.connect() as db:
            placeholders = ",".join("?" for _ in keys)
            row = db.execute(
                "SELECT COUNT(*),SUM(input),SUM(output),SUM(status<>'actual') "
                "FROM calls WHERE campaign=? AND task IN (" + placeholders + ")",
                (campaign, *keys),
            ).fetchone()
        if not row[0] or row[3] or not row[1] + row[2]:
            return None
        return {"calls": row[0], "input_tokens": row[1], "output_tokens": row[2]}

    def create_campaign(self, identifier: str, manifest: dict[str, Any], limit: int) -> None:
        if not 1000 <= limit <= 2_000_000:
            raise ValueError("campaign budget outside approved bounds")
        data = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
        with self.connect() as db:
            existing = db.execute(
                "SELECT manifest,limit_tokens,created FROM campaigns WHERE id=?", (identifier,)
            ).fetchone()
            if existing and existing[2] < self.reset_time():
                raise ValueError("graph has been reset")
            if existing and (existing[0] != data or existing[1] != limit):
                raise ValueError("campaign manifest is immutable")
            db.execute(
                "INSERT OR IGNORE INTO campaigns(id,manifest,limit_tokens,created) VALUES(?,?,?,?)",
                (identifier, data, limit, time.time()),
            )

    def assert_campaign_current(self, campaign: str) -> None:
        with self.connect() as db:
            row = db.execute("SELECT created FROM campaigns WHERE id=?", (campaign,)).fetchone()
        if row is None or row[0] < self.reset_time():
            raise ValueError("graph activity missing or reset")

    def add_task(self, campaign: str, key: str, phase: str, paper: str) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO tasks(campaign,key,phase,paper) VALUES(?,?,?,?)",
                (campaign, key, phase, paper),
            )

    def record_producer(self, campaign: str, task: str, model: str, recipe: str) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO task_producers VALUES(?,?,?,?)",
                (campaign, task, model, recipe),
            )

    def producer(self, campaign: str, task: str) -> tuple[str, str]:
        with self.connect() as db:
            row = db.execute(
                "SELECT model,recipe FROM task_producers WHERE campaign=? AND task=?",
                (campaign, task),
            ).fetchone()
        if row is None:
            raise ValueError("task producer unavailable")
        return str(row[0]), str(row[1])

    def revise_campaign(self, campaign: str, manifest: dict[str, Any], reason: str) -> None:
        """显式校准试点方案；保留调用账本及旧任务生产者，禁止重置预算。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT manifest FROM campaigns WHERE id=?", (campaign,)).fetchone()
            if row is None:
                raise ValueError("campaign not found")
            old = json.loads(row[0])
            if old == manifest:
                return
            if old["model"] != manifest["model"] or [p["paper_id"] for p in old["papers"]] != [
                p["paper_id"] for p in manifest["papers"]
            ]:
                raise ValueError("campaign revision must preserve corpus and model")
            if db.execute(
                "SELECT 1 FROM leases WHERE campaign=? AND expires>?", (campaign, time.time())
            ).fetchone():
                raise ValueError("cannot revise a running campaign")
            db.execute(
                "INSERT OR IGNORE INTO task_producers "
                "SELECT campaign,key,?,? FROM tasks WHERE campaign=?",
                (old["model"], old["recipe"], campaign),
            )
            data = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
            db.execute(
                "INSERT INTO campaign_revisions(campaign,old_manifest,new_manifest,"
                "reason,created) VALUES(?,?,?,?,?)",
                (campaign, row[0], data, reason, time.time()),
            )
            db.execute("UPDATE campaigns SET manifest=? WHERE id=?", (data, campaign))
            db.execute("DELETE FROM tasks WHERE campaign=? AND phase='plan'", (campaign,))
            db.execute(
                "UPDATE tasks SET status='pending' WHERE campaign=? AND phase='publication'",
                (campaign,),
            )

    def task(self, campaign: str, key: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM tasks WHERE campaign=? AND key=?", (campaign, key)
            ).fetchone()
        return dict(row) if row else None

    def finish_task(
        self,
        campaign: str,
        key: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE tasks SET status=?,result=?,error=? WHERE campaign=? AND key=?",
                (
                    "failed" if error else "done",
                    json.dumps(result, ensure_ascii=False),
                    error,
                    campaign,
                    key,
                ),
            )

    def reserve(self, campaign: str, key: str, phase: str, tokens: int) -> int:
        if tokens <= 0:
            raise ValueError("reservation must be positive")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT limit_tokens,stop FROM campaigns WHERE id=?", (campaign,)
            ).fetchone()
            if job is None or job[1]:
                raise ValueError("campaign missing or stopped")
            used = db.execute(
                "SELECT COALESCE(SUM(CASE WHEN status='actual' "
                "THEN input+output ELSE reserved END),0) "
                "FROM calls WHERE campaign=?",
                (campaign,),
            ).fetchone()[0]
            if used + tokens > job[0]:
                raise ValueError("campaign token budget exhausted")
            cursor = db.execute(
                "INSERT INTO calls(campaign,task,phase,reserved,created) VALUES(?,?,?,?,?)",
                (campaign, key, phase, tokens, time.time()),
            )
            if cursor.lastrowid is None:
                raise ValueError("reservation unavailable")
            return cursor.lastrowid

    def settle(self, call: int, input_tokens: int | None, output_tokens: int | None) -> None:
        if (
            input_tokens is not None
            and output_tokens is not None
            and min(input_tokens, output_tokens) < 0
        ):
            raise ValueError("negative usage")
        with self.connect() as db:
            db.execute(
                "UPDATE calls SET input=?,output=?,status=? WHERE id=? AND status='reserved'",
                (
                    input_tokens or 0,
                    output_tokens or 0,
                    "actual"
                    if input_tokens is not None and output_tokens is not None
                    else "uncertain",
                    call,
                ),
            )

    def stop(self, campaign: str, stopped: bool = True) -> None:
        with self.connect() as db:
            db.execute("UPDATE campaigns SET stop=? WHERE id=?", (int(stopped), campaign))

    def lease(self, campaign: str, owner: str, seconds: float) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT owner,expires FROM leases WHERE campaign=?", (campaign,)
            ).fetchone()
            if row and row[0] != owner and row[1] > time.time():
                raise ValueError("campaign already running")
            db.execute(
                "INSERT OR REPLACE INTO leases VALUES(?,?,?)",
                (campaign, owner, time.time() + seconds),
            )

    def release(self, campaign: str, owner: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM leases WHERE campaign=? AND owner=?", (campaign, owner))

    def status(self, campaign: str) -> dict[str, Any]:
        with self.connect() as db:
            job = db.execute("SELECT * FROM campaigns WHERE id=?", (campaign,)).fetchone()
            if job is None:
                raise ValueError("campaign not found")
            running = db.execute(
                "SELECT COUNT(*) FROM leases WHERE campaign=? AND expires>?",
                (campaign, time.time()),
            ).fetchone()[0]
            counts = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT status,COUNT(*) FROM tasks WHERE campaign=? GROUP BY status",
                    (campaign,),
                )
            }
            totals = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(input),0),COALESCE(SUM(output),0),"
                "COALESCE(SUM(CASE WHEN status='actual' THEN input+output "
                "ELSE reserved END),0) "
                "FROM calls WHERE campaign=?",
                (campaign,),
            ).fetchone()
            phases = [
                dict(r)
                for r in db.execute(
                    "SELECT phase,COUNT(*) AS calls,SUM(CASE WHEN status='actual' "
                    "THEN input+output ELSE reserved END) AS tokens "
                    "FROM calls WHERE campaign=? GROUP BY phase",
                    (campaign,),
                )
            ]
            pending = db.execute(
                "SELECT COALESCE(SUM(CASE WHEN status='reserved' THEN reserved ELSE 0 END),0),"
                "COALESCE(SUM(CASE WHEN status='uncertain' THEN reserved ELSE 0 END),0) "
                "FROM calls WHERE campaign=?",
                (campaign,),
            ).fetchone()
        return {
            "running": bool(running),
            "campaign_id": campaign,
            "limit_tokens": job["limit_tokens"],
            "stop_requested": bool(job["stop"]),
            "tasks": counts,
            "calls": totals[0],
            "input_tokens": totals[1],
            "output_tokens": totals[2],
            "accounted_tokens": totals[3],
            "settled_tokens": totals[1] + totals[2],
            "reserved_tokens": pending[0],
            "uncertain_tokens": pending[1],
            "remaining_tokens": max(0, job["limit_tokens"] - totals[3]),
            "phases": phases,
        }

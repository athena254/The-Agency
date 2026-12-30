"""SQLite persistence for the Agency memory service.

The store owns durable state only: revisions, exact identifiers, lexical index,
sources, projection outbox, tombstones and idempotency keys. Authorization and
lifecycle policy live in :mod:`agency.memory.service.models` and
:mod:`agency.memory.service.service`.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import aiosqlite
import structlog

from agency.memory.service import ontology

logger = structlog.get_logger(__name__)

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_record (
    id               TEXT PRIMARY KEY,
    workspace_id     TEXT NOT NULL,
    owner_id         TEXT NOT NULL,
    visibility       TEXT NOT NULL,
    thread_id        TEXT,
    project_id       TEXT,
    kind             TEXT NOT NULL,
    source_authority TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    lifecycle        TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memrec_scope ON memory_record(workspace_id, visibility, lifecycle);
CREATE INDEX IF NOT EXISTS idx_memrec_thread ON memory_record(workspace_id, thread_id);
CREATE INDEX IF NOT EXISTS idx_memrec_project ON memory_record(workspace_id, project_id);

CREATE TABLE IF NOT EXISTS memory_revision (
    record_id         TEXT NOT NULL,
    revision          INTEGER NOT NULL,
    title             TEXT NOT NULL,
    body_md           TEXT NOT NULL,
    source_manifest_id TEXT,
    source_refs       TEXT NOT NULL,
    actor             TEXT NOT NULL,
    event_at          TEXT NOT NULL,
    content_hash      TEXT NOT NULL,
    supersedes        INTEGER,
    PRIMARY KEY (record_id, revision)
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    record_id UNINDEXED, revision UNINDEXED, title, body,
    tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS memory_identifier (
    normalized TEXT NOT NULL,
    source_type TEXT NOT NULL,
    raw_value   TEXT NOT NULL,
    record_id   TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    PRIMARY KEY (normalized, record_id)
);
CREATE INDEX IF NOT EXISTS idx_memid_record ON memory_identifier(record_id);

CREATE TABLE IF NOT EXISTS memory_source (
    id            TEXT PRIMARY KEY,
    workspace_id  TEXT NOT NULL,
    owner_id      TEXT NOT NULL,
    visibility    TEXT NOT NULL,
    root_path     TEXT NOT NULL,
    public_ref    TEXT NOT NULL,
    origin        TEXT NOT NULL,
    include_paths TEXT NOT NULL,
    tracked_digest TEXT,
    cursor        TEXT,
    status        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_projection_event (
    event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id      TEXT NOT NULL,
    revision       INTEGER NOT NULL,
    operation      TEXT NOT NULL,
    destination    TEXT NOT NULL,
    expected_digest TEXT,
    state          TEXT NOT NULL DEFAULT 'pending',
    attempt        INTEGER NOT NULL DEFAULT 0,
    failure_code   TEXT,
    created_at     TEXT NOT NULL,
    UNIQUE (record_id, revision, operation, destination)
);
CREATE INDEX IF NOT EXISTS idx_projqueue ON memory_projection_event(state, event_id);

CREATE TABLE IF NOT EXISTS memory_projection_state (
    record_id   TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    digest      TEXT NOT NULL,
    status      TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_tombstone (
    record_id   TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    withdrawn_at TEXT NOT NULL,
    actor        TEXT NOT NULL,
    provenance   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_idempotency (
    workspace_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    operation    TEXT NOT NULL,
    request_id   TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    result_json  TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (workspace_id, principal_id, operation, request_id)
);
"""

_CURRENT_COLUMNS = """
    r.id AS record_id, r.workspace_id, r.owner_id, r.visibility, r.thread_id,
    r.project_id, r.kind, r.source_authority, r.current_revision, r.lifecycle,
    r.created_at, r.updated_at, rv.revision, rv.title, rv.body_md,
    rv.source_refs, rv.source_manifest_id, rv.actor, rv.event_at,
    rv.content_hash, rv.supersedes
"""
_CURRENT_FROM = (
    " FROM memory_record r "
    "JOIN memory_revision rv ON rv.record_id = r.id AND rv.revision = r.current_revision "
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _as_dict(row: aiosqlite.Row | None) -> dict[str, Any]:
    if row is None:
        return {}
    data: dict[str, Any] = dict(row)
    if isinstance(data.get("source_refs"), str):
        data["source_refs"] = json.loads(data["source_refs"])
    return data


class MemoryStore:
    """Async, single-connection SQLite store with explicit write transactions."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._initialized = False
        self._init_lock = asyncio.Lock()
        self.write_lock = asyncio.Lock()

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("MemoryStore is not initialized")
        return self._conn

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self._init_lock:
            if self._initialized:
                return
            self._conn = await aiosqlite.connect(self._db_path)
            self._conn.row_factory = aiosqlite.Row
            await self._conn.execute("PRAGMA journal_mode=WAL")
            await self._conn.execute("PRAGMA busy_timeout=5000")
            await self._conn.execute("PRAGMA foreign_keys=ON")
            await self._conn.executescript(_SCHEMA + ontology.SCHEMA)
            cursor = await self._conn.execute("PRAGMA table_info(memory_fts)")
            columns = {str(row[1]) for row in await cursor.fetchall()}
            if columns and "record_id" not in columns:
                await self._conn.execute("ALTER TABLE memory_fts RENAME TO memory_fts_legacy")
                await self._conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5("
                    "record_id UNINDEXED, revision UNINDEXED, title, body, "
                    "tokenize = 'porter unicode61')"
                )
            await self._conn.execute(
                "INSERT OR IGNORE INTO memory_meta(key, value) VALUES ('cursor_secret', ?)",
                (secrets.token_urlsafe(32),),
            )
            await self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            await self._conn.commit()
            self._initialized = True

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
            self._initialized = False

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        await self.initialize()
        async with self.write_lock:
            await self.connection.execute("BEGIN IMMEDIATE")
            try:
                yield self.connection
            except BaseException:
                await self.connection.rollback()
                raise
            else:
                await self.connection.commit()

    async def secret(self) -> str:
        await self.initialize()
        async with self.connection.execute(
            "SELECT value FROM memory_meta WHERE key = 'cursor_secret'"
        ) as cursor:
            row = await cursor.fetchone()
        return str(row["value"]) if row is not None else ""

    # ---------------------------------------------------------------- reads

    async def check_ready(self) -> bool:
        try:
            await self.initialize()
            async with self.connection.execute("SELECT 1 FROM memory_record LIMIT 1") as cursor:
                await cursor.fetchone()
            async with self.connection.execute("SELECT 1 FROM memory_fts LIMIT 1") as cursor:
                await cursor.fetchone()
        except Exception:  # noqa: BLE001 - readiness is a boolean probe
            return False
        return True

    async def fts_ready(self) -> bool:
        try:
            await self.initialize()
            async with self.connection.execute("SELECT 1 FROM memory_fts LIMIT 1") as cursor:
                await cursor.fetchone()
        except Exception:  # noqa: BLE001 - readiness is a boolean probe
            return False
        return True

    async def has_tombstone(self, record_id: str) -> bool:
        await self.initialize()
        async with self.connection.execute(
            "SELECT 1 FROM memory_tombstone WHERE record_id = ?", (record_id,)
        ) as cursor:
            return await cursor.fetchone() is not None

    async def get_current(self, record_id: str) -> dict[str, Any]:
        await self.initialize()
        async with self.connection.execute(
            "SELECT " + _CURRENT_COLUMNS + _CURRENT_FROM + "WHERE r.id = ?", (record_id,)
        ) as cursor:
            return _as_dict(await cursor.fetchone())

    async def get_revision(self, record_id: str, revision: int) -> dict[str, Any]:
        await self.initialize()
        async with self.connection.execute(
            "SELECT " + _CURRENT_COLUMNS + _CURRENT_FROM + "WHERE r.id = ? AND rv.revision = ?",
            (record_id, revision),
        ) as cursor:
            return _as_dict(await cursor.fetchone())

    async def query_records(
        self, where: str, params: list[Any], *, limit: int, offset: int = 0
    ) -> list[dict[str, Any]]:
        await self.initialize()
        sql = (
            "SELECT "
            + _CURRENT_COLUMNS
            + _CURRENT_FROM
            + f"WHERE {where} ORDER BY r.updated_at DESC, r.id ASC LIMIT ? OFFSET ?"
        )
        async with self.connection.execute(sql, [*params, limit, offset]) as cursor:
            return [_as_dict(row) for row in await cursor.fetchall()]

    async def count_records(self, where: str, params: list[Any]) -> int:
        await self.initialize()
        async with self.connection.execute(
            "SELECT COUNT(*) " + _CURRENT_FROM + "WHERE " + where, params
        ) as cursor:
            row = await cursor.fetchone()
            assert row is not None
            return int(row[0])

    async def search_fts(
        self,
        match: str,
        where: str,
        params: list[Any],
        *,
        limit: int,
        offset: int = 0,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        await self.initialize()
        rank = ""
        rank_params: list[Any] = []
        if query:
            rank = (
                "CASE WHEN lower(rv.title)=lower(?) OR lower(rv.body_md)=lower(?) THEN 0 "
                "WHEN instr(lower(rv.title),lower(?))>0 OR instr(lower(rv.body_md),lower(?))>0 "
                "THEN 1 ELSE 2 END, "
            )
            rank_params = [query, query, query, query]
        sql = (
            "SELECT "
            + _CURRENT_COLUMNS
            + "FROM memory_fts "
            + "JOIN memory_record r ON r.id = memory_fts.record_id "
            + "JOIN memory_revision rv ON rv.record_id = r.id AND rv.revision = memory_fts.revision "
            + f"WHERE memory_fts MATCH ? AND {where} "
            + f"ORDER BY {rank}bm25(memory_fts) ASC, r.updated_at DESC, r.id ASC LIMIT ? OFFSET ?"
        )
        async with self.connection.execute(
            sql, [match, *params, *rank_params, limit, offset]
        ) as cursor:
            return [_as_dict(row) for row in await cursor.fetchall()]

    # --------------------------------------------------------------- writes

    async def commit_revision(
        self,
        record: dict[str, Any],
        revision: dict[str, Any],
        identifiers: list[dict[str, str]],
        event: dict[str, Any] | None,
        expected_revision: int,
        *,
        on_commit: Callable[[aiosqlite.Connection], Awaitable[None]] | None = None,
    ) -> bool:
        """Insert or advance a record under an expected-revision check."""

        record_id = str(record.get("id", record.get("record_id")))
        next_revision = int(revision["revision"])
        async with self.transaction() as conn:
            async with conn.execute(
                "SELECT current_revision, lifecycle FROM memory_record WHERE id = ?", (record_id,)
            ) as cursor:
                existing = await cursor.fetchone()
            current = int(existing["current_revision"]) if existing is not None else 0
            if expected_revision == 0:
                if existing is not None:
                    return False
            elif (
                current != expected_revision
                or existing is None
                or existing["lifecycle"] == "withdrawn"
            ):
                return False
            if existing is None:
                await conn.execute(
                    "INSERT INTO memory_record (id, workspace_id, owner_id, visibility, "
                    "thread_id, project_id, kind, source_authority, current_revision, "
                    "lifecycle, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        record_id,
                        record["workspace_id"],
                        record["owner_id"],
                        record["visibility"],
                        record.get("thread_id"),
                        record.get("project_id"),
                        record["kind"],
                        record["source_authority"],
                        next_revision,
                        record["lifecycle"],
                        record["created_at"],
                        record["updated_at"],
                    ),
                )
            else:
                await conn.execute(
                    "UPDATE memory_record SET visibility=?, thread_id=?, project_id=?, "
                    "current_revision=?, lifecycle=?, updated_at=? WHERE id=?",
                    (
                        record["visibility"],
                        record.get("thread_id"),
                        record.get("project_id"),
                        next_revision,
                        record["lifecycle"],
                        record["updated_at"],
                        record_id,
                    ),
                )
            await conn.execute(
                "INSERT INTO memory_revision (record_id, revision, title, body_md, "
                "source_manifest_id, source_refs, actor, event_at, content_hash, supersedes) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    record_id,
                    next_revision,
                    revision["title"],
                    revision["body_md"],
                    revision.get("source_manifest_id"),
                    json.dumps(revision.get("source_refs", []), separators=(",", ":")),
                    revision["actor"],
                    revision["event_at"],
                    revision["content_hash"],
                    revision.get("supersedes"),
                ),
            )
            await conn.execute("DELETE FROM memory_identifier WHERE record_id = ?", (record_id,))
            for identifier in identifiers:
                await conn.execute(
                    "INSERT OR REPLACE INTO memory_identifier "
                    "(normalized, source_type, raw_value, record_id, revision) VALUES (?,?,?,?,?)",
                    (
                        identifier["normalized"],
                        identifier["source_type"],
                        identifier["raw_value"],
                        record_id,
                        next_revision,
                    ),
                )
            await conn.execute("DELETE FROM memory_fts WHERE record_id = ?", (record_id,))
            if record["lifecycle"] == "active":
                await conn.execute(
                    "INSERT INTO memory_fts (record_id, revision, title, body) VALUES (?,?,?,?)",
                    (record_id, next_revision, revision["title"], revision["body_md"]),
                )
            if event is not None:
                await conn.execute(
                    "INSERT OR IGNORE INTO memory_projection_event "
                    "(record_id, revision, operation, destination, expected_digest, state, "
                    "created_at) VALUES (?,?,?,?,?,'pending',?)",
                    (
                        record_id,
                        next_revision,
                        event["operation"],
                        event["destination"],
                        event.get("expected_digest"),
                        event["created_at"],
                    ),
                )
            if on_commit is not None:
                await on_commit(conn)
        return True

    async def withdraw(
        self,
        record_id: str,
        expected_revision: int,
        actor: str,
        provenance: dict[str, Any],
    ) -> bool:
        """Withdraw a current revision, tombstone it and drop all index rows."""

        async with self.transaction() as conn:
            async with conn.execute(
                "SELECT current_revision, workspace_id FROM memory_record WHERE id = ?",
                (record_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None or int(row["current_revision"]) != expected_revision:
                return False
            async with conn.execute(
                "SELECT 1 FROM memory_tombstone WHERE record_id = ?", (record_id,)
            ) as cursor:
                if await cursor.fetchone() is not None:
                    return False
            now = _utc_now()
            await conn.execute(
                "UPDATE memory_record SET lifecycle='withdrawn', updated_at=? WHERE id=?",
                (now, record_id),
            )
            await conn.execute(
                "INSERT INTO memory_tombstone (record_id, workspace_id, revision, "
                "withdrawn_at, actor, provenance) VALUES (?,?,?,?,?,?)",
                (
                    record_id,
                    row["workspace_id"],
                    expected_revision,
                    now,
                    actor,
                    json.dumps(provenance, separators=(",", ":")),
                ),
            )
            await conn.execute("DELETE FROM memory_fts WHERE record_id = ?", (record_id,))
            await conn.execute("DELETE FROM memory_identifier WHERE record_id = ?", (record_id,))
            await conn.execute(
                "INSERT OR IGNORE INTO memory_projection_event "
                "(record_id, revision, operation, destination, state, created_at) "
                "VALUES (?,?,'cleanup',?,'pending',?)",
                (record_id, expected_revision + 1, destination_for(row["workspace_id"]), now),
            )
        return True

    # --------------------------------------------------------------- sources

    async def register_source(self, source: dict[str, Any]) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                "INSERT INTO memory_source (id, workspace_id, owner_id, visibility, root_path, "
                "public_ref, origin, include_paths, tracked_digest, cursor, status, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    source["id"],
                    source["workspace_id"],
                    source["owner_id"],
                    source["visibility"],
                    source["root_path"],
                    source["public_ref"],
                    source["origin"],
                    json.dumps(source["include_paths"]),
                    None,
                    None,
                    "active",
                    source["created_at"],
                    source["updated_at"],
                ),
            )

    async def get_source(self, source_id: str) -> dict[str, Any]:
        await self.initialize()
        async with self.connection.execute(
            "SELECT * FROM memory_source WHERE id = ?", (source_id,)
        ) as cursor:
            row = await cursor.fetchone()
        data = _as_dict(row)
        if "include_paths" in data and isinstance(data["include_paths"], str):
            data["include_paths"] = json.loads(data["include_paths"])
        return data

    async def list_sources(self, workspace_id: str) -> list[dict[str, Any]]:
        await self.initialize()
        async with self.connection.execute(
            "SELECT id, public_ref, visibility, origin, status, cursor FROM memory_source "
            "WHERE workspace_id = ? ORDER BY id",
            (workspace_id,),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]

    async def set_source_cursor(self, source_id: str, digest: str, cursor: str) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                "UPDATE memory_source SET tracked_digest=?, cursor=?, updated_at=? WHERE id=?",
                (digest, cursor, _utc_now(), source_id),
            )

    # ------------------------------------------------------------ projection

    async def pending_events(self, limit: int) -> list[dict[str, Any]]:
        await self.initialize()
        async with self.connection.execute(
            "SELECT * FROM memory_projection_event WHERE state='pending' "
            "ORDER BY event_id ASC LIMIT ?",
            (limit,),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]

    async def mark_event(self, event_id: int, state: str, failure_code: str | None = None) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                "UPDATE memory_projection_event SET state=?, attempt=attempt+1, "
                "failure_code=? WHERE event_id=?",
                (state, failure_code, event_id),
            )

    async def projection_state(self, record_id: str) -> dict[str, Any]:
        await self.initialize()
        async with self.connection.execute(
            "SELECT * FROM memory_projection_state WHERE record_id = ?", (record_id,)
        ) as cursor:
            return dict(await cursor.fetchone() or {})

    async def set_projection_state(
        self, record_id: str, workspace_id: str, revision: int, digest: str, status: str
    ) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                "INSERT INTO memory_projection_state (record_id, workspace_id, revision, digest, "
                "status, updated_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(record_id) DO UPDATE SET workspace_id=excluded.workspace_id, "
                "revision=excluded.revision, digest=excluded.digest, status=excluded.status, "
                "updated_at=excluded.updated_at",
                (record_id, workspace_id, revision, digest, status, _utc_now()),
            )

    # ----------------------------------------------------------- idempotency

    async def idempotency_get(
        self, workspace_id: str, principal_id: str, operation: str, request_id: str
    ) -> tuple[str, dict[str, Any]] | None:
        await self.initialize()
        async with self.connection.execute(
            "SELECT payload_hash, result_json FROM memory_idempotency WHERE "
            "workspace_id=? AND principal_id=? AND operation=? AND request_id=?",
            (workspace_id, principal_id, operation, request_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return str(row["payload_hash"]), json.loads(row["result_json"])

    async def idempotency_put(
        self,
        workspace_id: str,
        principal_id: str,
        operation: str,
        request_id: str,
        payload_hash: str,
        result: dict[str, Any],
    ) -> None:
        async with self.transaction() as conn:
            await conn.execute(
                "INSERT INTO memory_idempotency (workspace_id, principal_id, operation, "
                "request_id, payload_hash, result_json, created_at) VALUES (?,?,?,?,?,?,?)",
                (
                    workspace_id,
                    principal_id,
                    operation,
                    request_id,
                    payload_hash,
                    json.dumps(result, separators=(",", ":"), sort_keys=True),
                    _utc_now(),
                ),
            )

    # --------------------------------------------------------------- health

    async def health_counts(self) -> dict[str, Any]:
        await self.initialize()
        counts: dict[str, Any] = {"watermark": 0, "queue_age": 0.0, "conflicts": 0, "sources": 0}
        async with self.connection.execute(
            "SELECT MAX(event_id) AS watermark, "
            "SUM(CASE WHEN state = 'conflict' THEN 1 ELSE 0 END) AS conflicts "
            "FROM memory_projection_event"
        ) as cursor:
            row = await cursor.fetchone()
        counts["watermark"] = int(row["watermark"] or 0) if row is not None else 0
        counts["conflicts"] = int(row["conflicts"] or 0) if row is not None else 0
        async with self.connection.execute(
            "SELECT MIN(created_at) AS oldest FROM memory_projection_event WHERE state='pending'"
        ) as cursor:
            row = await cursor.fetchone()
        oldest = row["oldest"] if row is not None else None
        if isinstance(oldest, str):
            try:
                stamp = datetime.fromisoformat(oldest)
                counts["queue_age"] = max(0.0, (datetime.now(UTC) - stamp).total_seconds())
            except ValueError:
                counts["queue_age"] = 0.0
        async with self.connection.execute(
            "SELECT COUNT(*) AS n FROM memory_source WHERE status='active'"
        ) as cursor:
            row = await cursor.fetchone()
        counts["sources"] = int(row["n"] or 0) if row is not None else 0
        return counts


def destination_for(workspace_id: str) -> str:
    """Stable projection destination identifier (never an absolute path)."""

    return f"markdown://workspaces/{workspace_id}/records"


__all__ = ["SCHEMA_VERSION", "MemoryStore", "destination_for"]

"""Immutable audit log backed by SQLite (async via ``aiosqlite``).

Every agent action that touches a target must be recorded here. The log is
write-once: entries are ``frozen`` Pydantic models, the storage layer only
ever issues ``INSERT`` statements, and ``entry_id`` is the PRIMARY KEY — there
is no update or delete path in this module by design.

The schema mirrors :class:`AuditEntry` exactly so the database is the
system of record even when application code changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

import aiosqlite
import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.kernel.identity import utcnow
from agency.kernel.policies import ActionClass


class AuditEntry(BaseModel):
    """A single, immutable audit record.

    ``entry_id`` is generated at creation and impossible to mutate afterwards
    (``frozen=True``). This does not make the SQLite file tamper-evident.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=utcnow)
    agent: str | None = Field(default=None, description="Agent id that performed the action.")
    task: str | None = Field(default=None, description="Task id the action belongs to.")
    target: str | None = Field(default=None, description="Scope or resource the action targeted.")
    authorization: str | None = Field(
        default=None,
        description="Match of the decision, e.g. 'granted' / 'denied' / permission id.",
    )
    capability: str | None = Field(default=None, description="Capability exercised.")
    action: ActionClass | str | None = Field(default=None, description="Action class attempted.")
    result: str = Field(
        default="allowed", description="Outcome, e.g. 'allowed', 'denied', 'failed'."
    )
    evidence: dict[str, Any] | None = Field(
        default=None, description="Supporting evidence payload."
    )
    model: str | None = Field(default=None, description="Model that proposed/executed the action.")
    model_version: str | None = Field(default=None)
    tool_version: str | None = Field(default=None)
    environment: dict[str, Any] | None = Field(default=None)

    def as_ts(self) -> str:
        """Return a stable ISO-8601 timestamp for storage."""
        ts = self.timestamp
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        return ts.isoformat()


class AuditFilter(BaseModel):
    """Query filter for :meth:`AuditLog.query`; all fields are optional."""

    agent: str | None = None
    task: str | None = None
    target: str | None = None
    action: str | None = None
    result: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    limit: int = Field(default=100, ge=1, le=10_000)
    offset: int = Field(default=0, ge=0)

    def _clauses(self) -> tuple[list[str], list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        if self.agent is not None:
            where.append("agent = ?")
            params.append(self.agent)
        if self.task is not None:
            where.append("task = ?")
            params.append(self.task)
        if self.target is not None:
            where.append("target = ?")
            params.append(self.target)
        if self.action is not None:
            where.append("action = ?")
            params.append(self.action)
        if self.result is not None:
            where.append("result = ?")
            params.append(self.result)
        if self.since is not None:
            where.append("timestamp >= ?")
            params.append(_iso(self.since))
        if self.until is not None:
            where.append("timestamp <= ?")
            params.append(_iso(self.until))
        return where, params


class AuditLog:
    """Append-only audit store.

    Usage
    -----
    .. code-block:: python

        log = AuditLog("audit.db")
        await log.initialize()
        await log.append(AuditEntry(agent="red-1", action="L2_CONTROLLED_TESTING", result="allowed"))
        rows = await log.query(AuditFilter(agent="red-1"))
        await log.close()
    """

    def __init__(
        self, db_path: str | Path, *, table: str = "audit_entries", _synchronous: str = "NORMAL"
    ) -> None:
        if _synchronous not in ("NORMAL", "FULL"):
            raise ValueError("invalid audit synchronous mode")
        self._db_path = Path(db_path)
        self._table = table
        self._synchronous = _synchronous
        self._conn: aiosqlite.Connection | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._log = structlog.get_logger(__name__)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def initialize(self) -> None:
        """Open the SQLite connection and create the schema if needed."""
        if self._conn is not None:
            return
        async with self._lifecycle_lock:
            if self._conn is not None:
                return
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = await aiosqlite.connect(self._db_path)
            try:
                # Concurrent first opens can briefly lock the WAL transition.
                for attempt in range(4):
                    try:
                        await conn.execute("PRAGMA journal_mode=WAL")
                        break
                    except aiosqlite.OperationalError as exc:
                        if attempt == 3 or "locked" not in str(exc).lower():
                            raise
                        await asyncio.sleep(0.05 * (2**attempt))
                await conn.execute(f"PRAGMA synchronous={self._synchronous}")
                await conn.execute(
                    f"""
                CREATE TABLE IF NOT EXISTS {self._table} (
                    entry_id       TEXT PRIMARY KEY,
                    timestamp      TEXT NOT NULL,
                    agent          TEXT,
                    task           TEXT,
                    target         TEXT,
                    authorization  TEXT,
                    capability     TEXT,
                    action         TEXT,
                    result         TEXT NOT NULL,
                    evidence       TEXT,
                    model          TEXT,
                    model_version  TEXT,
                    tool_version   TEXT,
                    environment    TEXT
                )
                """
                )
                await conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{self._table}_timestamp"
                    f" ON {self._table} (timestamp)"
                )
                await conn.commit()
            except BaseException:
                with contextlib.suppress(Exception):
                    await conn.close()
                raise
            self._conn = conn
            self._log.info("audit.ready", path=str(self._db_path))

    async def close(self) -> None:
        """Flush and close the underlying connection.

        Serialized with initialize; idempotent; a commit/close failure
        propagates without clearing the live connection (never a durable ack).
        """
        async with self._lifecycle_lock:
            if self._conn is None:
                return
            conn = self._conn
            await conn.commit()
            await conn.close()
            self._conn = None

    async def __aenter__(self) -> Self:
        await self.initialize()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # ------------------------------------------------------------------ #
    # Write path (append-only by construction)
    # ------------------------------------------------------------------ #

    async def append(self, entry: AuditEntry) -> str:
        """Record an entry; returns its ``entry_id``.

        Raises ``ValueError`` on duplicate ``entry_id`` (PK collision), which
        signals a tampering attempt against the chain.
        """
        conn = self._require_ready()
        sql = (
            f"INSERT INTO {self._table} "
            "(entry_id, timestamp, agent, task, target, authorization, capability, "
            " action, result, evidence, model, model_version, tool_version, environment) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        row = (
            entry.entry_id,
            entry.as_ts(),
            entry.agent,
            entry.task,
            entry.target,
            entry.authorization,
            entry.capability,
            _enum_value(entry.action),
            entry.result,
            _json(entry.evidence),
            entry.model,
            entry.model_version,
            entry.tool_version,
            _json(entry.environment),
        )
        try:
            await conn.execute(sql, row)
            await conn.commit()
        except aiosqlite.IntegrityError as exc:
            if "entry_id" in str(exc):
                raise ValueError(
                    f"duplicate audit entry_id {entry.entry_id!r} — chain tampering?"
                ) from exc
            raise
        self._log.info(
            "audit.append",
            entry_id=entry.entry_id,
            agent=entry.agent,
            action=_enum_value(entry.action),
            result=entry.result,
        )
        return entry.entry_id

    # ------------------------------------------------------------------ #
    # Read path
    # ------------------------------------------------------------------ #

    async def query(self, filters: AuditFilter | None = None) -> list[AuditEntry]:
        """Fetch entries matching optional filters, newest first."""
        conn = self._require_ready()
        filters = filters or AuditFilter()
        where, params = filters._clauses()
        sql = f"SELECT * FROM {self._table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY timestamp DESC LIMIT ? OFFSET ?"
        params += [filters.limit, filters.offset]
        cursor = await conn.execute(sql, params)
        rows = await cursor.fetchall()
        return [self._row_to_entry(tuple(row)) for row in rows]

    async def count(self, filters: AuditFilter | None = None) -> int:
        """Return the number of entries matching optional filters."""
        conn = self._require_ready()
        filters = filters or AuditFilter()
        where, params = filters._clauses()
        sql = f"SELECT COUNT(*) FROM {self._table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        cursor = await conn.execute(sql, params)
        row = await cursor.fetchone()
        total = row[0] if row is not None else 0
        return int(total)

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _require_ready(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("AuditLog not initialized — call initialize() first")
        return self._conn

    def _row_to_entry(self, row: tuple[Any, ...]) -> AuditEntry:
        columns = [
            "entry_id",
            "timestamp",
            "agent",
            "task",
            "target",
            "authorization",
            "capability",
            "action",
            "result",
            "evidence",
            "model",
            "model_version",
            "tool_version",
            "environment",
        ]
        raw = dict(zip(columns, row))
        return AuditEntry(
            entry_id=raw["entry_id"],
            timestamp=datetime.fromisoformat(raw["timestamp"]),
            agent=raw["agent"],
            task=raw["task"],
            target=raw["target"],
            authorization=raw["authorization"],
            capability=raw["capability"],
            action=_parse_action(raw["action"]),
            result=raw["result"],
            evidence=_unjson(raw["evidence"]),
            model=raw["model"],
            model_version=raw["model_version"],
            tool_version=raw["tool_version"],
            environment=_unjson(raw["environment"]),
        )

    def __repr__(self) -> str:
        return f"AuditLog(path={str(self._db_path)!r})"


_PENDING_BETA_CALL = """SELECT 1 FROM audit_entries AS intent
               WHERE intent.result = 'pending'
                 AND json_extract(intent.evidence, '$.phase') = 'intent'
                 AND NOT EXISTS (
                   SELECT 1 FROM audit_entries AS outcome
                   WHERE json_extract(outcome.evidence, '$.phase') = 'outcome'
                     AND json_extract(outcome.evidence, '$.call_id') =
                         json_extract(intent.evidence, '$.call_id')
                 ) LIMIT 1"""


class BetaAuditLog(AuditLog):
    """Disk-backed beta audit with SQLite WAL + synchronous FULL commits.

    An acknowledged append means SQLite committed and the row can be read
    back. This is not tamper evidence or a guarantee against faulty hardware.
    Use a dedicated, protected file; ordinary AuditLog remains NORMAL.
    """

    def __init__(self, db_path: str | Path) -> None:
        path = str(db_path)
        if not path.strip() or path == ":memory:" or path.lower().startswith("file:"):
            raise ValueError("beta audit requires a concrete disk path")
        super().__init__(db_path, _synchronous="FULL")

    async def has_pending_calls(self) -> bool:
        """Detect beta intents with no matching outcome, including after restart."""
        conn = self._require_ready()
        cursor = await conn.execute(_PENDING_BETA_CALL)
        return await cursor.fetchone() is not None

    async def claim_intent(self, entry: AuditEntry) -> bool:
        """Atomically refuse pending work or commit a verified beta intent."""
        self._require_ready()
        if (
            entry.result != "pending"
            or not entry.evidence
            or entry.evidence.get("phase") != "intent"
        ):
            raise ValueError("claim requires a beta intent")
        await self._verify_beta_connection(self._require_ready())
        async with aiosqlite.connect(self._db_path) as conn:
            await conn.execute("PRAGMA synchronous=FULL")
            await self._verify_beta_connection(conn)
            await conn.execute("BEGIN IMMEDIATE")
            cursor = await conn.execute(_PENDING_BETA_CALL)
            if await cursor.fetchone() is not None:
                await conn.rollback()
                return False
            await self._insert_claimed_intent(conn, entry)
            cursor = await conn.execute(
                "SELECT result, evidence FROM audit_entries WHERE entry_id = ?", (entry.entry_id,)
            )
            if await cursor.fetchone() != (entry.result, _json(entry.evidence)):
                raise RuntimeError("beta audit intent was not acknowledged")
            return True

    @staticmethod
    async def _insert_claimed_intent(conn: aiosqlite.Connection, entry: AuditEntry) -> None:
        """Commit one intent inside the caller's immediate transaction."""
        await conn.execute(
            "INSERT INTO audit_entries "
            "(entry_id, timestamp, agent, task, target, authorization, capability, "
            " action, result, evidence, model, model_version, tool_version, environment) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.entry_id,
                entry.as_ts(),
                entry.agent,
                entry.task,
                entry.target,
                entry.authorization,
                entry.capability,
                _enum_value(entry.action),
                entry.result,
                _json(entry.evidence),
                entry.model,
                entry.model_version,
                entry.tool_version,
                _json(entry.environment),
            ),
        )
        await conn.commit()

    @staticmethod
    async def _verify_beta_connection(conn: aiosqlite.Connection) -> None:
        journal = await conn.execute("PRAGMA journal_mode")
        if await journal.fetchone() != ("wal",):
            raise RuntimeError("beta audit is not using WAL")
        sync = await conn.execute("PRAGMA synchronous")
        if await sync.fetchone() != (2,):
            raise RuntimeError("beta audit is not synchronous FULL")
        databases = await conn.execute("PRAGMA database_list")
        rows = await databases.fetchall()
        if not any(row[1] == "main" and row[2] for row in rows):
            raise RuntimeError("beta audit has no disk-backed main database")

    async def append_beta(self, entry: AuditEntry) -> str:
        """Commit exactly once; acknowledge only a readable FULL-sync row."""
        conn = self._require_ready()
        await self._verify_beta_connection(conn)
        entry_id = await super().append(entry)
        cursor = await conn.execute(
            "SELECT result, evidence FROM audit_entries WHERE entry_id = ?", (entry_id,)
        )
        row = await cursor.fetchone()
        if not self.is_acknowledged(entry, entry_id, row):
            raise RuntimeError("beta audit append was not acknowledged")
        return entry_id

    @staticmethod
    def is_acknowledged(
        entry: AuditEntry, acknowledgement: str, row: Any
    ) -> bool:
        """One shared definition of a durable, readable beta acknowledgement."""
        return acknowledgement == entry.entry_id and row == (entry.result, _json(entry.evidence))

    async def append_verified(self, entry: AuditEntry) -> bool:
        """Append and return whether a durable acknowledgement was read back."""
        try:
            await self.append_beta(entry)
        except Exception:  # noqa: BLE001 - callers decide how to fail closed
            return False
        return True


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True, default=str)


def _unjson(value: str | None) -> Any:
    return None if value is None else json.loads(value)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()


def _enum_value(value: Any) -> Any:
    if isinstance(value, ActionClass):
        return value.value
    return value


def _parse_action(value: str | None) -> ActionClass | str | None:
    if value is None:
        return None
    try:
        return ActionClass(value)
    except ValueError:
        return value

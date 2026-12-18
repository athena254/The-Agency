"""SQLite-backed persistence for IDE sessions, turns and bounded output events.

The store is the durable truth for session identity, generation fencing and
the event log. It follows the pilot's single-writer SQLite posture (one
connection per process, serialized by a re-entrant lock, ``with conn``
transactions) the same way ``WorkspaceStore`` does.

Generation fencing is enforced inside the same transaction as the write:

* :meth:`IdeStore.append_event` refuses output from any generation other
  than the session's current one.
* :meth:`IdeStore.settle_turn` refuses to settle a turn unless both the
  turn and the session are still at the turn's admission generation.

The event log is size capped: after an append that pushes a session past
``max_events`` the oldest events are pruned down to ``retained_events`` and
a watermark records the highest pruned sequence, so a reconnect from a
stale cursor gets a bounded, explicitly truncated page instead of silent
data loss.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: A single output event payload is bounded (raw terminal history is kept
#: scoped and short-lived; the store is not a terminal transcript archive).
MAX_EVENT_BYTES = 16 * 1024

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ide_sessions (
    id                  TEXT PRIMARY KEY,
    owner_id            TEXT NOT NULL,
    workspace_id        TEXT NOT NULL,
    repository_id       TEXT NOT NULL,
    repository_root     TEXT NOT NULL,
    base_ref            TEXT NOT NULL,
    base_commit         TEXT NOT NULL,
    worktree_ref        TEXT NOT NULL,
    profile_id          TEXT NOT NULL,
    executor            TEXT NOT NULL,
    connection          TEXT NOT NULL,
    interaction         TEXT NOT NULL,
    evidence            TEXT NOT NULL,
    profile_revision    INTEGER NOT NULL,
    adapter             TEXT NOT NULL,
    adapter_version     TEXT NOT NULL,
    provider_session_id TEXT NOT NULL,
    generation          INTEGER NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ide_sessions_scope
    ON ide_sessions(owner_id, workspace_id, created_at);
CREATE TABLE IF NOT EXISTS ide_requests (
    scope_key      TEXT NOT NULL,
    operation      TEXT NOT NULL,
    request_id     TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    result_json    TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (scope_key, operation, request_id)
);
CREATE TABLE IF NOT EXISTS ide_turns (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    request_id      TEXT NOT NULL,
    payload_digest  TEXT NOT NULL,
    generation      INTEGER NOT NULL,
    state           TEXT NOT NULL,
    outcome         TEXT NOT NULL,
    terminal_reason TEXT NOT NULL,
    evidence_ref    TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    settled_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ide_turns_one_running
    ON ide_turns(session_id) WHERE state = 'running';
CREATE TABLE IF NOT EXISTS ide_events (
    session_id   TEXT NOT NULL,
    generation   INTEGER NOT NULL,
    seq          INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS ide_event_watermarks (
    session_id     TEXT PRIMARY KEY,
    pruned_through INTEGER NOT NULL
);
"""

_SESSION_COLUMNS = (
    "id",
    "owner_id",
    "workspace_id",
    "repository_id",
    "repository_root",
    "base_ref",
    "base_commit",
    "worktree_ref",
    "profile_id",
    "executor",
    "connection",
    "interaction",
    "evidence",
    "profile_revision",
    "adapter",
    "adapter_version",
    "provider_session_id",
    "generation",
    "created_at",
    "updated_at",
)
_UPDATABLE_SESSION_COLUMNS = frozenset(
    {
        "connection",
        "interaction",
        "evidence",
        "profile_revision",
        "adapter",
        "adapter_version",
        "provider_session_id",
        "worktree_ref",
        "base_commit",
    }
)
_TURN_COLUMNS = (
    "id",
    "session_id",
    "request_id",
    "payload_digest",
    "generation",
    "state",
    "outcome",
    "terminal_reason",
    "evidence_ref",
    "created_at",
    "settled_at",
)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


@dataclass(frozen=True)
class SessionRecord:
    """One IDE session: identity, scope, worktree binding and generation."""

    id: str
    owner_id: str
    workspace_id: str
    repository_id: str
    repository_root: str
    base_ref: str
    base_commit: str
    worktree_ref: str
    profile_id: str
    executor: str
    connection: str
    interaction: str
    evidence: str
    profile_revision: int
    adapter: str
    adapter_version: str
    provider_session_id: str
    generation: int
    created_at: str
    updated_at: str

    def view(self) -> dict[str, Any]:
        """Owner-facing projection; no credentials exist in this record."""
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "repository_id": self.repository_id,
            "base_ref": self.base_ref,
            "base_commit": self.base_commit,
            "worktree_ref": self.worktree_ref,
            "profile_id": self.profile_id,
            "executor": self.executor,
            "connection": self.connection,
            "interaction": self.interaction,
            "evidence": self.evidence,
            "profile_revision": self.profile_revision,
            "adapter": self.adapter,
            "adapter_version": self.adapter_version,
            "provider_session_id": self.provider_session_id,
            "generation": self.generation,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class TurnRecord:
    id: str
    session_id: str
    request_id: str
    payload_digest: str
    generation: int
    state: str
    outcome: str
    terminal_reason: str
    evidence_ref: str
    created_at: str
    settled_at: str

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "generation": self.generation,
            "state": self.state,
            "outcome": self.outcome,
            "terminal_reason": self.terminal_reason,
            "evidence_ref": self.evidence_ref,
            "created_at": self.created_at,
            "settled_at": self.settled_at,
        }


@dataclass(frozen=True)
class EventRecord:
    session_id: str
    generation: int
    seq: int
    kind: str
    payload: dict[str, Any]
    created_at: str

    def view(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "generation": self.generation,
            "kind": self.kind,
            "payload": self.payload,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class EventPage:
    """A bounded reconnect window; ``truncated`` means older events are gone."""

    events: tuple[EventRecord, ...]
    next_after: int
    truncated: bool


@dataclass(frozen=True)
class RequestReplay:
    """The stored result of an earlier request with the same key."""

    operation: str
    request_id: str
    payload_digest: str
    result: dict[str, Any]


def _session_from_row(row: sqlite3.Row) -> SessionRecord:
    return SessionRecord(**{column: row[column] for column in _SESSION_COLUMNS})


def _turn_from_row(row: sqlite3.Row) -> TurnRecord:
    return TurnRecord(**{column: row[column] for column in _TURN_COLUMNS})


def _insert_sql(table: str, columns: tuple[str, ...]) -> str:
    placeholders = ", ".join("?" for _ in columns)
    return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"


class IdeStore:
    """Durable session/turn/event store over one SQLite connection."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        max_events: int = 1000,
        retained_events: int = 500,
    ) -> None:
        if max_events < 1 or retained_events < 1:
            raise ValueError("event log bounds must be positive")
        self.lock = threading.RLock()
        self._max_events = max_events
        self._retained_events = min(retained_events, max_events)
        path = Path(db_path)
        if str(path) != ":memory:":
            if not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(path)
        self._conn: sqlite3.Connection | None = sqlite3.connect(
            self._db_path, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        with self.lock, self._conn:
            self._conn.executescript(_SCHEMA)

    @property
    def db_path(self) -> str:
        return self._db_path

    def close(self) -> None:
        """Close the SQLite connection. Safe to call more than once."""
        with self.lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("IDE store is closed")
        return self._conn

    # ------------------------------------------------------------------ #
    # Sessions
    # ------------------------------------------------------------------ #

    def create_session(self, record: SessionRecord) -> None:
        with self.lock, self._connection() as conn:
            conn.execute(
                _insert_sql("ide_sessions", _SESSION_COLUMNS), self._session_values(record)
            )

    @staticmethod
    def _session_values(record: SessionRecord) -> tuple[Any, ...]:
        return tuple(getattr(record, column) for column in _SESSION_COLUMNS)

    def get_session(self, session_id: str) -> SessionRecord | None:
        with self.lock:
            row = (
                self._connection()
                .execute("SELECT * FROM ide_sessions WHERE id = ?", (session_id,))
                .fetchone()
            )
        return _session_from_row(row) if row is not None else None

    def list_sessions(self, owner_id: str, workspace_id: str) -> list[SessionRecord]:
        with self.lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM ide_sessions WHERE owner_id = ? AND workspace_id = ?"
                    " ORDER BY created_at DESC, id DESC",
                    (owner_id, workspace_id),
                )
                .fetchall()
            )
        return [_session_from_row(row) for row in rows]

    def update_session(self, session_id: str, **fields: Any) -> SessionRecord:
        unknown = set(fields) - _UPDATABLE_SESSION_COLUMNS
        if unknown:
            raise ValueError(f"cannot update session fields: {sorted(unknown)}")
        assignments = [f"{name} = ?" for name in fields]
        assignments.append("updated_at = ?")
        params: list[Any] = [*fields.values(), now_iso(), session_id]
        with self.lock, self._connection() as conn:
            cursor = conn.execute(
                f"UPDATE ide_sessions SET {', '.join(assignments)} WHERE id = ?", params
            )
            if cursor.rowcount != 1:
                raise KeyError(session_id)
        record = self.get_session(session_id)
        assert record is not None
        return record

    def bump_generation(
        self,
        session_id: str,
        *,
        connection: str | None = None,
        interaction: str | None = None,
    ) -> SessionRecord:
        """Rotate the session generation; the previous one can no longer write."""
        assignments = ["generation = generation + 1", "updated_at = ?"]
        params: list[Any] = [now_iso()]
        if connection is not None:
            assignments.append("connection = ?")
            params.append(connection)
        if interaction is not None:
            assignments.append("interaction = ?")
            params.append(interaction)
        params.append(session_id)
        with self.lock, self._connection() as conn:
            cursor = conn.execute(
                f"UPDATE ide_sessions SET {', '.join(assignments)} WHERE id = ?", params
            )
            if cursor.rowcount != 1:
                raise KeyError(session_id)
        record = self.get_session(session_id)
        assert record is not None
        return record

    # ------------------------------------------------------------------ #
    # Request dedupe (scope + request id + payload digest)
    # ------------------------------------------------------------------ #

    def find_request(self, scope_key: str, operation: str, request_id: str) -> RequestReplay | None:
        with self.lock:
            row = (
                self._connection()
                .execute(
                    "SELECT payload_digest, result_json FROM ide_requests"
                    " WHERE scope_key = ? AND operation = ? AND request_id = ?",
                    (scope_key, operation, request_id),
                )
                .fetchone()
            )
        if row is None:
            return None
        return RequestReplay(
            operation=operation,
            request_id=request_id,
            payload_digest=row["payload_digest"],
            result=json.loads(row["result_json"]),
        )

    def remember_request(
        self,
        scope_key: str,
        operation: str,
        request_id: str,
        payload_digest: str,
        result: dict[str, Any],
    ) -> None:
        with self.lock, self._connection() as conn:
            conn.execute(
                "INSERT INTO ide_requests"
                " (scope_key, operation, request_id, payload_digest, result_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    scope_key,
                    operation,
                    request_id,
                    payload_digest,
                    json.dumps(result, sort_keys=True),
                    now_iso(),
                ),
            )

    # ------------------------------------------------------------------ #
    # Turns
    # ------------------------------------------------------------------ #

    def add_turn(self, turn: TurnRecord) -> None:
        """Insert a running turn; the partial unique index enforces one per session."""
        with self.lock, self._connection() as conn:
            conn.execute(_insert_sql("ide_turns", _TURN_COLUMNS), self._turn_values(turn))

    @staticmethod
    def _turn_values(turn: TurnRecord) -> tuple[Any, ...]:
        return tuple(getattr(turn, column) for column in _TURN_COLUMNS)

    def get_turn(self, turn_id: str) -> TurnRecord | None:
        with self.lock:
            row = (
                self._connection()
                .execute("SELECT * FROM ide_turns WHERE id = ?", (turn_id,))
                .fetchone()
            )
        return _turn_from_row(row) if row is not None else None

    def settle_turn(
        self,
        turn_id: str,
        generation: int,
        outcome: str,
        terminal_reason: str = "",
        evidence_ref: str = "",
    ) -> bool:
        """Settle a running turn only from the session's current generation.

        The caller must present the generation that is current *now*: a
        worker left over from a stopped generation is refused, while the
        supervisor acting at the post-stop generation may settle (as
        interrupted) a turn that was admitted before the rotation. ``False``
        means nothing changed.
        """
        with self.lock, self._connection() as conn:
            row = conn.execute(
                "SELECT session_id, state FROM ide_turns WHERE id = ?", (turn_id,)
            ).fetchone()
            if row is None:
                raise KeyError(turn_id)
            session = conn.execute(
                "SELECT generation FROM ide_sessions WHERE id = ?", (row["session_id"],)
            ).fetchone()
            if session is None or int(session["generation"]) != generation:
                return False
            cursor = conn.execute(
                "UPDATE ide_turns SET state = 'settled', outcome = ?, terminal_reason = ?,"
                " evidence_ref = ?, settled_at = ? WHERE id = ? AND state = 'running'",
                (outcome, terminal_reason, evidence_ref, now_iso(), turn_id),
            )
            return cursor.rowcount == 1

    # ------------------------------------------------------------------ #
    # Output events (generation-fenced, monotonic, bounded)
    # ------------------------------------------------------------------ #

    def append_event(
        self, session_id: str, generation: int, kind: str, payload: dict[str, Any]
    ) -> int | None:
        """Append one output event; ``None`` when the generation is stale."""
        if not isinstance(payload, dict) or not isinstance(kind, str) or not kind:
            raise ValueError("event kind and object payload are required")
        encoded = json.dumps(payload, sort_keys=True)
        if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
            raise ValueError("event payload exceeds the store bound")
        with self.lock, self._connection() as conn:
            row = conn.execute(
                "SELECT generation FROM ide_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                raise KeyError(session_id)
            if int(row["generation"]) != generation:
                return None
            seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM ide_events WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO ide_events"
                " (session_id, generation, seq, kind, payload_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, generation, seq, kind, encoded, now_iso()),
            )
            count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM ide_events WHERE session_id = ?", (session_id,)
                ).fetchone()[0]
            )
            if count > self._max_events:
                self._prune(session_id, self._retained_events)
            return seq

    def prune_events(self, session_id: str, keep: int) -> int:
        """Keep only the newest ``keep`` events; returns the pruned watermark."""
        with self.lock, self._connection():
            return self._prune(session_id, keep)

    def _prune(self, session_id: str, keep: int) -> int:
        # Caller holds the lock and an open transaction.
        conn = self._connection()
        row = conn.execute(
            "SELECT seq FROM ide_events WHERE session_id = ? ORDER BY seq DESC LIMIT 1 OFFSET ?",
            (session_id, keep),
        ).fetchone()
        if row is None:
            return 0
        cutoff = int(row["seq"])
        conn.execute(
            "DELETE FROM ide_events WHERE session_id = ? AND seq <= ?", (session_id, cutoff)
        )
        conn.execute(
            "INSERT INTO ide_event_watermarks (session_id, pruned_through) VALUES (?, ?)"
            " ON CONFLICT(session_id) DO UPDATE SET"
            " pruned_through = MAX(pruned_through, excluded.pruned_through)",
            (session_id, cutoff),
        )
        return cutoff

    def events_after(self, session_id: str, after: int, limit: int) -> EventPage:
        """Bounded reconnect window; ``truncated`` when ``after`` predates pruning."""
        with self.lock:
            watermark_row = (
                self._connection()
                .execute(
                    "SELECT pruned_through FROM ide_event_watermarks WHERE session_id = ?",
                    (session_id,),
                )
                .fetchone()
            )
            watermark = int(watermark_row["pruned_through"]) if watermark_row is not None else 0
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM ide_events WHERE session_id = ? AND seq > ?"
                    " ORDER BY seq LIMIT ?",
                    (session_id, after, limit),
                )
                .fetchall()
            )
        events = tuple(
            EventRecord(
                session_id=row["session_id"],
                generation=int(row["generation"]),
                seq=int(row["seq"]),
                kind=row["kind"],
                payload=json.loads(row["payload_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        )
        next_after = events[-1].seq if events else after
        return EventPage(events=events, next_after=next_after, truncated=after < watermark)


__all__ = [
    "MAX_EVENT_BYTES",
    "EventPage",
    "EventRecord",
    "IdeStore",
    "RequestReplay",
    "SessionRecord",
    "TurnRecord",
    "new_id",
    "now_iso",
]

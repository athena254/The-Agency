"""Durable, multi-user fair work queue with atomic cross-process limits and outbox.

Uses one isolated SQLite WAL database via ``run_sqlite_transaction``. Every
claim checks global, per-user, per-agent, provider-pool, budget, and Forge
sandbox limits inside the same ``BEGIN IMMEDIATE`` transaction while selecting
one eligible job per user per round-robin cycle (``last_served_seq``).
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agency.admission.models import PilotError
from agency.board_scope import WorkScope
from agency.prototype.board_store import connect_sqlite, run_sqlite_transaction

WORK_QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS wq_meta (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wq_users (
    partition       TEXT PRIMARY KEY,
    last_served_seq INTEGER NOT NULL DEFAULT 0,
    spent_budget    REAL NOT NULL DEFAULT 0.0
);
-- The status CHECK only applies to newly created databases: CREATE TABLE IF
-- NOT EXISTS leaves an existing wq_assignments table (and its rows) untouched.
CREATE TABLE IF NOT EXISTS wq_assignments (
    task_id                TEXT PRIMARY KEY,
    partition              TEXT NOT NULL,
    realm                  TEXT NOT NULL,
    workspace_id           TEXT NOT NULL,
    human_id               TEXT NOT NULL,
    thread_id              TEXT NOT NULL,
    work_id                TEXT NOT NULL,
    agent_id               TEXT NOT NULL,
    provider_pool          TEXT NOT NULL DEFAULT 'default',
    cost_reservation       REAL NOT NULL DEFAULT 0.0,
    requires_forge_sandbox INTEGER NOT NULL DEFAULT 0,
    dependencies_json      TEXT NOT NULL DEFAULT '[]',
    payload_json           TEXT NOT NULL DEFAULT '{}',
    priority               INTEGER NOT NULL DEFAULT 0,
    enqueue_seq            INTEGER NOT NULL,
    status                 TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','running','completed','failed','cancelled','uncertain')),
    lease_owner            TEXT,
    lease_gen              INTEGER NOT NULL DEFAULT 0,
    lease_expires_at       TEXT,
    backoff_until          TEXT,
    result_json            TEXT,
    error                  TEXT,
    attempts               INTEGER NOT NULL DEFAULT 0,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wq_pending_part
    ON wq_assignments (status, partition, priority DESC, enqueue_seq ASC, task_id ASC);
CREATE INDEX IF NOT EXISTS idx_wq_running_agent
    ON wq_assignments (status, agent_id);
CREATE INDEX IF NOT EXISTS idx_wq_running_pool
    ON wq_assignments (status, provider_pool);
CREATE INDEX IF NOT EXISTS idx_wq_work
    ON wq_assignments (partition, work_id);
CREATE TABLE IF NOT EXISTS wq_outbox (
    source       TEXT PRIMARY KEY,
    partition    TEXT NOT NULL,
    work_id      TEXT NOT NULL,
    task_id      TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    delivered_at TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wq_outbox_pending
    ON wq_outbox (delivered_at, created_at);
"""


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


# Closed sets for stored values. The schema CHECK only protects databases
# created after it existed; rows inherited from an older database (or written
# by direct SQL) can still hold anything, so every decode checks membership.
_ASSIGNMENT_STATUSES = frozenset(
    {"pending", "running", "completed", "failed", "cancelled", "uncertain"}
)
# Terminal states delivery may apply to a work binding: the settlement
# outcomes plus ``blocked`` when delivery authorization is revoked.
_OUTBOX_STATES = frozenset({"completed", "failed", "cancelled", "uncertain", "blocked"})


def _known_status(value: object) -> str:
    """Return a stored assignment status, failing closed on an unknown one."""
    status = str(value)
    if status not in _ASSIGNMENT_STATUSES:
        raise PilotError("store")
    return status


def _decode_outbox_payload(raw: object) -> dict[str, Any]:
    """Decode an outbox payload, rejecting any ``state`` the code cannot reason about.

    ``state`` is optional in the stored payload (delivery only needs it when it
    turns the payload into a binding decision), but when present it must be one
    of the known terminal states.
    """
    try:
        payload = json.loads(str(raw))
    except ValueError:
        raise PilotError("store") from None
    if not isinstance(payload, dict):
        raise PilotError("store")
    if "state" in payload and payload["state"] not in _OUTBOX_STATES:
        raise PilotError("store")
    return payload


@dataclass(frozen=True)
class QueueLimits:
    global_slots: int = 2
    per_user_slots: int = 2
    per_agent_slots: int = 1
    provider_slots: Mapping[str, int] = field(default_factory=dict)
    user_budget_limit: float | None = None
    forge_sandbox_slots: int = 1
    pending_per_user: int = 200
    pending_global: int = 5000
    aging_seconds: float = 60.0


@dataclass(frozen=True)
class WorkAssignment:
    task_id: str
    scope: WorkScope
    agent_id: str
    provider_pool: str = "default"
    cost_reservation: float = 0.0
    requires_forge_sandbox: bool = False
    dependencies: tuple[str, ...] = ()
    payload: Mapping[str, Any] = field(default_factory=dict)
    priority: int = 0


@dataclass(frozen=True)
class ClaimedAssignment:
    task_id: str
    scope: WorkScope
    agent_id: str
    provider_pool: str
    cost_reservation: float
    requires_forge_sandbox: bool
    dependencies: tuple[str, ...]
    payload: dict[str, Any]
    priority: int
    lease_owner: str
    lease_gen: int
    lease_expires_at: str
    attempts: int


def _row_to_claimed(row: sqlite3.Row) -> ClaimedAssignment:
    _known_status(row["status"])
    return ClaimedAssignment(
        task_id=str(row["task_id"]),
        scope=WorkScope(
            realm=str(row["realm"]),
            workspace_id=str(row["workspace_id"]),
            human_id=str(row["human_id"]),
            thread_id=str(row["thread_id"]),
            work_id=str(row["work_id"]),
        ),
        agent_id=str(row["agent_id"]),
        provider_pool=str(row["provider_pool"]),
        cost_reservation=float(row["cost_reservation"]),
        requires_forge_sandbox=bool(row["requires_forge_sandbox"]),
        dependencies=tuple(json.loads(str(row["dependencies_json"] or "[]"))),
        payload=json.loads(str(row["payload_json"] or "{}")),
        priority=int(row["priority"]),
        lease_owner=str(row["lease_owner"]),
        lease_gen=int(row["lease_gen"]),
        lease_expires_at=str(row["lease_expires_at"]),
        attempts=int(row["attempts"]),
    )


def _next_counter(conn: sqlite3.Connection, key: str) -> int:
    row = conn.execute("SELECT value FROM wq_meta WHERE key=?", (key,)).fetchone()
    nxt = (int(row["value"]) if row is not None else 0) + 1
    conn.execute(
        "INSERT INTO wq_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, nxt),
    )
    return nxt


class WorkQueue:
    """Atomic, multi-process fair queue over SQLite WAL."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        limits: QueueLimits | None = None,
        lease_seconds: int = 300,
    ) -> None:
        raw = str(db_path)
        if not raw.strip() or raw == ":memory:":
            raise PilotError("invalid_request")
        self._db_path = raw
        self._limits = limits or QueueLimits()
        self._lease_seconds = max(1, int(lease_seconds))

    @property
    def db_path(self) -> str:
        return self._db_path

    @property
    def limits(self) -> QueueLimits:
        return self._limits

    def initialize(self) -> None:
        conn = connect_sqlite(self._db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(WORK_QUEUE_SCHEMA)
        except sqlite3.Error:
            raise PilotError("store") from None
        finally:
            conn.close()

    def _enqueue_in_tx(self, conn: sqlite3.Connection, item: WorkAssignment, now_iso: str) -> bool:
        if not math.isfinite(item.cost_reservation) or item.cost_reservation < 0:
            raise PilotError("invalid_request")
        existing = conn.execute(
            "SELECT 1 FROM wq_assignments WHERE task_id=?", (item.task_id,)
        ).fetchone()
        if existing is not None:
            return False
        part = item.scope.partition
        g_pending = int(
            conn.execute("SELECT COUNT(*) FROM wq_assignments WHERE status='pending'").fetchone()[0]
        )
        if g_pending >= self._limits.pending_global:
            raise PilotError("quota")
        u_pending = int(
            conn.execute(
                "SELECT COUNT(*) FROM wq_assignments WHERE status='pending' AND partition=?",
                (part,),
            ).fetchone()[0]
        )
        if u_pending >= self._limits.pending_per_user:
            raise PilotError("quota")
        seq = _next_counter(conn, "enqueue_seq")
        conn.execute(
            "INSERT INTO wq_assignments ("
            "task_id, partition, realm, workspace_id, human_id, thread_id, work_id, "
            "agent_id, provider_pool, cost_reservation, requires_forge_sandbox, "
            "dependencies_json, payload_json, priority, enqueue_seq, status, "
            "lease_owner, lease_gen, lease_expires_at, backoff_until, result_json, "
            "error, attempts, created_at, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',NULL,0,NULL,NULL,NULL,NULL,0,?,?)",
            (
                item.task_id,
                part,
                item.scope.realm,
                item.scope.workspace_id,
                item.scope.human_id,
                item.scope.thread_id,
                item.scope.work_id,
                item.agent_id,
                item.provider_pool,
                float(item.cost_reservation),
                1 if item.requires_forge_sandbox else 0,
                json.dumps(list(item.dependencies)),
                json.dumps(dict(item.payload), sort_keys=True),
                int(item.priority),
                seq,
                now_iso,
                now_iso,
            ),
        )
        return True

    def enqueue(self, item: WorkAssignment) -> bool:
        now_iso = _iso(_now())
        return run_sqlite_transaction(
            self._db_path, lambda c: self._enqueue_in_tx(c, item, now_iso)
        )

    def enqueue_many(self, items: Sequence[WorkAssignment]) -> int:
        now_iso = _iso(_now())

        def work(conn: sqlite3.Connection) -> int:
            added = 0
            for item in items:
                if self._enqueue_in_tx(conn, item, now_iso):
                    added += 1
            return added

        return run_sqlite_transaction(self._db_path, work)

    def claim_next(
        self,
        *,
        worker_id: str,
        before_select: Callable[[sqlite3.Connection], object] | None = None,
    ) -> ClaimedAssignment | None:
        """Atomically select and lease one eligible task using per-user round-robin.

        ``before_select`` runs inside the same claim transaction so a caller can
        retire expired work before any candidate is leased.
        """
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise PilotError("unauthorized")
        limits = self._limits
        now = _now()
        now_iso = _iso(now)
        expires_iso = _iso(now + timedelta(seconds=self._lease_seconds))

        def work(conn: sqlite3.Connection) -> ClaimedAssignment | None:
            if before_select is not None:
                before_select(conn)
            running_global = int(
                conn.execute(
                    "SELECT COUNT(*) FROM wq_assignments WHERE status='running'"
                ).fetchone()[0]
            )
            if running_global >= limits.global_slots:
                return None

            # Snapshot active counts once inside the transaction.
            running_by_user: dict[str, int] = {}
            running_by_agent: dict[str, int] = {}
            running_by_pool: dict[str, int] = {}
            running_forge = 0
            for r in conn.execute(
                "SELECT partition, agent_id, provider_pool, requires_forge_sandbox "
                "FROM wq_assignments WHERE status='running'"
            ).fetchall():
                p = str(r["partition"])
                running_by_user[p] = running_by_user.get(p, 0) + 1
                a = str(r["agent_id"])
                running_by_agent[a] = running_by_agent.get(a, 0) + 1
                pool = str(r["provider_pool"])
                running_by_pool[pool] = running_by_pool.get(pool, 0) + 1
                if r["requires_forge_sandbox"]:
                    running_forge += 1

            # Committed budget spans every non-terminal assignment: a pending
            # retry (for example in backoff) still holds its reservation until
            # it settles. Settled rows are terminal and already charged to
            # ``spent_budget``, so they are not counted twice.
            reserved_by_user: dict[str, float] = {}
            for r in conn.execute(
                "SELECT partition, cost_reservation FROM wq_assignments "
                "WHERE status IN ('pending', 'running')"
            ).fetchall():
                p = str(r["partition"])
                reserved_by_user[p] = reserved_by_user.get(p, 0.0) + float(r["cost_reservation"])

            # Users with pending work ordered by last_served_seq ASC (round-robin).
            user_rows = conn.execute(
                "SELECT a.partition, COALESCE(u.last_served_seq, 0) AS lss, "
                "COALESCE(u.spent_budget, 0.0) AS spent, MIN(a.enqueue_seq) AS first_seq "
                "FROM wq_assignments a LEFT JOIN wq_users u ON u.partition = a.partition "
                "WHERE a.status='pending' AND (a.backoff_until IS NULL OR a.backoff_until <= ?) "
                "GROUP BY a.partition "
                "ORDER BY lss ASC, first_seq ASC",
                (now_iso,),
            ).fetchall()

            for urow in user_rows:
                part = str(urow["partition"])
                if running_by_user.get(part, 0) >= limits.per_user_slots:
                    continue
                spent = float(urow["spent"]) + reserved_by_user.get(part, 0.0)

                candidates = conn.execute(
                    "SELECT * FROM wq_assignments "
                    "WHERE status='pending' AND partition=? "
                    "AND (backoff_until IS NULL OR backoff_until <= ?) "
                    "ORDER BY priority + CAST((julianday(?) - julianday(created_at))*86400/? AS INTEGER) DESC, enqueue_seq, task_id",
                    (part, now_iso, now_iso, max(1, limits.aging_seconds)),
                )
                for row in candidates:
                    agent_id = str(row["agent_id"])
                    if running_by_agent.get(agent_id, 0) >= limits.per_agent_slots:
                        continue
                    pool = str(row["provider_pool"])
                    pool_cap = limits.provider_slots.get(pool)
                    if pool_cap is not None and running_by_pool.get(pool, 0) >= pool_cap:
                        continue
                    if (
                        row["requires_forge_sandbox"]
                        and running_forge >= limits.forge_sandbox_slots
                    ):
                        continue
                    # ``spent`` already includes this candidate's own
                    # reservation, so compare the committed total directly.
                    if limits.user_budget_limit is not None and spent > limits.user_budget_limit:
                        continue

                    serve_seq = _next_counter(conn, "serve_seq")
                    new_gen = int(row["lease_gen"]) + 1
                    new_attempts = int(row["attempts"]) + 1
                    conn.execute(
                        "UPDATE wq_assignments SET status='running', lease_owner=?, lease_gen=?, "
                        "lease_expires_at=?, attempts=?, updated_at=? WHERE task_id=?",
                        (
                            worker_id,
                            new_gen,
                            expires_iso,
                            new_attempts,
                            now_iso,
                            str(row["task_id"]),
                        ),
                    )
                    conn.execute(
                        "INSERT INTO wq_users(partition, last_served_seq, spent_budget) VALUES (?, ?, 0.0) "
                        "ON CONFLICT(partition) DO UPDATE SET last_served_seq=excluded.last_served_seq",
                        (part, serve_seq),
                    )
                    updated = conn.execute(
                        "SELECT * FROM wq_assignments WHERE task_id=?", (str(row["task_id"]),)
                    ).fetchone()
                    assert updated is not None
                    return _row_to_claimed(updated)
            return None

        return run_sqlite_transaction(self._db_path, work)

    def complete_fenced(
        self,
        *,
        task_id: str,
        lease_owner: str,
        lease_gen: int,
        status: str = "completed",
        result: Mapping[str, Any] | None = None,
        error: str | None = None,
        connection: sqlite3.Connection | None = None,
        outbox_source: str | None = None,
        outbox_payload: Mapping[str, Any] | None = None,
    ) -> bool:
        """Atomically settle a task under its exact lease and append outbox row.

        The cost reservation is charged to the partition's ``spent_budget``
        exactly once at terminal settlement for ``completed``, ``failed`` and
        ``uncertain`` outcomes: provider cost is incurred whatever the reported
        outcome, so failed or uncertain work must not be invisible to
        ``user_budget_limit``. ``cancelled`` is an explicit release and charges
        nothing. A requeued task keeps its reservation counted against the user
        budget while pending and is charged when the retry finally settles. A
        replay of an already-settled lease is a no-op and never charges twice.
        """
        if status not in {"completed", "failed", "cancelled", "uncertain"}:
            raise PilotError("invalid_request")
        now_iso = _iso(_now())

        def work(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT partition, work_id, cost_reservation, status, lease_owner, lease_gen, lease_expires_at "
                "FROM wq_assignments WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is None:
                return False
            # An unknown stored status is neither running nor safely terminal.
            stored_status = _known_status(row["status"])
            if (
                stored_status != "running"
                or str(row["lease_owner"]) != lease_owner
                or int(row["lease_gen"]) != lease_gen
                or row["lease_expires_at"] <= _iso(_now())
            ):
                return False

            conn.execute(
                "UPDATE wq_assignments SET status=?, result_json=?, error=?, lease_expires_at=NULL, updated_at=? "
                "WHERE task_id=? AND status='running' AND lease_owner=? AND lease_gen=?",
                (
                    status,
                    json.dumps(dict(result), sort_keys=True) if result is not None else None,
                    error,
                    now_iso,
                    task_id,
                    lease_owner,
                    lease_gen,
                ),
            )
            if status in {"completed", "failed", "uncertain"}:
                cost = float(row["cost_reservation"])
                if cost > 0:
                    conn.execute(
                        "INSERT INTO wq_users(partition, last_served_seq, spent_budget) VALUES (?, 0, ?) "
                        "ON CONFLICT(partition) DO UPDATE SET spent_budget = spent_budget + excluded.spent_budget",
                        (str(row["partition"]), cost),
                    )
            if outbox_source is not None and outbox_payload is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO wq_outbox(source, partition, work_id, task_id, payload_json, delivered_at, created_at) "
                    "VALUES (?,?,?,?,?,NULL,?)",
                    (
                        outbox_source,
                        str(row["partition"]),
                        str(row["work_id"]),
                        task_id,
                        json.dumps(dict(outbox_payload), sort_keys=True),
                        now_iso,
                    ),
                )
            return True

        return (
            work(connection)
            if connection is not None
            else run_sqlite_transaction(self._db_path, work)
        )

    def requeue_with_backoff(
        self,
        *,
        task_id: str,
        lease_owner: str,
        lease_gen: int,
        delay_seconds: float,
        use_fallback: int | None = None,
        page_issue: str | None = None,
        research_cache: dict[str, str] | None = None,
    ) -> bool:
        """Release the slot and persist retry instructions under the same lease.

        The reservation stays counted against the user budget while the task
        is pending and is charged at its final settlement.
        """
        now = _now()
        patch: dict[str, Any] = {}
        if research_cache:
            patch["research_cache"] = research_cache
        if use_fallback is not None:
            patch["use_fallback"] = use_fallback
        if page_issue:
            patch["page_issue"] = page_issue
        until = _iso(now + timedelta(seconds=max(0.0, delay_seconds)))
        now_iso = _iso(now)

        def work(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE wq_assignments SET status='pending', lease_owner=NULL, lease_expires_at=NULL, "
                "payload_json=json_patch(payload_json, ?), backoff_until=?, updated_at=? WHERE task_id=? AND status='running' AND lease_owner=? AND lease_gen=? AND lease_expires_at>?",
                (json.dumps(patch), until, now_iso, task_id, lease_owner, lease_gen, now_iso),
            )
            return cur.rowcount > 0

        return run_sqlite_transaction(self._db_path, work)

    def cancel_task(self, partition: str, task_id: str) -> bool:
        now_iso = _iso(_now())

        def work(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE wq_assignments SET status='cancelled', lease_owner=NULL, lease_expires_at=NULL, updated_at=? "
                "WHERE partition=? AND task_id=? AND status IN ('pending', 'running')",
                (now_iso, partition, task_id),
            )
            if (
                cur.rowcount
                and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_bindings'"
                ).fetchone()
            ):
                # Same durable workspace database: retire the admitted binding
                # so a cancelled request never stays queued/running forever and
                # a terminal state is never overwritten.
                conn.execute(
                    "UPDATE work_bindings SET state='cancelled', updated_at=? "
                    "WHERE partition=? AND task_id=? AND state NOT IN "
                    "('completed','failed','blocked','cancelled','uncertain')",
                    (now_iso, partition, task_id),
                )
            return cur.rowcount > 0

        return run_sqlite_transaction(self._db_path, work)

    def recover_expired_leases(self) -> int:
        now_iso = _iso(_now())

        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE wq_assignments SET status='pending', lease_owner=NULL, lease_expires_at=NULL, updated_at=? "
                "WHERE status='running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?",
                (now_iso, now_iso),
            )
            return int(cur.rowcount)

        return run_sqlite_transaction(self._db_path, work)

    def expire_lease_for_test(self, task_id: str) -> None:
        past = _iso(_now() - timedelta(seconds=10))
        run_sqlite_transaction(
            self._db_path,
            lambda c: c.execute(
                "UPDATE wq_assignments SET lease_expires_at=? WHERE task_id=?", (past, task_id)
            ),
        )

    def pending_outbox(self, *, limit: int = 100) -> list[dict[str, Any]]:
        conn = connect_sqlite(self._db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM wq_outbox WHERE delivered_at IS NULL ORDER BY created_at LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "source": str(r["source"]),
                    "partition": str(r["partition"]),
                    "work_id": str(r["work_id"]),
                    "task_id": str(r["task_id"]),
                    "payload": _decode_outbox_payload(r["payload_json"]),
                    "created_at": str(r["created_at"]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def ack_outbox(self, source: str) -> bool:
        now_iso = _iso(_now())

        def work(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE wq_outbox SET delivered_at=? WHERE source=? AND delivered_at IS NULL",
                (now_iso, source),
            )
            return cur.rowcount > 0

        return run_sqlite_transaction(self._db_path, work)

    def counts(self) -> dict[str, int]:
        conn = connect_sqlite(self._db_path)
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM wq_assignments GROUP BY status"
            ).fetchall()
            return {_known_status(r["status"]): int(r["cnt"]) for r in rows}
        finally:
            conn.close()

    @staticmethod
    def isolated_root(base: Path, claimed: ClaimedAssignment) -> Path:
        """Deterministic isolated directory scoped to ``(partition, work_id, task_id, lease_gen)``."""
        key = json.dumps(
            [claimed.scope.partition, claimed.scope.work_id, claimed.task_id, claimed.lease_gen],
            separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(key).hexdigest()[:24]
        return Path(base) / digest


__all__ = [
    "WORK_QUEUE_SCHEMA",
    "ClaimedAssignment",
    "QueueLimits",
    "WorkAssignment",
    "WorkQueue",
]

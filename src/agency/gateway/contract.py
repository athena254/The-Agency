"""Shared Butler gateway contract for humans and agents.

Butler is a service, not an Agency identity: it verifies principals, finds an
authorized thread, admits one durable request and relays typed progress. It
never grants scopes, dispatches work or releases anything on its own.

This module is storage and policy only — no network, no SDK, no new deps.
Every permission decision is made from the authenticated principal and the
stored authorizations, never from message text or model output.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

__all__ = [
    "AuthorizationError",
    "EventKind",
    "GatewayStore",
    "PrincipalBinding",
    "ProgressEvent",
    "RequestRecord",
    "TurnMetrics",
    "render_events",
    "status_link",
    "turn_fingerprint",
]

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PLATFORMS = frozenset({"local", "telegram", "slack", "whatsapp", "discord"})
_REQUEST_STATES = frozenset(
    {
        "admitted",
        "queued",
        "running",
        "blocked",
        "decision_needed",
        "completed",
        "failed",
        "uncertain",
        "cancelled",
    }
)
# A cancelled request only records intent while it can still change outcome:
# terminal work reports its terminal state instead of pretending to cancel.
# ``cancelled`` is terminal only when it is certain no worker ever started;
# once work has run the real outcome is recorded instead.
_TERMINAL_STATES = frozenset({"completed", "failed", "uncertain", "cancelled"})
_MAX_EVENT_TEXT = 65536
_MAX_TASK_TEXT = 65536
_MAX_EVIDENCE_IDS = 8
_MAX_STATUS_EVIDENCE_IDS = 32
_MAX_STATUS_FAILURES = 8
# A claimed request is owned for this long before another process may treat
# the row as abandoned. Recovery is terminal (never a re-execution), so a
# generous bound only delays the truthful uncertain state, never duplicates
# work; callers may pass a shorter lease explicitly.
DEFAULT_LEASE_SECONDS = 900.0
_MAX_LEASE_SECONDS = 86400.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gateway_bindings (
    owner_id         TEXT NOT NULL,
    platform         TEXT NOT NULL,
    account_id       TEXT NOT NULL,
    installation_id  TEXT NOT NULL,
    active           INTEGER NOT NULL,
    created_at       TEXT NOT NULL,
    revoked_at       TEXT,
    PRIMARY KEY (platform, account_id, installation_id)
);
CREATE TABLE IF NOT EXISTS gateway_thread_access (
    owner_id      TEXT NOT NULL,
    thread_id     TEXT NOT NULL,
    principal_id  TEXT NOT NULL,
    can_read      INTEGER NOT NULL,
    can_write     INTEGER NOT NULL,
    PRIMARY KEY (owner_id, thread_id, principal_id)
);
CREATE TABLE IF NOT EXISTS gateway_thread_destinations (
    owner_id       TEXT NOT NULL,
    thread_id      TEXT NOT NULL,
    platform       TEXT NOT NULL,
    destination_id TEXT NOT NULL,
    audience       TEXT NOT NULL,
    PRIMARY KEY (owner_id, thread_id, platform, destination_id)
);
CREATE TABLE IF NOT EXISTS gateway_requests (
    request_id      TEXT PRIMARY KEY,
    fingerprint     TEXT NOT NULL,
    owner_id        TEXT NOT NULL,
    platform        TEXT NOT NULL,
    sender_id       TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    thread_id       TEXT NOT NULL,
    destination     TEXT NOT NULL,
    state           TEXT NOT NULL,
    task_id         TEXT,
    project_id      TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    installation_id TEXT NOT NULL DEFAULT '',
    lease_owner     TEXT,
    lease_expires_at TEXT,
    attempt         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gateway_events (
    request_id    TEXT NOT NULL,
    sequence      INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    text          TEXT NOT NULL,
    published     INTEGER NOT NULL,
    task_id       TEXT,
    evidence_ids  TEXT NOT NULL,
    assessment_notice TEXT,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (request_id, sequence)
);
CREATE INDEX IF NOT EXISTS idx_gateway_requests_owner
    ON gateway_requests(owner_id, created_at);
CREATE INDEX IF NOT EXISTS idx_gateway_events_request
    ON gateway_events(request_id, sequence);
CREATE TABLE IF NOT EXISTS gateway_delivery_acks (
    request_id    TEXT NOT NULL,
    destination   TEXT NOT NULL,
    sequence      INTEGER NOT NULL,
    at            TEXT NOT NULL,
    PRIMARY KEY (request_id, destination)
);
CREATE TABLE IF NOT EXISTS gateway_turn_metrics (
    request_id          TEXT PRIMARY KEY,
    latency_s           REAL,
    route_agreement     INTEGER,
    repeated_submissions INTEGER NOT NULL DEFAULT 0,
    updated_at          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gateway_drafts (
    request_id TEXT PRIMARY KEY,
    owner_id   TEXT NOT NULL,
    draft_json TEXT NOT NULL,
    sequence   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_profiles (
    org         TEXT NOT NULL,
    id          TEXT NOT NULL,
    version     INTEGER NOT NULL,
    tone        TEXT NOT NULL,
    purpose     TEXT NOT NULL,
    workspace   TEXT NOT NULL,
    agents_json TEXT NOT NULL,
    PRIMARY KEY (org, id, version)
);
CREATE TABLE IF NOT EXISTS channel_routes (
    route_key   TEXT PRIMARY KEY,
    org         TEXT NOT NULL,
    profile_id  TEXT NOT NULL,
    version     INTEGER NOT NULL,
    owner_id    TEXT NOT NULL,
    thread_id   TEXT NOT NULL,
    destination TEXT NOT NULL,
    active      INTEGER NOT NULL,
    generation  INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_channel_routes_active_thread
    ON channel_routes(thread_id) WHERE active = 1;
CREATE TABLE IF NOT EXISTS channel_destination_coordinates (
    destination  TEXT PRIMARY KEY,
    org          TEXT NOT NULL,
    provider     TEXT NOT NULL,
    installation TEXT NOT NULL,
    account      TEXT NOT NULL,
    chat         TEXT NOT NULL,
    topic        TEXT NOT NULL,
    audience     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_workspace_threads (
    org       TEXT NOT NULL,
    workspace TEXT NOT NULL,
    owner_id  TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    PRIMARY KEY (org, workspace, owner_id, thread_id)
);
CREATE TABLE IF NOT EXISTS channel_account_proofs (
    org          TEXT NOT NULL,
    provider     TEXT NOT NULL,
    installation TEXT NOT NULL,
    account_key  TEXT NOT NULL,
    owner_id     TEXT NOT NULL,
    approved_by  TEXT NOT NULL,
    PRIMARY KEY (org, provider, installation, account_key)
);
CREATE TABLE IF NOT EXISTS channel_inbox (
    request_id      TEXT PRIMARY KEY,
    route_key       TEXT NOT NULL,
    generation      INTEGER NOT NULL,
    profile_version INTEGER NOT NULL,
    event_key       TEXT NOT NULL,
    task_text       TEXT NOT NULL,
    deadline        TEXT NOT NULL,
    state           TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_handoffs (
    grant_id         TEXT PRIMARY KEY,
    request_id       TEXT NOT NULL,
    source_route_key TEXT NOT NULL,
    target_route_key TEXT NOT NULL,
    org              TEXT NOT NULL,
    project_id       TEXT NOT NULL,
    approver         TEXT NOT NULL,
    source_version   TEXT NOT NULL,
    excerpt          TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    expires_at       TEXT NOT NULL,
    revoked_at       TEXT,
    delivered_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_channel_handoffs_approver
    ON channel_handoffs(approver, created_at);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _lease_deadline(lease_seconds: float) -> str:
    if type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= _MAX_LEASE_SECONDS:
        raise ValueError("lease_seconds out of range")
    return (datetime.now(UTC) + timedelta(seconds=lease_seconds)).isoformat()


def _require_id(value: str, name: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a bounded identifier.")
    return value


def _require_platform(value: str) -> str:
    if type(value) is not str or value not in _PLATFORMS:
        raise ValueError("unsupported platform")
    return value


def _require_text(value: str, name: str, limit: int) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a non-blank string.")
    return value.strip()[:limit]


class AuthorizationError(Exception):
    """A principal, destination or thread was not authorized.

    ``code`` is a fixed public token; details are never taken from input.
    """

    def __init__(self, code: str) -> None:
        if code not in {
            "unbound_principal",
            "revoked",
            "destination_not_allowed",
            "thread_not_allowed",
            "conflict",
            "not_found",
        }:
            code = "unbound_principal"
        self.code = code
        super().__init__(code)


class EventKind(str, Enum):
    """Typed, durable progress events returned by the Agency side."""

    ACKNOWLEDGED = "acknowledged"
    PROGRESS = "progress"
    DECISION_NEEDED = "decision_needed"
    PARTIAL = "partial"
    RESULT = "result"
    BLOCKED = "blocked"
    UNCERTAIN = "uncertain"
    RELEASE_RECEIPT = "release_receipt"
    # Same audit name Forge uses for a result refused by a stale lease.
    FENCED = "result_fenced"


@dataclass(frozen=True)
class PrincipalBinding:
    """A provider-verified account linked to one stable Agency owner ID."""

    owner_id: str
    platform: str
    account_id: str
    installation_id: str
    active: bool
    created_at: str
    revoked_at: str | None = None


@dataclass(frozen=True)
class RequestRecord:
    """One admitted request with a stable status link."""

    request_id: str
    fingerprint: str
    owner_id: str
    platform: str
    sender_id: str
    conversation_id: str
    thread_id: str
    destination: str
    state: str
    task_id: str | None
    project_id: str
    created_at: str
    updated_at: str
    cancel_requested: bool = False
    installation_id: str = ""
    lease_owner: str | None = None
    lease_expires_at: str | None = None
    attempt: int = 0


@dataclass(frozen=True)
class TurnMetrics:
    """Three cheap counters that tell us where a better router would help."""

    one_turn_latency_s: float | None
    route_agreement: bool | None
    repeated_submissions: int


@dataclass(frozen=True)
class ProgressEvent:
    """One sequenced, typed step of a request.

    ``published`` means an authorized human approved the fact for a shared
    audience. Unpublished events stay visible only to the owner's own scope.
    """

    request_id: str
    sequence: int
    kind: EventKind
    text: str
    published: bool
    task_id: str | None
    evidence_ids: tuple[str, ...]
    created_at: str
    assessment_notice: str | None = None


def status_link(request_id: str) -> str:
    """A stable, non-network link a thread can retain across restarts."""
    return f"gateway://request/{_require_id(request_id, 'request_id')}"


def turn_fingerprint(owner_id: str, thread_id: str, message: str) -> str:
    """Content fingerprint for one owner turn (the gateway dedupe key).

    Every entry that shares an admission ledger must compute this identically
    for the same turn: a repeated request ID with a different fingerprint is a
    conflict, never a second job.
    """
    return hashlib.sha256(f"{owner_id}\n{thread_id}\n{message}".encode()).hexdigest()


def render_events(events: list[ProgressEvent], *, limit: int = 20, max_chars: int = 2000) -> str:
    """Bounded adapter rendering: no traces, no unbounded private output."""
    if not 1 <= limit <= 50 or not 100 <= max_chars <= 10000:
        raise ValueError("invalid rendering bounds")
    lines = [f"[{event.sequence}] {event.kind.value}: {event.text}" for event in events[:limit]]
    return "\n".join(lines)[:max_chars]


class GatewayStore:
    """Synchronous SQLite store; owner and principal are always explicit."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        # Threads may share this store's single connection; one write unit at
        # a time keeps transactions from interleaving (RLock: nested writes).
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(_SCHEMA)
        event_columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(gateway_events)")
        }
        if "assessment_notice" not in event_columns:
            self._conn.execute("ALTER TABLE gateway_events ADD COLUMN assessment_notice TEXT")
        # Forward-only migration: a store created before project_id existed
        # stays readable instead of failing on SELECT *.
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(gateway_requests)")}
        if "project_id" not in columns:
            self._conn.execute(
                "ALTER TABLE gateway_requests ADD COLUMN project_id TEXT NOT NULL DEFAULT ''"
            )
        if "cancel_requested" not in columns:
            self._conn.execute(
                "ALTER TABLE gateway_requests ADD COLUMN"
                " cancel_requested INTEGER NOT NULL DEFAULT 0"
            )
        if "installation_id" not in columns:
            # Old rows keep ``''``: their installation was never verified, so
            # they stay preserved but cannot be claimed by any installation.
            self._conn.execute(
                "ALTER TABLE gateway_requests ADD COLUMN installation_id TEXT NOT NULL DEFAULT ''"
            )
        if "lease_owner" not in columns:
            self._conn.execute("ALTER TABLE gateway_requests ADD COLUMN lease_owner TEXT")
        if "lease_expires_at" not in columns:
            self._conn.execute("ALTER TABLE gateway_requests ADD COLUMN lease_expires_at TEXT")
        if "attempt" not in columns:
            self._conn.execute(
                "ALTER TABLE gateway_requests ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0"
            )
        self._conn.commit()

    @property
    def db_path(self) -> str:
        return self._db_path

    @property
    def connection(self) -> sqlite3.Connection:
        """The store's connection, for same-package modules sharing this schema."""
        return self._connection()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One write unit: a transaction at top level, a savepoint when nested.

        Composes the existing write methods into a caller-owned transaction
        without letting an inner ``with conn`` commit it early. The store lock
        serializes threads sharing the single connection.
        """
        with self._lock:
            conn = self._connection()
            if conn.in_transaction:
                conn.execute("SAVEPOINT gateway_write")
                try:
                    yield conn
                except BaseException:
                    conn.execute("ROLLBACK TO gateway_write")
                    conn.execute("RELEASE gateway_write")
                    raise
                else:
                    conn.execute("RELEASE gateway_write")
            else:
                with conn:
                    yield conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One transaction spanning several tables; nested store writes savepoint."""
        with self._write() as conn:
            yield conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("GatewayStore is closed.")
        return self._conn

    # ------------------------------------------------------------------ #
    # Verified, revocable account bindings
    # ------------------------------------------------------------------ #

    def bind_account(
        self, owner_id: str, platform: str, account_id: str, installation_id: str
    ) -> PrincipalBinding:
        """Link a provider-verified account to one owner, revoking prior links."""
        owner = _require_id(owner_id, "owner_id")
        platform = _require_platform(platform)
        account = _require_id(account_id, "account_id")
        installation = _require_id(installation_id, "installation_id")
        now = _now()
        with self._write() as conn:
            conn.execute(
                "UPDATE gateway_bindings SET active = 0, revoked_at = ?"
                " WHERE platform = ? AND account_id = ? AND installation_id = ? AND active = 1",
                (now, platform, account, installation),
            )
            conn.execute(
                "INSERT INTO gateway_bindings"
                " (owner_id, platform, account_id, installation_id, active, created_at, revoked_at)"
                " VALUES (?, ?, ?, ?, 1, ?, NULL)"
                " ON CONFLICT(platform, account_id, installation_id) DO UPDATE SET"
                " owner_id = excluded.owner_id, active = 1,"
                " created_at = excluded.created_at, revoked_at = NULL",
                (owner, platform, account, installation, now),
            )
        return PrincipalBinding(owner, platform, account, installation, True, now)

    def revoke_binding(self, platform: str, account_id: str, installation_id: str) -> bool:
        """Revoke one verified link; an active request is not silently retried."""
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "UPDATE gateway_bindings SET active = 0, revoked_at = ?"
                " WHERE platform = ? AND account_id = ? AND installation_id = ? AND active = 1",
                (
                    _now(),
                    platform,
                    _require_id(account_id, "account_id"),
                    _require_id(installation_id, "installation_id"),
                ),
            )
        return cursor.rowcount > 0

    def resolve_principal(
        self, platform: str, account_id: str, installation_id: str
    ) -> PrincipalBinding | None:
        """Resolve a principal only from provider-verified identifiers."""
        conn = self._connection()
        row = conn.execute(
            "SELECT owner_id, platform, account_id, installation_id, active, created_at, revoked_at"
            " FROM gateway_bindings"
            " WHERE platform = ? AND account_id = ? AND installation_id = ? AND active = 1",
            (
                _require_platform(platform),
                _require_id(account_id, "account_id"),
                _require_id(installation_id, "installation_id"),
            ),
        ).fetchone()
        if row is None:
            return None
        return PrincipalBinding(
            owner_id=row["owner_id"],
            platform=row["platform"],
            account_id=row["account_id"],
            installation_id=row["installation_id"],
            active=bool(row["active"]),
            created_at=row["created_at"],
            revoked_at=row["revoked_at"],
        )

    # ------------------------------------------------------------------ #
    # Thread membership and destination authorization (owner-configured)
    # ------------------------------------------------------------------ #

    def grant_thread_access(
        self, owner_id: str, thread_id: str, principal_id: str, *, write: bool = False
    ) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO gateway_thread_access"
                " (owner_id, thread_id, principal_id, can_read, can_write)"
                " VALUES (?, ?, ?, 1, ?)"
                " ON CONFLICT(owner_id, thread_id, principal_id) DO UPDATE SET"
                " can_read = 1, can_write = excluded.can_write",
                (
                    _require_id(owner_id, "owner_id"),
                    _require_id(thread_id, "thread_id"),
                    _require_id(principal_id, "principal_id"),
                    int(write),
                ),
            )

    def revoke_thread_access(self, owner_id: str, thread_id: str, principal_id: str) -> bool:
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "DELETE FROM gateway_thread_access"
                " WHERE owner_id = ? AND thread_id = ? AND principal_id = ?",
                (
                    _require_id(owner_id, "owner_id"),
                    _require_id(thread_id, "thread_id"),
                    _require_id(principal_id, "principal_id"),
                ),
            )
        return cursor.rowcount > 0

    def allow_destination(
        self,
        owner_id: str,
        thread_id: str,
        platform: str,
        destination_id: str,
        *,
        audience: str = "private",
    ) -> None:
        if audience not in {"private", "shared"}:
            raise ValueError("audience must be private or shared")
        with self._write() as conn:
            conn.execute(
                "INSERT INTO gateway_thread_destinations"
                " (owner_id, thread_id, platform, destination_id, audience)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(owner_id, thread_id, platform, destination_id)"
                " DO UPDATE SET audience = excluded.audience",
                (
                    _require_id(owner_id, "owner_id"),
                    _require_id(thread_id, "thread_id"),
                    _require_platform(platform),
                    _require_id(destination_id, "destination_id"),
                    audience,
                ),
            )

    def authorize_thread(
        self,
        *,
        owner_id: str,
        thread_id: str,
        principal_id: str,
        platform: str,
        destination_id: str,
        write: bool = False,
    ) -> str:
        """Check membership and destination before context reaches any model.

        Returns the authorized audience ("private" or "shared"). Raises
        :class:`AuthorizationError` on any missing grant; no existence oracle
        is exposed for a thread the principal cannot read.
        """
        conn = self._connection()
        access = conn.execute(
            "SELECT can_read, can_write FROM gateway_thread_access"
            " WHERE owner_id = ? AND thread_id = ? AND principal_id = ?",
            (
                _require_id(owner_id, "owner_id"),
                _require_id(thread_id, "thread_id"),
                _require_id(principal_id, "principal_id"),
            ),
        ).fetchone()
        if access is None or not access["can_read"] or (write and not access["can_write"]):
            raise AuthorizationError("thread_not_allowed")
        destination = conn.execute(
            "SELECT audience FROM gateway_thread_destinations"
            " WHERE owner_id = ? AND thread_id = ? AND platform = ? AND destination_id = ?",
            (
                _require_id(owner_id, "owner_id"),
                _require_id(thread_id, "thread_id"),
                _require_platform(platform),
                _require_id(destination_id, "destination_id"),
            ),
        ).fetchone()
        if destination is None:
            raise AuthorizationError("destination_not_allowed")
        return str(destination["audience"])

    # ------------------------------------------------------------------ #
    # Durable request ledger
    # ------------------------------------------------------------------ #

    def admit_request(
        self,
        *,
        request_id: str,
        fingerprint: str,
        owner_id: str,
        platform: str,
        sender_id: str,
        conversation_id: str,
        thread_id: str,
        destination_id: str,
        project_id: str = "",
        installation_id: str = "",
    ) -> tuple[RequestRecord, bool]:
        """Insert one request or return the existing one (replay-safe).

        A repeated request ID with a different fingerprint is a conflict, not
        a second job. Callers derive the ID from the native message/update ID.
        The dedup key includes the verified installation, so two bots that
        share an owner, account, thread and native update never share a
        receipt; an unattributed legacy row (``''``) is denied, not guessed.
        """
        request = _require_id(request_id, "request_id")
        digest = _require_id(fingerprint, "fingerprint")
        owner = _require_id(owner_id, "owner_id")
        platform = _require_platform(platform)
        sender = _require_id(sender_id, "sender_id")
        conversation = _require_id(conversation_id, "conversation_id")
        thread = _require_id(thread_id, "thread_id")
        destination = _require_id(destination_id, "destination_id")
        project = "" if project_id == "" else _require_id(project_id, "project_id")
        installation = (
            "" if installation_id == "" else _require_id(installation_id, "installation_id")
        )
        now = _now()
        conn = self._connection()
        with conn:
            row = conn.execute(
                "SELECT * FROM gateway_requests WHERE request_id = ?", (request,)
            ).fetchone()
            if row is not None:
                return self._replay_scoped(
                    self._record(row),
                    digest=digest,
                    owner_id=owner,
                    platform=platform,
                    sender_id=sender,
                    conversation_id=conversation,
                    thread_id=thread,
                    destination_id=destination,
                    installation_id=installation,
                )
            conn.execute(
                "INSERT INTO gateway_requests"
                " (request_id, fingerprint, owner_id, platform, sender_id, conversation_id,"
                "  thread_id, destination, state, task_id, project_id, installation_id,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'admitted', NULL, ?, ?, ?, ?)",
                (
                    request,
                    digest,
                    owner,
                    platform,
                    sender,
                    conversation,
                    thread,
                    destination,
                    project,
                    installation,
                    now,
                    now,
                ),
            )
        fresh = self.get_request(request)
        assert fresh is not None
        return fresh, False

    @staticmethod
    def _replay_scoped(
        record: RequestRecord,
        *,
        digest: str,
        owner_id: str,
        platform: str,
        sender_id: str,
        conversation_id: str,
        thread_id: str,
        destination_id: str,
        installation_id: str,
    ) -> tuple[RequestRecord, bool]:
        """The original receipt, only for the same verified scope and content.

        The dedup key is scoped to the verified principal, installation,
        channel and thread: a request ID presented under a different
        owner/platform/sender/installation/thread/destination is not this
        caller's receipt (no existence oracle, no replay of another scope's
        events), whatever fingerprint the caller forged alongside it.
        """
        scoped = (
            record.owner_id == owner_id
            and record.platform == platform
            and record.sender_id == sender_id
            and record.conversation_id == conversation_id
            and record.thread_id == thread_id
            and record.destination == destination_id
            and record.installation_id == installation_id
        )
        if not scoped:
            raise AuthorizationError("not_found")
        if record.fingerprint != digest:
            raise AuthorizationError("conflict")
        return record, True

    def admit_inbox_request(
        self,
        *,
        request_id: str,
        fingerprint: str,
        owner_id: str,
        platform: str,
        sender_id: str,
        conversation_id: str,
        thread_id: str,
        destination_id: str,
        installation_id: str,
        route_key: str,
        generation: int,
        profile_version: int,
        event_key: str,
        task_text: str,
        deadline: str,
        project_id: str = "",
    ) -> tuple[RequestRecord, bool]:
        """Atomically record one channel request, its acknowledgement and inbox row.

        All three rows commit together or not at all. The inbox row is unique
        per request ID and keeps the resolved route identity, the provider
        event, the protected task text, the deadline and the state. Replaying
        the same request key with the same content fingerprint returns the
        original record; changed content is a conflict; another scope is
        indistinguishable from an unknown request.
        """
        request = _require_id(request_id, "request_id")
        digest = _require_id(fingerprint, "fingerprint")
        owner = _require_id(owner_id, "owner_id")
        platform = _require_platform(platform)
        sender = _require_id(sender_id, "sender_id")
        conversation = _require_id(conversation_id, "conversation_id")
        thread = _require_id(thread_id, "thread_id")
        destination = _require_id(destination_id, "destination_id")
        installation = _require_id(installation_id, "installation_id")
        route = _require_id(route_key, "route_key")
        event = _require_id(event_key, "event_key")
        if type(generation) is not int or generation < 0:
            raise ValueError("generation must be a non-negative int.")
        if type(profile_version) is not int or profile_version < 1:
            raise ValueError("profile_version must be a positive int.")
        task = _require_text(task_text, "task_text", _MAX_TASK_TEXT)
        # The deadline is a stored fact for later workers, never parsed text.
        expires = _require_text(deadline, "deadline", 64)
        project = "" if project_id == "" else _require_id(project_id, "project_id")
        scope = {
            "digest": digest,
            "owner_id": owner,
            "platform": platform,
            "sender_id": sender,
            "conversation_id": conversation,
            "thread_id": thread,
            "destination_id": destination,
            "installation_id": installation,
        }
        now = _now()
        try:
            with self._write() as conn:
                row = conn.execute(
                    "SELECT * FROM gateway_requests WHERE request_id = ?", (request,)
                ).fetchone()
                if row is not None:
                    return self._replay_scoped(self._record(row), **scope)
                conn.execute(
                    "INSERT INTO gateway_requests"
                    " (request_id, fingerprint, owner_id, platform, sender_id, conversation_id,"
                    "  thread_id, destination, state, task_id, project_id, installation_id,"
                    "  created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'admitted', NULL, ?, ?, ?, ?)",
                    (
                        request,
                        digest,
                        owner,
                        platform,
                        sender,
                        conversation,
                        thread,
                        destination,
                        project,
                        installation,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO gateway_events"
                    " (request_id, sequence, kind, text, published, task_id, evidence_ids,"
                    "  created_at)"
                    " VALUES (?, 1, ?, 'Request admitted.', 1, NULL, '[]', ?)",
                    (request, EventKind.ACKNOWLEDGED.value, now),
                )
                conn.execute(
                    "INSERT INTO channel_inbox"
                    " (request_id, route_key, generation, profile_version, event_key, task_text,"
                    "  deadline, state, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 'admitted', ?, ?)",
                    (request, route, generation, profile_version, event, task, expires, now, now),
                )
        except sqlite3.IntegrityError:
            # Another connection won the same key between read and insert:
            # replay against the winner instead of surfacing a storage error.
            existing = self.get_request(request)
            if existing is None:
                raise
            return self._replay_scoped(existing, **scope)
        fresh = self.get_request(request)
        assert fresh is not None
        return fresh, False

    @staticmethod
    def _record(row: sqlite3.Row) -> RequestRecord:
        values = {key: row[key] for key in RequestRecord.__dataclass_fields__}
        values["cancel_requested"] = bool(values["cancel_requested"])
        return RequestRecord(**values)

    def get_request(self, request_id: str) -> RequestRecord | None:
        row = (
            self._connection()
            .execute(
                "SELECT * FROM gateway_requests WHERE request_id = ?",
                (_require_id(request_id, "request_id"),),
            )
            .fetchone()
        )
        return self._record(row) if row is not None else None

    def update_request(
        self, request_id: str, *, state: str, task_id: str | None = None
    ) -> RequestRecord:
        """Move one request, never rewriting a recovered ``uncertain`` row.

        ``uncertain`` is the terminal record of an unknown outcome (a crash
        recovery, a lost worker): a later writer gets the row back unchanged
        instead of replacing it. Other rows keep the historical projection
        behaviour (a completed chat turn can still gain durable Forge work).
        Workers settling their own claim use :meth:`settle_request`, which
        fences on the claim tokens.
        """
        if state not in _REQUEST_STATES:
            raise ValueError("unknown request state")
        request = _require_id(request_id, "request_id")
        now = _now()
        assignments = "state = ?, task_id = COALESCE(?, task_id), updated_at = ?"
        params: list[Any] = [state, task_id, now]
        if state != "running":
            # A settled request is no longer owned by a claimer: clear the
            # lease so crash recovery never touches a terminal or queued row.
            assignments += ", lease_owner = NULL, lease_expires_at = NULL"
        with self._write() as conn:
            cursor = conn.execute(
                f"UPDATE gateway_requests SET {assignments} WHERE request_id = ?"
                " AND state != 'uncertain'",
                (*params, request),
            )
            if cursor.rowcount:
                # The inbox is the same request's intake record: keep its
                # state truthful instead of leaving a stale admission value.
                conn.execute(
                    "UPDATE channel_inbox SET state = ?, updated_at = ? WHERE request_id = ?",
                    (state, now, request),
                )
        record = self.get_request(request)
        if record is None:
            raise AuthorizationError("not_found")
        return record

    def settle_request(
        self,
        request_id: str,
        *,
        state: str,
        task_id: str | None = None,
        lease_owner: str,
        attempt: int,
    ) -> RequestRecord | None:
        """Settle one claimed request with the fencing tokens its worker held.

        ``lease_owner``/``attempt`` are the claim's tokens (``attempt`` is the
        generation :meth:`claim_request` stamped). The settle is one
        conditional UPDATE guarded by ``state = 'running'`` and those exact
        tokens, so a worker that outlived its lease - recovered to a terminal
        ``uncertain`` row, or superseded by another claim - can never
        overwrite it. A refused verdict is audited as ``result_fenced`` and
        writes nothing. Returns the settled record, or ``None`` when fenced.
        """
        if state not in _REQUEST_STATES or state == "running":
            raise ValueError("unknown request state")
        request = _require_id(request_id, "request_id")
        owner = _require_id(lease_owner, "lease_owner")
        if type(attempt) is not int or attempt < 1:
            raise ValueError("attempt must be a positive int")
        now = _now()
        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE gateway_requests SET state = ?, task_id = COALESCE(?, task_id),"
                " lease_owner = NULL, lease_expires_at = NULL, updated_at = ?"
                " WHERE request_id = ? AND state = 'running'"
                " AND lease_owner = ? AND attempt = ?",
                (state, task_id, now, request, owner, attempt),
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "UPDATE channel_inbox SET state = ?, updated_at = ? WHERE request_id = ?",
                    (state, now, request),
                )
                settled = self.get_request(request)
                assert settled is not None
                return settled
            if (
                conn.execute(
                    "SELECT 1 FROM gateway_requests WHERE request_id = ?", (request,)
                ).fetchone()
                is not None
            ):
                self._insert_event(
                    conn,
                    request,
                    kind=EventKind.FENCED,
                    text="Late result refused: the claim lease was superseded.",
                    published=False,
                    task_id=None,
                    evidence_ids=(),
                )
        return None

    def claim_request(
        self,
        request_id: str,
        *,
        lease_owner: str,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
    ) -> RequestRecord | None:
        """Atomically claim one admitted request for execution under a lease.

        Returns the claimed record (state ``running``, lease stamped) or
        ``None`` when the claim lost: the request is not admitted any more, or
        a cancellation landed first. The flag check and the state write are
        one conditional UPDATE, so a worker that loses the claim must not
        execute. The lease is the only evidence of a live owner after a
        crash; :meth:`recover_expired_lease` is its counterpart.
        """
        request = _require_id(request_id, "request_id")
        owner = _require_id(lease_owner, "lease_owner")
        expires = _lease_deadline(lease_seconds)
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "UPDATE gateway_requests SET state = 'running', lease_owner = ?,"
                " lease_expires_at = ?, attempt = attempt + 1, updated_at = ?"
                " WHERE request_id = ? AND state = 'admitted' AND cancel_requested = 0",
                (owner, expires, _now(), request),
            )
        if cursor.rowcount != 1:
            return None
        return self.get_request(request)

    def recover_expired_lease(self, request_id: str) -> bool:
        """Finalize one running request whose claim lease expired.

        Crash recovery, never retry: the gateway cannot prove whether the
        dead worker submitted anything, so re-executing could duplicate work
        and charges. The row becomes a terminal, audited ``uncertain`` (task
        evidence preserved, no rewrite of anything terminal); an operator
        reviews it. Returns True only when this call did the recovery, so
        concurrent callers recover exactly once.
        """
        request = _require_id(request_id, "request_id")
        now = _now()
        with self._write() as conn:
            row = conn.execute(
                "SELECT state, lease_expires_at FROM gateway_requests WHERE request_id = ?",
                (request,),
            ).fetchone()
            if (
                row is None
                or row["state"] != "running"
                or row["lease_expires_at"] is None
                or str(row["lease_expires_at"]) > now
            ):
                return False
            cursor = conn.execute(
                "UPDATE gateway_requests SET state = 'uncertain', lease_owner = NULL,"
                " lease_expires_at = NULL, updated_at = ?"
                " WHERE request_id = ? AND state = 'running' AND lease_expires_at = ?",
                (now, request, row["lease_expires_at"]),
            )
            if cursor.rowcount != 1:
                return False
            # The audit row commits with the state change: a recovered
            # request is never terminal without its recorded reason.
            self._insert_event(
                conn,
                request,
                kind=EventKind.UNCERTAIN,
                text="Claim lease expired with no live owner; the outcome is uncertain.",
                # Fail closed: no human approved this fact for a shared
                # audience, so it stays in the owner's private scope.
                published=False,
                task_id=None,
                evidence_ids=(),
            )
            conn.execute(
                "UPDATE channel_inbox SET state = 'uncertain', updated_at = ? WHERE request_id = ?",
                (now, request),
            )
        return True

    def recover_expired_requests(self, limit: int = 20) -> list[str]:
        """Bounded sweep: recover at most ``limit`` abandoned running rows.

        Returns the request IDs this call actually recovered. Rows without a
        lease are left alone: they belong to an older claim or to the channel
        inbox lifecycle, which reconciles them from its own lease.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit out of range")
        rows = (
            self._connection()
            .execute(
                "SELECT request_id FROM gateway_requests"
                " WHERE state = 'running' AND lease_expires_at IS NOT NULL"
                " AND lease_expires_at <= ? ORDER BY lease_expires_at LIMIT ?",
                (_now(), limit),
            )
            .fetchall()
        )
        return [
            str(row["request_id"])
            for row in rows
            if self.recover_expired_lease(str(row["request_id"]))
        ]

    def list_owner_requests(self, owner_id: str, limit: int = 20) -> list[RequestRecord]:
        if not 1 <= limit <= 100:
            raise ValueError("limit out of range")
        rows = (
            self._connection()
            .execute(
                "SELECT * FROM gateway_requests WHERE owner_id = ?"
                " ORDER BY created_at DESC, request_id DESC LIMIT ?",
                (_require_id(owner_id, "owner_id"), limit),
            )
            .fetchall()
        )
        return [self._record(row) for row in rows]

    def request_cancel(self, request_id: str) -> RequestRecord:
        """Record durable cancellation intent for a non-terminal request.

        Idempotent: the first call flips the flag and appends one progress
        event; repeats return the same record without a second event.
        Terminal requests report their terminal state unchanged.
        """
        request = _require_id(request_id, "request_id")
        placeholders = ", ".join("?" for _ in _TERMINAL_STATES)
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "UPDATE gateway_requests SET cancel_requested = 1, updated_at = ?"
                " WHERE request_id = ? AND cancel_requested = 0"
                f" AND state NOT IN ({placeholders})",
                (_now(), request, *_TERMINAL_STATES),
            )
        if cursor.rowcount == 1:
            self.append_event(request, kind=EventKind.PROGRESS, text="Cancellation requested.")
        record = self.get_request(request)
        if record is None:
            raise AuthorizationError("not_found")
        return record

    # ------------------------------------------------------------------ #
    # Typed, sequenced progress events
    # ------------------------------------------------------------------ #

    def append_event(
        self,
        request_id: str,
        *,
        kind: EventKind,
        text: str,
        published: bool = False,
        task_id: str | None = None,
        evidence_ids: tuple[str, ...] = (),
        assessment_notice: str | None = None,
    ) -> ProgressEvent:
        """Append one event. ``published`` is an explicit approval decision."""
        request = _require_id(request_id, "request_id")
        if not isinstance(kind, EventKind):
            raise TypeError("kind must be an EventKind")
        if type(published) is not bool:
            raise ValueError("published must be a bool")
        if task_id is not None:
            task_id = _require_id(task_id, "task_id")
        evidence = tuple(_require_id(value, "evidence_id") for value in evidence_ids)
        if len(evidence) > _MAX_EVIDENCE_IDS:
            raise ValueError("too many evidence IDs")
        body = _require_text(text, "text", _MAX_EVENT_TEXT)
        if assessment_notice is not None:
            assessment_notice = _require_text(assessment_notice, "assessment_notice", 512)
            body = text[:_MAX_EVENT_TEXT]
        conn = self._connection()
        with conn:
            if (
                conn.execute(
                    "SELECT 1 FROM gateway_requests WHERE request_id = ?", (request,)
                ).fetchone()
                is None
            ):
                raise AuthorizationError("not_found")
            return self._insert_event(
                conn,
                request,
                kind=kind,
                text=body,
                published=published,
                task_id=task_id,
                evidence_ids=evidence,
                assessment_notice=assessment_notice,
            )

    def _insert_event(
        self,
        conn: sqlite3.Connection,
        request: str,
        *,
        kind: EventKind,
        text: str,
        published: bool,
        task_id: str | None,
        evidence_ids: tuple[str, ...],
        assessment_notice: str | None = None,
    ) -> ProgressEvent:
        """Insert one sequenced event on the caller's transaction."""
        now = _now()
        row = conn.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM gateway_events WHERE request_id = ?",
            (request,),
        ).fetchone()
        sequence = int(row[0])
        body = (text if assessment_notice else text.strip())[:_MAX_EVENT_TEXT]
        conn.execute(
            "INSERT INTO gateway_events"
            " (request_id, sequence, kind, text, published, task_id, evidence_ids, created_at, assessment_notice)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                request,
                sequence,
                kind.value,
                body,
                int(published),
                task_id,
                json.dumps(evidence_ids),
                now,
                assessment_notice,
            ),
        )
        return ProgressEvent(
            request, sequence, kind, body, published, task_id, evidence_ids, now, assessment_notice
        )

    def events_since(
        self, request_id: str, after_sequence: int = 0, *, shared: bool = False
    ) -> list[ProgressEvent]:
        """Resume delivery from the last acknowledged sequence.

        ``shared`` adapters only receive published, owner-approved events.
        """
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative int")
        rows = (
            self._connection()
            .execute(
                "SELECT * FROM gateway_events WHERE request_id = ? AND sequence > ?"
                " ORDER BY sequence ASC",
                (_require_id(request_id, "request_id"), after_sequence),
            )
            .fetchall()
        )
        events: list[ProgressEvent] = []
        for row in rows:
            if shared and not row["published"]:
                continue
            events.append(
                ProgressEvent(
                    request_id=row["request_id"],
                    sequence=int(row["sequence"]),
                    kind=EventKind(row["kind"]),
                    text=row["text"],
                    published=bool(row["published"]),
                    task_id=row["task_id"],
                    evidence_ids=tuple(json.loads(row["evidence_ids"])),
                    assessment_notice=row["assessment_notice"],
                    created_at=row["created_at"],
                )
            )
        return events

    def publish_event(self, request_id: str, sequence: int) -> ProgressEvent:
        """Explicit approval makes one event eligible for a shared audience."""
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "UPDATE gateway_events SET published = 1 WHERE request_id = ? AND sequence = ?",
                (_require_id(request_id, "request_id"), sequence),
            )
        if cursor.rowcount == 0:
            raise AuthorizationError("not_found")
        events = self.events_since(request_id, sequence - 1)
        return events[0]

    def ack_delivery(self, request_id: str, destination_id: str, sequence: int) -> None:
        """Persist the last event a destination confirmed, for resumable output.

        The acknowledgement only moves forward: a stale or repeated ack for an
        already-delivered event never rewinds the stream into re-delivery.
        """
        if type(sequence) is not int or sequence < 0:
            raise ValueError("sequence must be a non-negative int")
        conn = self._connection()
        with conn:
            conn.execute(
                "INSERT INTO gateway_delivery_acks (request_id, destination, sequence, at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(request_id, destination) DO UPDATE SET"
                " sequence = MAX(excluded.sequence, gateway_delivery_acks.sequence),"
                " at = excluded.at",
                (
                    _require_id(request_id, "request_id"),
                    _require_id(destination_id, "destination_id"),
                    sequence,
                    _now(),
                ),
            )

    def last_acknowledged(self, request_id: str, destination_id: str) -> int:
        row = (
            self._connection()
            .execute(
                "SELECT sequence FROM gateway_delivery_acks WHERE request_id = ? AND destination = ?",
                (
                    _require_id(request_id, "request_id"),
                    _require_id(destination_id, "destination_id"),
                ),
            )
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def record_turn_metrics(
        self,
        request_id: str,
        *,
        latency_s: float | None = None,
        route_agreement: bool | None = None,
        repeated_submission: bool = False,
    ) -> TurnMetrics:
        """Upsert bounded turn counters; omitted values keep the prior reading."""
        request = _require_id(request_id, "request_id")
        if latency_s is not None and (
            type(latency_s) not in (int, float) or not 0 <= latency_s <= 3600
        ):
            raise ValueError("latency_s out of range")
        if route_agreement is not None and type(route_agreement) is not bool:
            raise ValueError("route_agreement must be a bool")
        if type(repeated_submission) is not bool:
            raise ValueError("repeated_submission must be a bool")
        conn = self._connection()
        with conn:
            conn.execute(
                "INSERT INTO gateway_turn_metrics"
                " (request_id, latency_s, route_agreement, repeated_submissions, updated_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(request_id) DO UPDATE SET"
                " latency_s = COALESCE(excluded.latency_s, gateway_turn_metrics.latency_s),"
                " route_agreement = COALESCE(excluded.route_agreement,"
                " gateway_turn_metrics.route_agreement),"
                " repeated_submissions = gateway_turn_metrics.repeated_submissions"
                " + excluded.repeated_submissions,"
                " updated_at = excluded.updated_at",
                (
                    request,
                    latency_s,
                    None if route_agreement is None else int(route_agreement),
                    int(repeated_submission),
                    _now(),
                ),
            )
        row = conn.execute(
            "SELECT latency_s, route_agreement, repeated_submissions"
            " FROM gateway_turn_metrics WHERE request_id = ?",
            (request,),
        ).fetchone()
        assert row is not None
        return TurnMetrics(
            one_turn_latency_s=row["latency_s"],
            route_agreement=None
            if row["route_agreement"] is None
            else bool(row["route_agreement"]),
            repeated_submissions=int(row["repeated_submissions"]),
        )

    # ------------------------------------------------------------------ #
    # Durable Forge drafts (survive restart; sequence-bound)
    # ------------------------------------------------------------------ #

    def save_forge_draft(
        self, request_id: str, owner_id: str, draft_json: str, sequence: int
    ) -> None:
        """Persist one owner's draft snapshot under its decision sequence.

        A re-draft of the same request overwrites the snapshot (and its
        sequence), mirroring the service's in-memory overwrite semantics.
        """
        request = _require_id(request_id, "request_id")
        owner = _require_id(owner_id, "owner_id")
        if type(draft_json) is not str or not draft_json.strip():
            raise ValueError("draft_json must be a non-blank string")
        if type(sequence) is not int or sequence < 1:
            raise ValueError("sequence must be a positive integer")
        conn = self._connection()
        with conn:
            conn.execute(
                "INSERT INTO gateway_drafts (request_id, owner_id, draft_json, sequence)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(request_id) DO UPDATE SET owner_id = excluded.owner_id,"
                " draft_json = excluded.draft_json, sequence = excluded.sequence",
                (request, owner, draft_json, sequence),
            )

    def load_forge_draft(self, request_id: str, owner_id: str) -> tuple[str, int] | None:
        """Load ``(draft_json, sequence)`` for this owner only, or None."""
        row = (
            self._connection()
            .execute(
                "SELECT draft_json, sequence FROM gateway_drafts"
                " WHERE request_id = ? AND owner_id = ?",
                (_require_id(request_id, "request_id"), _require_id(owner_id, "owner_id")),
            )
            .fetchone()
        )
        if row is None:
            return None
        return str(row["draft_json"]), int(row["sequence"])

    def status(self, request_id: str) -> dict[str, Any]:
        """Factual status: state, stable link, verified facts and audit counters."""
        record = self.get_request(request_id)
        if record is None:
            raise AuthorizationError("not_found")
        events = self.events_since(record.request_id)
        evidence: list[str] = []
        for event in events:
            for value in event.evidence_ids:
                if value not in evidence and len(evidence) < _MAX_STATUS_EVIDENCE_IDS:
                    evidence.append(value)
        verified = next(
            (
                event.text
                for event in reversed(events)
                if event.kind in (EventKind.RESULT, EventKind.PARTIAL) and event.published
            ),
            None,
        )
        # The effective decision derives from the latest DECISION_NEEDED
        # event *and* what followed it: a later rejection, or the event
        # being published by approval, resolves the prompt — it must not
        # keep asking for confirmation after the owner already decided.
        decision_event = next(
            (event for event in reversed(events) if event.kind is EventKind.DECISION_NEEDED),
            None,
        )
        decision: str | None = None
        decision_state: str | None = None
        if decision_event is not None:
            later = [event for event in events if event.sequence > decision_event.sequence]
            if any(event.text.startswith("Draft rejected") for event in later):
                decision_state = "rejected"
            elif decision_event.published:
                decision_state = "approved"
            else:
                decision = decision_event.text
                decision_state = "pending"
        failures = [
            event.text[:200]
            for event in reversed(events)
            if event.kind in (EventKind.BLOCKED, EventKind.UNCERTAIN)
        ][:_MAX_STATUS_FAILURES]
        releases = [
            {
                "sequence": event.sequence,
                "text": event.text[:200],
                "evidence_ids": list(event.evidence_ids),
            }
            for event in events
            if event.kind is EventKind.RELEASE_RECEIPT
        ][:_MAX_STATUS_FAILURES]
        metric_row = (
            self._connection()
            .execute(
                "SELECT latency_s, route_agreement, repeated_submissions"
                " FROM gateway_turn_metrics WHERE request_id = ?",
                (record.request_id,),
            )
            .fetchone()
        )
        metrics = (
            {
                "one_turn_latency_s": metric_row["latency_s"],
                "route_agreement": (
                    None
                    if metric_row["route_agreement"] is None
                    else bool(metric_row["route_agreement"])
                ),
                "repeated_submissions": int(metric_row["repeated_submissions"]),
            }
            if metric_row is not None
            else None
        )
        return {
            "request_id": record.request_id,
            "status_link": status_link(record.request_id),
            "state": record.state,
            "task_id": record.task_id,
            "project_id": record.project_id,
            "cancel_requested": record.cancel_requested,
            "thread_id": record.thread_id,
            "destination": record.destination,
            "last_sequence": events[-1].sequence if events else 0,
            "last_verified_step": verified,
            "decision_needed": decision,
            "decision_state": decision_state,
            "evidence_ids": evidence,
            "failures": failures,
            "release_receipts": releases,
            "metrics": metrics,
        }

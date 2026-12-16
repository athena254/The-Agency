"""Shared Butler gateway contract for humans and agents.

Butler is a service, not an Agency identity: it verifies principals, finds an
authorized thread, admits one durable request and relays typed progress. It
never grants scopes, dispatches work or releases anything on its own.

This module is storage and policy only — no network, no SDK, no new deps.
Every permission decision is made from the authenticated principal and the
stored authorizations, never from message text or model output.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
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
]

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PLATFORMS = frozenset({"local", "telegram", "slack", "whatsapp", "discord"})
_REQUEST_STATES = frozenset(
    {"admitted", "running", "blocked", "decision_needed", "completed", "failed", "uncertain"}
)
# A cancelled request only records intent while it can still change outcome:
# terminal work reports its terminal state instead of pretending to cancel.
_TERMINAL_STATES = frozenset({"completed", "failed", "uncertain"})
_MAX_EVENT_TEXT = 2000
_MAX_EVIDENCE_IDS = 8
_MAX_STATUS_EVIDENCE_IDS = 32
_MAX_STATUS_FAILURES = 8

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
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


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


def status_link(request_id: str) -> str:
    """A stable, non-network link a thread can retain across restarts."""
    return f"gateway://request/{_require_id(request_id, 'request_id')}"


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
        self._conn: sqlite3.Connection | None = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(_SCHEMA)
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
        self._conn.commit()

    @property
    def db_path(self) -> str:
        return self._db_path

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
        conn = self._connection()
        with conn:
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
        conn = self._connection()
        with conn:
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
        conn = self._connection()
        with conn:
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
    ) -> tuple[RequestRecord, bool]:
        """Insert one request or return the existing one (replay-safe).

        A repeated request ID with a different fingerprint is a conflict, not
        a second job. Callers derive the ID from the native message/update ID.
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
        now = _now()
        conn = self._connection()
        with conn:
            row = conn.execute(
                "SELECT * FROM gateway_requests WHERE request_id = ?", (request,)
            ).fetchone()
            if row is not None:
                record = self._record(row)
                # The dedup key is scoped to the verified principal,
                # channel and thread: a request ID presented under a
                # different owner/platform/sender/thread/destination is
                # not this caller's receipt (no existence oracle, no
                # replay of another scope's events), whatever fingerprint
                # the caller forged alongside it.
                scoped = (
                    record.owner_id == owner
                    and record.platform == platform
                    and record.sender_id == sender
                    and record.conversation_id == conversation
                    and record.thread_id == thread
                    and record.destination == destination
                )
                if not scoped:
                    raise AuthorizationError("not_found")
                if record.fingerprint != digest:
                    raise AuthorizationError("conflict")
                return record, True
            conn.execute(
                "INSERT INTO gateway_requests"
                " (request_id, fingerprint, owner_id, platform, sender_id, conversation_id,"
                "  thread_id, destination, state, task_id, project_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'admitted', NULL, ?, ?, ?)",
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
                    now,
                    now,
                ),
            )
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
        if state not in _REQUEST_STATES:
            raise ValueError("unknown request state")
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "UPDATE gateway_requests SET state = ?,"
                " task_id = COALESCE(?, task_id), updated_at = ? WHERE request_id = ?",
                (state, task_id, _now(), _require_id(request_id, "request_id")),
            )
        if cursor.rowcount == 0:
            raise AuthorizationError("not_found")
        record = self.get_request(request_id)
        assert record is not None
        return record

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
        conn = self._connection()
        with conn:
            cursor = conn.execute(
                "UPDATE gateway_requests SET cancel_requested = 1, updated_at = ?"
                " WHERE request_id = ? AND cancel_requested = 0"
                " AND state NOT IN (?, ?, ?)",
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
        now = _now()
        conn = self._connection()
        with conn:
            if (
                conn.execute(
                    "SELECT 1 FROM gateway_requests WHERE request_id = ?", (request,)
                ).fetchone()
                is None
            ):
                raise AuthorizationError("not_found")
            row = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM gateway_events WHERE request_id = ?",
                (request,),
            ).fetchone()
            sequence = int(row[0])
            conn.execute(
                "INSERT INTO gateway_events"
                " (request_id, sequence, kind, text, published, task_id, evidence_ids, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    request,
                    sequence,
                    kind.value,
                    _require_text(text, "text", _MAX_EVENT_TEXT),
                    int(published),
                    task_id,
                    json.dumps(evidence),
                    now,
                ),
            )
        return ProgressEvent(
            request,
            sequence,
            kind,
            text.strip()[:_MAX_EVENT_TEXT],
            published,
            task_id,
            evidence,
            now,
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
        """Persist the last event a destination confirmed, for resumable output."""
        if type(sequence) is not int or sequence < 0:
            raise ValueError("sequence must be a non-negative int")
        conn = self._connection()
        with conn:
            conn.execute(
                "INSERT INTO gateway_delivery_acks (request_id, destination, sequence, at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(request_id, destination) DO UPDATE SET"
                " sequence = excluded.sequence, at = excluded.at",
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
        decision = next(
            (event.text for event in reversed(events) if event.kind is EventKind.DECISION_NEEDED),
            None,
        )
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
            "evidence_ids": evidence,
            "failures": failures,
            "release_receipts": releases,
            "metrics": metrics,
        }

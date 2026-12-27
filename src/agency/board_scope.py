"""Strict identity, partition-key, and durable work-binding boundaries.

Every board, work-queue, Butler retrieval, and Forge link row is partitioned by
a server-computed canonical JSON key ``[realm, workspace_id, human_id]``. A
client, header, URL, or model response can never mint or override a scope.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agency.admission.models import PilotError
from agency.peers.redaction import redact_text
from agency.prototype.board_store import (
    connect_sqlite,
    run_sqlite_read,
    run_sqlite_transaction,
)

if TYPE_CHECKING:
    from agency.gateway.bridge import ButlerGateway
    from agency.gateway.contract import PrincipalBinding
    from agency.prototype.workspaces_api import HumanPrincipal, Workspace

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REALMS = frozenset({"human", "owner", "channel"})
_VALID_STATES = frozenset(
    {
        "queued",
        "running",
        "completed",
        "failed",
        "blocked",
        "cancelled",
        "uncertain",
        "decision_needed",
    }
)

WORK_SCOPE_SCHEMA = """
CREATE TABLE IF NOT EXISTS work_bindings (
    partition         TEXT NOT NULL,
    request_id        TEXT NOT NULL,
    operation         TEXT NOT NULL DEFAULT 'admit',
    fingerprint       TEXT NOT NULL,
    realm             TEXT NOT NULL DEFAULT 'human',
    workspace_id      TEXT NOT NULL DEFAULT '',
    human_id          TEXT NOT NULL DEFAULT '',
    thread_id         TEXT NOT NULL,
    work_id           TEXT NOT NULL,
    parent_request_id TEXT,
    task_id           TEXT,
    forge_job_id      TEXT,
    message           TEXT NOT NULL DEFAULT '',
    state             TEXT NOT NULL DEFAULT 'queued',
    answer            TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (partition, request_id, operation)
);
CREATE INDEX IF NOT EXISTS idx_work_bindings_work
    ON work_bindings (partition, work_id, thread_id);
CREATE INDEX IF NOT EXISTS idx_work_bindings_task
    ON work_bindings (partition, task_id);
CREATE INDEX IF NOT EXISTS idx_work_bindings_forge_job
    ON work_bindings (partition, forge_job_id);
"""


def _validate_id(value: str, *, allow_empty: bool = False) -> str:
    if type(value) is not str:
        raise PilotError("invalid_request")
    if allow_empty and value == "":
        return value
    if _ID_RE.fullmatch(value) is None:
        raise PilotError("invalid_request")
    return value


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def partition_key(realm: str, workspace_id: str, human_id: str) -> str:
    """Compute canonical JSON partition key ``[realm, workspace_id, human_id]``."""
    if realm not in _REALMS:
        raise PilotError("invalid_request")
    _validate_id(workspace_id, allow_empty=(realm == "owner"))
    _validate_id(human_id)
    return json.dumps(
        [realm, workspace_id, human_id],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def request_fingerprint(operation: str, target: str, payload: Any) -> str:
    """SHA-256 fingerprint of canonical JSON for replay verification."""
    raw = json.dumps(
        {"op": operation, "target": target, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class WorkScope:
    """Frozen internal identity binding for one user's work item."""

    realm: str
    workspace_id: str
    human_id: str
    thread_id: str
    work_id: str

    def __post_init__(self) -> None:
        if self.realm not in _REALMS:
            raise PilotError("invalid_request")
        _validate_id(self.workspace_id, allow_empty=(self.realm == "owner"))
        _validate_id(self.human_id)
        _validate_id(self.thread_id, allow_empty=True)
        _validate_id(self.work_id, allow_empty=True)

    @property
    def partition(self) -> str:
        return partition_key(self.realm, self.workspace_id, self.human_id)

    @classmethod
    def base(cls, *, realm: str, workspace_id: str, human_id: str) -> WorkScope:
        """Return a partition-scoped base without a bound thread/work yet."""
        return cls(
            realm=realm,
            workspace_id=workspace_id,
            human_id=human_id,
            thread_id="",
            work_id="",
        )

    def with_work(self, *, thread_id: str, work_id: str) -> WorkScope:
        """Bind a verified thread/work pair inside the same partition."""
        _validate_id(thread_id)
        _validate_id(work_id)
        return WorkScope(
            realm=self.realm,
            workspace_id=self.workspace_id,
            human_id=self.human_id,
            thread_id=thread_id,
            work_id=work_id,
        )


@dataclass(frozen=True)
class WorkBinding:
    """Durable admitted request mapping keyed by ``(partition, request_id, operation)``."""

    partition: str
    request_id: str
    operation: str
    fingerprint: str
    realm: str
    workspace_id: str
    human_id: str
    thread_id: str
    work_id: str
    parent_request_id: str | None
    task_id: str | None
    forge_job_id: str | None
    message: str
    state: str
    answer: str | None
    created_at: str
    updated_at: str

    def scope(self) -> WorkScope:
        return WorkScope(
            realm=self.realm,
            workspace_id=self.workspace_id,
            human_id=self.human_id,
            thread_id=self.thread_id,
            work_id=self.work_id,
        )

    def public_view(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "work_id": self.work_id,
            "thread_id": self.thread_id,
            "parent_request_id": self.parent_request_id,
            "task_id": self.task_id,
            "forge_job_id": self.forge_job_id,
            "state": self.state,
            "answer": self.answer,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _row_to_binding(row: sqlite3.Row) -> WorkBinding:
    state = str(row["state"])
    if state not in _VALID_STATES:
        # A database written before the closed state set (or by direct SQL)
        # can hold a value this code cannot reason about: fail closed instead
        # of surfacing a half-valid binding.
        raise PilotError("store")
    return WorkBinding(
        partition=str(row["partition"]),
        request_id=str(row["request_id"]),
        operation=str(row["operation"]),
        fingerprint=str(row["fingerprint"]),
        realm=str(row["realm"]),
        workspace_id=str(row["workspace_id"]),
        human_id=str(row["human_id"]),
        thread_id=str(row["thread_id"]),
        work_id=str(row["work_id"]),
        parent_request_id=row["parent_request_id"],
        task_id=row["task_id"],
        forge_job_id=row["forge_job_id"],
        message=str(row["message"]),
        state=state,
        answer=row["answer"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def verify_thread_work_sync(
    conn: sqlite3.Connection, partition: str, thread_id: str, work_id: str
) -> bool:
    """Return True iff ``(partition, thread_id, work_id)`` has a durable binding."""
    row = conn.execute(
        "SELECT 1 FROM work_bindings WHERE partition=? AND thread_id=? AND work_id=? LIMIT 1",
        (partition, thread_id, work_id),
    ).fetchone()
    return row is not None


class WorkBindingStore:
    """Durable mapping of ``(partition, request_id, operation)`` to thread/work/task/job."""

    def __init__(self, db_path: str | Path) -> None:
        raw = str(db_path)
        if not raw.strip() or raw == ":memory:":
            raise PilotError("invalid_request")
        self._db_path = raw

    @property
    def db_path(self) -> str:
        return self._db_path

    def initialize(self) -> None:
        conn = connect_sqlite(self._db_path)
        try:
            conn.executescript(WORK_SCOPE_SCHEMA)
        except sqlite3.Error:
            raise PilotError("store") from None
        finally:
            conn.close()

    def admit(
        self,
        base_scope: WorkScope,
        *,
        request_id: str,
        thread_id: str,
        message: str,
        parent_request_id: str | None = None,
        operation: str = "admit",
        state: str = "queued",
    ) -> tuple[WorkBinding, bool]:
        """Atomically admit one request and return ``(binding, replayed)``.

        A new request mints a fresh ``work_id`` UUID. A continuation with
        ``parent_request_id`` inherits ``work_id`` only if the parent exists in
        the exact same partition and thread.
        """
        _validate_id(request_id)
        _validate_id(thread_id)
        _validate_id(operation)
        if parent_request_id is not None:
            _validate_id(parent_request_id)
        if type(message) is not str:
            raise PilotError("invalid_request")
        cleaned = redact_text(message.strip())
        if not cleaned or len(cleaned) > 8000:
            raise PilotError("invalid_request")
        if state not in _VALID_STATES:
            raise PilotError("invalid_request")

        part = base_scope.partition
        fp = request_fingerprint(
            operation,
            f"{part}|{thread_id}",
            {"message": cleaned, "parent_request_id": parent_request_id},
        )

        def work(conn: sqlite3.Connection) -> tuple[WorkBinding, bool]:
            existing = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (part, request_id, operation),
            ).fetchone()
            if existing is not None:
                binding = _row_to_binding(existing)
                if binding.fingerprint != fp:
                    raise PilotError("conflict")
                return binding, True

            if parent_request_id is not None:
                parent_row = conn.execute(
                    "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation='admit'",
                    (part, parent_request_id),
                ).fetchone()
                if parent_row is None:
                    raise PilotError("not_found")
                parent = _row_to_binding(parent_row)
                if parent.thread_id != thread_id:
                    raise PilotError("not_found")
                work_id = parent.work_id
            else:
                work_id = uuid4().hex

            now = _now_iso()
            conn.execute(
                "INSERT INTO work_bindings ("
                "partition, request_id, operation, fingerprint, realm, workspace_id, human_id,"
                "thread_id, work_id, parent_request_id, task_id, forge_job_id, message, state,"
                "answer, created_at, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    part,
                    request_id,
                    operation,
                    fp,
                    base_scope.realm,
                    base_scope.workspace_id,
                    base_scope.human_id,
                    thread_id,
                    work_id,
                    parent_request_id,
                    None,
                    None,
                    cleaned,
                    state,
                    None,
                    now,
                    now,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (part, request_id, operation),
            ).fetchone()
            assert inserted is not None
            return _row_to_binding(inserted), False

        return run_sqlite_transaction(self._db_path, work)

    def get(
        self, partition: str, request_id: str, *, operation: str = "admit"
    ) -> WorkBinding | None:
        _validate_id(request_id)
        _validate_id(operation)

        def work(conn: sqlite3.Connection) -> WorkBinding | None:
            row = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            return None if row is None else _row_to_binding(row)

        return run_sqlite_read(self._db_path, work)

    def get_by_work(self, partition: str, work_id: str) -> list[WorkBinding]:
        _validate_id(work_id)

        def work(conn: sqlite3.Connection) -> list[WorkBinding]:
            rows = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND work_id=? ORDER BY created_at, request_id",
                (partition, work_id),
            ).fetchall()
            return [_row_to_binding(row) for row in rows]

        return run_sqlite_read(self._db_path, work)

    def get_by_task(self, partition: str, task_id: str) -> WorkBinding | None:
        _validate_id(task_id)

        def work(conn: sqlite3.Connection) -> WorkBinding | None:
            row = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND task_id=? ORDER BY created_at DESC LIMIT 1",
                (partition, task_id),
            ).fetchone()
            return None if row is None else _row_to_binding(row)

        return run_sqlite_read(self._db_path, work)

    def get_by_forge_job(self, partition: str, job_id: str) -> WorkBinding | None:
        _validate_id(job_id)

        def work(conn: sqlite3.Connection) -> WorkBinding | None:
            row = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND forge_job_id=? ORDER BY created_at DESC LIMIT 1",
                (partition, job_id),
            ).fetchone()
            return None if row is None else _row_to_binding(row)

        return run_sqlite_read(self._db_path, work)

    def link_task(
        self, partition: str, request_id: str, task_id: str, *, operation: str = "admit"
    ) -> WorkBinding:
        _validate_id(request_id)
        _validate_id(task_id)

        def work(conn: sqlite3.Connection) -> WorkBinding:
            row = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            if row is None:
                raise PilotError("not_found")
            now = _now_iso()
            conn.execute(
                "UPDATE work_bindings SET task_id=?, updated_at=? WHERE partition=? AND request_id=? AND operation=?",
                (task_id, now, partition, request_id, operation),
            )
            updated = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            assert updated is not None
            return _row_to_binding(updated)

        return run_sqlite_transaction(self._db_path, work)

    def link_forge_job(
        self, partition: str, request_id: str, forge_job_id: str, *, operation: str = "admit"
    ) -> WorkBinding:
        _validate_id(request_id)
        _validate_id(forge_job_id)

        def work(conn: sqlite3.Connection) -> WorkBinding:
            row = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            if row is None:
                raise PilotError("not_found")
            now = _now_iso()
            conn.execute(
                "UPDATE work_bindings SET forge_job_id=?, updated_at=? WHERE partition=? AND request_id=? AND operation=?",
                (forge_job_id, now, partition, request_id, operation),
            )
            updated = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            assert updated is not None
            return _row_to_binding(updated)

        return run_sqlite_transaction(self._db_path, work)

    def update_state(
        self,
        partition: str,
        request_id: str,
        *,
        state: str,
        answer: str | None = None,
        operation: str = "admit",
    ) -> WorkBinding:
        _validate_id(request_id)
        if state not in _VALID_STATES:
            raise PilotError("invalid_request")
        safe_answer = redact_text(answer) if answer is not None else None

        def work(conn: sqlite3.Connection) -> WorkBinding:
            row = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            if row is None:
                raise PilotError("not_found")
            now = _now_iso()
            conn.execute(
                "UPDATE work_bindings SET state=?, answer=COALESCE(?, answer), updated_at=? "
                "WHERE partition=? AND request_id=? AND operation=?",
                (state, safe_answer, now, partition, request_id, operation),
            )
            updated = conn.execute(
                "SELECT * FROM work_bindings WHERE partition=? AND request_id=? AND operation=?",
                (partition, request_id, operation),
            ).fetchone()
            assert updated is not None
            return _row_to_binding(updated)

        return run_sqlite_transaction(self._db_path, work)

    def mark_interrupted_queued(self) -> int:
        """Fail closed on bindings whose queue admission never completed.

        A binding is committed before its queue row exists. At startup any
        binding still ``queued`` without a task has no live worker, so it is
        marked ``uncertain`` and never auto-resumed - the same interrupted-work
        rule the owner store applies. Returns the number reconciled.
        """
        now = _now_iso()

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE work_bindings SET state='uncertain', updated_at=? "
                "WHERE state='queued' AND task_id IS NULL",
                (now,),
            ).rowcount

        return run_sqlite_transaction(self._db_path, work)


def require_human_scope(
    principal: HumanPrincipal,
    workspace_id: str,
    *,
    action: str | None = None,
    thread_id: str | None = None,
    require_thread_owner: bool = True,
) -> Workspace:
    """Recheck membership, optional action, and optional thread ownership now."""
    from agency.prototype.workspaces_api import require_action, require_member, require_resource

    workspace = require_member(principal, workspace_id)
    if action is not None:
        require_action(principal, workspace, action)
    if thread_id is not None:
        view = require_resource(principal, workspace_id, "thread", thread_id)
        if require_thread_owner and view.get("owner_human_id") != principal.human_id:
            raise PilotError("not_found")
    return workspace


def recheck_gateway_scope(
    gateway: ButlerGateway,
    binding: PrincipalBinding,
    *,
    thread_id: str,
    destination_id: str,
    request_id: str | None = None,
    write: bool = False,
) -> WorkScope:
    """Re-verify channel binding, thread grant, and optional admitted request."""
    current = gateway._recheck_binding(binding)
    gateway.authorize_thread(
        current,
        thread_id=thread_id,
        destination_id=destination_id,
        write=write,
    )
    if request_id is not None:
        record = gateway.scoped_request(current, request_id)
        if record.thread_id != thread_id or record.destination != destination_id:
            raise PilotError("not_found")
    return WorkScope(
        realm="channel",
        workspace_id=current.installation_id or current.platform,
        human_id=current.account_id,
        thread_id=thread_id,
        work_id=request_id or "",
    )


__all__ = [
    "WORK_SCOPE_SCHEMA",
    "WorkBinding",
    "WorkBindingStore",
    "WorkScope",
    "partition_key",
    "recheck_gateway_scope",
    "request_fingerprint",
    "require_human_scope",
    "verify_thread_work_sync",
]

"""Versioned external agent intake over durable, workspace-scoped state."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from typing import Annotated, Any, ParamSpec

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.admission.models import OwnerPrincipal, PilotError
from agency.admission.service import OwnerPilotService
from agency.prototype.owner_guard import guard_owner_request
from agency.prototype.pilot import pilot_error_response

machine_router = APIRouter(prefix="/api/agent-intake/v1", tags=["machine-intake"])
review_router = APIRouter(prefix="/api/pilot", tags=["owner-intake-review"])
router = review_router

STORE_ATTR = "agent_intake_store"
DB_ATTR = "agent_intake_db"
DISPATCHER_ATTR = "agent_intake_dispatcher"
DEFAULT_DB = "data/agent_intake.sqlite3"

WORK_TYPES = ("research", "marketing", "coding", "software_build")
STATES = (
    "received",
    "needs_review",
    "needs_clarification",
    "accepted",
    "declined",
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "uncertain",
)
RESOURCE_KINDS = ("project", "repository", "task", "thread", "forge_job")
_TERMINAL = frozenset({"completed", "failed", "cancelled", "declined", "uncertain"})
_CREDENTIAL_RE = re.compile(r"agi_[A-Za-z0-9_-]{32,128}\Z")
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_MAX_BODY = 32768
_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50
_MAX_REQUESTS_PER_CLIENT = 1000
_MAX_REQUESTS_PER_WORKSPACE = 5000
_STORE_LOCK = threading.Lock()
_REASONS = {
    "unauthorized": "machine credential or owner authentication required",
    "forbidden": "credential lacks authority for this workspace or operation",
    "not_found": "resource not found in the authenticated scope",
    "conflict": "request ID or version conflicts with durable state",
    "too_large": "request body exceeds the bound",
    "media": "application/json body required",
    "invalid_request": "body or parameters failed strict validation",
    "quota": "per-client or per-workspace quota exhausted",
    "disabled": "required authority or service is unavailable",
    "uncertainty": "execution settlement could not be proven",
}

RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
OpaqueId = Annotated[str, Field(min_length=1, max_length=128)]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Goal = Annotated[str, Field(min_length=1, max_length=8000)]
Reason = Annotated[str, Field(min_length=0, max_length=2000)]
WorkType = Annotated[str, Field(pattern=r"^(research|marketing|coding|software_build)$")]
ResourceKind = Annotated[str, Field(pattern=r"^(project|repository|task|thread|forge_job)$")]

_P = ParamSpec("_P")


class ResourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: ResourceKind
    id: OpaqueId


class NewIntakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: RequestId
    title: Title
    goal: Goal
    work_type: WorkType
    acceptance_criteria: (
        Annotated[
            list[Annotated[str, Field(min_length=1, max_length=1000)]],
            Field(max_length=16),
        ]
        | None
    ) = None
    resource_refs: Annotated[list[ResourceRef], Field(max_length=8)] | None = None
    test_paths: (
        Annotated[
            list[Annotated[str, Field(min_length=1, max_length=1000)]],
            Field(max_length=16),
        ]
        | None
    ) = None
    acceptance_ids: (
        Annotated[
            list[Annotated[str, Field(min_length=1, max_length=64)]],
            Field(max_length=16),
        ]
        | None
    ) = None
    contract_sha256: Annotated[str, Field(pattern=r"^([0-9a-fA-F]{64})?$", max_length=64)] = ""


class CancelIntakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: RequestId


class NewConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: RequestId
    display_name: Title
    connector_type: Annotated[str, Field(min_length=1, max_length=64)]
    workspace_id: OpaqueId
    allowed_work_types: Annotated[list[WorkType], Field(min_length=1, max_length=4)]
    allowed_resource_refs: Annotated[list[ResourceRef], Field(max_length=8)] = Field(
        default_factory=list
    )
    request_limit: Annotated[int, Field(ge=1, le=_MAX_REQUESTS_PER_CLIENT)] = 20
    can_cancel: bool = False


class PatchConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Annotated[int, Field(ge=1, le=2**31 - 1)]
    display_name: Title | None = None
    allowed_work_types: Annotated[list[WorkType], Field(min_length=1, max_length=4)] | None = None
    status: Annotated[str, Field(pattern=r"^(active|paused)$")] | None = None
    rotate: bool = False


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: RequestId | None = None
    version: Annotated[int, Field(ge=1, le=2**31 - 1)]
    decision: Annotated[str, Field(pattern=r"^(accept|request_clarification|decline)$")]
    reason: Reason = ""


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def canonical_digest(body: dict[str, Any]) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def credential_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"


def new_credential() -> str:
    return "agi_" + secrets.token_urlsafe(32)


def _valid_id(value: str) -> bool:
    return type(value) is str and _ID_RE.fullmatch(value) is not None


def _error(code: str, reason: str) -> JSONResponse:
    body = json.loads(bytes(pilot_error_response(PilotError(code)).body))
    body["error"] = "Intake request denied."
    body["reason"] = _REASONS.get(reason, reason)
    return JSONResponse(status_code=PilotError(code).status_code, content=body)


def _safe(
    handler: Callable[_P, Awaitable[JSONResponse]],
) -> Callable[_P, Awaitable[JSONResponse]]:
    @wraps(handler)
    async def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> JSONResponse:
        try:
            return await handler(*args, **kwargs)
        except PilotError as exc:
            return _error(exc.code, exc.code)
        except (ValueError, TypeError, KeyError, sqlite3.Error, OSError):
            return _error("disabled", "internal_error")

    return wrapped


class IntakeStore:
    """Durable SQLite projection of connections, requests and routings."""

    def __init__(self, db_path: str | Path) -> None:
        path = Path(db_path)
        if not path.is_absolute() or path == Path(":"):
            raise PilotError("disabled")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(path)
        self.lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS connections ("
                "id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, "
                "display_name TEXT NOT NULL, connector_type TEXT NOT NULL, "
                "allowed_work_types TEXT NOT NULL, allowed_resource_refs TEXT NOT NULL, "
                "request_limit INTEGER NOT NULL, can_cancel INTEGER NOT NULL, "
                "status TEXT NOT NULL, credential_digest TEXT NOT NULL UNIQUE, "
                "version INTEGER NOT NULL, created_at TEXT NOT NULL, rotated_at TEXT, "
                "last_accepted_at TEXT);"
                "CREATE TABLE IF NOT EXISTS requests ("
                "id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, connection_id TEXT NOT NULL, "
                "client_id TEXT NOT NULL, request_id TEXT NOT NULL, operation TEXT NOT NULL, "
                "fingerprint TEXT NOT NULL, title TEXT NOT NULL, goal TEXT NOT NULL, "
                "work_type TEXT NOT NULL, acceptance_criteria TEXT NOT NULL, "
                "resource_refs TEXT NOT NULL, test_paths TEXT NOT NULL DEFAULT '[]', "
                "acceptance_ids TEXT NOT NULL DEFAULT '[]', "
                "contract_sha256 TEXT NOT NULL DEFAULT '', "
                "requested_by TEXT NOT NULL, source TEXT NOT NULL, "
                "requester_kind TEXT NOT NULL DEFAULT 'external_agent', "
                "proposed_destination TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL, "
                "decision TEXT, decision_reason TEXT, decided_by TEXT, "
                "stop_requested INTEGER NOT NULL DEFAULT 0, output_summary TEXT, result_ref TEXT, "
                "submitted_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "UNIQUE(workspace_id, client_id, request_id, operation));"
                "CREATE TABLE IF NOT EXISTS destinations ("
                "receipt_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, "
                "destination_kind TEXT NOT NULL, destination_id TEXT NOT NULL, "
                "created_at TEXT NOT NULL);"
                "CREATE INDEX IF NOT EXISTS idx_intake_requests_workspace "
                "ON requests(workspace_id, submitted_at);"
                "CREATE INDEX IF NOT EXISTS idx_intake_requests_connection "
                "ON requests(connection_id);"
            )
            columns = {str(r[1]) for r in conn.execute("PRAGMA table_info(requests)").fetchall()}
            for column, ddl in (
                (
                    "test_paths",
                    "ALTER TABLE requests ADD COLUMN test_paths TEXT NOT NULL DEFAULT '[]'",
                ),
                (
                    "acceptance_ids",
                    "ALTER TABLE requests ADD COLUMN acceptance_ids TEXT NOT NULL DEFAULT '[]'",
                ),
                (
                    "contract_sha256",
                    "ALTER TABLE requests ADD COLUMN contract_sha256 TEXT NOT NULL DEFAULT ''",
                ),
            ):
                if column not in columns:
                    conn.execute(ddl)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._db_path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def _one(self, sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
        with self.lock, self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def _all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        with self.lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    @staticmethod
    def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
        keys = list(row)
        conn.execute(
            f"INSERT INTO {table}({','.join(keys)}) VALUES({','.join(':' + key for key in keys)})",
            row,
        )

    @staticmethod
    def _update(
        conn: sqlite3.Connection,
        table: str,
        row: dict[str, Any],
        keys: list[str],
        key: str = "id",
    ) -> None:
        assignments = ",".join(f"{name}=:{name}" for name in keys)
        conn.execute(f"UPDATE {table} SET {assignments} WHERE {key}=:{key}", row)

    def create_connection(
        self, owner_id: str, payload: NewConnection
    ) -> tuple[dict[str, Any], str]:
        token = new_credential()
        row = {
            "id": new_id("conn"),
            "owner_id": owner_id,
            "workspace_id": payload.workspace_id,
            "display_name": payload.display_name,
            "connector_type": payload.connector_type,
            "allowed_work_types": json.dumps(list(payload.allowed_work_types)),
            "allowed_resource_refs": json.dumps(
                [ref.model_dump() for ref in payload.allowed_resource_refs]
            ),
            "request_limit": payload.request_limit,
            "can_cancel": int(payload.can_cancel),
            "status": "active",
            "credential_digest": credential_digest(token),
            "version": 1,
            "created_at": now_iso(),
            "rotated_at": None,
            "last_accepted_at": None,
        }
        try:
            with self._tx() as conn:
                self._insert(conn, "connections", row)
        except sqlite3.IntegrityError:
            raise PilotError("conflict") from None
        return connection_view(row), token

    def list_connections(self, owner_id: str) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT * FROM connections WHERE owner_id=? ORDER BY created_at, id", (owner_id,)
        )
        return [connection_view(row) for row in rows]

    def connection_by_digest(self, digest: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM connections WHERE credential_digest=?", (digest,))

    def patch_connection(
        self, owner_id: str, connection_id: str, payload: PatchConnection
    ) -> tuple[dict[str, Any] | None, str | None, bool]:
        changes: dict[str, Any] = {}
        token: str | None = None
        if payload.display_name is not None:
            changes["display_name"] = payload.display_name
        if payload.allowed_work_types is not None:
            changes["allowed_work_types"] = json.dumps(list(payload.allowed_work_types))
        if payload.status is not None:
            changes["status"] = payload.status
        if payload.rotate:
            token = new_credential()
            changes["credential_digest"] = credential_digest(token)
            changes["rotated_at"] = now_iso()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM connections WHERE owner_id=? AND id=?",
                (owner_id, connection_id),
            ).fetchone()
            if row is None:
                return None, None, False
            current = dict(row)
            if current["status"] == "revoked" or current["version"] != payload.version:
                return connection_view(current), None, True
            if payload.rotate and changes["credential_digest"] == current["credential_digest"]:
                raise PilotError("conflict")
            updated = dict(current)
            updated.update(changes)
            updated["version"] = current["version"] + 1
            assignments = ", ".join(f"{key}=:{key}" for key in changes) + ", version=:version"
            conn.execute(
                f"UPDATE connections SET {assignments} WHERE id=:id",
                {**changes, "version": updated["version"], "id": connection_id},
            )
        return connection_view(updated), token, False

    def revoke_connection(self, owner_id: str, connection_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM connections WHERE owner_id=? AND id=?",
                (owner_id, connection_id),
            ).fetchone()
            if row is None:
                return None
            current = dict(row)
            if current["status"] != "revoked":
                conn.execute(
                    "UPDATE connections SET status='revoked', version=version+1 WHERE id=?",
                    (connection_id,),
                )
                current["status"] = "revoked"
                current["version"] += 1
        return connection_view(current)

    def touch_accepted(self, connection_id: str) -> None:
        with self.lock, self._connect() as conn:
            conn.execute(
                "UPDATE connections SET last_accepted_at=? WHERE id=?", (now_iso(), connection_id)
            )

    def submit(
        self,
        *,
        connection: dict[str, Any],
        payload: NewIntakeRequest,
        fingerprint: str,
        refs: list[dict[str, str]],
    ) -> tuple[dict[str, Any], bool]:
        client_id = str(connection["id"])
        workspace_id = str(connection["workspace_id"])
        lookup = (
            "SELECT * FROM requests WHERE workspace_id=? AND client_id=? "
            "AND request_id=? AND operation='submit'"
        )
        try:
            with self._tx() as conn:
                existing = conn.execute(
                    lookup, (workspace_id, client_id, payload.request_id)
                ).fetchone()
                if existing is not None:
                    row = dict(existing)
                    if row["fingerprint"] != fingerprint:
                        raise PilotError("conflict")
                    return receipt_view(row), True
                used = conn.execute(
                    "SELECT COUNT(*) FROM requests WHERE connection_id=?", (client_id,)
                ).fetchone()[0]
                total = conn.execute(
                    "SELECT COUNT(*) FROM requests WHERE workspace_id=?", (workspace_id,)
                ).fetchone()[0]
                if used >= int(connection["request_limit"]) or total >= _MAX_REQUESTS_PER_WORKSPACE:
                    raise PilotError("quota")
                row = {
                    "id": new_id("req"),
                    "workspace_id": workspace_id,
                    "connection_id": client_id,
                    "client_id": client_id,
                    "request_id": payload.request_id,
                    "operation": "submit",
                    "fingerprint": fingerprint,
                    "title": payload.title,
                    "goal": payload.goal,
                    "work_type": payload.work_type,
                    "acceptance_criteria": json.dumps(payload.acceptance_criteria or []),
                    "resource_refs": json.dumps(refs),
                    "test_paths": json.dumps(payload.test_paths or []),
                    "acceptance_ids": json.dumps(payload.acceptance_ids or []),
                    "contract_sha256": payload.contract_sha256 or "",
                    "requested_by": connection["display_name"],
                    "source": connection["connector_type"],
                    "requester_kind": "external_agent",
                    "proposed_destination": self._destination(payload.work_type),
                    "state": "needs_review",
                    "version": 1,
                    "decision": None,
                    "decision_reason": None,
                    "decided_by": None,
                    "stop_requested": 0,
                    "output_summary": None,
                    "result_ref": None,
                    "submitted_at": now_iso(),
                    "updated_at": now_iso(),
                }
                self._insert(conn, "requests", row)
        except sqlite3.IntegrityError:
            existing = self._one(lookup, (workspace_id, client_id, payload.request_id))
            if existing is None or existing["fingerprint"] != fingerprint:
                raise PilotError("conflict") from None
            return receipt_view(existing), True
        return receipt_view(row), False

    @staticmethod
    def _destination(work_type: str) -> str:
        return {
            "research": "research_capability",
            "marketing": "marketing_workflow",
            "coding": "coding_agent",
            "software_build": "forge_work_order",
        }[work_type]

    def get_request(
        self, workspace_id: str, client_id: str, receipt_id: str
    ) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM requests WHERE workspace_id=? AND client_id=? AND id=?",
            (workspace_id, client_id, receipt_id),
        )

    def owned_receipt(self, owner_id: str, receipt_id: str) -> dict[str, Any] | None:
        return self._one(
            """SELECT r.* FROM requests r JOIN connections c ON c.id=r.connection_id
               WHERE r.id=? AND c.owner_id=?""",
            (receipt_id, owner_id),
        )

    def incoming(
        self,
        *,
        owner_id: str,
        workspace_id: str | None,
        status: str | None,
        kind: str | None,
        connection_id: str | None,
        limit: int,
        cursor: str | None,
        secret: str,
    ) -> tuple[list[dict[str, Any]], str | None]:
        clauses = ["c.owner_id=?"]
        params: list[Any] = [owner_id]
        if workspace_id is not None:
            clauses.append("r.workspace_id=?")
            params.append(workspace_id)
        if status is not None:
            clauses.append("r.state=?")
            params.append(status)
        if kind is not None:
            clauses.append("r.requester_kind=?")
            params.append(kind)
        if connection_id is not None:
            clauses.append("r.connection_id=?")
            params.append(connection_id)
        if cursor is not None:
            cutoff = _sequence(secret, owner_id, cursor)
            clauses.append("r.rowid < ?")
            params.append(cutoff)
        params.append(limit + 1)
        rows = self._all(
            "SELECT r.rowid AS seq, r.* FROM requests r JOIN connections c ON c.id=r.connection_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY r.rowid DESC LIMIT ?",
            tuple(params),
        )
        page = rows[:limit]
        next_cursor = (
            _cursor(secret, owner_id, int(page[-1]["seq"])) if len(rows) > limit and page else None
        )
        return [incoming_view(row) for row in page], next_cursor

    def decide(
        self,
        *,
        owner_id: str,
        workspace_id: str | None,
        receipt_id: str,
        version: int,
        decision: str,
        reason: str,
        actor: str,
    ) -> tuple[dict[str, Any] | None, bool]:
        state = {
            "accept": "accepted",
            "request_clarification": "needs_clarification",
            "decline": "declined",
        }[decision]
        sql = """SELECT r.* FROM requests r JOIN connections c ON c.id=r.connection_id
                 WHERE r.id=? AND c.owner_id=?"""
        params: tuple[Any, ...] = (receipt_id, owner_id)
        if workspace_id is not None:
            sql += " AND r.workspace_id=?"
            params += (workspace_id,)
        try:
            with self._tx() as conn:
                row = conn.execute(sql, params).fetchone()
                if row is None:
                    return None, False
                current = dict(row)
                if current["version"] != version or current["decision"] not in (
                    None,
                    "request_clarification",
                ):
                    return current, False
                updated = dict(current)
                updated.update(
                    {
                        "state": state,
                        "decision": decision,
                        "decision_reason": reason,
                        "decided_by": actor,
                        "version": current["version"] + 1,
                        "updated_at": now_iso(),
                    }
                )
                self._update(
                    conn,
                    "requests",
                    updated,
                    ["state", "decision", "decision_reason", "decided_by", "version", "updated_at"],
                )
                if decision == "accept":
                    self._insert(
                        conn,
                        "destinations",
                        {
                            "receipt_id": receipt_id,
                            "workspace_id": current["workspace_id"],
                            "destination_kind": (
                                "forge_job" if current["work_type"] == "software_build" else "task"
                            ),
                            "destination_id": new_id("dest"),
                            "created_at": now_iso(),
                        },
                    )
        except sqlite3.IntegrityError:
            return current, False
        return updated, True

    def set_route_result(self, receipt_id: str, result: dict[str, Any]) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM requests WHERE id=?", (receipt_id,)).fetchone()
            if row is None:
                return None
            current = dict(row)
            state = str(result.get("state", "queued"))
            if state not in STATES or state in {"received", "needs_review"}:
                state = "uncertain"
            updated = dict(current)
            updated.update(
                {
                    "state": state,
                    "output_summary": str(result.get("output_summary", ""))[:2000] or None,
                    "result_ref": str(result.get("id", ""))[:128] or None,
                    "version": current["version"] + 1,
                    "updated_at": now_iso(),
                }
            )
            self._update(
                conn,
                "requests",
                updated,
                ["state", "output_summary", "result_ref", "version", "updated_at"],
            )
        return updated

    def mark_failed_route(self, receipt_id: str) -> dict[str, Any] | None:
        return self.set_route_result(receipt_id, {"state": "uncertain"})

    def mark_stop(
        self, receipt_id: str, request_id: str, workspace_id: str, client_id: str
    ) -> tuple[dict[str, Any] | None, bool]:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE id=? AND workspace_id=? AND client_id=?",
                (receipt_id, workspace_id, client_id),
            ).fetchone()
            if row is None:
                return None, False
            current = dict(row)
            if current["request_id"] != request_id:
                raise PilotError("conflict")
            if current["stop_requested"]:
                return current, True
            updated = dict(current)
            updated.update(
                {"stop_requested": 1, "version": current["version"] + 1, "updated_at": now_iso()}
            )
            self._update(conn, "requests", updated, ["stop_requested", "version", "updated_at"])
        return updated, False

    def settle_cancel(self, receipt_id: str) -> None:
        with self.lock, self._connect() as conn:
            conn.execute(
                "UPDATE requests SET state='cancelled', updated_at=? WHERE id=? AND state NOT IN "
                "('completed', 'failed', 'declined', 'cancelled', 'uncertain')",
                (now_iso(), receipt_id),
            )


def connection_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "workspace_id": row["workspace_id"],
        "display_name": row["display_name"],
        "connector_type": row["connector_type"],
        "allowed_work_types": json.loads(row["allowed_work_types"]),
        "allowed_resource_refs": json.loads(row["allowed_resource_refs"]),
        "request_limit": row["request_limit"],
        "can_cancel": bool(row["can_cancel"]),
        "status": row["status"],
        "version": row["version"],
        "created_at": row["created_at"],
        "rotated_at": row["rotated_at"],
        "last_accepted_at": row["last_accepted_at"],
    }


def receipt_view(row: dict[str, Any]) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": row["id"],
        "request_id": row["request_id"],
        "state": row["state"],
        "updated_at": row["updated_at"],
    }
    if row["decision_reason"] is not None:
        view["decision_reason"] = row["decision_reason"]
    if row["output_summary"] is not None:
        view["output_summary"] = row["output_summary"]
    if row["result_ref"] is not None:
        view["result_ref"] = row["result_ref"]
    return view


def incoming_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "request_id": row["request_id"],
        "workspace_id": row["workspace_id"],
        "state": row["state"],
        "version": row["version"],
        "requested_by": row["requested_by"],
        "source": row["source"],
        "connector_instance": row["connection_id"],
        "work_type": row["work_type"],
        "title": row["title"],
        "goal": row["goal"],
        "proposed_destination": row["proposed_destination"],
        "scope": json.loads(row["resource_refs"]),
        "resource_refs": json.loads(row["resource_refs"]),
        "acceptance_criteria": json.loads(row["acceptance_criteria"]),
        "test_paths": json.loads(row.get("test_paths") or "[]"),
        "acceptance_ids": json.loads(row.get("acceptance_ids") or "[]"),
        "contract_sha256": row.get("contract_sha256") or "",
        "decision": row["decision"],
        "decision_reason": row["decision_reason"],
        "decided_by": row["decided_by"],
        "stop_requested": bool(row["stop_requested"]),
        "output_summary": row["output_summary"],
        "result_ref": row["result_ref"],
        "submitted_at": row["submitted_at"],
    }


def _cursor(secret: str, owner_id: str, sequence: int) -> str:
    payload = f"{owner_id}:{sequence}".encode()
    mac = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(payload + mac).decode("ascii").rstrip("=")


def _sequence(secret: str, owner_id: str, cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if len(raw) <= 16 or len(cursor) > 256:
            raise ValueError
        payload, mac = raw[:-16], raw[-16:]
        expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            raise ValueError
        owner, value = payload.decode("utf-8").split(":", 1)
        if owner != owner_id or not value.isdigit():
            raise ValueError
        return int(value)
    except (ValueError, UnicodeError, TypeError):
        raise PilotError("invalid_request") from None


def store_for(request: Request) -> IntakeStore:
    store = getattr(request.app.state, STORE_ATTR, None)
    if isinstance(store, IntakeStore):
        return store
    with _STORE_LOCK:
        store = getattr(request.app.state, STORE_ATTR, None)
        if isinstance(store, IntakeStore):
            return store
        configured = getattr(request.app.state, DB_ATTR, None)
        if isinstance(configured, (str, Path)):
            path: str | Path = configured
        else:
            path = str(Path(os.getenv("AGENCY_AGENT_INTAKE_DB", DEFAULT_DB)).resolve())
        store = IntakeStore(path)
        setattr(request.app.state, STORE_ATTR, store)
    return store


def dispatcher_for(request: Request) -> IntakeDispatcher:
    dispatcher = getattr(request.app.state, DISPATCHER_ATTR, None)
    if isinstance(dispatcher, IntakeDispatcher):
        return dispatcher
    created = IntakeDispatcher()
    setattr(request.app.state, DISPATCHER_ATTR, created)
    return created


def _header(request: Request, name: bytes) -> str | None:
    values = [value for key, value in request.scope["headers"] if key.lower() == name]
    if len(values) > 1:
        raise PilotError("unauthorized")
    if not values:
        return None
    value = values[0]
    if len(value) > 512 or any(byte < 32 or byte > 126 for byte in value):
        raise PilotError("unauthorized")
    return str(value.decode("ascii"))


def _reject_constant(value: str) -> None:
    raise ValueError("Non-JSON constant")


async def _machine_body(request: Request) -> dict[str, Any]:
    media = _header(request, b"content-type")
    if (
        media is None
        or re.fullmatch(
            r"application/json(?: *; *charset *= *(?:utf-8|\"utf-8\"))? *", media, re.IGNORECASE
        )
        is None
    ):
        raise PilotError("media")
    encoding = _header(request, b"content-encoding")
    if encoding is not None and encoding.lower() != "identity":
        raise PilotError("media")
    length = _header(request, b"content-length")
    if length is not None and (re.fullmatch(r"[0-9]+", length) is None or int(length) > _MAX_BODY):
        raise PilotError("too_large")
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > _MAX_BODY:
                raise PilotError("too_large")
            body.extend(chunk)
    except PilotError:
        raise
    except Exception:  # noqa: BLE001 — sanitize transport failures.
        raise PilotError("invalid_request") from None
    if length is not None and len(body) != int(length):
        raise PilotError("invalid_request")
    try:
        decoded = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise PilotError("invalid_request") from None
    if not isinstance(decoded, dict):
        raise PilotError("invalid_request")
    return decoded


async def _machine(
    request: Request, workspace_id: str, *, write: bool = False
) -> tuple[IntakeStore, dict[str, Any], dict[str, Any] | None]:
    if not _valid_id(workspace_id):
        raise PilotError("invalid_request")
    authorization = _header(request, b"authorization")
    if authorization is None or not authorization.startswith("Bearer "):
        raise PilotError("unauthorized")
    token = authorization[len("Bearer ") :]
    if not _CREDENTIAL_RE.fullmatch(token):
        raise PilotError("unauthorized")
    store = store_for(request)
    connection = store.connection_by_digest(credential_digest(token))
    if connection is None:
        raise PilotError("unauthorized")
    if connection["status"] != "active":
        raise PilotError("forbidden")
    if connection["workspace_id"] != workspace_id:
        raise PilotError("forbidden")
    store.touch_accepted(str(connection["id"]))
    body = await _machine_body(request) if write else None
    return store, connection, body


async def _owner(
    request: Request, *, write: bool = False
) -> tuple[IntakeStore, OwnerPrincipal, dict[str, Any] | None]:
    principal, body = await guard_owner_request(
        request,
        getattr(request.app.state, "owner_authenticator", None),
        csrf_token=getattr(request.app.state, "csrf_token", None),
        write=write,
    )
    return store_for(request), principal, body


def _resolve_refs(payload: NewIntakeRequest, connection: dict[str, Any]) -> list[dict[str, str]]:
    allowed = {
        (str(ref["kind"]), str(ref["id"]))
        for ref in json.loads(connection["allowed_resource_refs"])
    }
    refs: list[dict[str, str]] = []
    for ref in payload.resource_refs or []:
        value = {"kind": ref.kind, "id": ref.id}
        if value["kind"] not in RESOURCE_KINDS or (value["kind"], value["id"]) not in allowed:
            raise PilotError("invalid_request")
        refs.append(value)
    return refs


def _validate_choice(value: str | None, choices: tuple[str, ...]) -> None:
    if value is not None and value not in choices:
        raise PilotError("invalid_request")


class IntakeDispatcher:
    """Route accepted intake through the existing admission services only."""

    async def route(
        self,
        request: Request,
        principal: OwnerPrincipal,
        row: dict[str, Any],
    ) -> dict[str, Any]:
        from agency.admission.models import OwnerTaskRequest
        from agency.prototype.forge_api import ForgeJobRequest, _call

        pilot = getattr(request.app.state, "pilot", None)
        if type(pilot) is not OwnerPilotService:
            raise PilotError("disabled")
        bound = f"intake-{row['id']}"
        task_bound = f"intake-task-{row['id']}"
        if row["work_type"] == "software_build":
            acceptance = [str(item)[:1000] for item in json.loads(row["acceptance_criteria"])][:16]
            test_paths = [str(item)[:1000] for item in json.loads(row.get("test_paths") or "[]")][
                :16
            ]
            acceptance_ids = tuple(
                str(item)[:64] for item in json.loads(row.get("acceptance_ids") or "[]")
            )[:16]
            contract = str(row.get("contract_sha256") or "")
            payload = ForgeJobRequest(
                request_id=bound,
                title=str(row["title"])[:200],
                task=str(row["goal"])[:8000],
                acceptance=acceptance,
                test_paths=test_paths,
                language="",
                authorize_code=bool(
                    test_paths and acceptance and all(x.strip() for x in acceptance)
                )
                and not contract,
            )
            fingerprint = canonical_digest(payload.model_dump(mode="json"))
            submit_kwargs: dict[str, Any] = {"scope": "code"}
            if contract:
                submit_kwargs["contract_sha256"] = contract
                submit_kwargs["acceptance_ids"] = acceptance_ids
            elif payload.authorize_code:
                submit_kwargs["approving_owner"] = principal.owner_id
            job, _ = _call(
                request,
                lambda gateway: gateway.submit(
                    request_id=bound, fingerprint=fingerprint, payload=payload, **submit_kwargs
                ),
            )
            return {"id": job["job_id"], "state": "queued", "output_summary": "work order queued"}
        _receipt, thread = await pilot.create_thread(
            principal, f"intake-thread-{row['id']}", str(row["title"])[:120]
        )
        message = (
            str(row["goal"])[:7000]
            + "\nAcceptance: "
            + ", ".join(str(item)[:200] for item in json.loads(row["acceptance_criteria"]))[:900]
        )
        view = await pilot.submit(
            principal,
            OwnerTaskRequest(request_id=task_bound, thread_id=thread.id, message=message[:8000]),
        )
        return {"id": view.task_id, "state": "queued", "output_summary": "task admitted"}

    async def cancel(self, request: Request, row: dict[str, Any]) -> bool:
        return False


@machine_router.post("/workspaces/{workspace_id}/requests")
@_safe
async def submit_request(request: Request, workspace_id: str) -> JSONResponse:
    store, connection, body = await _machine(request, workspace_id, write=True)
    assert body is not None
    try:
        payload = NewIntakeRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if payload.work_type not in json.loads(connection["allowed_work_types"]):
        raise PilotError("forbidden")
    refs = _resolve_refs(payload, connection)
    receipt, replayed = store.submit(
        connection=connection, payload=payload, fingerprint=canonical_digest(body), refs=refs
    )
    return JSONResponse(
        status_code=200 if replayed else 202,
        content={"receipt": receipt, "replayed": replayed},
    )


@machine_router.get("/workspaces/{workspace_id}/requests/{receipt_id}")
@_safe
async def read_request(request: Request, workspace_id: str, receipt_id: str) -> JSONResponse:
    store, connection, _ = await _machine(request, workspace_id)
    if not _valid_id(receipt_id):
        raise PilotError("not_found")
    row = store.get_request(workspace_id, str(connection["id"]), receipt_id)
    if row is None:
        raise PilotError("not_found")
    return JSONResponse(content=receipt_view(row))


@machine_router.post("/workspaces/{workspace_id}/requests/{receipt_id}/cancel")
@_safe
async def cancel_request(request: Request, workspace_id: str, receipt_id: str) -> JSONResponse:
    store, connection, body = await _machine(request, workspace_id, write=True)
    assert body is not None
    if not connection["can_cancel"]:
        raise PilotError("forbidden")
    try:
        payload = CancelIntakeRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if not _valid_id(receipt_id):
        raise PilotError("not_found")
    row, replayed = store.mark_stop(
        receipt_id, payload.request_id, workspace_id, str(connection["id"])
    )
    if row is None:
        raise PilotError("not_found")
    if (
        not replayed
        and row["state"] not in _TERMINAL
        and await dispatcher_for(request).cancel(request, row)
    ):
        store.settle_cancel(receipt_id)
        row = store.get_request(workspace_id, str(connection["id"]), receipt_id) or row
    return JSONResponse(
        content={
            "id": row["id"],
            "request_id": row["request_id"],
            "state": row["state"],
            "stop_requested": bool(row["stop_requested"]),
            "replayed": replayed,
        }
    )


@review_router.get("/incoming")
@_safe
async def list_incoming(request: Request) -> JSONResponse:
    store, principal, _ = await _owner(request)
    workspace = request.query_params.get("workspace")
    status = request.query_params.get("status")
    kind = request.query_params.get("kind")
    connection_id = request.query_params.get("connector_instance") or request.query_params.get(
        "connection"
    )
    cursor = request.query_params.get("cursor")
    raw_limit = request.query_params.get("limit", str(_DEFAULT_LIMIT))
    if (
        len(request.query_params.getlist("cursor")) > 1
        or re.fullmatch(r"[0-9]{1,3}", raw_limit) is None
        or not 1 <= int(raw_limit) <= _MAX_LIMIT
    ):
        raise PilotError("invalid_request")
    if workspace is not None and not _valid_id(workspace):
        raise PilotError("invalid_request")
    if connection_id is not None and not _valid_id(connection_id):
        raise PilotError("invalid_request")
    _validate_choice(status, STATES)
    _validate_choice(kind, ("human", "external_agent", "agent"))
    if kind == "agent":
        kind = "external_agent"
    secret = str(getattr(request.app.state, "csrf_token", ""))
    items, next_cursor = store.incoming(
        owner_id=principal.owner_id,
        workspace_id=workspace,
        status=status,
        kind=kind,
        connection_id=connection_id,
        limit=int(raw_limit),
        cursor=cursor,
        secret=secret,
    )
    return JSONResponse(content={"items": items, "next_cursor": next_cursor})


@review_router.post("/incoming/{receipt_id}/decision")
@_safe
async def decide_incoming(request: Request, receipt_id: str) -> JSONResponse:
    store, principal, body = await _owner(request, write=True)
    assert body is not None
    try:
        payload = DecisionRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if payload.decision != "accept" and not payload.reason.strip():
        raise PilotError("invalid_request")
    workspace = request.query_params.get("workspace")
    if workspace is not None and not _valid_id(workspace):
        raise PilotError("invalid_request")
    if not _valid_id(receipt_id):
        raise PilotError("not_found")
    current = store.owned_receipt(principal.owner_id, receipt_id)
    if current is None:
        raise PilotError("not_found")
    if payload.request_id is not None and payload.request_id != current["request_id"]:
        raise PilotError("conflict")
    row, claimed = store.decide(
        owner_id=principal.owner_id,
        workspace_id=workspace,
        receipt_id=receipt_id,
        version=payload.version,
        decision=payload.decision,
        reason=payload.reason,
        actor=principal.owner_id,
    )
    if row is None:
        raise PilotError("not_found")
    if not claimed:
        return JSONResponse(
            status_code=409, content={"code": "conflict", "item": incoming_view(row)}
        )
    if payload.decision == "accept":
        try:
            result = await dispatcher_for(request).route(request, principal, row)
        except PilotError:
            store.mark_failed_route(receipt_id)
            raise
        updated = store.set_route_result(receipt_id, result)
        if updated is None:
            raise PilotError("store")
        row = updated
    return JSONResponse(content={"item": incoming_view(row), "replayed": False})


@review_router.get("/agent-connections")
@_safe
async def list_agent_connections(request: Request) -> JSONResponse:
    store, principal, _ = await _owner(request)
    return JSONResponse(content={"items": store.list_connections(principal.owner_id)})


@review_router.post("/agent-connections")
@_safe
async def create_agent_connection(request: Request) -> JSONResponse:
    store, principal, body = await _owner(request, write=True)
    assert body is not None
    try:
        payload = NewConnection.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if not _valid_id(payload.workspace_id):
        raise PilotError("invalid_request")
    view, credential = store.create_connection(principal.owner_id, payload)
    return JSONResponse(status_code=201, content={"connection": view, "credential": credential})


@review_router.patch("/agent-connections/{connection_id}")
@_safe
async def patch_agent_connection(request: Request, connection_id: str) -> JSONResponse:
    store, principal, body = await _owner(request, write=True)
    assert body is not None
    try:
        payload = PatchConnection.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if not _valid_id(connection_id):
        raise PilotError("not_found")
    view, credential, stale = store.patch_connection(principal.owner_id, connection_id, payload)
    if view is None:
        raise PilotError("not_found")
    if stale:
        return JSONResponse(status_code=409, content={"code": "conflict", "connection": view})
    body_out: dict[str, Any] = {"connection": view}
    if credential is not None:
        body_out["credential"] = credential
    return JSONResponse(content=body_out)


@review_router.delete("/agent-connections/{connection_id}")
@_safe
async def delete_agent_connection(request: Request, connection_id: str) -> JSONResponse:
    store, principal, _ = await _owner(request)
    if not _valid_id(connection_id):
        raise PilotError("not_found")
    view = store.revoke_connection(principal.owner_id, connection_id)
    if view is None:
        raise PilotError("not_found")
    return JSONResponse(content={"connection": view, "revoked": True})

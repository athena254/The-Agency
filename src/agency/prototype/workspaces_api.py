"""Separate human-session and workspace-visibility boundary for shared workspaces.

This module is deliberately independent of the owner bearer pilot. Humans sign
in with a named account and receive an opaque, revocable server-side session
carried in an HttpOnly cookie. Credentials are stored only as salted digests.
The owner bearer path and pilot records are never read or modified here.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agency.admission.models import PilotError
from agency.prototype.pilot import pilot_error_response

router = APIRouter(prefix="/api/workspaces", tags=["human-workspaces"])

COOKIE_NAME = "agency_human_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
MAX_BODY = 8192
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
STORE_ATTR = "workspaces_store"
DB_ATTR = "workspaces_db"
DB_ENV = "AGENCY_WORKSPACES_DB"
_STORE_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_humans (
    human_id    TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    salt        BLOB NOT NULL,
    secret_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_sessions (
    token      TEXT PRIMARY KEY,
    public_id  TEXT NOT NULL,
    human_id   TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS workspaces (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    owner_human_id TEXT NOT NULL,
    members_json   TEXT NOT NULL,
    connectors_json TEXT NOT NULL,
    grants_json    TEXT NOT NULL,
    seq            INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_resources (
    id             TEXT PRIMARY KEY,
    workspace_id   TEXT NOT NULL,
    kind           TEXT NOT NULL,
    title          TEXT NOT NULL,
    visibility     TEXT NOT NULL,
    owner_human_id TEXT NOT NULL,
    shared_with_json TEXT NOT NULL,
    seq            INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    payload_json   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_shares (
    id             TEXT PRIMARY KEY,
    workspace_id   TEXT NOT NULL,
    resource_id    TEXT NOT NULL,
    kind           TEXT NOT NULL,
    visibility     TEXT NOT NULL,
    shared_with_json TEXT NOT NULL,
    reason         TEXT NOT NULL,
    shared_by      TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
"""

Role = Literal["Administrator", "Operator", "Viewer"]
Visibility = Literal["private", "workspace", "members"]
ROLES: frozenset[str] = frozenset({"Administrator", "Operator", "Viewer"})
VISIBILITIES: frozenset[str] = frozenset({"private", "workspace", "members"})
RESOURCE_KINDS: frozenset[str] = frozenset(
    {
        "thread",
        "task",
        "incoming",
        "planning_item",
        "calendar_event",
        "forge_job",
        "forge_receipt",
        "artifact",
        "memory",
        "audit",
        "pilot_record",
    }
)

VIEW = "workspace.view"
MANAGE_MEMBERS = "members.manage"
MANAGE_CONNECTORS = "connectors.manage"
SUBMIT_WORK = "work.submit"
MANAGE_WORK = "work.manage"
SHARE_RESOURCE = "resource.share"
FORGE_SHIP = "forge.ship"
PEER_GOVERNANCE = "peer.governance"
AGENT_INTAKE = "agent_intake.review"

_ROLE_ACTIONS: dict[str, frozenset[str]] = {
    "Administrator": frozenset(
        {VIEW, MANAGE_MEMBERS, MANAGE_CONNECTORS, SUBMIT_WORK, MANAGE_WORK, SHARE_RESOURCE}
    ),
    "Operator": frozenset({VIEW, SUBMIT_WORK, MANAGE_WORK, SHARE_RESOURCE}),
    "Viewer": frozenset({VIEW}),
}

_Id = Annotated[str, Field(min_length=1, max_length=128)]
_HumanId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
_Secret = Annotated[str, Field(min_length=1, max_length=256)]
_Reason = Annotated[str, Field(min_length=1, max_length=500)]
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,128}\Z")


@dataclass(frozen=True)
class HumanAccount:
    human_id: str
    display_name: str
    salt: bytes = field(repr=False)
    secret_hash: bytes = field(repr=False)


@dataclass(frozen=True)
class Session:
    token: str = field(repr=False, compare=False)
    public_id: str
    human_id: str
    created_at: str
    expires_at: str
    revoked: bool = False

    def active(self) -> bool:
        if self.revoked:
            return False
        try:
            return datetime.fromisoformat(self.expires_at) > datetime.now(UTC)
        except ValueError:
            return False


@dataclass(frozen=True)
class Resource:
    id: str
    workspace_id: str
    kind: str
    title: str
    visibility: str
    owner_human_id: str
    shared_with: frozenset[str]
    seq: int
    created_at: str
    updated_at: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ShareRecord:
    id: str
    workspace_id: str
    resource_id: str
    kind: str
    visibility: str
    shared_with: tuple[str, ...]
    reason: str
    shared_by: str
    created_at: str


@dataclass
class Workspace:
    id: str
    name: str
    owner_human_id: str
    members: dict[str, str]
    connectors: dict[str, dict[str, Any]]
    grants: set[tuple[str, str, str, str]]
    seq: int


@dataclass(frozen=True)
class HumanPrincipal:
    human_id: str
    session_id: str
    store: WorkspaceStore = field(repr=False, compare=False)


class WorkspaceStore:
    """Human/workspace store; optionally durable in SQLite.

    ``WorkspaceStore()`` (no path) keeps the historical in-memory behavior —
    existing tests and the e2e seeding fixture rely on it. Passing a path
    (or resolving one via :func:`store_for`) mirrors every mutation into
    SQLite so humans, sessions, workspaces, shares and resources — and the
    cursor secret — survive a restart. The in-memory dicts remain the read
    cache loaded from the file at open; a second process over the same file
    is not supported (single-writer pilot posture, like GatewayStore).
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.lock = threading.RLock()
        self.secret = secrets.token_urlsafe(32)
        self.humans: dict[str, HumanAccount] = {}
        self.sessions: dict[str, Session] = {}
        self.workspaces: dict[str, Workspace] = {}
        self.resources: dict[str, Resource] = {}
        self.shares: dict[str, ShareRecord] = {}
        self._resource_seq = 0
        self._share_seq = 0
        self._db_path: str | None = None
        self._conn: sqlite3.Connection | None = None
        if db_path is not None:
            path = Path(db_path)
            if str(path) != ":memory:":
                if not path.is_absolute():
                    path = (Path.cwd() / path).resolve()
                path.parent.mkdir(parents=True, exist_ok=True)
            self._db_path = str(path)
            self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
            self._load()
            self._persist_meta()

    # ------------------------------------------------------------------ #
    # Durability (no-op for the in-memory store)
    # ------------------------------------------------------------------ #

    @property
    def db_path(self) -> str | None:
        return self._db_path

    def close(self) -> None:
        """Close the SQLite connection. Safe to call more than once."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _load(self) -> None:
        assert self._conn is not None
        conn = self._conn
        meta = {
            str(row["key"]): str(row["value"])
            for row in conn.execute("SELECT key, value FROM workspace_meta")
        }
        if "secret" in meta:
            self.secret = meta["secret"]
        self._resource_seq = int(meta.get("resource_seq", "0"))
        self._share_seq = int(meta.get("share_seq", "0"))
        for row in conn.execute(
            "SELECT human_id, display_name, salt, secret_hash FROM workspace_humans"
        ):
            self.humans[row["human_id"]] = HumanAccount(
                row["human_id"], row["display_name"], bytes(row["salt"]), bytes(row["secret_hash"])
            )
        for row in conn.execute(
            "SELECT token, public_id, human_id, created_at, expires_at, revoked"
            " FROM workspace_sessions"
        ):
            self.sessions[row["token"]] = Session(
                token=row["token"],
                public_id=row["public_id"],
                human_id=row["human_id"],
                created_at=row["created_at"],
                expires_at=row["expires_at"],
                revoked=bool(row["revoked"]),
            )
        for row in conn.execute(
            "SELECT id, name, owner_human_id, members_json, connectors_json, grants_json, seq"
            " FROM workspaces"
        ):
            self.workspaces[row["id"]] = Workspace(
                id=row["id"],
                name=row["name"],
                owner_human_id=row["owner_human_id"],
                members={str(k): str(v) for k, v in json.loads(row["members_json"]).items()},
                connectors=json.loads(row["connectors_json"]),
                grants={
                    (str(g[0]), str(g[1]), str(g[2]), str(g[3]))
                    for g in json.loads(row["grants_json"])
                },
                seq=int(row["seq"]),
            )
        for row in conn.execute(
            "SELECT id, workspace_id, kind, title, visibility, owner_human_id,"
            " shared_with_json, seq, created_at, updated_at, payload_json FROM workspace_resources"
        ):
            self.resources[row["id"]] = Resource(
                id=row["id"],
                workspace_id=row["workspace_id"],
                kind=row["kind"],
                title=row["title"],
                visibility=row["visibility"],
                owner_human_id=row["owner_human_id"],
                shared_with=frozenset(json.loads(row["shared_with_json"])),
                seq=int(row["seq"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                payload=json.loads(row["payload_json"]),
            )
        for row in conn.execute(
            "SELECT id, workspace_id, resource_id, kind, visibility, shared_with_json,"
            " reason, shared_by, created_at FROM workspace_shares"
        ):
            self.shares[row["id"]] = ShareRecord(
                id=row["id"],
                workspace_id=row["workspace_id"],
                resource_id=row["resource_id"],
                kind=row["kind"],
                visibility=row["visibility"],
                shared_with=tuple(json.loads(row["shared_with_json"])),
                reason=row["reason"],
                shared_by=row["shared_by"],
                created_at=row["created_at"],
            )

    def _write_tx(self, *steps: Callable[[sqlite3.Connection], None]) -> None:
        """Run every step in one SQLite transaction.

        Rolls back all steps when any raises, so callers apply their in-memory
        change only after this returns. No-op for the in-memory store.
        """
        if self._conn is None:
            return
        with self.lock, self._conn:
            for step in steps:
                step(self._conn)

    def _persist(
        self, write: Callable[[sqlite3.Connection], None], conn: sqlite3.Connection | None = None
    ) -> None:
        """Persist one row now (own transaction) or as part of ``conn``'s."""
        if self._conn is None:
            return
        if conn is None:
            self._write_tx(write)
        else:
            write(conn)

    def _persist_meta(
        self,
        conn: sqlite3.Connection | None = None,
        *,
        resource_seq: int | None = None,
        share_seq: int | None = None,
    ) -> None:
        rows = [
            ("secret", self.secret),
            ("resource_seq", str(self._resource_seq if resource_seq is None else resource_seq)),
            ("share_seq", str(self._share_seq if share_seq is None else share_seq)),
        ]

        def write(c: sqlite3.Connection) -> None:
            c.executemany("INSERT OR REPLACE INTO workspace_meta (key, value) VALUES (?, ?)", rows)

        self._persist(write, conn)

    def _persist_human(self, account: HumanAccount) -> None:
        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT OR REPLACE INTO workspace_humans"
                " (human_id, display_name, salt, secret_hash) VALUES (?, ?, ?, ?)",
                (account.human_id, account.display_name, account.salt, account.secret_hash),
            )

        self._persist(write)

    def _persist_session(self, session: Session) -> None:
        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT OR REPLACE INTO workspace_sessions"
                " (token, public_id, human_id, created_at, expires_at, revoked)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session.token,
                    session.public_id,
                    session.human_id,
                    session.created_at,
                    session.expires_at,
                    int(session.revoked),
                ),
            )

        self._persist(write)

    def _persist_workspace(self, workspace: Workspace) -> None:
        values = (
            workspace.id,
            workspace.name,
            workspace.owner_human_id,
            json.dumps(workspace.members),
            json.dumps(workspace.connectors),
            json.dumps([list(g) for g in sorted(workspace.grants)]),
            workspace.seq,
        )

        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT OR REPLACE INTO workspaces"
                " (id, name, owner_human_id, members_json, connectors_json, grants_json, seq)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                values,
            )

        self._persist(write, None)

    def _persist_resource(self, resource: Resource, conn: sqlite3.Connection | None = None) -> None:
        values = (
            resource.id,
            resource.workspace_id,
            resource.kind,
            resource.title,
            resource.visibility,
            resource.owner_human_id,
            json.dumps(sorted(resource.shared_with)),
            resource.seq,
            resource.created_at,
            resource.updated_at,
            json.dumps(resource.payload),
        )

        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT OR REPLACE INTO workspace_resources"
                " (id, workspace_id, kind, title, visibility, owner_human_id, shared_with_json,"
                "  seq, created_at, updated_at, payload_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )

        self._persist(write, conn)

    def _persist_share(self, share: ShareRecord, conn: sqlite3.Connection | None = None) -> None:
        values = (
            share.id,
            share.workspace_id,
            share.resource_id,
            share.kind,
            share.visibility,
            json.dumps(list(share.shared_with)),
            share.reason,
            share.shared_by,
            share.created_at,
        )

        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT OR REPLACE INTO workspace_shares"
                " (id, workspace_id, resource_id, kind, visibility, shared_with_json,"
                "  reason, shared_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )

        self._persist(write, conn)

    def _commit_workspace(self, workspace: Workspace, updated: Workspace) -> None:
        """Persist ``updated`` first, then mirror it into the live object."""
        self._persist_workspace(updated)
        workspace.name = updated.name
        workspace.members = updated.members
        workspace.connectors = updated.connectors
        workspace.grants = updated.grants
        workspace.seq = updated.seq

    def add_human(self, human_id: str, secret: str, display_name: str | None = None) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", human_id):
            raise PilotError("invalid_request")
        if not 1 <= len(secret) <= 256:
            raise PilotError("invalid_request")
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, 120_000)
        with self.lock:
            if human_id in self.humans:
                raise PilotError("conflict")
            account = HumanAccount(human_id, display_name or human_id, salt, digest)
            self._persist_human(account)
            self.humans[human_id] = account

    def verify_human(self, human_id: str, secret: str) -> bool:
        with self.lock:
            account = self.humans.get(human_id)
        if account is None:
            hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), b"agency-no-account", 120_000)
            return False
        candidate = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), account.salt, 120_000)
        return hmac.compare_digest(candidate, account.secret_hash)

    def open_session(self, human_id: str) -> Session:
        now = datetime.now(UTC)
        session = Session(
            token=secrets.token_urlsafe(32),
            public_id=new_id("ses"),
            human_id=human_id,
            created_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat(),
        )
        with self.lock:
            self._persist_session(session)
            self.sessions[session.token] = session
        return session

    def session(self, token: str) -> Session | None:
        with self.lock:
            session = self.sessions.get(token)
            if session is None:
                return None
            if not session.active():
                revoked = Session(
                    token=session.token,
                    public_id=session.public_id,
                    human_id=session.human_id,
                    created_at=session.created_at,
                    expires_at=session.expires_at,
                    revoked=True,
                )
                self._persist_session(revoked)
                self.sessions[token] = revoked
                return None
            return session

    def revoke_session(self, token: str) -> bool:
        with self.lock:
            session = self.sessions.get(token)
            if session is None:
                return False
            revoked = Session(
                token=session.token,
                public_id=session.public_id,
                human_id=session.human_id,
                created_at=session.created_at,
                expires_at=session.expires_at,
                revoked=True,
            )
            self._persist_session(revoked)
            self.sessions[token] = revoked
            return True

    def add_workspace(self, workspace_id: str, name: str, owner_human_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", workspace_id):
            raise PilotError("invalid_request")
        if not name.strip() or len(name) > 120:
            raise PilotError("invalid_request")
        with self.lock:
            if workspace_id in self.workspaces:
                raise PilotError("conflict")
            workspace = Workspace(
                id=workspace_id,
                name=name,
                owner_human_id=owner_human_id,
                members={},
                connectors={},
                grants=set(),
                seq=0,
            )
            self._persist_workspace(workspace)
            self.workspaces[workspace_id] = workspace

    def add_member(self, workspace_id: str, human_id: str, role: str) -> None:
        if role not in ROLES:
            raise PilotError("invalid_request")
        with self.lock:
            workspace = self.workspaces.get(workspace_id)
            if workspace is None:
                raise PilotError("not_found")
            self._commit_workspace(
                workspace,
                replace(
                    workspace,
                    members={**workspace.members, human_id: role},
                    seq=workspace.seq + 1,
                ),
            )

    def add_connector(self, workspace_id: str, connector_id: str, **fields: Any) -> None:
        safe = {
            key: value
            for key, value in fields.items()
            if key in {"name", "connector_type", "status", "allowed_workspace", "last_activity_at"}
            and isinstance(value, (str, int, float, bool, type(None)))
        }
        with self.lock:
            workspace = self.workspaces.get(workspace_id)
            if workspace is None:
                raise PilotError("not_found")
            if connector_id in workspace.connectors:
                raise PilotError("conflict")
            self._commit_workspace(
                workspace,
                replace(
                    workspace,
                    connectors={**workspace.connectors, connector_id: {"id": connector_id, **safe}},
                ),
            )

    def add_resource(
        self,
        workspace_id: str,
        kind: str,
        title: str,
        *,
        owner_human_id: str,
        visibility: str = "private",
        shared_with: tuple[str, ...] = (),
        payload: dict[str, Any] | None = None,
    ) -> Resource:
        if kind not in RESOURCE_KINDS or visibility not in VISIBILITIES:
            raise PilotError("invalid_request")
        if not title.strip() or len(title) > 200:
            raise PilotError("invalid_request")
        with self.lock:
            workspace = self.workspaces.get(workspace_id)
            if workspace is None:
                raise PilotError("not_found")
            seq = self._resource_seq + 1
            now = now_iso()
            resource = Resource(
                id=new_id("res"),
                workspace_id=workspace_id,
                kind=kind,
                title=title,
                visibility=visibility,
                owner_human_id=owner_human_id,
                shared_with=frozenset(shared_with),
                seq=seq,
                created_at=now,
                updated_at=now,
                payload=copy.deepcopy(payload or {}),
            )
            if self._conn is not None:
                json.dumps(resource.payload)  # durable payloads must be JSON-shaped
            self._write_tx(
                lambda c: self._persist_resource(resource, c),
                lambda c: self._persist_meta(c, resource_seq=seq),
            )
            self._resource_seq = seq
            self.resources[resource.id] = resource
            return resource

    def grant(self, human_id: str, workspace_id: str, action: str, resource_id: str = "*") -> None:
        with self.lock:
            workspace = self.workspaces.get(workspace_id)
            if workspace is None:
                raise PilotError("not_found")
            self._commit_workspace(
                workspace,
                replace(
                    workspace,
                    grants=workspace.grants | {(human_id, workspace_id, action, resource_id)},
                ),
            )

    def role(self, workspace_id: str, human_id: str) -> str | None:
        with self.lock:
            workspace = self.workspaces.get(workspace_id)
            if workspace is None:
                return None
            return workspace.members.get(human_id)

    def can_view(self, human_id: str, resource: Resource, workspace: Workspace) -> bool:
        if resource.owner_human_id == human_id:
            return True
        if human_id not in workspace.members:
            return False
        if resource.visibility == "workspace":
            return True
        if resource.visibility == "members":
            return human_id in resource.shared_with
        return False

    def available_actions(self, workspace: Workspace, human_id: str) -> list[str]:
        role = workspace.members.get(human_id)
        actions = set(_ROLE_ACTIONS.get(role or "", frozenset()))
        with self.lock:
            for grant_human, grant_workspace, action, resource_id in workspace.grants:
                if grant_human != human_id or grant_workspace != workspace.id:
                    continue
                if resource_id == "*" or any(
                    row.id == resource_id and row.workspace_id == workspace.id
                    for row in self.resources.values()
                ):
                    actions.add(action)
        return sorted(actions)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _configured_db_path(request: Request) -> Path | None:
    """Durable path resolution: app-state attr, then env, then beside the
    prototype app's Forge DB (the pilot data dir), else in-memory."""
    configured = getattr(request.app.state, DB_ATTR, None)
    if isinstance(configured, (str, Path)) and str(configured):
        path = Path(configured).expanduser()
    else:
        env_path = os.getenv(DB_ENV, "").strip()
        forge_db = getattr(request.app.state, "forge_db", None)
        if env_path:
            path = Path(env_path).expanduser()
        elif isinstance(forge_db, Path) and forge_db.is_absolute():
            path = forge_db.with_name("workspaces.db")
        else:
            return None
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    return path


def store_for(request: Request) -> WorkspaceStore:
    store = getattr(request.app.state, STORE_ATTR, None)
    if not isinstance(store, WorkspaceStore):
        with _STORE_LOCK:
            store = getattr(request.app.state, STORE_ATTR, None)
            if not isinstance(store, WorkspaceStore):
                store = WorkspaceStore(_configured_db_path(request))
                setattr(request.app.state, STORE_ATTR, store)
    return store


async def workspaces_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PilotError)
    return pilot_error_response(exc)


def _reject_constant(value: str) -> Any:
    raise ValueError("Non-JSON constant")


async def _read_body(request: Request) -> dict[str, Any]:
    media = request.headers.get("content-type", "")
    if media.split(";", 1)[0].strip().lower() != "application/json":
        raise PilotError("media")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise PilotError("too_large")
    try:
        decoded = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise PilotError("invalid_request") from None
    if not isinstance(decoded, dict):
        raise PilotError("invalid_request")
    return decoded


def _model(model: type[BaseModel], body: dict[str, Any]) -> BaseModel:
    try:
        return model.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None


def _session_token(request: Request) -> str | None:
    found: list[str] = []
    for key, value in request.scope["headers"]:
        if key.lower() != b"cookie":
            continue
        try:
            text = value.decode("latin-1")
        except UnicodeError:
            raise PilotError("unauthorized") from None
        for part in text.split(";"):
            name, separator, candidate = part.strip().partition("=")
            if separator and name == COOKIE_NAME:
                found.append(candidate)
    if len(found) > 1:
        raise PilotError("unauthorized")
    if not found:
        return None
    if _TOKEN_RE.fullmatch(found[0]) is None:
        raise PilotError("unauthorized")
    return found[0]


def _check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        return
    match = re.fullmatch(r"https?://([^/?#]+)", origin.strip(), re.IGNORECASE)
    host = request.headers.get("host", "")
    if match is None or match[1].lower().rstrip(".") != host.lower().rstrip("."):
        raise PilotError("forbidden")


def authenticate(request: Request) -> HumanPrincipal:
    store = store_for(request)
    token = _session_token(request)
    if token is None:
        raise PilotError("unauthorized")
    session = store.session(token)
    if session is None:
        raise PilotError("unauthorized")
    _check_origin(request)
    return HumanPrincipal(human_id=session.human_id, session_id=session.public_id, store=store)


def session_principal(request: Request) -> HumanPrincipal | None:
    """Valid human session for this request, or None in owner-bearer-only mode."""
    try:
        token = _session_token(request)
    except PilotError:
        return None
    if token is None:
        return None
    store = store_for(request)
    session = store.session(token)
    if session is None:
        return None
    _check_origin(request)
    return HumanPrincipal(human_id=session.human_id, session_id=session.public_id, store=store)


def require_member(principal: HumanPrincipal, workspace_id: str) -> Workspace:
    store = principal.store
    with store.lock:
        workspace = store.workspaces.get(workspace_id)
        if workspace is None or principal.human_id not in workspace.members:
            raise PilotError("not_found")
        return workspace


def require_action(principal: HumanPrincipal, workspace: Workspace, action: str) -> None:
    if action not in principal.store.available_actions(workspace, principal.human_id):
        raise PilotError("forbidden")


def require_resource(
    principal: HumanPrincipal, workspace_id: str, kind: str, resource_id: str
) -> dict[str, Any]:
    """Re-check workspace, membership and resource visibility on every open."""
    store = principal.store
    with store.lock:
        workspace = store.workspaces.get(workspace_id)
        if workspace is None or principal.human_id not in workspace.members:
            raise PilotError("not_found")
        resource = store.resources.get(resource_id)
        if (
            resource is None
            or resource.workspace_id != workspace_id
            or resource.kind != kind
            or not store.can_view(principal.human_id, resource, workspace)
        ):
            raise PilotError("not_found")
        return _resource_view(store, workspace, principal, resource)


@dataclass(frozen=True)
class PilotScope:
    principal: HumanPrincipal
    workspace_id: str
    visibility: str
    shared_with: tuple[str, ...]


def _workspace_id(request: Request) -> str:
    value = request.query_params.get("workspace_id")
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value) is None
    ):
        raise PilotError("invalid_request")
    return value


def _pilot_resource(
    store: WorkspaceStore, workspace_id: str, kind: str, pilot_id: str
) -> Resource | None:
    with store.lock:
        for resource in store.resources.values():
            if (
                resource.workspace_id == workspace_id
                and resource.kind == kind
                and resource.payload.get("pilot_id") == pilot_id
            ):
                return resource
    return None


def private_owner_thread(request: Request, thread_id: str) -> bool:
    """Workspace-backed threads never receive the local owner's memory tools."""
    if session_principal(request) is not None:
        return False
    store = store_for(request)
    with store.lock:
        return not any(
            resource.kind == "thread" and resource.payload.get("pilot_id") == thread_id
            for resource in store.resources.values()
        )


def scope_open(request: Request, kind: str, pilot_id: str) -> bool:
    """Re-check visibility on a workspace-scoped open; no-op in owner mode."""
    principal = session_principal(request)
    if principal is None:
        return False
    store = principal.store
    requested = request.query_params.get("workspace_id")
    with store.lock:
        candidates = [
            resource
            for resource in store.resources.values()
            if resource.kind == kind
            and resource.payload.get("pilot_id") == pilot_id
            and (requested is None or resource.workspace_id == requested)
            and resource.workspace_id in store.workspaces
            and principal.human_id in store.workspaces[resource.workspace_id].members
        ]
    if not candidates:
        raise PilotError("not_found")
    if requested is None:
        if len(candidates) != 1:
            raise PilotError("invalid_request")
        workspace_id = candidates[0].workspace_id
    else:
        workspace_id = requested
    require_resource(principal, workspace_id, kind, candidates[0].id)
    return True


def scope_visible(request: Request, kind: str) -> set[str] | None:
    """Visible pilot record IDs for a list, or None in owner mode."""
    principal = session_principal(request)
    if principal is None:
        return None
    workspace_id = _workspace_id(request)
    require_member(principal, workspace_id)
    store = principal.store
    with store.lock:
        candidates = [
            resource
            for resource in store.resources.values()
            if resource.workspace_id == workspace_id
            and resource.kind == kind
            and isinstance(resource.payload.get("pilot_id"), str)
        ]
    visible: set[str] = set()
    for resource in candidates:
        try:
            require_resource(principal, workspace_id, kind, resource.id)
        except PilotError:
            continue
        identifier = resource.payload.get("pilot_id")
        if isinstance(identifier, str):
            visible.add(identifier)
    return visible


def thread_scope(
    request: Request,
    workspace_id: str | None,
    visibility: str | None,
    shared_with: list[str] | None,
) -> PilotScope | None:
    """Validate additive thread visibility fields against workspace membership."""
    if workspace_id is None and visibility is None and shared_with is None:
        return None
    if not isinstance(workspace_id, str) or _workspace_id_value(workspace_id) is None:
        raise PilotError("invalid_request")
    principal = session_principal(request)
    if principal is None:
        raise PilotError("unauthorized")
    workspace = require_member(principal, workspace_id)
    chosen = visibility if visibility is not None else "private"
    if chosen not in VISIBILITIES:
        raise PilotError("invalid_request")
    named = tuple(sorted(set(shared_with or ())))
    if any(human_id not in workspace.members for human_id in named):
        raise PilotError("invalid_request")
    if chosen != "private":
        require_action(principal, workspace, SHARE_RESOURCE)
    if chosen == "members" and not named:
        raise PilotError("invalid_request")
    return PilotScope(principal, workspace_id, chosen, () if chosen != "members" else named)


def _workspace_id_value(value: str) -> str | None:
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value) else None


def upsert_pilot_resource(
    request: Request, scope: PilotScope, kind: str, pilot_id: str, title: str
) -> Resource:
    """Store the visibility metadata a workspace directory needs to open a pilot record."""
    store = store_for(request)
    with store.lock:
        existing = _pilot_resource(store, scope.workspace_id, kind, pilot_id)
        if existing is not None:
            if existing.visibility != scope.visibility or existing.shared_with != frozenset(
                scope.shared_with
            ):
                raise PilotError("conflict")
            return existing
        return store.add_resource(
            scope.workspace_id,
            kind,
            title,
            owner_human_id=scope.principal.human_id,
            visibility=scope.visibility,
            shared_with=scope.shared_with,
            payload={"pilot_id": pilot_id},
        )


def _visible_links(
    store: WorkspaceStore, workspace: Workspace, human_id: str, payload: dict[str, Any]
) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    raw = payload.get("links")
    if not isinstance(raw, list):
        return links
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        link_id = entry.get("id")
        kind = entry.get("kind")
        if not isinstance(link_id, str) or not isinstance(kind, str):
            continue
        linked = store.resources.get(link_id)
        if (
            linked is not None
            and linked.workspace_id == workspace.id
            and store.can_view(human_id, linked, workspace)
        ):
            links.append({"kind": kind, "id": link_id})
    return links


def _resource_view(
    store: WorkspaceStore,
    workspace: Workspace,
    principal: HumanPrincipal,
    resource: Resource,
) -> dict[str, Any]:
    links = _visible_links(store, workspace, principal.human_id, resource.payload)
    payload = copy.deepcopy(resource.payload)
    if "links" in payload:
        payload["links"] = links
    return {
        "id": resource.id,
        "workspace_id": resource.workspace_id,
        "kind": resource.kind,
        "title": resource.title,
        "visibility": resource.visibility,
        "owner_human_id": resource.owner_human_id,
        "shared_with": sorted(resource.shared_with),
        "links": links,
        "available_actions": store.available_actions(workspace, principal.human_id),
        "payload": payload,
        "created_at": resource.created_at,
        "updated_at": resource.updated_at,
    }


def _workspace_view(
    store: WorkspaceStore, workspace: Workspace, principal: HumanPrincipal
) -> dict[str, Any]:
    role = workspace.members.get(principal.human_id)
    return {
        "id": workspace.id,
        "name": workspace.name,
        "role": role,
        "available_actions": store.available_actions(workspace, principal.human_id),
        "member_count": len(workspace.members),
        "connector_count": len(workspace.connectors),
    }


def _cursor(
    store: WorkspaceStore, principal: HumanPrincipal, workspace_id: str, kind: str, seq: int
) -> str:
    payload = f"{principal.human_id}|{workspace_id}|{kind}|{seq}".encode()
    mac = hmac.new(store.secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(payload + mac).decode("ascii").rstrip("=")


def _cursor_seq(
    store: WorkspaceStore,
    principal: HumanPrincipal,
    workspace_id: str,
    kind: str,
    cursor: str,
) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if len(raw) <= 16:
            raise ValueError
        payload, mac = raw[:-16], raw[-16:]
        expected = hmac.new(store.secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            raise ValueError
        human_id, scope, cursor_kind, value = payload.decode("utf-8").split("|", 3)
        if human_id != principal.human_id or scope != workspace_id or cursor_kind != kind:
            raise ValueError
        if not value.isdigit():
            raise ValueError
        return int(value)
    except (ValueError, UnicodeError, TypeError):
        raise PilotError("invalid_request") from None


def _page_params(request: Request) -> tuple[int, str | None]:
    raw_limit = request.query_params.get("limit", str(DEFAULT_LIMIT))
    cursors = request.query_params.getlist("cursor")
    if (
        len(cursors) > 1
        or re.fullmatch(r"[0-9]{1,3}", raw_limit) is None
        or not 1 <= int(raw_limit) <= MAX_LIMIT
    ):
        raise PilotError("invalid_request")
    return int(raw_limit), (cursors[0] if cursors else None)


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    human_id: _HumanId
    secret: _Secret


class MemberChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    human_id: _HumanId
    role: Role


class MemberRemoval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    human_id: _HumanId


class RelatedResource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: str
    id: _Id

    @field_validator("kind")
    @classmethod
    def _valid_kind(cls, value: str) -> str:
        if value not in RESOURCE_KINDS:
            raise ValueError("unsupported resource kind")
        return value


class NewShare(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    resource: RelatedResource
    visibility: Visibility
    shared_with: list[_HumanId] = Field(default_factory=list)
    reason: _Reason


@router.post("/session")
async def create_session(request: Request) -> JSONResponse:
    body = _model(SignIn, await _read_body(request))
    assert isinstance(body, SignIn)
    store = store_for(request)
    if not store.verify_human(body.human_id, body.secret):
        raise PilotError("unauthorized")
    session = store.open_session(body.human_id)
    response = JSONResponse(
        content={
            "session": {
                "id": session.public_id,
                "human_id": session.human_id,
                "created_at": session.created_at,
                "expires_at": session.expires_at,
            }
        }
    )
    response.set_cookie(
        COOKIE_NAME,
        session.token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.delete("/session")
async def delete_session(request: Request) -> JSONResponse:
    token = _session_token(request)
    if token is None:
        raise PilotError("unauthorized")
    store = store_for(request)
    session = store.session(token)
    if session is None:
        raise PilotError("unauthorized")
    store.revoke_session(token)
    response = JSONResponse(content={"signed_out": True, "session_id": session.public_id})
    response.delete_cookie(COOKIE_NAME, path="/")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("")
async def list_workspaces(request: Request) -> JSONResponse:
    principal = authenticate(request)
    store = principal.store
    limit, cursor = _page_params(request)
    with store.lock:
        rows = [
            workspace
            for workspace in store.workspaces.values()
            if principal.human_id in workspace.members
        ]
        rows.sort(key=lambda row: row.seq, reverse=True)
        if cursor is not None:
            anchor = _cursor_seq(store, principal, "*", "*", cursor)
            if not any(row.seq == anchor for row in rows):
                raise PilotError("invalid_request")
            rows = [row for row in rows if row.seq < anchor]
        page = rows[:limit]
        views = [_workspace_view(store, row, principal) for row in page]
        next_cursor = (
            _cursor(store, principal, "*", "*", page[-1].seq)
            if len(rows) > limit and page
            else None
        )
    return JSONResponse(
        content={"workspaces": views, "count": len(views), "next_cursor": next_cursor}
    )


@router.get("/{workspace_id}")
async def get_workspace(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    with principal.store.lock:
        view = _workspace_view(principal.store, workspace, principal)
    return JSONResponse(content=view)


@router.get("/{workspace_id}/members")
async def list_members(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    with principal.store.lock:
        members = [
            {"human_id": human_id, "role": role}
            for human_id, role in sorted(workspace.members.items())
        ]
    return JSONResponse(content={"members": members})


@router.post("/{workspace_id}/members")
async def add_member(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    require_action(principal, workspace, MANAGE_MEMBERS)
    payload = _model(MemberChange, await _read_body(request))
    assert isinstance(payload, MemberChange)
    store = principal.store
    with store.lock:
        if payload.human_id not in store.humans:
            raise PilotError("invalid_request")
        if payload.human_id == workspace.owner_human_id and payload.role != "Administrator":
            raise PilotError("conflict")
        store._commit_workspace(
            workspace,
            replace(
                workspace,
                members={**workspace.members, payload.human_id: payload.role},
                seq=workspace.seq + 1,
            ),
        )
        view = _workspace_view(store, workspace, principal)
    return JSONResponse(status_code=201, content=view)


@router.delete("/{workspace_id}/members")
async def remove_member(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    require_action(principal, workspace, MANAGE_MEMBERS)
    payload = _model(MemberRemoval, await _read_body(request))
    assert isinstance(payload, MemberRemoval)
    store = principal.store
    with store.lock:
        if payload.human_id == workspace.owner_human_id:
            raise PilotError("conflict")
        if payload.human_id not in workspace.members:
            raise PilotError("not_found")
        store._commit_workspace(
            workspace,
            replace(
                workspace,
                members={
                    human_id: role
                    for human_id, role in workspace.members.items()
                    if human_id != payload.human_id
                },
                seq=workspace.seq + 1,
            ),
        )
    return JSONResponse(content={"removed": True, "human_id": payload.human_id})


@router.get("/{workspace_id}/shares")
async def list_shares(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    store = principal.store
    with store.lock:
        records = []
        for share in sorted(
            (row for row in store.shares.values() if row.workspace_id == workspace_id),
            key=lambda row: row.id,
        ):
            resource = store.resources.get(share.resource_id)
            if resource is not None and store.can_view(principal.human_id, resource, workspace):
                records.append(_share_view(share))
    return JSONResponse(content={"shares": records})


@router.post("/{workspace_id}/shares")
async def create_share(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    require_action(principal, workspace, SHARE_RESOURCE)
    payload = _model(NewShare, await _read_body(request))
    assert isinstance(payload, NewShare)
    store = principal.store
    viewed = require_resource(principal, workspace_id, payload.resource.kind, payload.resource.id)
    with store.lock:
        if any(human_id not in workspace.members for human_id in payload.shared_with):
            raise PilotError("invalid_request")
        if payload.visibility == "members" and not payload.shared_with:
            raise PilotError("invalid_request")
        shared_with = (
            () if payload.visibility != "members" else tuple(sorted(set(payload.shared_with)))
        )
        resource = store.resources[payload.resource.id]
        replacement = Resource(
            id=resource.id,
            workspace_id=resource.workspace_id,
            kind=resource.kind,
            title=resource.title,
            visibility=payload.visibility,
            owner_human_id=resource.owner_human_id,
            shared_with=frozenset(shared_with),
            seq=resource.seq,
            created_at=resource.created_at,
            updated_at=now_iso(),
            payload=copy.deepcopy(resource.payload),
        )
        share_seq = store._share_seq + 1
        share = ShareRecord(
            id=new_id("shr"),
            workspace_id=workspace_id,
            resource_id=resource.id,
            kind=resource.kind,
            visibility=payload.visibility,
            shared_with=shared_with,
            reason=payload.reason,
            shared_by=principal.human_id,
            created_at=now_iso(),
        )
        store._write_tx(
            lambda c: store._persist_resource(replacement, c),
            lambda c: store._persist_meta(c, share_seq=share_seq),
            lambda c: store._persist_share(share, c),
        )
        store.resources[replacement.id] = replacement
        store._share_seq = share_seq
        store.shares[share.id] = share
        result = _share_view(share)
    assert viewed is not None
    return JSONResponse(status_code=201, content=result)


def _share_view(share: ShareRecord) -> dict[str, Any]:
    return {
        "id": share.id,
        "resource": {"kind": share.kind, "id": share.resource_id},
        "visibility": share.visibility,
        "shared_with": list(share.shared_with),
        "reason": share.reason,
        "shared_by": share.shared_by,
        "created_at": share.created_at,
    }


@router.get("/{workspace_id}/context")
async def workspace_context(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    store = principal.store
    with store.lock:
        by_role = {role: 0 for role in sorted(ROLES)}
        for role in workspace.members.values():
            by_role[role] = by_role.get(role, 0) + 1
        body = {
            "workspace": _workspace_view(store, workspace, principal),
            "selected_workspace_id": workspace_id,
            "role": workspace.members.get(principal.human_id),
            "available_actions": store.available_actions(workspace, principal.human_id),
            "member_summary": {"total": len(workspace.members), "by_role": by_role},
            "connectors": [copy.deepcopy(row) for row in workspace.connectors.values()],
        }
    return JSONResponse(content=body)


@router.get("/{workspace_id}/resources")
async def list_resources(request: Request, workspace_id: str) -> JSONResponse:
    principal = authenticate(request)
    workspace = require_member(principal, workspace_id)
    store = principal.store
    limit, cursor = _page_params(request)
    kind = request.query_params.get("kind", "*")
    if kind != "*" and kind not in RESOURCE_KINDS:
        raise PilotError("invalid_request")
    with store.lock:
        rows = [
            resource
            for resource in store.resources.values()
            if resource.workspace_id == workspace_id
            and (kind == "*" or resource.kind == kind)
            and store.can_view(principal.human_id, resource, workspace)
        ]
        rows.sort(key=lambda row: row.seq, reverse=True)
        if cursor is not None:
            anchor = _cursor_seq(store, principal, workspace_id, kind, cursor)
            if not any(row.seq == anchor for row in rows):
                raise PilotError("invalid_request")
            rows = [row for row in rows if row.seq < anchor]
        page = rows[:limit]
        views = [_resource_view(store, workspace, principal, row) for row in page]
        next_cursor = (
            _cursor(store, principal, workspace_id, kind, page[-1].seq)
            if len(rows) > limit and page
            else None
        )
    return JSONResponse(
        content={"resources": views, "count": len(views), "next_cursor": next_cursor}
    )


@router.get("/{workspace_id}/resources/{kind}/{resource_id}")
async def get_resource(
    request: Request, workspace_id: str, kind: str, resource_id: str
) -> JSONResponse:
    principal = authenticate(request)
    if kind not in RESOURCE_KINDS:
        raise PilotError("not_found")
    view = require_resource(principal, workspace_id, kind, resource_id)
    return JSONResponse(content=view)


__all__ = [
    "AGENT_INTAKE",
    "COOKIE_NAME",
    "FORGE_SHIP",
    "MANAGE_CONNECTORS",
    "MANAGE_MEMBERS",
    "MANAGE_WORK",
    "PEER_GOVERNANCE",
    "RESOURCE_KINDS",
    "SHARE_RESOURCE",
    "SUBMIT_WORK",
    "VIEW",
    "HumanPrincipal",
    "PilotScope",
    "Session",
    "WorkspaceStore",
    "authenticate",
    "require_action",
    "require_member",
    "require_resource",
    "router",
    "scope_open",
    "scope_visible",
    "session_principal",
    "store_for",
    "thread_scope",
    "upsert_pilot_resource",
    "workspaces_error_handler",
]

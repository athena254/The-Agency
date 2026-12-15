"""Verified channel-to-owner/workspace bindings for the pilot directory.

Channel identity and owner/workspace mapping are provisioned from
provider-verified identifiers by trusted server code. Request bodies and query
parameters never establish identity, sender, destination or visibility.
"""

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
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.admission.models import OwnerPrincipal, OwnerTaskRequest, PilotError
from agency.prototype import workspaces_api
from agency.prototype.owner_guard import guard_owner_request

router = APIRouter(prefix="/api/pilot/channels", tags=["pilot-channels"])
STORE_ATTR = "channel_bindings_store"
DB_ATTR = "channel_bindings_db"
DB_ENV = "AGENCY_CHANNEL_BINDINGS_DB"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_identities (
    channel_id          TEXT PRIMARY KEY,
    channel             TEXT NOT NULL,
    owner_id            TEXT NOT NULL,
    workspace_id        TEXT NOT NULL,
    account_fingerprint TEXT NOT NULL,
    active              INTEGER NOT NULL,
    created_at          TEXT NOT NULL,
    revoked_at          TEXT
);
CREATE TABLE IF NOT EXISTS channel_thread_bindings (
    shared_thread_id   TEXT NOT NULL,
    channel_id         TEXT NOT NULL,
    thread_id          TEXT NOT NULL,
    owner_id           TEXT NOT NULL,
    workspace_id       TEXT NOT NULL,
    visibility         TEXT NOT NULL,
    participant_names_json TEXT NOT NULL,
    origin             INTEGER NOT NULL,
    active             INTEGER NOT NULL,
    created_at         TEXT NOT NULL,
    revoked_at         TEXT,
    PRIMARY KEY (shared_thread_id, channel_id)
);
"""
CHANNEL_ORDER = ("browser", "telegram")
CHANNELS = frozenset(CHANNEL_ORDER)
VISIBILITIES = frozenset({"private", "workspace", "members"})
STATES = frozenset({"verified", "unverified", "revoked"})
MAX_NAMES = 16
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_STORE_LOCK = threading.Lock()
_RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]


@dataclass(frozen=True)
class ChannelIdentity:
    channel_id: str
    channel: str
    owner_id: str
    workspace_id: str
    account_fingerprint: str = field(repr=False)
    active: bool
    created_at: str
    revoked_at: str | None = None


@dataclass(frozen=True)
class ThreadBinding:
    shared_thread_id: str
    thread_id: str
    channel_id: str
    owner_id: str
    workspace_id: str
    visibility: str
    participant_names: tuple[str, ...]
    origin: bool
    active: bool
    created_at: str
    revoked_at: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _require_id(value: str, name: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise PilotError("invalid_request")
    return value


def _require_channel(value: str) -> str:
    if type(value) is not str or value not in CHANNELS:
        raise PilotError("invalid_request")
    return value


def _require_visibility(value: str) -> str:
    if type(value) is not str or value not in VISIBILITIES:
        raise PilotError("invalid_request")
    return value


def _require_names(values: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)) or len(values) > MAX_NAMES:
        raise PilotError("invalid_request")
    names: list[str] = []
    for value in values:
        if type(value) is not str or not value.strip() or len(value) > 128:
            raise PilotError("invalid_request")
        names.append(value.strip())
    return tuple(names)


def _fingerprint(channel: str, account_ref: str) -> str:
    if type(channel) is not str or not 1 <= len(channel) <= 32:
        raise PilotError("invalid_request")
    if type(account_ref) is not str or not 1 <= len(account_ref) <= 256:
        raise PilotError("invalid_request")
    payload = f"{channel}|{account_ref}".encode()
    return hashlib.sha256(payload).hexdigest()


class ChannelBindingStore:
    """Revocable bindings; every read observes the current state.

    ``ChannelBindingStore()`` (no path) keeps the historical in-memory
    behavior. Passing a path mirrors identities, thread bindings, the
    revoke cascade and the cursor secret into SQLite (GatewayStore-style
    single connection) so bindings survive a restart. In-memory dicts
    remain the read cache loaded at open; multi-process writers over one
    file are not supported (single-writer pilot posture).
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.lock = threading.RLock()
        self.secret = secrets.token_urlsafe(32)
        self.identities: dict[str, ChannelIdentity] = {}
        self.bindings: dict[tuple[str, str], ThreadBinding] = {}
        self._fingerprints: dict[str, str] = {}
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
        row = conn.execute("SELECT value FROM channel_meta WHERE key = 'secret'").fetchone()
        if row is not None:
            self.secret = str(row["value"])
        for r in conn.execute(
            "SELECT channel_id, channel, owner_id, workspace_id, account_fingerprint,"
            " active, created_at, revoked_at FROM channel_identities"
        ):
            identity = ChannelIdentity(
                channel_id=r["channel_id"],
                channel=r["channel"],
                owner_id=r["owner_id"],
                workspace_id=r["workspace_id"],
                account_fingerprint=r["account_fingerprint"],
                active=bool(r["active"]),
                created_at=r["created_at"],
                revoked_at=r["revoked_at"],
            )
            self.identities[identity.channel_id] = identity
            self._fingerprints[identity.account_fingerprint] = identity.channel_id
        for r in conn.execute(
            "SELECT shared_thread_id, channel_id, thread_id, owner_id, workspace_id,"
            " visibility, participant_names_json, origin, active, created_at, revoked_at"
            " FROM channel_thread_bindings"
        ):
            binding = ThreadBinding(
                shared_thread_id=r["shared_thread_id"],
                thread_id=r["thread_id"],
                channel_id=r["channel_id"],
                owner_id=r["owner_id"],
                workspace_id=r["workspace_id"],
                visibility=r["visibility"],
                participant_names=tuple(json.loads(r["participant_names_json"])),
                origin=bool(r["origin"]),
                active=bool(r["active"]),
                created_at=r["created_at"],
                revoked_at=r["revoked_at"],
            )
            self.bindings[(binding.shared_thread_id, binding.channel_id)] = binding

    def _persist_meta(self) -> None:
        if self._conn is None:
            return
        with self.lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO channel_meta (key, value) VALUES ('secret', ?)",
                (self.secret,),
            )

    def _persist_identity(self, identity: ChannelIdentity) -> None:
        if self._conn is None:
            return
        with self.lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO channel_identities"
                " (channel_id, channel, owner_id, workspace_id, account_fingerprint,"
                "  active, created_at, revoked_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    identity.channel_id,
                    identity.channel,
                    identity.owner_id,
                    identity.workspace_id,
                    identity.account_fingerprint,
                    int(identity.active),
                    identity.created_at,
                    identity.revoked_at,
                ),
            )

    def _persist_binding(self, binding: ThreadBinding) -> None:
        if self._conn is None:
            return
        with self.lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO channel_thread_bindings"
                " (shared_thread_id, channel_id, thread_id, owner_id, workspace_id,"
                "  visibility, participant_names_json, origin, active, created_at, revoked_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    binding.shared_thread_id,
                    binding.channel_id,
                    binding.thread_id,
                    binding.owner_id,
                    binding.workspace_id,
                    binding.visibility,
                    json.dumps(list(binding.participant_names)),
                    int(binding.origin),
                    int(binding.active),
                    binding.created_at,
                    binding.revoked_at,
                ),
            )

    def register_channel(
        self, channel: str, account_ref: str, *, owner_id: str, workspace_id: str
    ) -> ChannelIdentity:
        channel = _require_channel(channel)
        owner = _require_id(owner_id, "owner_id")
        workspace = _require_id(workspace_id, "workspace_id")
        digest = _fingerprint(channel, account_ref)
        with self.lock:
            known = self._fingerprints.get(digest)
            if known is not None:
                existing = self.identities[known]
                if (
                    existing.active
                    and existing.owner_id == owner
                    and existing.workspace_id == workspace
                ):
                    return existing
                raise PilotError("conflict")
            identity = ChannelIdentity(
                channel_id=f"chn_{secrets.token_urlsafe(12)}",
                channel=channel,
                owner_id=owner,
                workspace_id=workspace,
                account_fingerprint=digest,
                active=True,
                created_at=_now(),
            )
            self.identities[identity.channel_id] = identity
            self._fingerprints[digest] = identity.channel_id
            self._persist_identity(identity)
            return identity

    def resolve_channel(self, channel: str, account_ref: str) -> ChannelIdentity | None:
        """Resolve a provider-verified identifier; never a display name or label."""
        channel = _require_channel(channel)
        digest = _fingerprint(channel, account_ref)
        with self.lock:
            channel_id = self._fingerprints.get(digest)
            if channel_id is None:
                return None
            identity = self.identities[channel_id]
            return identity if identity.active else None

    def revoke_channel(self, channel_id: str) -> bool:
        channel_id = _require_id(channel_id, "channel_id")
        with self.lock:
            identity = self.identities.get(channel_id)
            if identity is None or not identity.active:
                return False
            now = _now()
            revoked_identity = replace(identity, active=False, revoked_at=now)
            self.identities[channel_id] = revoked_identity
            self._persist_identity(revoked_identity)
            for key, binding in self.bindings.items():
                if binding.channel_id == channel_id and binding.active:
                    revoked_binding = replace(binding, active=False, revoked_at=now)
                    self.bindings[key] = revoked_binding
                    self._persist_binding(revoked_binding)
            return True

    def bind_thread(
        self,
        channel_id: str,
        *,
        shared_thread_id: str,
        thread_id: str,
        visibility: str,
        participant_names: tuple[str, ...] | list[str] = (),
    ) -> ThreadBinding:
        channel_id = _require_id(channel_id, "channel_id")
        shared = _require_id(shared_thread_id, "shared_thread_id")
        thread = _require_id(thread_id, "thread_id")
        visibility = _require_visibility(visibility)
        names = _require_names(participant_names)
        with self.lock:
            identity = self.identities.get(channel_id)
            if identity is None or not identity.active:
                raise PilotError("not_found")
            key = (shared, channel_id)
            existing = self.bindings.get(key)
            if existing is not None:
                if (
                    existing.thread_id != thread
                    or existing.visibility != visibility
                    or existing.participant_names != names
                    or not existing.active
                ):
                    raise PilotError("conflict")
                return existing
            for binding in self.bindings.values():
                if binding.shared_thread_id == shared and binding.active:
                    if binding.thread_id != thread or binding.owner_id != identity.owner_id:
                        raise PilotError("conflict")
                    if binding.workspace_id != identity.workspace_id:
                        raise PilotError("conflict")
            origin = not any(
                binding.shared_thread_id == shared and binding.active
                for binding in self.bindings.values()
            )
            binding = ThreadBinding(
                shared_thread_id=shared,
                thread_id=thread,
                channel_id=channel_id,
                owner_id=identity.owner_id,
                workspace_id=identity.workspace_id,
                visibility=visibility,
                participant_names=names,
                origin=origin,
                active=True,
                created_at=_now(),
            )
            self.bindings[key] = binding
            self._persist_binding(binding)
            return binding

    def revoke_thread(self, shared_thread_id: str, *, channel_id: str | None = None) -> bool:
        shared = _require_id(shared_thread_id, "shared_thread_id")
        with self.lock:
            changed = False
            now = _now()
            for key, binding in self.bindings.items():
                if (
                    binding.shared_thread_id != shared
                    or not binding.active
                    or (channel_id is not None and binding.channel_id != channel_id)
                ):
                    continue
                revoked_binding = replace(binding, active=False, revoked_at=now)
                self.bindings[key] = revoked_binding
                self._persist_binding(revoked_binding)
                changed = True
            return changed

    def _live(self, binding: ThreadBinding) -> bool:
        identity = self.identities.get(binding.channel_id)
        return bool(
            binding.active
            and identity is not None
            and identity.active
            and identity.owner_id == binding.owner_id
            and identity.workspace_id == binding.workspace_id
        )

    def live(self, shared_thread_id: str, *, channel: str | None = None) -> ThreadBinding | None:
        shared = _require_id(shared_thread_id, "shared_thread_id")
        with self.lock:
            rows = [
                binding
                for binding in self.bindings.values()
                if binding.shared_thread_id == shared and self._live(binding)
            ]
            rows.sort(key=lambda row: (not row.origin, row.channel_id))
            for binding in rows:
                identity = self.identities[binding.channel_id]
                if channel is None or identity.channel == channel:
                    return binding
            return None

    def owner_bindings(self, owner_id: str) -> list[ThreadBinding]:
        owner = _require_id(owner_id, "owner_id")
        with self.lock:
            rows = [
                binding
                for binding in self.bindings.values()
                if binding.owner_id == owner and self._live(binding)
            ]
        grouped: dict[str, ThreadBinding] = {}
        for binding in rows:
            known = grouped.get(binding.shared_thread_id)
            if known is None or (binding.origin and not known.origin):
                grouped[binding.shared_thread_id] = binding
        return sorted(grouped.values(), key=lambda row: row.shared_thread_id)

    def channels_of(self, shared_thread_id: str) -> list[str]:
        shared = _require_id(shared_thread_id, "shared_thread_id")
        with self.lock:
            channels = {
                self.identities[binding.channel_id].channel
                for binding in self.bindings.values()
                if binding.shared_thread_id == shared and self._live(binding)
            }
        return [channel for channel in CHANNEL_ORDER if channel in channels]

    def state(self) -> dict[str, Any]:
        from agency.prototype.capability_copy import copy_for

        with self.lock:
            identities = [identity for identity in self.identities.values() if identity.active]
            bindings = [binding for binding in self.bindings.values() if self._live(binding)]
            verified = [
                {
                    "channel": self.identities[binding.channel_id].channel,
                    "owner_id": binding.owner_id,
                    "workspace_id": binding.workspace_id,
                    "shared_thread_id": binding.shared_thread_id,
                    "thread_id": binding.thread_id,
                    "visibility": binding.visibility,
                }
                for binding in sorted(bindings, key=lambda row: row.shared_thread_id)
            ]
            channels: dict[str, dict[str, Any]] = {}
            for channel in CHANNEL_ORDER:
                mapped = [row for row in identities if row.channel == channel]
                bound = [
                    row for row in bindings if self.identities[row.channel_id].channel == channel
                ]
                available = bool(mapped and bound)
                reason = (
                    "verified_owner_workspace_binding"
                    if available
                    else "no_verified_channel_owner_mapping"
                    if not mapped
                    else "no_verified_channel_thread_binding"
                )
                copy_message, copy_fix = copy_for(reason, available=available)
                channels[channel] = {
                    "channel": channel,
                    "available": available,
                    "verified": available,
                    "reason": reason,
                    "message": copy_message,
                    "fix": copy_fix,
                }
        available = any(row["available"] for row in channels.values())
        top_reason = (
            "verified_channel_owner_mapping" if available else "no_verified_channel_owner_mapping"
        )
        copy_message, copy_fix = copy_for(top_reason, available=available)
        return {
            "available": available,
            "channels": channels,
            "verified_bindings": verified,
            "reason": top_reason,
            "message": copy_message,
            "fix": copy_fix,
        }


def _configured_db_path(state: Any) -> Path | None:
    """Durable path: app-state attr, then env, then beside the prototype
    app's Forge DB (the pilot data dir), else in-memory."""
    configured = getattr(state, DB_ATTR, None)
    if isinstance(configured, (str, Path)) and str(configured):
        path = Path(configured).expanduser()
    else:
        env_path = os.getenv(DB_ENV, "").strip()
        forge_db = getattr(state, "forge_db", None)
        if env_path:
            path = Path(env_path).expanduser()
        elif isinstance(forge_db, Path) and forge_db.is_absolute():
            path = forge_db.with_name("channel_bindings.db")
        else:
            return None
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    return path


def store_for(application: FastAPI | Request) -> ChannelBindingStore:
    state = application.state if isinstance(application, FastAPI) else application.app.state
    store = getattr(state, STORE_ATTR, None)
    if not isinstance(store, ChannelBindingStore):
        with _STORE_LOCK:
            store = getattr(state, STORE_ATTR, None)
            if not isinstance(store, ChannelBindingStore):
                store = ChannelBindingStore(_configured_db_path(state))
                setattr(state, STORE_ATTR, store)
    return store


def channel_state(application: FastAPI | Request) -> dict[str, Any]:
    """Additive capability projection; unbound channels stay unavailable."""
    return store_for(application).state()


async def _boundary(
    request: Request, *, write: bool = False
) -> tuple[OwnerPrincipal, Any, dict[str, Any] | None]:
    principal, body = await guard_owner_request(
        request,
        getattr(request.app.state, "owner_authenticator", None),
        csrf_token=getattr(request.app.state, "csrf_token", None),
        write=write,
    )
    pilot = getattr(request.app.state, "pilot", None)
    if pilot is None or not callable(getattr(pilot, "list_messages", None)):
        raise PilotError("disabled")
    return principal, pilot, body


def _human(request: Request) -> workspaces_api.HumanPrincipal | None:
    principal = workspaces_api.session_principal(request)
    if principal is None and workspaces_api.COOKIE_NAME in request.cookies:
        raise PilotError("unauthorized")
    return principal


def _resource_for_thread(
    store: workspaces_api.WorkspaceStore, workspace_id: str, thread_id: str
) -> workspaces_api.Resource | None:
    with store.lock:
        for resource in store.resources.values():
            if (
                resource.workspace_id == workspace_id
                and resource.kind == "thread"
                and resource.payload.get("pilot_id") == thread_id
            ):
                return resource
    return None


def _authorize(
    request: Request, principal: OwnerPrincipal, binding: ThreadBinding, *, write: bool = False
) -> tuple[str, str]:
    store = store_for(request)
    live = store.live(binding.shared_thread_id)
    if live is None or live.owner_id != principal.owner_id:
        raise PilotError("not_found")
    human = _human(request)
    if human is None:
        return live.visibility, live.workspace_id
    workspace_store = human.store
    resource = _resource_for_thread(workspace_store, live.workspace_id, live.thread_id)
    if resource is None:
        raise PilotError("not_found")
    view = workspaces_api.require_resource(human, live.workspace_id, "thread", resource.id)
    if write:
        workspace = workspaces_api.require_member(human, live.workspace_id)
        workspaces_api.require_action(human, workspace, workspaces_api.SUBMIT_WORK)
    return str(view["visibility"]), live.workspace_id


def _seal_cursor(store: ChannelBindingStore, owner: str, human: str, anchor: str) -> str:
    payload = json.dumps(
        {"owner": owner, "human": human, "anchor": anchor},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    mac = hmac.new(store.secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(payload + mac).decode("ascii").rstrip("=")


def _open_cursor(store: ChannelBindingStore, owner: str, human: str, cursor: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if len(raw) <= 16:
            raise ValueError
        payload, mac = raw[:-16], raw[-16:]
        expected = hmac.new(store.secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            raise ValueError
        parsed = json.loads(payload.decode("utf-8"))
        if (
            not isinstance(parsed, dict)
            or parsed.get("owner") != owner
            or parsed.get("human") != human
            or not isinstance(parsed.get("anchor"), str)
        ):
            raise ValueError
        return str(parsed["anchor"])
    except (ValueError, UnicodeError, TypeError):
        raise PilotError("invalid_request") from None


def _view(row: Any) -> dict[str, Any]:
    dumped = row.model_dump(mode="json") if hasattr(row, "model_dump") else row
    if not isinstance(dumped, dict):
        raise PilotError("store")
    return dumped


class RelayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: _RequestId
    message: Annotated[str, Field(min_length=1, max_length=8000)]


@router.get("/threads")
async def list_channel_threads(request: Request) -> JSONResponse:
    principal, pilot, _ = await _boundary(request)
    store = store_for(request)
    human = _human(request)
    human_id = human.human_id if human is not None else ""
    visible: list[tuple[ThreadBinding, str]] = []
    for binding in store.owner_bindings(principal.owner_id):
        if store.live(binding.shared_thread_id) is None:
            continue
        try:
            visibility, _ = _authorize(request, principal, binding)
        except PilotError:
            continue
        visible.append((binding, visibility))

    cursors = request.query_params.getlist("cursor")
    if len(cursors) > 1:
        raise PilotError("invalid_request")
    start = 0
    if cursors:
        anchor = _open_cursor(store, principal.owner_id, human_id, cursors[0])
        keys = [binding.shared_thread_id for binding, _ in visible]
        if anchor not in keys:
            raise PilotError("invalid_request")
        start = keys.index(anchor) + 1
    page = visible[start : start + 50]
    next_cursor = (
        _seal_cursor(store, principal.owner_id, human_id, page[-1][0].shared_thread_id)
        if len(visible) > start + 50 and page
        else None
    )

    titles: dict[str, str] = {}
    for row in await pilot.list_threads(principal):
        view = _view(row)
        if isinstance(view.get("id"), str) and isinstance(view.get("title"), str):
            titles[view["id"]] = str(view["title"])
    threads = [
        {
            "id": binding.thread_id,
            "thread_id": binding.thread_id,
            "shared_thread_id": binding.shared_thread_id,
            "source_channel": store.identities[binding.channel_id].channel,
            "channels": store.channels_of(binding.shared_thread_id),
            "title": titles.get(binding.thread_id, "Channel thread"),
            "visibility": visibility,
            "verified_binding": "verified",
            "workspace_id": binding.workspace_id,
            "participant_names": list(binding.participant_names),
            "latest_activity_at": None,
        }
        for binding, visibility in page
    ]
    state = store.state()
    return JSONResponse(
        content={
            "threads": threads,
            "count": len(threads),
            "next_cursor": next_cursor,
            "channels": state["channels"],
            "available": state["available"],
            "reason": state["reason"],
        }
    )


@router.get("/threads/{shared_thread_id}/messages")
async def channel_messages(request: Request, shared_thread_id: str) -> JSONResponse:
    principal, pilot, _ = await _boundary(request)
    store = store_for(request)
    binding = store.live(_require_id(shared_thread_id, "shared_thread_id"))
    if binding is None:
        raise PilotError("not_found")
    visibility, workspace_id = _authorize(request, principal, binding)
    rows = await pilot.list_messages(principal, binding.thread_id)
    return JSONResponse(
        content={
            "thread_id": binding.thread_id,
            "shared_thread_id": binding.shared_thread_id,
            "source_channel": store.identities[binding.channel_id].channel,
            "verified_binding": "verified",
            "visibility": visibility,
            "workspace_id": workspace_id,
            "participant_names": list(binding.participant_names),
            "messages": [_view(row) for row in rows],
            "next_cursor": None,
        }
    )


@router.post("/threads/{shared_thread_id}/relay")
async def channel_relay(request: Request, shared_thread_id: str) -> JSONResponse:
    principal, pilot, body = await _boundary(request, write=True)
    assert body is not None
    try:
        payload = RelayRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    store = store_for(request)
    binding = store.live(_require_id(shared_thread_id, "shared_thread_id"))
    if binding is None:
        raise PilotError("not_found")
    visibility, _ = _authorize(request, principal, binding, write=True)
    view = await pilot.submit(
        principal,
        OwnerTaskRequest(
            request_id=payload.request_id,
            thread_id=binding.thread_id,
            message=payload.message,
        ),
    )
    receipt = _view(view)
    return JSONResponse(
        status_code=200 if receipt.get("replayed") is True else 202,
        content={
            "request": receipt,
            "thread_id": binding.thread_id,
            "shared_thread_id": binding.shared_thread_id,
            "source_channel": store.identities[binding.channel_id].channel,
            "verified_binding": "verified",
            "visibility": visibility,
        },
    )


__all__ = [
    "CHANNEL_ORDER",
    "STORE_ATTR",
    "ChannelBindingStore",
    "ChannelIdentity",
    "ThreadBinding",
    "channel_state",
    "router",
    "store_for",
]

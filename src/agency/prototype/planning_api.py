"""Owner-scoped planning board and shared primitives for pilot read models."""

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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agency.admission.models import OwnerPrincipal, PilotError
from agency.admission.service import OwnerPilotService
from agency.prototype import workspaces_api as scopes
from agency.prototype.pilot import _boundary, pilot_error_response

router = APIRouter(prefix="/api/pilot/planning-items", tags=["owner-planning"])

RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
OpaqueId = Annotated[str, Field(min_length=1, max_length=128)]
Title = Annotated[str, Field(min_length=1, max_length=200)]
DateOnly = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", max_length=10)]
Status = Literal["backlog", "ready", "in_progress", "done"]
Priority = Literal["low", "medium", "high"]
ResourceKind = Literal["task", "thread", "forge_job", "planning_item"]

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_AGENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
MAX_RECORDS = 500
MAX_BINDINGS = 2000
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
STORE_ATTR = "planning_calendar_store"
DB_ATTR = "planning_calendar_db"
DB_ENV = "AGENCY_PLANNING_CALENDAR_DB"
_STORE_LOCK = threading.Lock()


class RelatedResource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: ResourceKind
    id: OpaqueId


class NewPlanningItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: RequestId
    title: Title
    description: Annotated[str, Field(max_length=4000)] | None = None
    priority: Priority | None = None
    planned_agent_id: Annotated[str, Field(max_length=128)] | None = None
    due_date: DateOnly | None = None
    related_resource: RelatedResource | None = None


class PatchPlanningItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Annotated[int, Field(ge=1, le=2**31 - 1)]
    title: Title | None = None
    description: Annotated[str, Field(max_length=4000)] | None = None
    status: Status | None = None
    priority: Priority | None = None
    planned_agent_id: Annotated[str, Field(max_length=128)] | None = None
    due_date: DateOnly | None = None
    related_resource: RelatedResource | None = None

    @field_validator("title")
    @classmethod
    def _title_not_null(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("title may not be null")
        return value


@dataclass
class OwnerData:
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: dict[str, dict[str, Any]] = field(default_factory=dict)
    bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    sequence: int = 0


class OwnerDataStore:
    """Owner buckets; optionally mirrored to a file-backed SQLite database."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.lock = threading.RLock()
        self._owners: dict[str, OwnerData] = {}
        self._db_path: str | None = None
        if db_path is None:
            return
        path = Path(db_path)
        if not path.is_absolute() or path == Path(":"):
            raise PilotError("disabled")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = str(path)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS owner_data ("
                "owner_id TEXT PRIMARY KEY, items TEXT NOT NULL, events TEXT NOT NULL, "
                "bindings TEXT NOT NULL, sequence INTEGER NOT NULL);"
            )
            for row in conn.execute(
                "SELECT owner_id, items, events, bindings, sequence FROM owner_data"
            ):
                self._owners[str(row["owner_id"])] = OwnerData(
                    items=json.loads(row["items"]),
                    events=json.loads(row["events"]),
                    bindings=json.loads(row["bindings"]),
                    sequence=int(row["sequence"]),
                )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        database = self._db_path
        if database is None:
            raise PilotError("disabled")
        conn = sqlite3.connect(database, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def bucket(self, owner_id: str) -> OwnerData:
        with self.lock:
            return self._owners.setdefault(owner_id, OwnerData())

    @contextmanager
    def edit(self, owner_id: str) -> Iterator[None]:
        """Restore the last committed view if a durable mutation fails."""
        with self.lock:
            bucket = self.bucket(owner_id)
            previous = copy.deepcopy(bucket) if self._db_path is not None else None
            try:
                yield
            except BaseException:
                if previous is not None:
                    bucket.items = previous.items
                    bucket.events = previous.events
                    bucket.bindings = previous.bindings
                    bucket.sequence = previous.sequence
                raise

    def persist(self, owner_id: str) -> None:
        """Atomically mirror one owner bucket; a no-op without a configured database."""
        if self._db_path is None:
            return
        with self.lock:
            bucket = self._owners.get(owner_id)
            if bucket is None:
                return
            payload = {
                "owner_id": owner_id,
                "items": json.dumps(bucket.items, sort_keys=True, separators=(",", ":")),
                "events": json.dumps(bucket.events, sort_keys=True, separators=(",", ":")),
                "bindings": json.dumps(bucket.bindings, sort_keys=True, separators=(",", ":")),
                "sequence": bucket.sequence,
            }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO owner_data(owner_id, items, events, bindings, sequence) "
                    "VALUES(:owner_id, :items, :events, :bindings, :sequence) "
                    "ON CONFLICT(owner_id) DO UPDATE SET items=excluded.items, "
                    "events=excluded.events, bindings=excluded.bindings, "
                    "sequence=excluded.sequence",
                    payload,
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise


def store_for(request: Request) -> OwnerDataStore:
    store = getattr(request.app.state, STORE_ATTR, None)
    if isinstance(store, OwnerDataStore):
        return store
    with _STORE_LOCK:
        store = getattr(request.app.state, STORE_ATTR, None)
        if not isinstance(store, OwnerDataStore):
            configured = getattr(request.app.state, DB_ATTR, None)
            if not isinstance(configured, (str, Path)) or not str(configured):
                env_path = os.getenv(DB_ENV, "").strip()
                configured = env_path or None
            path = Path(configured).expanduser() if configured is not None else None
            if path is not None and not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            store = OwnerDataStore(path)
            setattr(request.app.state, STORE_ATTR, store)
    return store


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def canonical_digest(body: dict[str, Any]) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def is_date(value: object) -> bool:
    if type(value) is not str or _DATE_RE.fullmatch(value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def is_agent_id(value: object) -> bool:
    return type(value) is str and _AGENT_RE.fullmatch(value) is not None


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"


def binding_for(
    bucket: OwnerData, request_id: str, action: str, digest: str
) -> tuple[str | None, bool]:
    """Return (existing record id, replay flag); raise on a conflicting binding."""
    binding = bucket.bindings.get(request_id)
    if binding is None:
        return None, False
    if binding["action"] == action and binding["digest"] == digest:
        return binding["resource_id"], True
    raise PilotError("conflict")


def ensure_binding_capacity(bucket: OwnerData, request_id: str) -> None:
    if request_id not in bucket.bindings and len(bucket.bindings) >= MAX_BINDINGS:
        raise PilotError("quota")


def bind_request(
    bucket: OwnerData, request_id: str, action: str, digest: str, resource_id: str
) -> None:
    bucket.bindings[request_id] = {
        "action": action,
        "digest": digest,
        "resource_id": resource_id,
    }


def cursor_for(secret: str, owner_id: str, sequence: int) -> str:
    payload = f"{owner_id}:{sequence}".encode()
    mac = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(payload + mac).decode("ascii").rstrip("=")


def sequence_for(secret: str, owner_id: str, cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if len(raw) <= 16:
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


async def related_accessible(
    request: Request,
    pilot: OwnerPilotService,
    principal: OwnerPrincipal,
    related: RelatedResource | dict[str, Any] | None,
) -> bool:
    if related is None:
        return False
    kind = related["kind"] if isinstance(related, dict) else related.kind
    rid = related["id"] if isinstance(related, dict) else related.id
    if scopes.session_principal(request) is not None:
        try:
            scopes.scope_open(request, kind, rid)
        except PilotError:
            return False
    bucket = store_for(request).bucket(principal.owner_id)
    try:
        if kind == "task":
            await pilot.get_task(principal, rid)
        elif kind == "thread":
            if not any(row.id == rid for row in await pilot.list_threads(principal)):
                return False
        elif kind == "planning_item":
            if rid not in bucket.items:
                return False
        elif kind == "forge_job":
            from agency.prototype.forge_api import _call

            _call(request, lambda gateway: gateway.get(rid))
        else:
            return False
    except Exception:  # noqa: BLE001 — fail closed when an owner cannot resolve a link.
        return False
    return True


async def related_view(
    request: Request,
    pilot: OwnerPilotService,
    principal: OwnerPrincipal,
    related: RelatedResource | dict[str, Any] | None,
) -> dict[str, Any] | None:
    if related is None:
        return None
    if not await related_accessible(request, pilot, principal, related):
        return None
    return dict(related) if isinstance(related, dict) else {"kind": related.kind, "id": related.id}


async def require_related(
    request: Request,
    pilot: OwnerPilotService,
    principal: OwnerPrincipal,
    related: RelatedResource | None,
) -> dict[str, Any] | None:
    if related is None:
        return None
    value = {"kind": related.kind, "id": related.id}
    if not await related_accessible(request, pilot, principal, value):
        raise PilotError("invalid_request")
    return value


def conflict_response(field: str, view: dict[str, Any]) -> JSONResponse:
    body = json.loads(bytes(pilot_error_response(PilotError("conflict")).body))
    body[field] = view
    return JSONResponse(status_code=409, content=body)


def invalid_choice_response(message: str, **details: Any) -> JSONResponse:
    body = json.loads(bytes(pilot_error_response(PilotError("invalid_request")).body))
    body["error"] = message
    body.update(details)
    return JSONResponse(status_code=422, content=body)


def item_view(record: dict[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(record[key])
        for key in (
            "id",
            "title",
            "description",
            "status",
            "priority",
            "planned_agent_id",
            "due_date",
            "related_resource",
            "version",
            "created_at",
            "updated_at",
        )
    }


@router.get("")
async def list_items(request: Request) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    raw_limit = request.query_params.get("limit", str(DEFAULT_LIMIT))
    cursors = request.query_params.getlist("cursor")
    if (
        len(cursors) > 1
        or re.fullmatch(r"[0-9]{1,3}", raw_limit) is None
        or not 1 <= int(raw_limit) <= MAX_LIMIT
    ):
        raise PilotError("invalid_request")
    secret = str(getattr(request.app.state, "csrf_token", ""))
    bucket = store_for(request).bucket(principal.owner_id)
    visible = scopes.scope_visible(request, "planning_item")
    with store_for(request).lock:
        records = sorted(bucket.items.values(), key=lambda row: row["seq"], reverse=True)
        if visible is not None:
            records = [row for row in records if row["id"] in visible]
        if cursors:
            cutoff = sequence_for(secret, principal.owner_id, cursors[0])
            if not any(row["seq"] == cutoff for row in records):
                raise PilotError("invalid_request")
            records = [row for row in records if row["seq"] < cutoff]
        page = [copy.deepcopy(row) for row in records[: int(raw_limit)]]
        next_cursor = (
            cursor_for(secret, principal.owner_id, page[-1]["seq"])
            if len(records) > int(raw_limit) and page
            else None
        )
    items = []
    for row in page:
        view = item_view(row)
        view["related_resource"] = await related_view(
            request, pilot, principal, row["related_resource"]
        )
        items.append(view)
    return JSONResponse(content={"items": items, "next_cursor": next_cursor})


async def replay_item(
    request: Request, pilot: OwnerPilotService, principal: OwnerPrincipal, record: dict[str, Any]
) -> JSONResponse:
    view = item_view(record)
    view["related_resource"] = await related_view(
        request, pilot, principal, view["related_resource"]
    )
    return JSONResponse(status_code=200, content={"item": view, "replayed": True})


@router.post("")
async def create_item(request: Request) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        payload = NewPlanningItem.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    digest = canonical_digest(body)
    store = store_for(request)
    bucket = store.bucket(principal.owner_id)
    with store.lock:
        existing, replayed = binding_for(bucket, payload.request_id, "planning_create", digest)
        snapshot = copy.deepcopy(bucket.items.get(existing or "")) if replayed else None
    if replayed:
        if snapshot is None:
            raise PilotError("not_found")
        return await replay_item(request, pilot, principal, snapshot)
    if payload.due_date is not None and not is_date(payload.due_date):
        raise PilotError("invalid_request")
    if payload.planned_agent_id is not None and not is_agent_id(payload.planned_agent_id):
        raise PilotError("invalid_request")
    related = await require_related(request, pilot, principal, payload.related_resource)
    with store.edit(principal.owner_id):
        existing, replayed = binding_for(bucket, payload.request_id, "planning_create", digest)
        if replayed:
            snapshot = copy.deepcopy(bucket.items.get(existing or ""))
        else:
            if len(bucket.items) >= MAX_RECORDS:
                raise PilotError("quota")
            ensure_binding_capacity(bucket, payload.request_id)
            bucket.sequence += 1
            record = {
                "id": new_id("plan"),
                "title": payload.title,
                "description": payload.description,
                "status": "backlog",
                "priority": payload.priority,
                "planned_agent_id": payload.planned_agent_id,
                "due_date": payload.due_date,
                "related_resource": related,
                "version": 1,
                "created_at": now_iso(),
                "updated_at": now_iso(),
                "seq": bucket.sequence,
            }
            record_id = str(record["id"])
            bucket.items[record_id] = record
            bind_request(bucket, payload.request_id, "planning_create", digest, record_id)
            snapshot = copy.deepcopy(record)
            store.persist(principal.owner_id)
    if replayed:
        if snapshot is None:
            raise PilotError("not_found")
        return await replay_item(request, pilot, principal, snapshot)
    assert snapshot is not None
    view = item_view(snapshot)
    view["related_resource"] = related
    return JSONResponse(status_code=202, content={"item": view, "replayed": False})


@router.get("/{item_id}")
async def get_item(request: Request, item_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    if not item_id or len(item_id) > 128:
        raise PilotError("not_found")
    scopes.scope_open(request, "planning_item", item_id)
    bucket = store_for(request).bucket(principal.owner_id)
    with store_for(request).lock:
        record = bucket.items.get(item_id)
        if record is None:
            raise PilotError("not_found")
        view = item_view(record)
        related = copy.deepcopy(record["related_resource"])
    view["related_resource"] = await related_view(request, pilot, principal, related)
    return JSONResponse(content=view)


@router.patch("/{item_id}")
async def patch_item(request: Request, item_id: str) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        payload = PatchPlanningItem.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if not item_id or len(item_id) > 128:
        raise PilotError("not_found")
    scopes.scope_open(request, "planning_item", item_id)
    changes = payload.model_dump(exclude_unset=True, exclude={"version"})
    if (
        "due_date" in changes
        and changes["due_date"] is not None
        and not is_date(changes["due_date"])
    ):
        raise PilotError("invalid_request")
    if (
        "planned_agent_id" in changes
        and changes["planned_agent_id"] is not None
        and not is_agent_id(changes["planned_agent_id"])
    ):
        raise PilotError("invalid_request")
    store = store_for(request)
    bucket = store.bucket(principal.owner_id)
    with store.lock:
        if item_id not in bucket.items:
            raise PilotError("not_found")
    related_change = None
    if "related_resource" in changes and changes["related_resource"] is not None:
        related_change = RelatedResource.model_validate(changes["related_resource"])
        await require_related(request, pilot, principal, related_change)
    with store.edit(principal.owner_id):
        record = bucket.items.get(item_id)
        if record is None:
            raise PilotError("not_found")
        stale = record["version"] != payload.version
        if stale:
            fresh = item_view(record)
            latest_related = copy.deepcopy(record["related_resource"])
        else:
            for key, value in changes.items():
                if key != "related_resource":
                    record[key] = value
            if "related_resource" in changes:
                record["related_resource"] = (
                    {"kind": related_change.kind, "id": related_change.id}
                    if related_change is not None
                    else None
                )
            record["version"] += 1
            record["updated_at"] = now_iso()
            fresh = item_view(record)
            latest_related = copy.deepcopy(record["related_resource"])
            store.persist(principal.owner_id)
    fresh["related_resource"] = await related_view(request, pilot, principal, latest_related)
    return conflict_response("item", fresh) if stale else JSONResponse(content=fresh)

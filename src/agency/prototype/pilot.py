"""Authenticated local owner-pilot transport over the real execution service."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.admission.calculator_verification import CalculatorTaskRequest
from agency.admission.models import (
    OwnerError,
    OwnerPrincipal,
    OwnerTaskRequest,
    PilotError,
)
from agency.admission.service import OwnerPilotService
from agency.factory.coding_models import FactoryCodingRequest
from agency.prototype.collaboration import (
    AgentDirectory,
    CancelRunRequest,
    CollaborationEngine,
    ConversationStore,
    RunLimits,
    RuntimeAgentDirectory,
    StartRunRequest,
    event_of,
    paginate,
    paginate_tail,
    resolve_actual_executor,
    summary_of,
    validate_thread_metadata,
)
from agency.prototype.owner_guard import guard_owner_request

router = APIRouter(prefix="/api/pilot", tags=["owner-pilot"])
_RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
_ResourceId = Annotated[str, Field(min_length=1, max_length=128)]


class NewThread(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: _RequestId
    title: Annotated[str, Field(min_length=1, max_length=120)]
    parent_thread_id: _ResourceId | None = None
    kind: Literal["butler", "direct", "group"] | None = None
    participant_agent_ids: list[_ResourceId] | None = None
    source_channel: Annotated[str | None, Field(max_length=64)] = None
    visibility: Literal["private", "workspace", "members"] | None = None
    shared_with_principal_ids: list[_ResourceId] | None = None
    workspace_id: _ResourceId | None = None


class ExtendedTask(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: _RequestId
    thread_id: _ResourceId
    message: Annotated[str, Field(min_length=1, max_length=8000)]
    target_agent_id: _ResourceId | None = None
    reply_to_message_id: _ResourceId | None = None


class CancelTask(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: _RequestId


def pilot_error_response(exc: PilotError) -> JSONResponse:
    """Use only the fixed public error catalog, never raw exception text."""
    safe = PilotError(exc.code, uncertain=exc.uncertain)
    body = OwnerError(
        error=str(safe),
        code=safe.code,
        request_id=None,
        task_id=None,
        uncertain=safe.uncertain,
        retryable=False,
    )
    return JSONResponse(status_code=safe.status_code, content=body.model_dump(mode="json"))


async def _boundary(
    request: Request, *, write: bool = False
) -> tuple[OwnerPilotService, OwnerPrincipal, dict[str, Any] | None]:
    principal, body = await guard_owner_request(
        request,
        getattr(request.app.state, "owner_authenticator", None),
        csrf_token=getattr(request.app.state, "csrf_token", None),
        write=write,
    )
    pilot = getattr(request.app.state, "pilot", None)
    if type(pilot) is not OwnerPilotService:
        raise PilotError("disabled")
    return pilot, principal, body


async def _conversation_store(request: Request, pilot: OwnerPilotService) -> ConversationStore:
    store = getattr(request.app.state, "collaboration_store", None)
    if type(store) is ConversationStore:
        return store
    lock = getattr(request.app.state, "collaboration_lock", None)
    if type(lock) is not asyncio.Lock:
        lock = asyncio.Lock()
        request.app.state.collaboration_lock = lock
    async with lock:
        store = getattr(request.app.state, "collaboration_store", None)
        if type(store) is not ConversationStore:
            store = ConversationStore(pilot._store._db_path)
            await store.initialize()
            request.app.state.collaboration_store = store
        return store


async def _engine(request: Request, pilot: OwnerPilotService) -> CollaborationEngine:
    engine = getattr(request.app.state, "collaboration_engine", None)
    if type(engine) is CollaborationEngine:
        return engine
    store = await _conversation_store(request, pilot)
    lock = request.app.state.collaboration_lock
    async with lock:
        engine = getattr(request.app.state, "collaboration_engine", None)
        if type(engine) is not CollaborationEngine:
            directory = getattr(request.app.state, "collaboration_directory", None)
            if directory is None:
                directory = RuntimeAgentDirectory(pilot)
            limits = getattr(request.app.state, "collaboration_limits", None)
            engine = CollaborationEngine(
                pilot, store, directory, limits=limits if type(limits) is RunLimits else None
            )
            await engine.reconcile()
            request.app.state.collaboration_engine = engine
        return engine


def _agent_directory(request: Request, pilot: OwnerPilotService) -> AgentDirectory:
    """Server-side registry used to bind a requested target (MC-P0).

    Prefers the directory already bound to the collaboration engine, then an
    explicitly injected directory, then the runtime identity registry. The
    client never supplies this; an unbound or revoked target fails closed.
    """
    engine = getattr(request.app.state, "collaboration_engine", None)
    if type(engine) is CollaborationEngine:
        return engine._directory
    directory = getattr(request.app.state, "collaboration_directory", None)
    if directory is not None and callable(getattr(directory, "describe", None)):
        # Duck-checked above: the only member of the AgentDirectory protocol is
        # a callable describe(). Cast documents that check without changing runtime.
        return cast(AgentDirectory, directory)
    return RuntimeAgentDirectory(pilot)


def _resolve_target(ext: dict[str, Any], supplied: str | None) -> str | None:
    kind = ext["kind"]
    participants = [str(value) for value in ext["participant_agent_ids"]]
    if kind == "butler":
        if supplied is not None:
            raise PilotError("invalid_request")
        return None
    if kind == "direct":
        sole = participants[0] if len(participants) == 1 else None
        if sole is None or (supplied is not None and supplied != sole):
            raise PilotError("not_found")
        return sole
    if supplied is None:
        return None
    if supplied not in participants:
        raise PilotError("not_found")
    return supplied


def _run_body(data: dict[str, Any]) -> dict[str, Any]:
    return summary_of(data).model_dump(mode="json", exclude_none=True)


def _scopes() -> Any:
    from agency.prototype import workspaces_api

    return workspaces_api


def _subsystem_map(
    request: Request, pilot: OwnerPilotService, *, blocked: bool = False
) -> dict[str, dict[str, Any]]:
    def entry(available: bool, reason: str) -> dict[str, Any]:
        from agency.prototype.capability_copy import copy_for

        message, fix = copy_for(reason, available=available)
        return {"available": available, "reason": reason, "message": message, "fix": fix}

    from agency.prototype.inventories_api import (
        inventory_state,
        registered_paths,
        schedule_feed_state,
    )

    def admission(reason: str) -> dict[str, Any]:
        return entry(not blocked, "uncertainty_blocked" if blocked else reason)

    state = request.app.state
    orchestrator = getattr(getattr(pilot, "_butler", None), "_orchestrator", None)
    registry = getattr(orchestrator, "_identity_registry", None)
    # Honest availability (LT-21): a registry object that exists but holds no
    # agents is not an available roster. ``bool(registry)`` would conflate
    # the two because the kernel registry is falsy when empty (__len__).
    agents_available = False
    if registry is not None:
        count = getattr(registry, "count", None)
        if callable(count):
            try:
                agents_available = count(include_revoked=True) > 0
            except TypeError:
                agents_available = count() > 0
        elif callable(getattr(registry, "list_agents", None)):
            agents_available = len(registry.list_agents()) > 0
    forge = bool(getattr(state, "forge_db", None))
    paths = registered_paths(request.app.routes)
    planning = any(path.startswith("/api/pilot/planning-items") for path in paths)
    calendar = any(path.startswith("/api/pilot/calendar") for path in paths)
    skills = any(path.startswith("/api/pilot/observe/skills") for path in paths)
    evidence = any(path.startswith("/api/pilot/observe/evidence") for path in paths)
    return {
        "butler": admission("owner_pilot"),
        "channels": entry(False, "no_verified_channel_owner_mapping"),
        "agents": entry(
            agents_available, "identity_registry" if agents_available else "no_registry"
        ),
        "blueprints": inventory_state(request.app, "blueprints"),
        "prompts": inventory_state(request.app, "prompts"),
        "tools": entry(True, "owner_tool_policy"),
        "skills": entry(skills, "owner_skill_read" if skills else "owner_skill_read_unavailable"),
        "workflows": inventory_state(request.app, "workflows"),
        "tasks": admission("owner_admission"),
        "autonomy_loop": entry(False, "owner_loop_read_unavailable"),
        "memory": entry(
            any(path.startswith("/api/pilot/memory") for path in paths),
            "agency_memory_service",
        ),
        "evidence": entry(
            evidence, "owner_evidence_read" if evidence else "owner_evidence_read_unavailable"
        ),
        "audit": entry(True, "owner_audit_log"),
        "forge": entry(forge, "forge_database" if forge else "forge_not_configured"),
        "approvals": entry(False, "approval_service_absent"),
        "lattice": entry(False, "separate_governance_grant"),
        "peers": entry(False, "no_authorized_peer"),
        "bridges": entry(False, "no_authorized_bridge"),
        "provider_usage": entry(True, "owner_spending_read"),
        "planning": entry(
            planning, "owner_planning_read" if planning else "owner_planning_read_unavailable"
        ),
        "calendar": entry(
            calendar, "owner_calendar_read" if calendar else "owner_calendar_read_unavailable"
        ),
        "schedule_feed": schedule_feed_state(request.app),
        "collaboration": entry(True, "bounded_run_engine"),
        "collaboration_runs": entry(True, "bounded_run_engine"),
    }


@router.get("/capabilities")
async def capabilities(request: Request) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    base = (await pilot.capabilities(principal)).model_dump(mode="json")
    base.update(
        {
            "direct_chat": True,
            "group_chat": True,
            "collaboration_runs": True,
            "subsystems": _subsystem_map(request, pilot, blocked=base["uncertainty_blocked"]),
        }
    )
    from agency.prototype.agent_capabilities_api import capability_state
    from agency.prototype.channels_api import channel_state

    channels = channel_state(request.app)
    base.update(channels)
    # Keep the plain-English channel copy only on the subsystem entry.
    base.pop("message", None)
    base.pop("fix", None)
    base["subsystems"]["channels"] = {
        "available": channels["available"],
        "reason": channels["reason"],
        "message": channels["message"],
        "fix": channels["fix"],
    }
    base.update(capability_state(request.app))
    return JSONResponse(content=base)


# Parsed-manifest cache keyed by (path, mtime, size) — the same stamp the
# Butler manifest sync uses (butler/service.py sync_manifest_agents). The
# manifest is re-parsed only when the file actually changes, so operator
# additions/removals still appear without a restart (LT-24).
_MANIFEST_CACHE: tuple[tuple[str, float, int], Any] | None = None


def _load_manifest_rows(path: Path) -> Any:
    """Return parsed manifest rows, re-parsing only when the file changed."""
    global _MANIFEST_CACHE
    try:
        stat = path.stat()
    except OSError:
        stamp: tuple[str, float, int] | None = None
    else:
        stamp = (str(path), stat.st_mtime, stat.st_size)
    if stamp is not None and _MANIFEST_CACHE is not None and _MANIFEST_CACHE[0] == stamp:
        return _MANIFEST_CACHE[1]
    from agency.factory.manager import AgentManager

    rows = AgentManager(path=path).load()
    if stamp is not None:
        _MANIFEST_CACHE = (stamp, rows)
    return rows


@router.get("/agents")
async def agents(request: Request) -> JSONResponse:
    """Every installed agent from the durable manifest (the registry source).

    Parsed rows are cached by (path, mtime, size); agents added or removed
    by an operator (pak-sync apply, manual approval) appear on the next
    changed read without a restart.
    """
    _pilot, _principal, _ = await _boundary(request)
    from agency.factory.manager import AGENTS_FILE

    rows = _load_manifest_rows(Path(AGENTS_FILE))
    return JSONResponse(
        content={
            "agents": [
                {
                    "id": row.id,
                    "name": row.name,
                    "domain": row.domain,
                    "role": row.role.value,
                    "parent_id": row.parent_id,
                    "identity_source": row.identity_source.value,
                }
                for row in rows
            ],
            "total": len(rows),
        }
    )


@router.get("/tool-status")
async def tool_status(request: Request) -> JSONResponse:
    """Report opt-in guard availability and why a disabled tool is off."""
    pilot, principal, _ = await _boundary(request)
    return JSONResponse(content=await pilot.tool_status(principal))


@router.get("/spending")
async def spending(request: Request) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    return JSONResponse(content=await pilot.spending(principal))


@router.get("/threads")
async def threads(request: Request) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    store = await _conversation_store(request, pilot)
    decorated = await store.decorate_threads(principal, await pilot.list_threads(principal))
    visible = _scopes().scope_visible(request, "thread")
    if visible is not None:
        decorated = [row for row in decorated if row["id"] in visible]
    window, next_cursor = paginate(
        decorated,
        cursor=request.query_params.get("cursor"),
        scope="threads",
        owner_id=principal.owner_id,
        thread_id="",
        key=lambda row: row["id"],
    )
    return JSONResponse(content={"threads": window, "next_cursor": next_cursor})


@router.post("/threads")
async def create_thread(request: Request) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = NewThread.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    kind, participants = validate_thread_metadata(payload.kind, payload.participant_agent_ids)
    scopes = _scopes()
    scope = scopes.thread_scope(
        request, payload.workspace_id, payload.visibility, payload.shared_with_principal_ids
    )
    receipt, thread = await pilot.create_thread(
        principal, payload.request_id, payload.title, payload.parent_thread_id
    )
    store = await _conversation_store(request, pilot)
    ext, _ = await store.put_thread(
        principal,
        thread.id,
        payload.request_id,
        kind,
        participants,
        payload.source_channel,
    )
    view = {
        **thread.model_dump(mode="json"),
        "kind": ext["kind"],
        "participant_agent_ids": ext["participant_agent_ids"],
        "source_channel": ext.get("source_channel"),
        "latest_activity_at": ext.get("latest_activity_at") or thread.updated_at,
    }
    if scope is not None:
        scopes.upsert_pilot_resource(request, scope, "thread", thread.id, payload.title)
        view["workspace_id"] = scope.workspace_id
        view["visibility"] = scope.visibility
        view["shared_with_principal_ids"] = list(scope.shared_with)
    return JSONResponse(
        status_code=200 if receipt.replayed else 201,
        content={"request": receipt.model_dump(mode="json"), "thread": view},
    )


@router.get("/threads/{thread_id}/messages")
async def messages(request: Request, thread_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    _scopes().scope_open(request, "thread", thread_id)
    store = await _conversation_store(request, pilot)
    decorated = await store.decorate_messages(
        principal, await pilot.list_messages(principal, thread_id)
    )
    cursor = request.query_params.get("cursor")
    tails = request.query_params.getlist("tail")
    olders = request.query_params.getlist("older_cursor")
    if len(tails) > 1 or len(olders) > 1:
        raise PilotError("invalid_request")
    tail = tails[0] if tails else None
    older = olders[0] if olders else None
    if tail not in (None, "0", "1") or (older is not None and tail != "1"):
        raise PilotError("invalid_request")
    if tail == "1":
        # Opt-in newest-first window: the caller pages backward with the
        # additive older_cursor and never mixes in the forward cursor.
        if cursor is not None:
            raise PilotError("invalid_request")
        window, older_cursor = paginate_tail(
            decorated,
            cursor=older,
            scope="messages",
            owner_id=principal.owner_id,
            thread_id=thread_id,
            key=lambda row: row["id"],
        )
        return JSONResponse(content={"messages": window, "older_cursor": older_cursor})
    window, next_cursor = paginate(
        decorated,
        cursor=cursor,
        scope="messages",
        owner_id=principal.owner_id,
        thread_id=thread_id,
        key=lambda row: row["id"],
    )
    body: dict[str, Any] = {"messages": window}
    if cursor is not None or bool(decorated):
        body["next_cursor"] = next_cursor
    return JSONResponse(content=body)


@router.post("/tasks")
async def submit(request: Request) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = ExtendedTask.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    store = await _conversation_store(request, pilot)
    threads = await pilot.list_threads(principal)
    if not any(row.id == payload.thread_id for row in threads):
        raise PilotError("not_found")
    ext = await store.thread_ext(principal, payload.thread_id)
    target = _resolve_target(ext, payload.target_agent_id)
    if target is not None and not _agent_directory(request, pilot).describe(target).eligible:
        # Targeted execution requires a server-side binding (MC-P0): never run
        # the shared provider silently under an unbound agent's name.
        raise PilotError("forbidden")
    executor_kind, executor_agent_id = resolve_actual_executor(pilot)
    if payload.reply_to_message_id is not None:
        messages = await pilot.list_messages(principal, payload.thread_id)
        if not any(row.id == payload.reply_to_message_id for row in messages):
            raise PilotError("not_found")
    view = await pilot.submit(
        principal,
        OwnerTaskRequest(
            request_id=payload.request_id, thread_id=payload.thread_id, message=payload.message
        ),
        butler_turn=ext["kind"] == "butler"
        and _scopes().private_owner_thread(request, payload.thread_id),
    )
    if not view.replayed:
        row = await pilot._store.get(principal, view.task_id)
        owner_fields: dict[str, Any] = {
            "author_kind": "owner",
            "author_id": principal.owner_id,
            "task_id": view.task_id,
        }
        if target is not None:
            owner_fields["target_agent_ids"] = [target]
        if payload.reply_to_message_id is not None:
            owner_fields["reply_to_message_id"] = payload.reply_to_message_id
        assistant_fields = {
            "author_kind": "agent" if target is not None else "butler",
            "author_id": target,
            "author_display_name": target,
            "task_id": view.task_id,
            "executor_kind": executor_kind,
            "executor_agent_id": executor_agent_id,
        }
        if target is not None:
            assistant_fields["requested_target_agent_id"] = target
        await store.link_task(
            principal,
            payload.thread_id,
            view.task_id,
            row.user_message_id or "",
            row.assistant_message_id or "",
            owner_fields,
            assistant_fields,
        )
    return JSONResponse(
        status_code=200 if view.replayed else 202, content=view.model_dump(mode="json")
    )


@router.get("/tasks")
async def tasks(request: Request) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    values = request.query_params.getlist("limit")
    raw = values[0] if values else "50"
    if len(values) > 1 or re.fullmatch(r"[0-9]{1,3}", raw) is None or not 1 <= int(raw) <= 100:
        raise PilotError("invalid_request")
    rows = await pilot.list_tasks(principal, limit=int(raw))
    return JSONResponse(content={"tasks": [row.model_dump(mode="json") for row in rows]})


@router.post("/calculator-tasks")
async def submit_calculator(request: Request) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = CalculatorTaskRequest.model_validate(body).as_owner_task()
    except ValidationError:
        raise PilotError("invalid_request") from None
    store = await _conversation_store(request, pilot)
    threads = await pilot.list_threads(principal)
    if not any(row.id == payload.thread_id for row in threads):
        raise PilotError("not_found")
    executor_kind, executor_agent_id = resolve_actual_executor(pilot)
    view = await pilot.submit(principal, payload)
    if not view.replayed:
        row = await pilot._store.get(principal, view.task_id)
        await store.link_task(
            principal,
            payload.thread_id,
            view.task_id,
            row.user_message_id or "",
            row.assistant_message_id or "",
            {
                "author_kind": "owner",
                "author_id": principal.owner_id,
                "task_id": view.task_id,
            },
            {
                "author_kind": "butler",
                "author_id": None,
                "author_display_name": None,
                "task_id": view.task_id,
                "executor_kind": executor_kind,
                "executor_agent_id": executor_agent_id,
            },
        )
    return JSONResponse(
        status_code=200 if view.replayed else 202, content=view.model_dump(mode="json")
    )


@router.get("/coding-status")
async def coding_status(request: Request) -> JSONResponse:
    """Report the real coding-executor state without widening the frozen capabilities schema."""
    pilot, _principal, _ = await _boundary(request)
    coding = getattr(pilot, "_coding", None)
    return JSONResponse(
        content={
            "available": coding is not None,
            "reason": "configured" if coding is not None else "not_configured",
            "profile_id": getattr(getattr(coding, "profile", None), "profile_id", None),
        }
    )


@router.post("/coding-tasks")
async def submit_coding(request: Request) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = FactoryCodingRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    view = await pilot.submit_coding(principal, payload)
    return JSONResponse(
        status_code=200 if view.replayed else 202, content=view.model_dump(mode="json")
    )


@router.get("/coding-tasks/{task_id}")
async def coding_receipt(request: Request, task_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    return JSONResponse(content=await pilot.get_coding_receipt(principal, task_id))


@router.get("/tasks/{task_id}/verification")
async def verification(request: Request, task_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    return JSONResponse(content=await pilot.get_verification(principal, task_id))


@router.get("/tasks/{task_id}")
async def task(request: Request, task_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    view = await pilot.get_task(principal, task_id)
    return JSONResponse(content=view.model_dump(mode="json"))


@router.post("/tasks/{task_id}/cancel")
async def cancel(request: Request, task_id: str) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = CancelTask.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    view = await pilot.cancel(principal, task_id, payload.request_id)
    return JSONResponse(
        status_code=200 if view.replayed else 202,
        content={"task": view.model_dump(mode="json")},
    )


@router.post("/threads/{thread_id}/runs")
async def start_run(request: Request, thread_id: str) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = StartRunRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    engine = await _engine(request, pilot)
    if payload.topic_id and not getattr(request.app.state, "board_enabled", False):
        raise PilotError("disabled")
    data, replayed = await engine.start(
        principal,
        thread_id,
        payload.request_id,
        payload.goal,
        payload.initial_agent_ids,
        payload.topic_id,
    )
    return JSONResponse(status_code=200 if replayed else 202, content=_run_body(data))


@router.get("/threads/{thread_id}/runs")
async def list_runs(request: Request, thread_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    await _engine(request, pilot)
    store = await _conversation_store(request, pilot)
    rows = await store.list_runs(principal, thread_id)
    window, next_cursor = paginate(
        rows,
        cursor=request.query_params.get("cursor"),
        scope="runs",
        owner_id=principal.owner_id,
        thread_id=thread_id,
        key=lambda row: row["id"],
    )
    return JSONResponse(
        content={"runs": [_run_body(row) for row in window], "next_cursor": next_cursor}
    )


@router.get("/threads/{thread_id}/runs/{run_id}")
async def read_run(request: Request, thread_id: str, run_id: str) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    await _engine(request, pilot)
    store = await _conversation_store(request, pilot)
    raw = request.query_params.get("after", "0")
    if re.fullmatch(r"[0-9]{1,10}", raw) is None:
        raise PilotError("invalid_request")
    data = await store.get_run(principal, thread_id, run_id)
    events, next_after = await store.list_events(principal, thread_id, run_id, int(raw))
    return JSONResponse(
        content={
            "run": _run_body(data),
            "events": [event_of(row).model_dump(mode="json", exclude_none=True) for row in events],
            "next_after": next_after,
        }
    )


@router.post("/threads/{thread_id}/runs/{run_id}/cancel")
async def cancel_run(request: Request, thread_id: str, run_id: str) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    try:
        payload = CancelRunRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    engine = await _engine(request, pilot)
    data, replayed = await engine.cancel(principal, thread_id, run_id, payload.request_id)
    return JSONResponse(status_code=200 if replayed else 202, content=_run_body(data))


async def _board_boundary(
    request: Request,
) -> tuple[ConversationStore, OwnerPrincipal, dict[str, Any] | None]:
    pilot, principal, body = await _boundary(request, write=request.method == "POST")
    if not getattr(request.app.state, "board_enabled", False):
        raise PilotError("disabled")
    return await _conversation_store(request, pilot), principal, body


@router.get("/board/topics")
async def board_list(
    request: Request,
    state: str | None = None,
    work_id: str | None = None,
    q: str | None = None,
    limit: int = 25,
    cursor: str | None = None,
) -> dict[str, Any]:
    store, p, _ = await _board_boundary(request)
    return await store.board_list_topics(
        p, state=state, work_id=work_id, q=q, limit=limit, cursor=cursor
    )


@router.get("/board/topics/{topic_id}")
async def board_detail(request: Request, topic_id: str, after: int = 0) -> dict[str, Any]:
    store, p, _ = await _board_boundary(request)
    if getattr(request.app.state, "board_forge_enabled", False):
        from agency.forge.board_bridge import refresh
        from agency.prototype.forge_api import _gateway

        await refresh(store, p, topic_id, _gateway(request))
    return await store.board_get_topic(p, topic_id, after=after)


@router.post("/board/topics")
@router.post("/board/topics/{topic_id}/posts")
@router.post("/board/topics/{topic_id}/changes")
async def board_write(request: Request, topic_id: str | None = None) -> dict[str, Any]:
    from agency.prototype import board
    from agency.prototype.work_api import parse_board

    store, p, body = await _board_boundary(request)
    if body is None:
        raise PilotError("invalid_request")
    if topic_id is None:
        cmd = parse_board(board.OpenTopic, body)
        if cmd.work_id != cmd.thread_id:
            raise PilotError("not_found")
        return await store.board_open_topic(p, cmd)
    if request.url.path.endswith("/changes"):
        return await store.board_change(p, topic_id, parse_board(board.Change, body))
    return await store.board_reply(p, topic_id, parse_board(board.Reply, body))

"""Human-scoped private work admission and board routes under ``/api/workspaces/{workspace_id}``.

Deliberately separate from owner bearer ``/api/pilot/*`` routes: never mints an
``OwnerPrincipal`` from a human session, never reads or writes the pilot DB,
and rechecks workspace membership, role actions, and resource ownership on
every request.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from agency.admission.models import PilotError
from agency.board_scope import (
    WorkBinding,
    WorkBindingStore,
    WorkScope,
    require_human_scope,
)
from agency.prototype import board
from agency.prototype.workspaces_api import (
    SUBMIT_WORK,
    VIEW,
    HumanPrincipal,
    WorkspaceStore,
    _check_origin,
    _read_body,
    authenticate,
    require_member,
)

router = APIRouter(prefix="/api/workspaces", tags=["human-work"])

_ModelT = TypeVar("_ModelT", bound=BaseModel)

_Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
_Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
_BINDING_LOCK = threading.Lock()
# Serializes the read-then-create admission section (prior binding lookup,
# private thread creation, binding insert). Without it two simultaneous
# identical requests each create a thread and the loser conflicts, orphaning
# its thread. One application authority per workspace store is the supported
# deployment, so a process-wide lock is the correct boundary.
_ADMIT_LOCK = threading.Lock()


class AdmitWorkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: _Id
    message: _Message
    thread_id: _Id | None = None
    parent_request_id: _Id | None = None


def binding_store_for(request: Request, store: WorkspaceStore) -> WorkBindingStore:
    """Resolve the durable WorkBindingStore bound to the workspace DB only."""
    existing = getattr(request.app.state, "work_binding_store", None)
    if isinstance(existing, WorkBindingStore):
        return existing
    db_path = store.db_path
    if db_path is None or db_path == ":memory:":
        raise PilotError("disabled")
    with _BINDING_LOCK:
        existing = getattr(request.app.state, "work_binding_store", None)
        if isinstance(existing, WorkBindingStore):
            return existing
        bindings = WorkBindingStore(Path(db_path))
        bindings.initialize()
        board.ensure_board_schema(db_path)
        request.app.state.work_binding_store = bindings
        return bindings


def _require_csrf_if_configured(request: Request) -> None:
    """Enforce origin check and optional human CSRF header when app sets one."""
    _check_origin(request)
    expected = getattr(request.app.state, "human_csrf_token", None)
    if isinstance(expected, str) and expected:
        import secrets

        supplied = request.headers.get("X-Prototype-CSRF", "")
        if not secrets.compare_digest(supplied, expected):
            raise PilotError("forbidden")


def _parse_admit(raw: dict[str, Any]) -> AdmitWorkRequest:
    try:
        return AdmitWorkRequest.model_validate(raw)
    except ValidationError:
        raise PilotError("invalid_request") from None


@router.post("/{workspace_id}/work")
async def admit_workspace_work(request: Request, workspace_id: str) -> JSONResponse:
    """Admit a private human request or continuation inside one workspace."""
    data, replayed = await submit_workspace_message(request, workspace_id)
    return JSONResponse(status_code=200 if replayed else 202, content=data)


async def submit_workspace_message(
    request: Request,
    workspace_id: str,
    *,
    caller: str | None = None,
    message: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    principal = authenticate(request)
    if caller is not None and principal.human_id != caller:
        raise PilotError("forbidden")
    _require_csrf_if_configured(request)
    require_human_scope(principal, workspace_id, action=SUBMIT_WORK)

    queue = getattr(request.app.state, "human_work_queue", None)
    if queue is None:
        raise PilotError("disabled")

    payload = _parse_admit(message if message is not None else await _read_body(request))
    store = principal.store
    bindings = binding_store_for(request, store)

    base_scope = WorkScope.base(
        realm="human",
        workspace_id=workspace_id,
        human_id=principal.human_id,
    )
    with _ADMIT_LOCK:
        prior = bindings.get(base_scope.partition, payload.parent_request_id or payload.request_id)
        if payload.parent_request_id and not prior:
            raise PilotError("not_found")
        thread_id = payload.thread_id or (prior.thread_id if prior else None)
        if thread_id is not None:
            require_human_scope(
                principal,
                workspace_id,
                action=SUBMIT_WORK,
                thread_id=thread_id,
                require_thread_owner=True,
            )
        else:
            title = "Private work"
            resource = store.add_resource(
                workspace_id,
                "thread",
                title,
                owner_human_id=principal.human_id,
                visibility="private",
                payload={"kind": "human_work"},
            )
            thread_id = resource.id

        binding, replayed = bindings.admit(
            base_scope,
            request_id=payload.request_id,
            thread_id=thread_id,
            message=payload.message,
            parent_request_id=payload.parent_request_id,
        )

    if hasattr(queue, "admit") and binding.state == "queued":
        await queue.admit(principal, binding)
    elif not replayed:
        enqueue = getattr(queue, "enqueue_work", None)
        if callable(enqueue):
            await enqueue(binding.scope(), binding)

    body = {
        "request_id": binding.request_id,
        "work_id": binding.work_id,
        "thread_id": binding.thread_id,
        "state": binding.state,
        "replayed": replayed,
    }
    return body, replayed


@router.get("/{workspace_id}/work/{request_id}")
async def get_workspace_work(request: Request, workspace_id: str, request_id: str) -> JSONResponse:
    """Return scoped status and answer for one admitted human work request."""
    binding = _authorized_binding(request, workspace_id, request_id)
    queue = getattr(request.app.state, "human_work_queue", None)
    progress = queue.progress(binding) if queue is not None and hasattr(queue, "progress") else {}
    if progress.get("artifact") == "index.html":
        progress["preview_url"] = request.url.path.rstrip("/") + "/index.html"
    return JSONResponse(content={**binding.public_view(), **progress})


@router.get("/{workspace_id}/work/{request_id}/{page_name}")
async def preview_page(
    request: Request, workspace_id: str, request_id: str, page_name: str
) -> Response:
    from agency.work_page import PAGE_HEADERS

    binding = _authorized_binding(request, workspace_id, request_id)
    queue = getattr(request.app.state, "human_work_queue", None)
    html = (
        queue.reviewed_page(binding, page_name)
        if queue is not None and hasattr(queue, "reviewed_page")
        else None
    )
    if not html:
        raise PilotError("not_found")
    return Response(html, media_type="text/html", headers=PAGE_HEADERS)


def _authorized_binding(request: Request, workspace_id: str, request_id: str) -> WorkBinding:
    principal = authenticate(request)
    require_member(principal, workspace_id)
    bindings = binding_store_for(request, principal.store)
    base_scope = WorkScope.base(
        realm="human",
        workspace_id=workspace_id,
        human_id=principal.human_id,
    )
    binding = bindings.get(base_scope.partition, request_id)
    if binding is None:
        raise PilotError("not_found")
    require_human_scope(
        principal,
        workspace_id,
        action=VIEW,
        thread_id=binding.thread_id,
        require_thread_owner=True,
    )
    return binding


__all__ = [
    "AdmitWorkRequest",
    "binding_store_for",
    "router",
]


def _access(
    request: Request, workspace_id: str, write: bool = False
) -> tuple[str, str, Callable[[str], None], HumanPrincipal]:
    principal = authenticate(request)
    if not getattr(request.app.state, "board_enabled", False):
        raise PilotError("disabled")
    if write:
        _require_csrf_if_configured(request)
    action = SUBMIT_WORK if write else VIEW
    require_human_scope(principal, workspace_id, action=action)
    bindings = binding_store_for(request, principal.store)
    owner = WorkScope.base(
        realm="human", workspace_id=workspace_id, human_id=principal.human_id
    ).partition

    def check(thread: str) -> None:
        require_human_scope(principal, workspace_id, action=action, thread_id=thread)

    return bindings.db_path, owner, check, principal


@router.get("/{workspace_id}/board/topics")
async def topics(
    request: Request,
    workspace_id: str,
    state: str | None = None,
    work_id: str | None = None,
    q: str | None = None,
    limit: int = 25,
    cursor: str | None = None,
) -> dict[str, Any]:
    db, owner, check, principal = _access(request, workspace_id)
    if state not in (None, "open", "resolved", "saved"):
        raise PilotError("invalid_request")
    topic_state = cast(Literal["open", "resolved", "saved"] | None, state)
    from agency.prototype.board_store import run_sqlite_transaction

    def list_topics() -> dict[str, Any]:
        # Lock order is store.lock -> SQLite everywhere else (workspace
        # persistence, delivery). Opening the write transaction first and only
        # calling check() (which wants store.lock) per row would invert it and
        # stall both sides on the 5 s busy timeout under contention. The RLock
        # is re-entered by check() on this same worker thread.
        with principal.store.lock:
            return run_sqlite_transaction(
                db,
                lambda c: board.list_topics_in_tx(
                    c,
                    owner=owner,
                    state=topic_state,
                    work_id=work_id,
                    q=q,
                    limit=limit,
                    cursor=cursor,
                    authorize=check,
                ),
            )

    return await asyncio.to_thread(list_topics)


@router.get("/{workspace_id}/board/topics/{topic_id}")
async def detail(
    request: Request, workspace_id: str, topic_id: str, after: int = 0
) -> dict[str, Any]:
    db, owner, check, _ = _access(request, workspace_id)

    def get_topic() -> dict[str, Any]:
        data = board.board_get_topic_sync(db, owner=owner, topic_id=topic_id, after=after)
        check(data["topic"]["thread_id"])
        return data

    return await asyncio.to_thread(get_topic)


def parse_board(model: type[_ModelT], body: dict[str, Any]) -> _ModelT:
    try:
        return model.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None


@router.post("/{workspace_id}/board/topics")
async def create_topic(request: Request, workspace_id: str) -> dict[str, Any]:
    body = await _read_body(request)
    db, owner, check, principal = _access(request, workspace_id, True)
    cmd = parse_board(board.OpenTopic, body)

    def create() -> dict[str, Any]:
        check(cmd.thread_id)
        return board.board_create_topic_sync(
            db, owner=owner, actor_kind="human", actor_id=principal.human_id, cmd=cmd
        )

    return await asyncio.to_thread(create)


@router.post("/{workspace_id}/board/topics/{topic_id}/posts")
@router.post("/{workspace_id}/board/topics/{topic_id}/changes")
async def mutate(request: Request, workspace_id: str, topic_id: str) -> dict[str, Any]:
    body = await _read_body(request)
    db, owner, check, principal = _access(request, workspace_id, True)
    change = request.url.path.endswith("/changes")
    cmd = parse_board(board.Change if change else board.Reply, body)

    def apply() -> dict[str, Any]:
        check(board.board_get_topic_sync(db, owner=owner, topic_id=topic_id)["topic"]["thread_id"])
        if change:
            return board.board_change_sync(
                db,
                owner=owner,
                actor_kind="human",
                actor_id=principal.human_id,
                topic_id=topic_id,
                cmd=cast(board.Change, cmd),
            )
        return board.board_reply_sync(
            db,
            owner=owner,
            actor_kind="human",
            actor_id=principal.human_id,
            topic_id=topic_id,
            cmd=cast(board.Reply, cmd),
        )

    return await asyncio.to_thread(apply)


@router.get("/{workspace_id}/work")
async def recent_work(request: Request, workspace_id: str) -> dict[str, Any]:
    from contextlib import closing

    from agency.prototype.board_store import connect_sqlite

    db, owner, check, _ = _access(request, workspace_id)

    def recent() -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        with closing(connect_sqlite(db)) as c:
            for row in c.execute(
                """SELECT request_id,work_id,thread_id,state,updated_at FROM work_bindings
                WHERE partition=? AND operation='admit' ORDER BY created_at DESC""",
                (owner,),
            ):
                try:
                    check(row["thread_id"])
                except PilotError:
                    continue
                items.append(dict(row))
                if len(items) == 50:
                    break
        return items

    return {
        "items": await asyncio.to_thread(recent),
        "enabled": getattr(request.app.state, "human_work_queue", None) is not None,
    }

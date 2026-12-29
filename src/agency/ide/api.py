"""Owner-only IDE router (``/api/pilot/ide``).

Mounted on the Agency API server. Every route authenticates the owner bearer
token through the existing ``agency.api.auth`` registry before the IDE
service is touched; the service itself is resolved from
``app.state.ide_service``, so the router stays stateless and testable without
a database. Browser input supplies only IDs, prompts and bounded terminal
data -- repository roots and launch profiles are resolved server-side.

Routes: ``GET /options``, ``GET|POST /sessions``, ``GET /sessions/{id}``,
``POST /sessions/{id}/turns``, ``POST /sessions/{id}/stop``,
``GET /sessions/{id}/events?after=&limit=`` and ``GET /sessions/{id}/changes``.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.admission.models import PilotError
from agency.api.auth import Principal, principal_dependency
from agency.ide.service import IdeService, SessionScope

router = APIRouter(prefix="/api/pilot/ide", tags=["ide"])

_MAX_BODY = 32768
_RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
_ResourceId = Annotated[str, Field(min_length=1, max_length=128)]
_WorkspaceId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]

_Endpoint = TypeVar("_Endpoint", bound=Callable[..., Awaitable[JSONResponse]])


class CreateSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: _RequestId
    repository_id: _ResourceId
    profile_id: _ResourceId
    base_ref: str = Field(default="", max_length=160)
    workspace_id: _WorkspaceId = "default"


class SubmitTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: _RequestId
    prompt: Annotated[str, Field(min_length=1, max_length=8000)]


class StopSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: _RequestId


def _translate(endpoint: _Endpoint) -> _Endpoint:
    """Map the domain error catalog onto the HTTP error catalog, fixed text only."""

    @functools.wraps(endpoint)
    async def wrapper(*args: Any, **kwargs: Any) -> JSONResponse:
        try:
            return await endpoint(*args, **kwargs)
        except PilotError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    return wrapper  # type: ignore[return-value]


def _service(request: Request) -> IdeService:
    service = getattr(request.app.state, "ide_service", None)
    if not isinstance(service, IdeService):
        raise PilotError("disabled")
    return service


def _scope(principal: Principal, workspace_id: str) -> SessionScope:
    return SessionScope(principal.caller_id, workspace_id)


async def _read_body(request: Request) -> dict[str, Any]:
    media = request.headers.get("content-type", "")
    if media.split(";", 1)[0].strip().lower() != "application/json":
        raise PilotError("media")
    raw = await request.body()
    if len(raw) > _MAX_BODY:
        raise PilotError("too_large")
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise PilotError("invalid_request") from None
    if not isinstance(decoded, dict):
        raise PilotError("invalid_request")
    return decoded


def _model(model: type[BaseModel], body: dict[str, Any]) -> BaseModel:
    try:
        return model.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None


Owner = Annotated[Principal, Depends(principal_dependency())]


@router.get("/options")
@_translate
async def options(request: Request, principal: Owner) -> JSONResponse:
    return JSONResponse(content=_service(request).options())


@router.get("/sessions")
@_translate
async def list_sessions(
    request: Request, principal: Owner, workspace_id: str = "default"
) -> JSONResponse:
    rows = _service(request).list_sessions(_scope(principal, workspace_id))
    return JSONResponse(content={"sessions": rows, "count": len(rows)})


@router.post("/sessions")
@_translate
async def create_session(request: Request, principal: Owner) -> JSONResponse:
    payload = _model(CreateSession, await _read_body(request))
    assert isinstance(payload, CreateSession)
    body, replayed = _service(request).create_session(
        _scope(principal, payload.workspace_id),
        payload.request_id,
        repository_id=payload.repository_id,
        profile_id=payload.profile_id,
        base_ref=payload.base_ref,
    )
    return JSONResponse(status_code=200 if replayed else 201, content=body)


@router.get("/sessions/{session_id}")
@_translate
async def get_session(
    request: Request, principal: Owner, session_id: str, workspace_id: str = "default"
) -> JSONResponse:
    return JSONResponse(
        content=_service(request).get_session(_scope(principal, workspace_id), session_id)
    )


@router.post("/sessions/{session_id}/turns")
@_translate
async def submit_turn(
    request: Request, principal: Owner, session_id: str, workspace_id: str = "default"
) -> JSONResponse:
    payload = _model(SubmitTurn, await _read_body(request))
    assert isinstance(payload, SubmitTurn)
    body, replayed = _service(request).submit_turn(
        _scope(principal, workspace_id), session_id, payload.request_id, payload.prompt
    )
    return JSONResponse(status_code=200 if replayed else 202, content=body)


@router.post("/sessions/{session_id}/stop")
@_translate
async def stop_session(
    request: Request, principal: Owner, session_id: str, workspace_id: str = "default"
) -> JSONResponse:
    payload = _model(StopSession, await _read_body(request))
    assert isinstance(payload, StopSession)
    body, replayed = _service(request).stop_session(
        _scope(principal, workspace_id), session_id, payload.request_id
    )
    return JSONResponse(status_code=200 if replayed else 202, content=body)


@router.post("/sessions/{session_id}/close")
@_translate
async def close_session(
    request: Request, principal: Owner, session_id: str, workspace_id: str = "default"
) -> JSONResponse:
    payload = _model(StopSession, await _read_body(request))
    assert isinstance(payload, StopSession)
    body, _replayed = _service(request).close_session(
        _scope(principal, workspace_id), session_id, payload.request_id
    )
    return JSONResponse(status_code=200, content=body)


@router.get("/sessions/{session_id}/events")
@_translate
async def session_events(
    request: Request, principal: Owner, session_id: str, workspace_id: str = "default"
) -> JSONResponse:
    after = request.query_params.get("after", "0")
    limit = request.query_params.get("limit", "200")
    if re.fullmatch(r"[0-9]{1,10}", after) is None or re.fullmatch(r"[0-9]{1,3}", limit) is None:
        raise PilotError("invalid_request")
    return JSONResponse(
        content=_service(request).events(
            _scope(principal, workspace_id), session_id, after=int(after), limit=int(limit)
        )
    )


@router.get("/sessions/{session_id}/changes")
@_translate
async def session_changes(
    request: Request, principal: Owner, session_id: str, workspace_id: str = "default"
) -> JSONResponse:
    return JSONResponse(
        content=_service(request).changes(_scope(principal, workspace_id), session_id)
    )


@router.get("/sessions/{session_id}/diff")
@_translate
async def session_diff(
    request: Request,
    principal: Owner,
    session_id: str,
    workspace_id: str = "default",
    path: str = "",
) -> JSONResponse:
    return JSONResponse(
        content=_service(request).diff(_scope(principal, workspace_id), session_id, path)
    )


__all__ = ["CreateSession", "StopSession", "SubmitTurn", "router"]

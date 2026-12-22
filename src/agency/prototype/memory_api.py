"""Owner-scoped HTTP surface for the Agency Memory Service.

The route family under ``/api/pilot/memory`` reuses the pilot's bearer/CSRF
boundary and its fixed public error catalog. A server-owned
:class:`~agency.memory.service.MemoryPrincipal` is built from the authenticated
owner (or a verified human workspace session); no identity, scope, owner or
write authority is ever taken from a request body. Query text, note content,
private paths and secrets are never logged.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.admission.models import OwnerError, OwnerPrincipal, PilotError
from agency.memory.service import (
    MemoryConflictError,
    MemoryDeniedError,
    MemoryError,
    MemoryPrincipal,
    MemoryService,
    MemoryValidationError,
)
from agency.memory.service.markdown import MarkdownInvalid, markdown_path, read_markdown
from agency.prototype import workspaces_api
from agency.prototype.owner_guard import guard_owner_request

_RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
_SafeId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
_Kind = Literal["decision", "fact", "preference", "constraint", "checkpoint", "document"]
_Visibility = Literal["private", "thread", "project", "workspace"]
_RefKind = Literal["message", "file", "forge_job", "evidence", "thread", "task", "source"]

_MAX_QUERY_CHARS = 2000
_MAX_TITLE_CHARS = 500
_MAX_BODY_CHARS = 100_000
_MAX_BUNDLE_ITEMS = 50


# --------------------------------------------------------------------------- #
# Lifecycle — the router owns the service it creates, without touching app.py
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def _memory_lifespan(application: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        service = getattr(application.state, "memory_service", None)
        if isinstance(service, MemoryService):
            try:
                await service.close()
            finally:
                application.state.memory_service = None


router = APIRouter(prefix="/api/pilot/memory", tags=["owner-memory"], lifespan=_memory_lifespan)


# --------------------------------------------------------------------------- #
# Request models — closed schemas, every field bounded at the edge
# --------------------------------------------------------------------------- #


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SearchRequest(_Wire):
    query: Annotated[str, Field(min_length=1, max_length=_MAX_QUERY_CHARS)]
    scope_filter: _Visibility | None = None
    kind: _Kind | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    cursor: Annotated[str | None, Field(max_length=512)] = None


class SourceRef(_Wire):
    kind: _RefKind
    id: _SafeId


class ProposalRequest(_Wire):
    request_id: _RequestId
    kind: _Kind
    title: Annotated[str, Field(min_length=1, max_length=_MAX_TITLE_CHARS)]
    body_md: Annotated[str, Field(min_length=1, max_length=_MAX_BODY_CHARS)]
    source_refs: list[SourceRef] = Field(default_factory=list)
    target_scope: str | dict[str, Any] | None = None


class MutationRequest(_Wire):
    request_id: _RequestId
    expected_revision: Annotated[int, Field(ge=1, le=1_000_000)]


class LinkDecisionRequest(_Wire):
    checkpoint_revision: Annotated[int, Field(ge=1, le=1_000_000)]
    decision_id: Annotated[str, Field(min_length=1, max_length=128)]
    decision_revision: Annotated[int, Field(ge=1, le=1_000_000)]


class ReviseRequest(MutationRequest):
    title: Annotated[str | None, Field(min_length=1, max_length=_MAX_TITLE_CHARS)] = None
    body_md: Annotated[str | None, Field(min_length=1, max_length=_MAX_BODY_CHARS)] = None
    base_digest: Annotated[str | None, Field(pattern=r"^[0-9a-fA-F]{64}$")] = None


class PreviewRequest(_Wire):
    bundle: dict[str, Any]


class ImportApplyRequest(_Wire):
    request_id: _RequestId
    preview_hash: Annotated[str, Field(min_length=1, max_length=128)]
    bundle: dict[str, Any]
    target_workspace: _SafeId | None = None


class ExportRequest(_Wire):
    record_ids: Annotated[list[_SafeId], Field(max_length=_MAX_BUNDLE_ITEMS)] | None = None


# --------------------------------------------------------------------------- #
# Boundary helpers
# --------------------------------------------------------------------------- #


async def _boundary(
    request: Request, *, write: bool = False
) -> tuple[OwnerPrincipal, dict[str, Any]]:
    owner, body = await guard_owner_request(
        request,
        getattr(request.app.state, "owner_authenticator", None),
        csrf_token=getattr(request.app.state, "csrf_token", None),
        write=write,
    )
    return owner, body if body is not None else {}


def _principal(request: Request, owner: OwnerPrincipal) -> MemoryPrincipal:
    """Build identity from the verified boundary only, never from the body."""
    human = workspaces_api.session_principal(request)
    if human is not None:
        workspace_id = request.query_params.get("workspace_id")
        if workspace_id is None:
            return MemoryPrincipal(
                principal_id=human.human_id,
                principal_kind="human",
                workspace_id=f"private-{human.human_id}",
                roles=frozenset({"viewer", "operator"}),
            )
        workspace = workspaces_api.require_member(human, workspace_id)
        actions = set(human.store.available_actions(workspace, human.human_id))
        if workspaces_api.VIEW not in actions:
            raise PilotError("forbidden")
        roles: set[str] = {"viewer"}
        if actions & {
            workspaces_api.SUBMIT_WORK,
            workspaces_api.MANAGE_WORK,
            workspaces_api.SHARE_RESOURCE,
        }:
            roles.add("operator")
        return MemoryPrincipal(
            principal_id=human.human_id,
            principal_kind="human",
            workspace_id=workspace_id,
            roles=frozenset(roles),
        )
    return MemoryPrincipal(
        principal_id=owner.owner_id,
        principal_kind="owner",
        workspace_id=f"legacy-{owner.owner_id}-{owner.transport}",
        roles=frozenset({"owner"}),
    )


def _paths(state: Any) -> tuple[str, Path]:
    db: str | Path | None = getattr(state, "memory_db_path", None)
    root: str | Path | None = getattr(state, "memory_markdown_root", None)
    directory = getattr(state, "e2e_data_dir", None)
    if db is None and directory is not None:
        base = Path(str(directory))
        db = base / "memory.db"
        root = base / "markdown"
    db_path = Path(db) if db is not None else Path("data/memory/memory.db")
    markdown_root = Path(root) if root is not None else db_path.parent / "markdown"
    return str(db_path), markdown_root


async def service_from_state(state: Any) -> MemoryService:
    """Return the app's one AMS instance, creating it under a lock if needed."""

    if getattr(state, "memory_disabled", False):
        raise PilotError("disabled")
    service = getattr(state, "memory_service", None)
    if isinstance(service, MemoryService):
        return service
    lock = getattr(state, "memory_service_lock", None)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        state.memory_service_lock = lock
    async with lock:
        service = getattr(state, "memory_service", None)
        if isinstance(service, MemoryService):
            return service
        db_path, markdown_root = _paths(state)
        created = MemoryService(db_path, markdown_root=markdown_root)
        try:
            await created.initialize()
        except Exception:  # noqa: BLE001 - storage faults must stay opaque
            raise PilotError("disabled") from None
        state.memory_service = created
        return created


async def _service(request: Request) -> MemoryService:
    return await service_from_state(request.app.state)


def _model(model: type[BaseModel], body: dict[str, Any]) -> BaseModel:
    try:
        return model.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None


async def _conflict_response(
    request: Request,
    service: MemoryService,
    principal: MemoryPrincipal,
    exc: MemoryConflictError,
    record_id: str | None,
) -> JSONResponse:
    fresh: dict[str, Any] | None = None
    rid = record_id
    if rid is None and isinstance(exc.record, dict):
        candidate = exc.record.get("record_id")
        if isinstance(candidate, str):
            rid = candidate
    if rid is not None:
        try:
            fresh = await service.get(principal, rid)
        except MemoryError:
            fresh = None
    safe = PilotError("conflict")
    body = OwnerError(
        error=str(safe),
        code=safe.code,
        request_id=None,
        task_id=None,
        uncertain=False,
        retryable=False,
    ).model_dump(mode="json")
    body["reason"] = exc.reason
    body["record"] = fresh
    if isinstance(exc.record, dict) and "conflicts" in exc.record:
        body["conflicts"] = exc.record["conflicts"]
    return JSONResponse(status_code=safe.status_code, content=body)


async def _invoke(
    request: Request,
    principal: MemoryPrincipal,
    operation: Callable[[MemoryService], Awaitable[dict[str, Any]]],
    *,
    record_id: str | None = None,
) -> JSONResponse:
    service = await _service(request)
    try:
        data = await operation(service)
    except MemoryDeniedError:
        raise PilotError("not_found") from None
    except MemoryValidationError:
        raise PilotError("invalid_request") from None
    except MemoryConflictError as exc:
        return await _conflict_response(request, service, principal, exc, record_id)
    return JSONResponse(content=data)


# --------------------------------------------------------------------------- #
# Recall
# --------------------------------------------------------------------------- #


@router.post("/search")
async def search(request: Request) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(SearchRequest, body)
    assert isinstance(payload, SearchRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.search(
            principal,
            payload.query,
            payload.scope_filter,
            payload.kind,
            payload.limit,
            payload.cursor,
            review_proposals=True,
        )

    return await _invoke(request, principal, operation)


@router.get("/records/{record_id}")
async def get_record(request: Request, record_id: str) -> JSONResponse:
    owner, _ = await _boundary(request)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        record = await service.get(principal, record_id)
        if record is None:
            raise PilotError("not_found")
        return record

    return await _invoke(request, principal, operation, record_id=record_id)


@router.get("/records/{record_id}/markdown")
async def download_markdown(request: Request, record_id: str) -> JSONResponse:
    """Reauthorize at download time and report projection lag separately."""
    owner, _ = await _boundary(request)
    principal = _principal(request, owner)
    service = await _service(request)
    try:
        record = await service.get(principal, record_id)
    except MemoryDeniedError:
        raise PilotError("not_found") from None
    except MemoryValidationError:
        raise PilotError("invalid_request") from None
    if record is None:
        raise PilotError("not_found")

    state = await service.store.projection_state(record_id)
    status = str(state.get("status") or "pending")
    projected_revision = state.get("revision")
    text: str | None = None
    try:
        current = read_markdown(
            markdown_path(service.markdown_root, str(record["workspace_id"]), record_id)
        )
    except (MarkdownInvalid, OSError, ValueError):
        current = None
    if current is not None:
        digest, candidate = current
        if state.get("digest") != digest:
            status = "conflict"
        elif projected_revision == record["revision"]:
            status = "ready"
            text = candidate
    lag = text is None
    return JSONResponse(
        content={
            "record_id": record_id,
            "revision": int(record["revision"]),
            "markdown": text,
            "markdown_status": status,
            "projection_lag": lag,
            "projected_revision": projected_revision,
        }
    )


# --------------------------------------------------------------------------- #
# Lifecycle mutations
# --------------------------------------------------------------------------- #


@router.post("/proposals")
async def propose(request: Request) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(ProposalRequest, body)
    assert isinstance(payload, ProposalRequest)
    principal = _principal(request, owner)
    refs = [ref.model_dump() for ref in payload.source_refs]

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.propose(
            principal,
            payload.request_id,
            payload.kind,
            payload.title,
            payload.body_md,
            refs,
            payload.target_scope,
        )

    return await _invoke(request, principal, operation)


@router.post("/records/{record_id}/implements")
async def link_decision(request: Request, record_id: str) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(LinkDecisionRequest, body)
    assert isinstance(payload, LinkDecisionRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.link_decision(
            principal,
            record_id,
            payload.checkpoint_revision,
            payload.decision_id,
            payload.decision_revision,
        )

    return await _invoke(request, principal, operation, record_id=record_id)


@router.post("/records/{record_id}/approve")
async def approve(request: Request, record_id: str) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(MutationRequest, body)
    assert isinstance(payload, MutationRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.approve(
            principal, record_id, payload.request_id, payload.expected_revision
        )

    return await _invoke(request, principal, operation, record_id=record_id)


@router.post("/records/{record_id}/revise")
async def revise(request: Request, record_id: str) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(ReviseRequest, body)
    assert isinstance(payload, ReviseRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.revise(
            principal,
            record_id,
            payload.request_id,
            payload.expected_revision,
            payload.title,
            payload.body_md,
            payload.base_digest,
        )

    return await _invoke(request, principal, operation, record_id=record_id)


@router.post("/records/{record_id}/withdraw")
async def withdraw(request: Request, record_id: str) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(MutationRequest, body)
    assert isinstance(payload, MutationRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.withdraw(
            principal, record_id, payload.request_id, payload.expected_revision
        )

    return await _invoke(request, principal, operation, record_id=record_id)


# --------------------------------------------------------------------------- #
# Portability
# --------------------------------------------------------------------------- #


@router.post("/imports/preview")
async def import_preview(request: Request) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(PreviewRequest, body)
    assert isinstance(payload, PreviewRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.import_preview(principal, payload.bundle)

    return await _invoke(request, principal, operation)


@router.post("/imports/apply")
async def import_apply(request: Request) -> JSONResponse:
    owner, body = await _boundary(request, write=True)
    payload = _model(ImportApplyRequest, body)
    assert isinstance(payload, ImportApplyRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.import_apply(
            principal,
            payload.request_id,
            payload.preview_hash,
            payload.bundle,
            payload.target_workspace,
        )

    return await _invoke(request, principal, operation)


@router.post("/exports")
async def export_bundle(request: Request) -> JSONResponse:
    owner, body = await _boundary(request)
    payload = _model(ExportRequest, body)
    assert isinstance(payload, ExportRequest)
    principal = _principal(request, owner)

    async def operation(service: MemoryService) -> dict[str, Any]:
        return await service.export_bundle(principal, payload.record_ids)

    return await _invoke(request, principal, operation)


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    owner, _ = await _boundary(request)
    principal = _principal(request, owner)
    return await _invoke(request, principal, lambda service: service.health())


__all__ = ["router"]

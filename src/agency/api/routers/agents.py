"""Agent router — CRUD operations over :class:`agency.kernel.registry.AgentRegistry`.

Mounted by :mod:`agency.api.server` at ``/v1/agents``.

Endpoints
---------
GET    /v1/agents                        List agents.
POST   /v1/agents                        Register an agent.
GET    /v1/agents/{agent_id}             Fetch one agent.
DELETE /v1/agents/{agent_id}             Revoke an agent identity.
PATCH  /v1/agents/{agent_id}/capabilities Grant/revoke capabilities.
"""

from __future__ import annotations

from typing import Any, Literal, cast

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from agency.api.auth import Principal, principal_dependency
from agency.api.authority import require_agent_intake_authority, require_peer_authority
from agency.kernel.identity import Agent, Capability, TrustLevel, parse_identity_source, parse_role
from agency.kernel.identity_admission import (
    RESERVED_METADATA_KEYS,
    assert_admissible,
)
from agency.kernel.registry import AgentRegistry

log = structlog.get_logger(__name__)

_classify_principal = principal_dependency("tasks:write")

# POST /v1/agents uses the swapped, owner-gated verifier (gaps.md #21e). Every
# other route keeps the unchanged peer-authority gate.
router = APIRouter(tags=["agents"])


# --------------------------------------------------------------------------- #
# Request models (Pydantic v2, kernel-anchored)
# --------------------------------------------------------------------------- #


class AgentCreateRequest(BaseModel):
    """Payload for ``POST /v1/agents``.

    Intake is a *typed proposal* ingress, not a raw identity write: the caller
    supplies role/parent/source for an already-approved definition, and the
    admission gate re-checks the hierarchy contract. Grants and reserved
    typed metadata are refused outright.
    """

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, description="Explicit id; generated when omitted.")
    name: str = Field(min_length=1)
    domain: str = Field(default="general")
    capabilities: list[str | Capability] = Field(default_factory=list)
    trust_level: TrustLevel = Field(default=TrustLevel.UNKNOWN)
    metadata: dict[str, Any] = Field(default_factory=dict)
    role: Any = None
    owner_id: str = ""
    parent_id: str | None = None
    identity_source: Any = None
    grants: Any = None


class CapabilityUpdateRequest(BaseModel):
    """Payload for ``PATCH /v1/agents/{id}/capabilities``."""

    model_config = ConfigDict(extra="forbid")

    capabilities: list[str | Capability] = Field(min_length=1)
    mode: Literal["merge", "replace"] = Field(default="merge")


class AgentClassifyRequest(BaseModel):
    """Owner-approved classification of a legacy Factory blueprint.

    The actor is bound server-side to the authenticated principal; a
    caller-supplied actor is refused by ``extra="forbid"``.
    """

    model_config = ConfigDict(extra="forbid")

    blueprint_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    role: Any
    owner_id: str = Field(min_length=1)
    evidence: str = Field(min_length=1, max_length=4096)
    parent_id: str | None = None
    identity_source: Any = None


# --------------------------------------------------------------------------- #
# Dependencies
# --------------------------------------------------------------------------- #


def _registry(request: Request) -> AgentRegistry:
    registry = getattr(request.app.state, "agent_registry", None)
    if registry is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent registry is not initialised.",
        )
    return cast(AgentRegistry, registry)


def _factory(request: Request) -> Any:
    factory = getattr(request.app.state, "agent_factory", None)
    if factory is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent Factory is not initialised.",
        )
    return factory


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


@router.get(
    "",
    response_model=list[Agent],
    summary="List agents",
    dependencies=[Depends(require_peer_authority)],
)
def list_agents(
    request: Request,
    domain: str | None = Query(default=None, description="Restrict to a single domain."),
    include_revoked: bool = Query(default=False, description="Include revoked identities."),
    limit: int = Query(default=100, ge=1, le=1000),
) -> list[Agent]:
    """List registered agents, newest first."""
    registry = _registry(request)
    return registry.list_agents(include_revoked=include_revoked, domain=domain)[:limit]


@router.post(
    "",
    response_model=Agent,
    status_code=status.HTTP_201_CREATED,
    summary="Register an agent",
    dependencies=[Depends(require_agent_intake_authority)],
)
def register_agent(payload: AgentCreateRequest, request: Request) -> Agent:
    """Register a new typed agent identity (grants no permissions by itself).

    The existing intake authority gate is preserved. On top of it the payload
    must be a typed proposal: no caller-supplied grants or reserved metadata,
    and the role/parent/source contract must pass the shared admission gate.
    """
    from agency.kernel.identity import Agent as AgentModel

    registry = _registry(request)
    if payload.grants is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="caller-supplied grants are refused"
        )
    reserved = sorted(set(payload.metadata) & RESERVED_METADATA_KEYS)
    if reserved:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"reserved identity metadata keys are refused: {', '.join(reserved)}",
        )
    if payload.role is None or payload.identity_source is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="a typed proposal with role and identity_source is required",
        )
    try:
        role = parse_role(payload.role)
        source = parse_identity_source(payload.identity_source)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    fields: dict[str, Any] = {
        "name": payload.name,
        "domain": payload.domain,
        "capabilities": list(payload.capabilities),
        "trust_level": payload.trust_level,
        "metadata": dict(payload.metadata),
        "role": role,
        "owner_id": payload.owner_id,
        "parent_id": payload.parent_id,
        "identity_source": source,
    }
    if payload.id is not None:
        fields["id"] = payload.id
    try:
        agent = AgentModel(**fields)
        decision = assert_admissible(agent, existing=registry.list_agents(include_revoked=True))
        if not decision.admitted:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=decision.reason)
        return registry.register(agent)
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/classify",
    summary="Classify a legacy Factory blueprint",
    dependencies=[Depends(_classify_principal)],
)
async def classify_blueprint(
    payload: AgentClassifyRequest,
    request: Request,
) -> dict[str, Any]:
    """Record an owner-approved classification through the governed Factory.

    The actor is the authenticated principal. The Factory re-checks the typed
    contract, singleton and parent lifecycle, and reconciliation of any live
    identity before it commits the classification event.
    """
    factory = _factory(request)
    principal = cast(Principal, request.state.principal)
    try:
        blueprint = factory.classify(
            payload.blueprint_id,
            payload.version,
            role=payload.role,
            owner_id=payload.owner_id,
            actor=principal.caller_id,
            evidence=payload.evidence,
            parent_id=payload.parent_id,
            identity_source=payload.identity_source,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return cast(dict[str, Any], blueprint.to_dict())


@router.get(
    "/{agent_id}",
    response_model=Agent,
    summary="Get an agent",
    dependencies=[Depends(require_peer_authority)],
)
def get_agent(agent_id: str, request: Request) -> Agent:
    """Fetch one agent by id."""
    registry = _registry(request)
    agent = registry.get(agent_id)
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown agent {agent_id!r}"
        )
    return agent


@router.delete(
    "/{agent_id}",
    response_model=Agent,
    summary="Revoke an agent",
    dependencies=[Depends(require_peer_authority)],
)
def revoke_agent(agent_id: str, request: Request) -> Agent:
    """Revoke an agent identity in place (record retained for audit)."""
    registry = _registry(request)
    try:
        agent = registry.revoke(agent_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    log.warning("api.agent.revoked", agent_id=agent_id)
    return agent


@router.patch(
    "/{agent_id}/capabilities",
    response_model=Agent,
    summary="Update capabilities",
    dependencies=[Depends(require_peer_authority)],
)
def update_capabilities(agent_id: str, payload: CapabilityUpdateRequest, request: Request) -> Agent:
    """Merge or replace an agent's capability set."""
    registry = _registry(request)
    try:
        return registry.update_capabilities(
            agent_id, payload.capabilities, replace=(payload.mode == "replace")
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


__all__ = ["AgentCreateRequest", "CapabilityUpdateRequest", "router"]

"""Butler HTTP server — FastAPI front-end over :class:`ButlerService`.

Endpoints
---------
POST /v1/message   Accept a message, route to an agent, return the reply.
GET  /v1/agents    List registered agents.
GET  /v1/health    Liveness + readiness probe.

Run with::

    uvicorn agency.butler.server:app --host 127.0.0.1 --port 8001
    # or
    butler start
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import uuid4

import structlog
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agency import __version__
from agency.api.auth import Principal, TokenRegistry, principal_dependency, require_principal
from agency.api.authority import (
    GRANT_HEADER,
    attach_fencing_commit,
    attach_grant_authority,
    detach_grant_authority,
    intake_dependency,
    reconcile_fencing_intents,
    require_peer_authority,
)
from agency.butler.commands import ThreadCommands
from agency.butler.config import ButlerConfig, resolve_butler_llm_config
from agency.butler.service import ButlerService
from agency.gateway.channel_controls import (
    inspect_installation,
    inspect_installations,
    pause_route,
    resume_route,
    revoke_installation,
)
from agency.gateway.channel_ingress import (
    ChannelRequestPayload,
    InstallationAuthError,
    InstallationCredential,
    InstallationRegistry,
    intake_channel_request,
    read_channel_request,
)
from agency.gateway.channel_jobs import ChannelJobConsumer
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
from agency.gateway.lease_recovery import LeaseRecoverySweeper
from agency.gateway.profiles import KNOWN_PROVIDERS
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager
from agency.orchestrator import AgencyOrchestrator, service_tool_config


def _database_path(env_var: str, default: str) -> str:
    return os.environ.get(env_var, default)


log = structlog.get_logger(__name__)

_CALLER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _wire_forge_gateway(
    application: FastAPI, config: ButlerConfig, service: ButlerService
) -> tuple[Any, Any]:
    """Compose the private Workboard gateway and optional Forge support.

    Mirrors the prototype composition (``prototype/app.py``): the gateway
    ledger lives beside the Forge DB unless ``gateway_db`` is set, and the
    job gateway is a ``ForgeGateway`` over the same DB/repo. Unlike the
    prototype's silent unwired fallback, a configured-but-invalid path
    fails startup closed — an operator who configured Forge must not get a
    silently draft-less Butler. Returns the owned ``(store, forge)`` pair
    (or ``(None, None)``) so lifespan shutdown can close exactly what it
    built; a caller-wired gateway/service is left untouched.
    """
    if getattr(application.state, "butler_gateway", None) is not None:
        return None, None
    if getattr(service, "_forge_gateway", None) is not None:
        return None, None
    board_enabled = os.getenv("AGENCY_BOARD_ENABLED") == "1"
    if not config.forge_db and not board_enabled:
        return None, None
    forge_db = forge_repo = None
    if config.forge_db:
        forge_db = Path(config.forge_db).expanduser()
        if not forge_db.is_absolute() or not forge_db.parent.is_dir():
            raise RuntimeError("butler forge_db must be an absolute path in an existing directory")
        if config.forge_repo is None:
            raise RuntimeError("butler forge_repo is required when forge_db is configured")
        forge_repo = Path(config.forge_repo).expanduser()
        if not forge_repo.is_absolute() or not forge_repo.is_dir():
            raise RuntimeError("butler forge_repo must be an existing absolute directory")
    if config.gateway_db:
        gateway_db = Path(config.gateway_db).expanduser()
        if not gateway_db.is_absolute() or not gateway_db.parent.is_dir():
            raise RuntimeError(
                "butler gateway_db must be an absolute path in an existing directory"
            )
    elif forge_db is not None:
        gateway_db = forge_db.with_name("butler_gateway.db")
    else:
        thread_db = service.thread_store.db_path
        if thread_db == ":memory:":
            raise RuntimeError("Private Workboard requires a gateway_db or persistent threads.")
        gateway_db = Path(thread_db).resolve().with_name("butler_gateway.db")
    store: Any = None
    forge: Any = None
    try:
        from agency.gateway.bridge import ButlerGateway
        from agency.gateway.contract import GatewayStore
        from agency.prototype.forge_api import ForgeGateway

        store = GatewayStore(str(gateway_db))
        gateway = ButlerGateway(store, service, service.thread_store)
        if board_enabled:
            gateway.enable_board(explicit_only=True)
        if forge_db is not None and forge_repo is not None:
            forge = ForgeGateway(forge_db, forge_repo)
    except Exception as exc:
        if forge is not None:
            try:
                forge.shutdown()
            except Exception:  # noqa: BLE001 — startup failure cleanup is best effort.
                log.warning("butler.forge_gateway_startup_cleanup_failed")
        if store is not None:
            store.close()
        raise RuntimeError("butler forge gateway wiring failed") from exc
    if forge is not None:
        service.attach_forge_gateway(gateway, forge)
    application.state.butler_gateway = gateway
    application.state.butler_gateway_store = store
    application.state.forge_gateway = forge
    return store, forge


def _build_llm_callable(config: ButlerConfig):  # type: ignore[no-untyped-def]
    """Build an LLM routing callable from Butler config via LLMAdapter.

    Returns ``LLMAdapter.generate`` bound method when an LLM provider is
    configured, else ``None`` (keyword routing fallback). Key/model/base_url
    come from the one unified resolver (``resolve_butler_llm_config``) shared
    with the service HTTP dispatch — never from a second precedence chain.
    """
    if not config.llm_enabled:
        return None
    try:
        from pydantic import SecretStr

        from agency.llm.adapter import LLMAdapter
        from agency.llm.config import ProviderKind, load_config
    except ImportError:
        log.warning("butler.llm_unavailable")
        return None
    try:
        name = config.llm_provider.strip().lower()
        provider = ProviderKind("google" if name == "gemini" else name)
    except ValueError:
        log.warning("butler.unknown_llm_provider", provider=config.llm_provider)
        return None
    resolved = resolve_butler_llm_config(config)
    log.info(
        "butler.llm_resolved",
        provider=resolved.provider,
        model=resolved.model,
        source_var_name=resolved.source_var_name,
    )
    llm_config = load_config(
        provider=provider,
        model=resolved.model or None,
        load_dotenv=False,
    )
    updates: dict[str, Any] = {
        # Resolver wins over load_config's own env scan: parity with the
        # service HTTP path is the point of the unification.
        "api_key": SecretStr(resolved.api_key) if resolved.api_key else None,
        "timeout": min(float(config.timeout), float(config.routing_timeout)),
    }
    if resolved.provider in ("google", "gemini", "anthropic", "openrouter", "openai"):
        updates["base_url"] = resolved.http_base()
    elif resolved.base_url:
        updates["base_url"] = resolved.base_url
    # Routing-adapter provider clamp (LE-8): this adapter serves routing
    # only, so its provider timeout never exceeds the smaller of the
    # whole-turn budget and the routing slice. Executor provider
    # timeouts are a separate follow-up (LE-11b) and stay untouched.
    llm_config = llm_config.model_copy(update=updates)
    adapter = LLMAdapter(config=llm_config)
    if adapter.echo_mode:
        return None
    return adapter.generate


# --------------------------------------------------------------------------- #
# Request / response models (Pydantic v2)
# --------------------------------------------------------------------------- #


if TYPE_CHECKING:
    from agency.work_dispatch import WorkspaceDispatcher


class MessageRequest(BaseModel):
    """Payload for ``POST /v1/message``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, description="User message text.")
    sender: str = Field(default="anonymous", min_length=1, description="Sender identity.")
    context: dict[str, Any] = Field(default_factory=dict, description="Extra routing context.")


class MessageResponse(BaseModel):
    """Reply for ``POST /v1/message``."""

    model_config = ConfigDict(extra="forbid")

    response: str
    assessment_notice: str | None = None
    # Agent fields are null on deterministic command turns (no agent ran).
    agent_id: str | None = None
    agent_name: str | None = None
    domain: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Structured turn receipt, preserved verbatim by channel adapters.
    # request_id echoes the caller's context request_id; project_id is the
    # thread's workspace when the turn is threaded.
    state: str | None = None
    receipt_state: str | None = None
    task_id: str | None = None
    # LE-11a additive failure receipt: sanitized error class/status,
    # forwarded on failed turns only (never exception text/provider bodies).
    error_class: str | None = None
    error_status: int | None = None
    thread_id: str | None = None
    project_id: str | None = None
    request_id: str | None = None
    status_link: str | None = None


class TaskCancelResponse(BaseModel):
    """Cancellation receipt for ``POST /v1/requests/{request_id}/cancel``."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    status_link: str
    state: str
    task_id: str | None = None
    cancel_requested: bool


class ForgeDraftStateResponse(BaseModel):
    """Current revision and digest for ``GET /v1/forge/drafts/{ref}``."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    revision: int
    digest: str
    product: str
    decision: str
    # Full review scope, separate from the 120-char product preview.
    user_goal: str = ""
    assumptions: tuple[str, ...] = ()
    acceptance: tuple[str, ...] = ()


class ForgeDraftCreateRequest(BaseModel):
    """One draft turn for ``POST /v1/forge/drafts`` (grants no scope)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)
    thread_id: str = Field(default="", max_length=64)


class ForgeDraftDecisionRequest(BaseModel):
    """One exact decision for ``POST /v1/forge/drafts/{ref}/decision``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["approve", "reject"]
    revision: int = Field(ge=1)
    expected_digest: str = Field(min_length=16, max_length=128)


class ForgeDraftDecisionResponse(BaseModel):
    """Receipt for a recorded draft decision."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    decision: str
    revision: int
    state: str
    job_id: str | None = None


class ChannelRequestResponse(BaseModel):
    """Receipt for one durably admitted channel request (opaque reference only)."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    status_link: str
    state: str
    thread_id: str
    replayed: bool


class AgentResponse(BaseModel):
    """Public agent descriptor for ``GET /v1/agents``."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    domain: str
    trust_level: str
    capabilities: list[str] = Field(default_factory=list)


class RedactedAgentResponse(BaseModel):
    """Bearer-visible descriptor for ``GET /v1/agents`` (LE-12 Option B)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    domain: str


class HealthResponse(BaseModel):
    """Payload for ``GET /v1/health``."""

    model_config = ConfigDict(extra="forbid")

    status: str = Field(default="ok")
    version: str = Field(default=__version__)
    butler: str = Field(default="running")
    agents: int = Field(default=0)
    lattice: dict[str, Any] | None = Field(default=None, description="Lattice status if available.")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ProfileResponse(BaseModel):
    """Verified caller profile for ``GET /v1/profile`` (server-resolved only)."""

    model_config = ConfigDict(extra="forbid")

    principal: str
    installation: str
    workspace: str = ""
    reply_destination: str


# --------------------------------------------------------------------------- #
# Application factory
# --------------------------------------------------------------------------- #


async def _agents_authority(request: Request) -> str:
    """Branch GET /v1/agents auth by credential kind (LE-12).

    A presented ``X-Agency-Grant`` takes the unchanged peer path; anything
    else takes the bearer path scoped to ``tasks:read``. Deliberately not
    ``intake_dependency``: that helper routes by Authorization presence and
    would let a bearer shadow a grant here.
    """
    if request.headers.get(GRANT_HEADER) is not None:
        require_peer_authority(request)
        request.state.auth_kind = "grant"
        return "grant"
    await require_principal(request, "tasks:read")
    request.state.auth_kind = "bearer"
    request.state.grant_id = None
    return "bearer"


def _factory_owner(request: Request, principal: Principal) -> bool:
    return (
        getattr(request.state, "auth_kind", None) == "bearer"
        and principal.role == "owner"
        and principal.has_scopes("tasks:admin", "tasks:write")
    )


async def _admit_gateway_turn(
    request: Request,
    service: ButlerService,
    gateway: Any,
    principal: Principal,
    payload: MessageRequest,
) -> MessageResponse:
    """One HTTP turn through ``ButlerGateway.admit_turn`` (gateway-wired only).

    Trust basis: the caller identity was already verified by the route's
    intake dependency (bearer registry or signed grant), and the sender is
    bound server-side to that verified caller — never to the request body.
    A first authenticated turn therefore self-provisions a ``local``
    binding (installation = account = caller_id) plus thread access, and
    auto-creates an active thread via the deterministic commands machinery
    when the principal has none. Admission then runs the ordinary service
    turn exactly once (replays return the stored receipt), so forge-draft
    turns create drafts instead of surfacing as agent-less 400s.
    """
    sender = principal.caller_id
    if _CALLER_ID_RE.fullmatch(sender) is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid caller identity for gateway binding.",
        )
    context = payload.context if isinstance(payload.context, dict) else {}
    raw_workspace = context.get("workspace_id")
    context_workspace = (
        raw_workspace if isinstance(raw_workspace, str) and raw_workspace.strip() else None
    )
    parent = context.get("parent_request_id")
    record_on_board = context.get("record_on_board", False)
    if not isinstance(record_on_board, bool) or (
        parent is not None and (not isinstance(parent, str) or not _CALLER_ID_RE.fullmatch(parent))
    ):
        raise HTTPException(status_code=400, detail="Invalid board request.")
    raw_thread = context.get("thread_id")
    if parent:
        verified = _gateway_binding(gateway, sender)
        original = gateway.scoped_request(verified, parent)
        if (
            original.destination != sender
            or gateway.authorize_thread(
                verified, thread_id=original.thread_id, destination_id=sender, write=True
            )
            != "private"
        ):
            raise AuthorizationError("not_found")
        if raw_thread is None:
            raw_thread = original.thread_id
        elif raw_thread != original.thread_id:
            raise AuthorizationError("not_found")
        await gateway.refresh_board(verified, parent)
    thread_id = raw_thread if isinstance(raw_thread, str) and raw_thread.strip() else None
    raw_request_id = context.get("request_id")
    supplied_request_id = (
        raw_request_id
        if isinstance(raw_request_id, str) and _CALLER_ID_RE.fullmatch(raw_request_id)
        else None
    )
    if thread_id is not None:
        # Owner-scoped check before any binding/admission work: unknown and
        # foreign ids raise the same KeyError the unwired path maps to 404.
        service.thread_store.get_thread(sender, thread_id)
    elif supplied_request_id is not None:
        # Replay first: an identical retry after a thread switch (e.g. the
        # /new that created a new active thread) must resolve to the
        # *resulting* thread recorded on the original request, not the
        # sender's current active thread — otherwise the dedup scope
        # check fails and a legitimate retry looks unauthorized.
        existing = None
        try:
            existing = gateway._store.get_request(supplied_request_id)
        except Exception:  # noqa: BLE001 - lookup miss falls through to normal resolution.
            existing = None
        if (
            existing is not None
            and existing.owner_id == sender
            and existing.sender_id == sender
            and existing.thread_id
        ):
            thread_id = existing.thread_id
        else:
            active = service.thread_store.get_active_thread(sender, context_workspace)
            thread_id = active.id if active is not None else None
    else:
        active = service.thread_store.get_active_thread(sender, context_workspace)
        thread_id = active.id if active is not None else None
    if thread_id is None:
        created = service.commands.execute(sender, "new", "General", workspace_id=context_workspace)
        thread_id = created.thread_id
    if thread_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Gateway thread provisioning unavailable.",
        )
    store = gateway._store
    if parent:
        binding = verified
    elif supplied_request_id and store.get_request(supplied_request_id) is not None:
        binding = _gateway_binding(gateway, sender)
        gateway.authorize_thread(binding, thread_id=thread_id, destination_id=sender, write=True)
    else:
        binding = store.bind_account(sender, "local", sender, sender)
        store.grant_thread_access(sender, thread_id, sender, write=True)
        store.allow_destination(sender, thread_id, "local", sender)
    request_id = supplied_request_id if supplied_request_id is not None else f"local-{uuid4().hex}"
    fingerprint = hashlib.sha256(f"{sender}\n{thread_id}\n{payload.message}".encode()).hexdigest()
    receipt = await gateway.admit_turn(
        binding=binding,
        message=payload.message,
        request_id=request_id,
        thread_id=thread_id,
        destination_id=sender,
        conversation_id=sender,
        fingerprint=fingerprint,
        commands_enabled=True,
        factory_enabled=_factory_owner(request, principal),
        parent_request_id=parent,
        record_on_board=record_on_board,
        bridge_chat=True,
    )
    log.info(
        "butler.api.message",
        sender=sender,
        role=principal.role,
        auth_kind=getattr(request.state, "auth_kind", "gateway"),
        grant_id=getattr(request.state, "grant_id", None),
        gateway_replayed=receipt.replayed,
    )
    response_thread_id = thread_id
    is_command = ThreadCommands.parse(payload.message) is not None
    if is_command and not receipt.replayed:
        # A replay returns the original response verbatim: the resulting
        # thread recorded at admission, never today's active thread.
        active_after = service.thread_store.get_active_thread(sender, context_workspace)
        if active_after is not None:
            response_thread_id = active_after.id
    agent = service.router.get_agent(receipt.agent_id) if receipt.agent_id else None
    executor_id = receipt.agent_id
    if receipt.replayed and receipt.task_id and _factory_owner(request, principal):
        from agency.agents.staffing import is_staffing_request

        if is_staffing_request(payload.message):
            try:
                child = await service.orchestrator.get_task(receipt.task_id)
            except ValueError:
                pass  # A receipt can outlive task retention.
            else:
                executor_id = child.created_by
    if agent is None and executor_id:
        agent = service.orchestrator._identity_registry.get(executor_id)
    try:
        project_id = service.thread_store.get_thread(sender, response_thread_id).workspace_id
    except KeyError:
        project_id = None
    event = receipt.events[-1] if receipt.events else None
    notice = event.assessment_notice if event else None
    reply = receipt.reply_text
    if (
        receipt.replayed
        and event
        and (
            notice
            or (is_command and receipt.state == "completed" and event.kind is EventKind.RESULT)
        )
    ):
        reply = event.text
    return MessageResponse(
        response=reply,
        assessment_notice=notice,
        agent_id=agent.id if agent is not None else executor_id,
        agent_name=agent.name if agent is not None else None,
        domain=agent.domain if agent is not None else None,
        state=receipt.state,
        receipt_state=receipt.state,
        task_id=receipt.task_id,
        thread_id=response_thread_id,
        project_id=project_id or None,
        request_id=receipt.request_id,
        status_link=receipt.status_link,
    )


def _get_service(request: Request) -> ButlerService:
    service = getattr(request.app.state, "butler", None)
    if not isinstance(service, ButlerService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Butler service is not initialised.",
        )
    return service


def _get_gateway(request: Request) -> Any:
    gateway = getattr(request.app.state, "butler_gateway", None)
    if gateway is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Butler gateway is not initialised.",
        )
    return gateway


def _gateway_binding(gateway: Any, caller_id: str) -> Any:
    """Resolve the verified bearer caller's own binding; no self-provisioning."""
    try:
        return gateway.resolve("local", caller_id, caller_id)
    except AuthorizationError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Gateway admission denied.",
        ) from None


def _gateway_http_error(exc: AuthorizationError) -> HTTPException:
    """Map gateway refusals: unknown and foreign are the same 404."""
    if exc.code == "not_found":
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found.")
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Gateway admission denied.")


def _channel_credential(request: Request) -> InstallationCredential:
    """Authenticate the dedicated installation credential, never an owner token."""
    registry = getattr(request.app.state, "channel_installation_registry", None)
    if not isinstance(registry, InstallationRegistry):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel ingress is not initialised.",
        )
    try:
        return registry.authenticate(request.headers.get("authorization"))
    except InstallationAuthError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing installation credential.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None


def _channel_ledger(request: Request) -> GatewayStore:
    store = getattr(request.app.state, "butler_gateway_store", None)
    if not isinstance(store, GatewayStore):
        raise HTTPException(status_code=503, detail="Channel ledger is not initialised.")
    return store


def _channel_context(request: Request) -> tuple[GatewayStore, bytes]:
    """The gateway ledger and key secret the private ingress writes through."""
    store = _channel_ledger(request)
    secret = getattr(request.app.state, "channel_secret", None)
    if not isinstance(secret, bytes) or not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel ingress is not initialised.",
        )
    return store, secret


def _channel_http_error(exc: AuthorizationError) -> HTTPException:
    """Map intake refusals: every denied binding is one indistinguishable 403."""
    if exc.code == "conflict":
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Channel request conflicts with an earlier submission.",
        )
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Channel admission denied.")


def _owned_installation(
    store: GatewayStore, principal: Principal, provider: str, installation: str
) -> dict[str, Any]:
    """One installation view inside the caller's owner scope; foreign is 404."""
    if provider not in KNOWN_PROVIDERS or _CALLER_ID_RE.fullmatch(installation) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Channel installation not found."
        )
    view = inspect_installation(
        store, owner_id=principal.caller_id, provider=provider, installation=installation
    )
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Channel installation not found."
        )
    return view


def _channel_control_error(exc: AuthorizationError) -> HTTPException:
    """Map owner-control refusals: unknown/foreign 404, non-resumable 409."""
    if exc.code == "not_found":
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Channel resource not found."
        )
    if exc.code == "conflict":
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Channel route cannot be resumed; recheck the installation and bindings.",
        )
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Channel control denied.")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Build the orchestrator + ButlerService on startup; stop them on shutdown."""
    config = getattr(application.state, "butler_config", None) or ButlerConfig()
    service = getattr(application.state, "butler", None)
    task_store: TaskStore | None = None
    governed_factory: Any = None
    governed_prompts: Any = None
    attestations = None
    # Defined even on the library-injected-service path (no server-owned
    # dispatcher there); the built path below re-reads app.state.
    orchestrator: AgencyOrchestrator | None = None
    if service is None:
        orchestrator = getattr(application.state, "orchestrator", None)
        if orchestrator is None:
            # Store-backed queue shared with the api server (same file), so
            # tasks submitted anywhere execute via the dispatcher here.
            task_store = TaskStore(_database_path("AGENCY_TASKS_DB", "data/tasks.db"))
            await task_store.initialize()
            application.state.task_store = task_store
            from agency.skills.executor import OperationRegistry
            from agency.tools.builtin.calculator import CalculatorTool

            operations = OperationRegistry()
            if service_tool_config()["tools_enable_utilities"]:
                operations.register("builtin.calculator", CalculatorTool().operation)
            orchestrator = AgencyOrchestrator(
                skill_operations=operations,
                task_manager=TaskManager(task_store),
                config={
                    "skill_auto_publish": os.environ.get("AGENCY_SKILL_AUTO_PUBLISH", "")
                    .strip()
                    .lower()
                    in {"1", "true", "yes", "on"},
                    **service_tool_config(),
                },
            )
            application.state.orchestrator = orchestrator
        # Governed default-agent seeding (H-2a): the same env-named governor
        # authorizer the api server builds (approve+recover+classify for
        # exactly the governor approver) is installed on the factory AND
        # passed as the seed authorizer/approver, so startup seeding issues
        # factory identities — including classifying pre-upgrade legacy rows
        # and recovering after registry loss — instead of legacy ungoverned
        # registrations. Prompt callbacks mirror api/server.
        from agency.api.server import build_governor_authorizer, governor_approver_from_env
        from agency.factory.default_agents import DEFAULT_AGENT_DOMAINS
        from agency.factory.prompts import PromptRegistry
        from agency.factory.service import AgentFactory

        governed_prompts = PromptRegistry(_database_path("AGENCY_PROMPTS_DB", "data/prompts.db"))
        governor = governor_approver_from_env()
        governor_authorizer = build_governor_authorizer(governor)
        from agency.skills.registry import SkillStatus

        serving_skills = getattr(orchestrator, "skill_registry", None)
        governed_factory = AgentFactory(
            _database_path("AGENCY_FACTORY_DB", "data/factory.db"),
            authorizer=governor_authorizer,
            allowed_capabilities=set(DEFAULT_AGENT_DOMAINS) | {"respond"},
            kernel_registry=getattr(orchestrator, "_identity_registry", None),
            runtime_registry=getattr(orchestrator, "_runtime_registry", None),
            is_prompt_published=governed_prompts.is_published,
            is_skill_published=lambda sid, version: (
                serving_skills is not None
                and serving_skills.get(sid, version).status is SkillStatus.PUBLISHED
            ),
            prompt_resolver=governed_prompts,
        )
        if isinstance(orchestrator, AgencyOrchestrator):
            orchestrator.attach_tool_factory(governed_factory)
            if (
                orchestrator.skill_registry is not None
                and orchestrator.requested_agent_service is None
            ):
                from agency.agents.staffing import reference_registry
                from agency.capability.attestation import AttestationStore
                from agency.factory.requested_agent import RequestedAgentService

                profiles = reference_registry(
                    config.factory_profiles,
                    orchestrator.skill_registry,
                    governor,
                    governor_authorizer,
                )
                if config.factory_profiles:
                    attestations = AttestationStore(
                        db_path=_database_path("AGENCY_ATTESTATION_DB", "data/attestations.db")
                    )
                orchestrator.attach_requested_agent_service(
                    RequestedAgentService(
                        factory=governed_factory,
                        prompt_registry=governed_prompts,
                        skill_registry=orchestrator.skill_registry,
                        profile_registry=profiles,
                        attestation_store=attestations,
                        approver=governor,
                    )
                )
        llm = _build_llm_callable(config)
        service = ButlerService(
            config=config,
            orchestrator=orchestrator,
            llm=llm,
            factory=governed_factory,
            prompt_registry=governed_prompts,
            seed_authorizer=governor_authorizer,
            seed_approver=governor,
        )
        application.state.butler = service
    if isinstance(orchestrator, AgencyOrchestrator):
        from agency.agents.staffing import StaffingPolicy

        orchestrator.configure_staffing(
            StaffingPolicy(
                actors=frozenset(a.strip() for a in config.factory_actors.split(",") if a.strip()),
                domains=tuple(config.factory_domains.split(",")),
                profiles=dict(config.factory_profiles),
            )
        )
    # Private gateway composition (board or Forge): a configured-but-
    # invalid path raises here, before the service starts serving turns.
    gateway_store, gateway_forge = _wire_forge_gateway(application, config, service)
    try:
        await service.start()
    except Exception:
        log.exception("butler.startup_failed")
        raise
    # Manifest bootstrap parity (fin-execfix): ``service.start()`` seeds
    # factory agents into the orchestrator kernel but manifest agents only
    # into the router, so a manifest agent claimed by THIS process's
    # dispatcher would fail assignment validation. Bootstrap the manifest
    # into the kernel registry here -- after start (factory seeding done)
    # and before the dispatcher starts below, so no task can be claimed
    # before both agent sets validate. The canonical coding/blacksmith
    # identities are registered first, mirroring the API lifespan: the
    # manifest's unclassified legacy rows for those two agents are only
    # admissible as canonical skips, and without them the bootstrap aborts
    # on the first entry before any DOMAIN manifest agent is installed.
    _bootstrap_orchestrator = (
        orchestrator if orchestrator is not None else getattr(service, "_orchestrator", None)
    )
    _kernel_registry = (
        getattr(_bootstrap_orchestrator, "_identity_registry", None)
        if _bootstrap_orchestrator is not None
        else None
    )
    _runtime_registry = (
        getattr(_bootstrap_orchestrator, "_runtime_registry", None)
        if _bootstrap_orchestrator is not None
        else None
    )
    if _kernel_registry is not None:
        try:
            from agency.agents.bootstrap import bootstrap_agents

            if _runtime_registry is not None:
                from agency.agents.coding_bootstrap import bootstrap_coding_agent
                from agency.autonomy.blacksmith import activate_blacksmith
                from agency.factory.prompts import PromptRegistry
                from agency.factory.prompts_builtin import ensure_builtin_prompts
                from agency.factory.service import AgentFactory

                bootstrap_coding_agent(_kernel_registry, _runtime_registry)
                blacksmith_prompts = PromptRegistry(":memory:")
                ensure_builtin_prompts(blacksmith_prompts)
                activate_blacksmith(
                    AgentFactory(
                        ":memory:",
                        kernel_registry=_kernel_registry,
                        runtime_registry=_runtime_registry,
                        allowed_capabilities={"forge"},
                        is_prompt_published=blacksmith_prompts.is_published,
                        prompt_resolver=blacksmith_prompts,
                    )
                )
            bootstrap_agents(_kernel_registry)
        except Exception as exc:  # noqa: BLE001 - startup must not crash
            log.warning(
                "butler.startup.agent_bootstrap_failed",
                error_type=type(exc).__name__,
            )
    log.info("butler.api_startup", version=__version__)
    # Pinned genesis + grant ledger when available — enables the signed-grant
    # alternative on POST /v1/message (gaps.md #18 route swap).
    attach_grant_authority(application)
    # Resource-side fencing commit for grant-admitted tasks (gaps.md #18):
    # this process shares the task queue with the api server, so its
    # dispatcher must fence grant-admitted claims exactly like the api one.
    fencing_commit = attach_fencing_commit(application, orchestrator)
    if orchestrator is not None:
        # §18b: reconcile crash-window intents BEFORE the dispatcher starts.
        await reconcile_fencing_intents(application, orchestrator)
        # Server-owned queue consumer: chat turns flow through the shared
        # dispatcher (library ButlerService callers stay inline).
        await orchestrator.start_dispatcher()
    # One supervised channel-job consumer in the private Butler lifespan:
    # only when the channel ingress (store + key secret) is configured AND
    # the dispatcher above is actually consuming the queue. It claims inbox
    # rows atomically and runs each once through the dispatcher - never as
    # a fire-and-forget HTTP background task.
    channel_consumer: ChannelJobConsumer | None = None
    channel_store = getattr(application.state, "butler_gateway_store", None)
    channel_secret = getattr(application.state, "channel_secret", None)
    # Bounded periodic crash recovery for the shared bridge ledger: a claim
    # whose owner died is finalized (audited uncertain) even when no channel
    # consumer runs in this process. It calls the store's existing sweep -
    # never a second recovery mechanism - and a live lease is never touched.
    lease_sweeper: LeaseRecoverySweeper | None = None
    if isinstance(channel_store, GatewayStore) and config.lease_sweep_enabled:
        lease_sweeper = LeaseRecoverySweeper(
            channel_store,
            interval=config.lease_sweep_interval,
            batch=config.lease_sweep_batch,
        )
        await lease_sweeper.start()
        application.state.lease_recovery_sweeper = lease_sweeper
    if (
        isinstance(channel_store, GatewayStore)
        and isinstance(channel_secret, bytes)
        and channel_secret
        and getattr(getattr(service, "orchestrator", None), "has_dispatcher", False)
    ):
        channel_consumer = ChannelJobConsumer(channel_store, service)
        await channel_consumer.start()
        application.state.channel_job_consumer = channel_consumer
    workspace = getattr(application.state, "human_work_queue", None)

    async def report_work(gateway: Any) -> None:
        cursor = 0
        while True:
            await asyncio.sleep(2)
            try:
                cursor = await gateway.notify_pending(cursor)
            except Exception as exc:  # noqa: BLE001 - isolate retries from other conversations
                log.warning("butler.board_refresh_failed", error_type=type(exc).__name__)

    gateway = getattr(application.state, "butler_gateway", None)
    reporter = asyncio.create_task(report_work(gateway)) if hasattr(gateway, "_board") else None
    worker = asyncio.create_task(workspace.serve()) if workspace is not None else None
    try:
        yield
    finally:
        if reporter is not None:
            reporter.cancel()
            await asyncio.gather(reporter, return_exceptions=True)
        if worker is not None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if application.state.owns_pool and workspace is not None:
                workspace.store.close()
        if channel_consumer is not None:
            try:
                await channel_consumer.stop()
            except Exception:
                log.exception("butler.channel_consumer_stop_failed")
            application.state.channel_job_consumer = None
        if lease_sweeper is not None:
            try:
                await lease_sweeper.stop()
            except Exception:
                log.exception("butler.lease_sweeper_stop_failed")
            application.state.lease_recovery_sweeper = None
        try:
            await service.stop()
        except Exception:
            log.exception("butler.shutdown_failed")
        if fencing_commit is not None:
            try:
                await fencing_commit.close()
            except Exception:
                log.exception("butler.fencing_store_close_failed")
        if gateway_forge is not None:
            try:
                gateway_forge.shutdown()
            except Exception:
                log.exception("butler.forge_gateway_close_failed")
            application.state.forge_gateway = None
        if gateway_store is not None:
            try:
                gateway_store.close()
            except Exception:
                log.exception("butler.gateway_store_close_failed")
            application.state.butler_gateway_store = None
            application.state.butler_gateway = None
        if task_store is not None:
            try:
                await task_store.close()
            except Exception:
                log.exception("butler.task_store_close_failed")
        if attestations is not None:
            attestations.close()
        if governed_factory is not None:
            try:
                governed_factory.close()
            except Exception:
                log.exception("butler.factory_close_failed")
        if governed_prompts is not None:
            try:
                governed_prompts.close()
            except Exception:
                log.exception("butler.prompt_registry_close_failed")
        detach_grant_authority(application)
        log.info("butler.api_shutdown")


def create_app(
    config: ButlerConfig | None = None, *, workspace_dispatcher: WorkspaceDispatcher | None = None
) -> FastAPI:
    """Build the Butler FastAPI application."""
    owns_pool = workspace_dispatcher is None and bool(os.environ.get("AGENCY_BUTLER_WORKERS"))
    if owns_pool:
        from agency.butler.workers import configured_pool

        workspace_dispatcher = configured_pool(os.environ["AGENCY_BUTLER_WORKERS"])
    session_path = "/v1/requests/workspaces/session"
    application = FastAPI(
        title="Butler API",
        version=__version__,
        description="Conversational gateway for The Agency.",
        lifespan=lifespan,
    )
    application.state.owns_pool = owns_pool
    application.state.butler_config = config or ButlerConfig()
    # Owner-issued bearer tokens (agency.api.auth). ``None`` keeps /v1/message
    # at 503 — the default-deny posture is unchanged.
    application.state.token_registry = TokenRegistry.from_env()
    # Dedicated channel installation credentials and the ingress key secret.
    # Both unset by default, so the private channel routes stay 503 until an
    # operator provisions them; they are never owner bearer tokens.
    application.state.channel_installation_registry = InstallationRegistry.from_env()
    _channel_secret = os.environ.get("BUTLER_CHANNEL_SECRET", "").strip()
    application.state.channel_secret = _channel_secret.encode() if _channel_secret else None
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def deny_unverified_authority(request: Request, call_next: Any) -> Any:
        # A mounted child receives a root-prefixed ASGI path. GET health is
        # public; /v1/message is served to authenticated callers (route
        # dependency) when a token registry is configured, and also to callers
        # presenting a signed intake grant (X-Agency-Grant, verified by the
        # route dependency against the pinned grant ledger — gaps.md #18).
        # GET /v1/agents is a peer-scoped read (api.authority.READ_SCOPES):
        # it passes with a pinned grant ledger and a presented grant (route
        # dependency verifies it), or — LE-12 LT-13 carve-out — with a
        # configured token registry and a presented bearer, which the route
        # dependency scopes to a redacted roster. An owner bearer is
        # deliberately NOT peer authority and never sees the full shape.
        # Everything else fails closed.
        path = request.scope["path"]
        root = request.scope.get("root_path", "")
        if root and path.startswith(root + "/"):
            path = path[len(root) :]
        if request.method == "GET" and path == "/v1/health":
            return await call_next(request)
        has_grant_intake = (
            getattr(application.state, "grant_ledger", None) is not None
            and request.headers.get(GRANT_HEADER) is not None
        )
        if path == "/v1/message" and (
            getattr(application.state, "token_registry", None) is not None or has_grant_intake
        ):
            return await call_next(request)
        has_bearer_auth = (
            getattr(application.state, "token_registry", None) is not None
            and request.headers.get("authorization") is not None
        )
        # Private channel ingress: a dedicated installation credential (never
        # an owner bearer) authenticates at the route; off unless configured.
        is_channel_route = (path == "/v1/channel/requests" and request.method == "POST") or (
            path.startswith("/v1/channel/requests/") and request.method == "GET"
        )
        if (
            is_channel_route
            and getattr(application.state, "channel_installation_registry", None) is not None
            and request.headers.get("authorization") is not None
        ):
            return await call_next(request)
        # Owner channel controls: the owner bearer (never an installation
        # credential) is verified at the route; the middleware only admits a
        # presented bearer when the registry is configured.
        is_channel_control_route = (
            (path == "/v1/channel/installations" and request.method == "GET")
            or (path.startswith("/v1/channel/installations/") and request.method in ("GET", "POST"))
            or (path.startswith("/v1/channel/routes/") and request.method == "POST")
        )
        if is_channel_control_route and has_bearer_auth:
            return await call_next(request)
        # Caller-scoped task status/cancel over the gateway receipt ledger:
        # bearer-only (no grant scope exists for these routes yet).
        is_request_route = path.startswith("/v1/requests/") and (
            request.method == "GET" or (request.method == "POST" and path.endswith("/cancel"))
        )
        is_session_route = (
            workspace_dispatcher is not None
            and path == session_path
            and request.method in ("POST", "DELETE")
        )
        if (is_request_route or is_session_route) and has_bearer_auth:
            return await call_next(request)
        # Owner-bearer Forge draft surface (F05): the middleware only admits a
        # presented bearer when the registry is configured; the route
        # dependency verifies the token and derives the principal.
        is_forge_draft_route = (
            path == "/v1/forge/drafts" or path.startswith("/v1/forge/drafts/")
        ) and request.method in ("GET", "POST")
        if is_forge_draft_route and has_bearer_auth:
            return await call_next(request)
        if request.method == "GET" and path == "/v1/profile" and has_bearer_auth:
            return await call_next(request)
        if (
            request.method == "GET"
            and path == "/v1/agents"
            and (has_grant_intake or has_bearer_auth)
        ):
            return await call_next(request)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Peer authorization is unavailable."},
        )

    if workspace_dispatcher is not None:
        from agency.admission.models import PilotError
        from agency.prototype.work_api import (
            get_workspace_work,
            preview_page,
            submit_workspace_message,
        )
        from agency.prototype.workspaces_api import (
            _check_origin,
            authenticate,
            create_session,
            delete_session,
            workspaces_error_handler,
        )

        application.state.human_work_queue = workspace_dispatcher
        application.state.workspaces_store = workspace_dispatcher.store
        application.add_exception_handler(PilotError, workspaces_error_handler)

        async def session_access(
            request: Request,
            principal: Annotated[Principal, Depends(principal_dependency("chat:send"))],
        ) -> None:
            _check_origin(request)
            if request.method == "POST":
                from agency.prototype.workspaces_api import _read_body

                body = await _read_body(request)
                if not isinstance(body, dict) or body.get("human_id") != principal.caller_id:
                    raise PilotError("forbidden")
            elif authenticate(request).human_id != principal.caller_id:
                raise PilotError("forbidden")

        application.post(session_path, dependencies=[Depends(session_access)])(create_session)
        application.delete(session_path, dependencies=[Depends(session_access)])(delete_session)

        async def verify_reader(
            request: Request,
            principal: Annotated[Principal, Depends(principal_dependency("tasks:read"))],
        ) -> None:
            if authenticate(request).human_id != principal.caller_id:
                raise PilotError("forbidden")

        prefix = "/v1/requests/workspaces/{workspace_id}/{request_id}"
        application.get(prefix, dependencies=[Depends(verify_reader)])(get_workspace_work)
        application.get(prefix + "/{page_name}", dependencies=[Depends(verify_reader)])(
            preview_page
        )

    @application.post(
        "/v1/message", response_model=MessageResponse, tags=["butler"], summary="Send a message"
    )
    async def post_message(
        payload: MessageRequest,
        request: Request,
        principal: Annotated[
            Principal, Depends(intake_dependency("POST /v1/message", "chat:send"))
        ],
    ) -> MessageResponse:
        service = _get_service(request)
        if len(payload.message) > service.config.max_message_length:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"message exceeds {service.config.max_message_length} chars.",
            )
        scoped_request = workspace_dispatcher is not None and (
            "workspace_id" in payload.context and "request_id" in payload.context
        )
        if "workspace_work" in payload.context or scoped_request:
            if workspace_dispatcher is None:
                raise HTTPException(status_code=503, detail="Workspace work unavailable.")
            if getattr(request.state, "auth_kind", None) != "bearer":
                raise HTTPException(status_code=403, detail="Workspace bearer required.")
            context = payload.context
            workspace = context.get("workspace_id")
            if (
                context.get("workspace_work", True) is not True
                or not isinstance(workspace, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", workspace)
                or context.keys()
                - {"workspace_work", "workspace_id", "request_id", "thread_id", "parent_request_id"}
            ):
                raise HTTPException(status_code=422, detail="Invalid workspace context.")
            data = {k: v for k, v in context.items() if k not in ("workspace_work", "workspace_id")}
            admitted, _ = await submit_workspace_message(
                request,
                workspace,
                caller=principal.caller_id,
                message={**data, "message": payload.message},
            )
            key = admitted["request_id"]
            return MessageResponse(
                response="Private workspace request " + admitted["state"] + ".",
                state=admitted["state"],
                receipt_state=admitted["state"],
                request_id=key,
                thread_id=admitted["thread_id"],
                project_id=workspace,
                status_link=f"/v1/requests/workspaces/{workspace}/{key}",
            )
        # Authenticated channel: the caller's identity is bound server-side
        # (never to the request body) — the bearer caller or, on the grant
        # path, the verified grant issuer — so thread selection and
        # sender-scoped memory recall are safe to enable.
        sender = principal.caller_id
        # Gateway-wired composition: admit through ButlerGateway (local
        # self-binding + auto-provisioned active thread). The unwired path
        # below is byte-for-byte the historical behavior.
        gateway = getattr(request.app.state, "butler_gateway", None)
        if gateway is not None:
            try:
                return await _admit_gateway_turn(request, service, gateway, principal, payload)
            except KeyError:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Thread not found.",
                ) from None
            except AuthorizationError as exc:
                raise HTTPException(
                    status_code=(
                        status.HTTP_409_CONFLICT
                        if exc.code == "conflict"
                        else status.HTTP_403_FORBIDDEN
                    ),
                    detail="Gateway admission denied.",
                ) from None
        if payload.context.get("record_on_board") or payload.context.get("parent_request_id"):
            raise HTTPException(status_code=503, detail="Board gateway unavailable.")
        # One real turn produces the reply and the identity of the agent that
        # actually ran. No second route() call for response metadata: a
        # classifier may be nondeterministic, and the reported agent must be
        # the executor's. This route is authenticated-only (middleware +
        # intake_dependency verified the principal and the sender is bound
        # server-side), so deterministic thread commands are enabled here;
        # other callers keep the service default (commands off).
        try:
            turn = await service.handle_message_turn(
                payload.message,
                sender,
                payload.context,
                commands_enabled=True,
                factory_enabled=_factory_owner(request, principal),
            )
        except KeyError:
            # Unknown/foreign context.thread_id: the service authorizes the
            # thread before routing or writing, so nothing was appended.
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Thread not found.",
            ) from None
        log.info(
            "butler.api.message",
            sender=sender,
            role=principal.role,
            auth_kind=getattr(request.state, "auth_kind", "unknown"),
            grant_id=getattr(request.state, "grant_id", None),
        )
        if turn.agent is None and turn.status not in {"command", "unavailable"}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No routed agent for this message.",
            )
        return MessageResponse(
            response=turn.text,
            assessment_notice=getattr(turn, "assessment_notice", None),
            agent_id=turn.agent.id if turn.agent is not None else None,
            agent_name=turn.agent.name if turn.agent is not None else None,
            domain=turn.agent.domain if turn.agent is not None else None,
            state=turn.receipt_state or turn.status,
            receipt_state=turn.receipt_state or None,
            task_id=turn.task_id,
            error_class=getattr(turn, "error_class", None) if turn.status == "failed" else None,
            error_status=getattr(turn, "error_status", None) if turn.status == "failed" else None,
            thread_id=turn.thread_id,
            project_id=getattr(turn, "project_id", None),
            request_id=getattr(turn, "request_id", None),
        )

    @application.get(
        "/v1/requests/{request_id}",
        tags=["butler"],
        summary="Task status",
    )
    async def get_request_status(
        request: Request,
        request_id: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:read"))],
    ) -> dict[str, Any]:
        """Caller-scoped status of one gateway request; foreign is 404."""
        gateway = _get_gateway(request)
        if _CALLER_ID_RE.fullmatch(request_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found.")
        binding = _gateway_binding(gateway, principal.caller_id)
        try:
            await gateway.refresh_board(binding, request_id)
            payload: dict[str, Any] = gateway.status(binding, request_id)
        except KeyError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Request not found."
            ) from None
        except AuthorizationError as exc:
            raise _gateway_http_error(exc) from None
        return payload

    @application.post(
        "/v1/requests/{request_id}/cancel",
        response_model=TaskCancelResponse,
        tags=["butler"],
        summary="Cancel a task",
    )
    async def cancel_request(
        request: Request,
        request_id: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:write"))],
    ) -> TaskCancelResponse:
        """Record cancellation intent; repeats are idempotent, terminal is a no-op."""
        gateway = _get_gateway(request)
        if _CALLER_ID_RE.fullmatch(request_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found.")
        binding = _gateway_binding(gateway, principal.caller_id)
        try:
            result = await gateway.cancel_work(binding, request_id)
        except KeyError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Request not found."
            ) from None
        except AuthorizationError as exc:
            raise _gateway_http_error(exc) from None
        return TaskCancelResponse(**result)

    @application.post(
        "/v1/forge/drafts",
        response_model=ForgeDraftStateResponse,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["forge"],
        summary="Draft a Forge work order",
    )
    async def create_forge_draft(
        request: Request,
        body: ForgeDraftCreateRequest,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:write"))],
    ) -> ForgeDraftStateResponse:
        """Open one draft revision; it grants no scope and queues nothing."""
        gateway = _get_gateway(request)
        binding = _gateway_binding(gateway, principal.caller_id)
        service = _get_service(request)
        try:
            state = service.begin_forge_draft(
                binding, body.request_id, body.message, body.thread_id
            )
        except RuntimeError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Forge is not configured.",
            ) from None
        except AuthorizationError as exc:
            raise _gateway_http_error(exc) from None
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)[:200]
            ) from None
        return ForgeDraftStateResponse(**state)

    @application.get(
        "/v1/forge/drafts/{ref}",
        response_model=ForgeDraftStateResponse,
        tags=["forge"],
        summary="Forge draft state",
    )
    async def get_forge_draft(
        request: Request,
        ref: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:read"))],
    ) -> ForgeDraftStateResponse:
        """Current revision and digest for the caller's own draft."""
        gateway = _get_gateway(request)
        binding = _gateway_binding(gateway, principal.caller_id)
        service = _get_service(request)
        state = service.forge_draft_state(binding, ref)
        if state is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft not found.")
        return ForgeDraftStateResponse(**state)

    @application.post(
        "/v1/forge/drafts/{ref}/decision",
        response_model=ForgeDraftDecisionResponse,
        tags=["forge"],
        summary="Decide a Forge draft",
    )
    async def decide_forge_draft_http(
        request: Request,
        ref: str,
        body: ForgeDraftDecisionRequest,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:write"))],
    ) -> ForgeDraftDecisionResponse:
        """Record one exact decision; the principal comes from authentication."""
        gateway = _get_gateway(request)
        binding = _gateway_binding(gateway, principal.caller_id)
        service = _get_service(request)
        try:
            result = service.decide_forge_draft(
                binding,
                ref,
                decision=body.decision,
                revision=body.revision,
                expected_digest=body.expected_digest,
            )
        except KeyError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Draft not found."
            ) from None
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)[:200]
            ) from None
        except RuntimeError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Forge is not configured.",
            ) from None
        job = result.get("job") or {}
        return ForgeDraftDecisionResponse(
            request_id=ref,
            decision=str(result["decision"]),
            revision=body.revision,
            state="rejected" if result["decision"] == "reject" else "submitted",
            job_id=job.get("job_id"),
        )

    @application.post(
        "/v1/channel/requests",
        response_model=ChannelRequestResponse,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["channel"],
        summary="Admit a verified channel request",
    )
    async def post_channel_request(
        payload: ChannelRequestPayload,
        request: Request,
        credential: Annotated[InstallationCredential, Depends(_channel_credential)],
    ) -> ChannelRequestResponse:
        """Trusted-connector intake: route and principal are resolved server-side.

        The connector supplies only provider-verified fields; the installation
        and org come from its credential, and the owner, thread and destination
        from the operator-bound route. It never calls the local self-binding
        handler, never grants access and never accepts an owner override.
        """
        service = _get_service(request)
        if len(payload.text) > service.config.max_message_length:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"message exceeds {service.config.max_message_length} chars.",
            )
        store, secret = _channel_context(request)
        try:
            receipt = intake_channel_request(
                store, secret=secret, credential=credential, payload=payload
            )
        except AuthorizationError as exc:
            raise _channel_http_error(exc) from None
        log.info(
            "butler.channel.request",
            provider=credential.provider,
            installation=credential.installation,
            request_id=receipt.request_id,
            replayed=receipt.replayed,
        )
        return ChannelRequestResponse(
            request_id=receipt.request_id,
            status_link=receipt.status_link,
            state=receipt.state,
            thread_id=receipt.thread_id,
            replayed=receipt.replayed,
        )

    @application.get(
        "/v1/channel/requests/{request_id}",
        tags=["channel"],
        summary="Channel request status",
    )
    async def get_channel_request(
        request: Request,
        request_id: str,
        credential: Annotated[InstallationCredential, Depends(_channel_credential)],
    ) -> dict[str, Any]:
        """Status inside the presenting installation's scope; foreign is 404."""
        store, _secret = _channel_context(request)
        try:
            return read_channel_request(store, credential=credential, request_id=request_id)
        except AuthorizationError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Request not found."
            ) from None

    # ------------------------------------------------------------------ #
    # Owner channel controls: the owner bearer (TokenRegistry), scoped to
    # the caller's own installations and routes. A connector credential is
    # never accepted here and an owner bearer is never accepted at ingress.
    # ------------------------------------------------------------------ #

    @application.get(
        "/v1/channel/installations",
        tags=["channel"],
        summary="Inspect the caller's channel installations",
    )
    async def list_channel_installations(
        request: Request,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:read"))],
    ) -> dict[str, Any]:
        """Redacted state of the caller's own installations and routes."""
        store = _channel_ledger(request)
        return {"installations": inspect_installations(store, owner_id=principal.caller_id)}

    @application.get(
        "/v1/channel/installations/{provider}/{installation}",
        tags=["channel"],
        summary="Inspect one channel installation",
    )
    async def get_channel_installation(
        request: Request,
        provider: str,
        installation: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:read"))],
    ) -> dict[str, Any]:
        """One installation inside the caller's owner scope; foreign is 404."""
        store = _channel_ledger(request)
        return {"installation": _owned_installation(store, principal, provider, installation)}

    @application.post(
        "/v1/channel/routes/{route_key}/pause",
        tags=["channel"],
        summary="Pause a channel route",
    )
    async def pause_channel_route(
        request: Request,
        route_key: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:admin"))],
    ) -> dict[str, Any]:
        """Deactivate one owned route; pending delivery is invalidated."""
        store, _secret = _channel_context(request)
        if _CALLER_ID_RE.fullmatch(route_key) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Channel resource not found."
            )
        try:
            route = pause_route(store, route_key, owner_id=principal.caller_id)
        except AuthorizationError as exc:
            raise _channel_control_error(exc) from None
        return {"route": route}

    @application.post(
        "/v1/channel/routes/{route_key}/resume",
        tags=["channel"],
        summary="Resume a channel route",
    )
    async def resume_channel_route(
        request: Request,
        route_key: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:admin"))],
    ) -> dict[str, Any]:
        """Reactivate one owned route after the full ingress recheck."""
        store, secret = _channel_context(request)
        if _CALLER_ID_RE.fullmatch(route_key) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Channel resource not found."
            )
        try:
            route = resume_route(store, secret, route_key, owner_id=principal.caller_id)
        except AuthorizationError as exc:
            raise _channel_control_error(exc) from None
        return {"route": route}

    @application.post(
        "/v1/channel/installations/{provider}/{installation}/revoke",
        tags=["channel"],
        summary="Revoke a channel installation",
    )
    async def revoke_channel_installation(
        request: Request,
        provider: str,
        installation: str,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:admin"))],
    ) -> dict[str, Any]:
        """Revoke one owned installation's bindings and routes; foreign is 404."""
        store, _secret = _channel_context(request)
        if provider not in KNOWN_PROVIDERS or _CALLER_ID_RE.fullmatch(installation) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Channel installation not found."
            )
        try:
            view = revoke_installation(
                store, owner_id=principal.caller_id, provider=provider, installation=installation
            )
        except AuthorizationError as exc:
            raise _channel_control_error(exc) from None
        return {"installation": view}

    @application.get(
        "/v1/agents",
        response_model=list[AgentResponse] | list[RedactedAgentResponse],
        tags=["butler"],
        summary="List agents",
    )
    async def list_agents(
        request: Request,
        auth_kind: Annotated[str, Depends(_agents_authority)],
    ) -> list[AgentResponse] | list[RedactedAgentResponse]:
        """List agents (LE-12 / LT-13 carve-out).

        A bearer (``tasks:read``) is not peer authority: it receives only
        the redacted ``{id, name, domain}`` roster — from the same router
        list ``GET /v1/health`` counts — and never ``trust_level`` or
        ``capabilities``. A presented ``X-Agency-Grant`` keeps the existing
        peer path and full shape unchanged.
        """
        service = _get_service(request)
        agents = service.router.list_agents()
        if auth_kind == "grant":
            return [
                AgentResponse(
                    id=agent.id,
                    name=agent.name,
                    domain=agent.domain,
                    trust_level=str(agent.trust_level.value),
                    capabilities=[c.name for c in agent.capabilities],
                )
                for agent in agents
            ]
        return [
            RedactedAgentResponse(id=agent.id, name=agent.name, domain=agent.domain)
            for agent in agents
        ]

    @application.get(
        "/v1/health", response_model=HealthResponse, tags=["ops"], summary="Health check"
    )
    async def health(request: Request) -> HealthResponse:
        service = getattr(request.app.state, "butler", None)
        count = len(service.router.list_agents()) if service is not None else 0
        running = service is not None and getattr(service, "_started", False)

        # Include Lattice status if available
        lattice_status = None
        lat = service.lattice if service is not None else None
        if lat is not None:
            try:
                lattice_status = await lat.get_status()
            except Exception:  # noqa: BLE001 — report optional Lattice health as unavailable.
                lattice_status = {"error": "unavailable"}

        return HealthResponse(
            status="ok" if running else "starting",
            butler="running" if running else "starting",
            agents=count,
            lattice=lattice_status,
        )

    @application.get(
        "/v1/profile",
        response_model=ProfileResponse,
        tags=["butler"],
        summary="Caller profile",
    )
    async def get_profile(
        request: Request,
        principal: Annotated[Principal, Depends(principal_dependency("tasks:read"))],
    ) -> ProfileResponse:
        """The verified caller's own profile; resolved server-side, never from the body."""
        gateway = _get_gateway(request)
        binding = _gateway_binding(gateway, principal.caller_id)
        service = _get_service(request)
        workspace = ""
        threads = getattr(service, "_threads", None)
        if threads is not None:
            active = threads.get_active_thread(principal.caller_id)
            if active is not None:
                workspace = active.workspace_id
        return ProfileResponse(
            principal=principal.caller_id,
            installation=binding.installation_id,
            workspace=workspace,
            reply_destination=f"{binding.platform}:{binding.account_id}",
        )

    @application.get("/", include_in_schema=False)
    async def root() -> dict[str, Any]:
        return {
            "service": "butler",
            "version": __version__,
            "docs": "/docs",
            "health": "/v1/health",
        }

    @application.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, HTTPException):
            raise exc
        log.exception("butler.api_unhandled", path=str(request.url.path))
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    return application


app: FastAPI = create_app()

__all__ = [
    "AgentResponse",
    "HealthResponse",
    "MessageRequest",
    "MessageResponse",
    "RedactedAgentResponse",
    "app",
    "create_app",
    "lifespan",
]

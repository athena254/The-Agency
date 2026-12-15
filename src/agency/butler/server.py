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

import hashlib
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import structlog
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agency import __version__
from agency.api.auth import Principal, TokenRegistry
from agency.api.authority import (
    GRANT_HEADER,
    attach_fencing_commit,
    attach_grant_authority,
    detach_grant_authority,
    intake_dependency,
    require_peer_authority,
)
from agency.butler.commands import ThreadCommands
from agency.butler.config import ButlerConfig
from agency.butler.service import ButlerService
from agency.gateway.contract import AuthorizationError
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager
from agency.orchestrator import AgencyOrchestrator


def _database_path(env_var: str, default: str) -> str:
    return os.environ.get(env_var, default)


log = structlog.get_logger(__name__)

_CALLER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _wire_forge_gateway(
    application: FastAPI, config: ButlerConfig, service: ButlerService
) -> tuple[Any, Any]:
    """Compose the forge-draft gateway when ``forge_db`` is configured.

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
    if not config.forge_db:
        return None, None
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
    else:
        gateway_db = forge_db.with_name("butler_gateway.db")
    store: Any = None
    forge: Any = None
    try:
        from agency.gateway.bridge import ButlerGateway
        from agency.gateway.contract import GatewayStore
        from agency.prototype.forge_api import ForgeGateway

        store = GatewayStore(str(gateway_db))
        gateway = ButlerGateway(store, service, service.thread_store)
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
    service.attach_forge_gateway(gateway, forge)
    application.state.butler_gateway = gateway
    application.state.butler_gateway_store = store
    application.state.forge_gateway = forge
    return store, forge


def _build_llm_callable(config: ButlerConfig):  # type: ignore[no-untyped-def]
    """Build an LLM routing callable from Butler config via LLMAdapter.

    Returns ``LLMAdapter.generate`` bound method when an LLM provider is
    configured, else ``None`` (keyword routing fallback).
    """
    if not config.llm_enabled:
        return None
    try:
        from agency.llm.adapter import LLMAdapter
        from agency.llm.config import ProviderKind, load_config
    except ImportError:
        log.warning("butler.llm_unavailable")
        return None
    try:
        provider = ProviderKind(config.llm_provider.strip().lower())
    except ValueError:
        log.warning("butler.unknown_llm_provider", provider=config.llm_provider)
        return None
    llm_config = load_config(
        provider=provider,
        model=config.llm_model or None,
        load_dotenv=False,
    )
    # Routing-adapter provider clamp (LE-8): this adapter serves routing
    # only, so its provider timeout never exceeds the smaller of the
    # whole-turn budget and the routing slice. Executor provider
    # timeouts are a separate follow-up (LE-11b) and stay untouched.
    llm_config = llm_config.model_copy(
        update={"timeout": min(float(config.timeout), float(config.routing_timeout))}
    )
    adapter = LLMAdapter(config=llm_config)
    if adapter.echo_mode:
        return None
    return adapter.generate


# --------------------------------------------------------------------------- #
# Request / response models (Pydantic v2)
# --------------------------------------------------------------------------- #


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


class AgentResponse(BaseModel):
    """Public agent descriptor for ``GET /v1/agents``."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    domain: str
    trust_level: str
    capabilities: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    """Payload for ``GET /v1/health``."""

    model_config = ConfigDict(extra="forbid")

    status: str = Field(default="ok")
    version: str = Field(default=__version__)
    butler: str = Field(default="running")
    agents: int = Field(default=0)
    lattice: dict[str, Any] | None = Field(default=None, description="Lattice status if available.")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


# --------------------------------------------------------------------------- #
# Application factory
# --------------------------------------------------------------------------- #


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
    raw_thread = context.get("thread_id")
    thread_id = raw_thread if isinstance(raw_thread, str) and raw_thread.strip() else None
    if thread_id is not None:
        # Owner-scoped check before any binding/admission work: unknown and
        # foreign ids raise the same KeyError the unwired path maps to 404.
        service.thread_store.get_thread(sender, thread_id)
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
    binding = store.bind_account(sender, "local", sender, sender)
    store.grant_thread_access(sender, thread_id, sender, write=True)
    store.allow_destination(sender, thread_id, "local", sender)
    raw_request_id = context.get("request_id")
    request_id = (
        raw_request_id
        if isinstance(raw_request_id, str) and _CALLER_ID_RE.fullmatch(raw_request_id)
        else f"local-{uuid4().hex}"
    )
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
    if ThreadCommands.parse(payload.message) is not None:
        active_after = service.thread_store.get_active_thread(sender, context_workspace)
        if active_after is not None:
            response_thread_id = active_after.id
    agent = next(
        (row for row in service.router.list_agents() if row.id == receipt.agent_id),
        None,
    )
    try:
        project_id = service.thread_store.get_thread(sender, response_thread_id).workspace_id
    except KeyError:
        project_id = None
    return MessageResponse(
        response=receipt.reply_text,
        agent_id=agent.id if agent is not None else receipt.agent_id,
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


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Build the orchestrator + ButlerService on startup; stop them on shutdown."""
    config = getattr(application.state, "butler_config", None) or ButlerConfig()
    service = getattr(application.state, "butler", None)
    task_store: TaskStore | None = None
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
            orchestrator = AgencyOrchestrator(
                task_manager=TaskManager(task_store),
                config={
                    "skill_auto_publish": os.environ.get("AGENCY_SKILL_AUTO_PUBLISH", "")
                    .strip()
                    .lower()
                    in {"1", "true", "yes", "on"},
                    "tools_enable_optin_external": os.environ.get(
                        "AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", ""
                    )
                    .strip()
                    .lower()
                    in {"1", "true", "yes", "on"},
                },
            )
            application.state.orchestrator = orchestrator
        llm = _build_llm_callable(config)
        service = ButlerService(config=config, orchestrator=orchestrator, llm=llm)
        application.state.butler = service
    # Forge-draft gateway composition (forge_db-gated): a configured-but-
    # invalid path raises here, before the service starts serving turns.
    gateway_store, gateway_forge = _wire_forge_gateway(application, config, service)
    try:
        await service.start()
        if orchestrator is not None:
            # Server-owned queue consumer: chat turns flow through the shared
            # dispatcher (library ButlerService callers stay inline).
            await orchestrator.start_dispatcher()
    except Exception:
        log.exception("butler.startup_failed")
        raise
    log.info("butler.api_startup", version=__version__)
    # Pinned genesis + grant ledger when available — enables the signed-grant
    # alternative on POST /v1/message (gaps.md #18 route swap).
    attach_grant_authority(application)
    # Resource-side fencing commit for grant-admitted tasks (gaps.md #18):
    # this process shares the task queue with the api server, so its
    # dispatcher must fence grant-admitted claims exactly like the api one.
    fencing_commit = attach_fencing_commit(application, orchestrator)
    try:
        yield
    finally:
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
        detach_grant_authority(application)
        log.info("butler.api_shutdown")


def create_app(config: ButlerConfig | None = None) -> FastAPI:
    """Build the Butler FastAPI application."""
    application = FastAPI(
        title="Butler API",
        version=__version__,
        description="Conversational gateway for The Agency.",
        lifespan=lifespan,
    )
    application.state.butler_config = config or ButlerConfig()
    # Owner-issued bearer tokens (agency.api.auth). ``None`` keeps /v1/message
    # at 503 — the default-deny posture is unchanged.
    application.state.token_registry = TokenRegistry.from_env()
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
        # it passes only with a pinned grant ledger and a presented grant,
        # and the route dependency verifies it. An owner bearer is
        # deliberately NOT peer authority (LT-13), so it stays 503 here.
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
        if request.method == "GET" and path == "/v1/agents" and has_grant_intake:
            return await call_next(request)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Peer authorization is unavailable."},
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
        # One real turn produces the reply and the identity of the agent that
        # actually ran. No second route() call for response metadata: a
        # classifier may be nondeterministic, and the reported agent must be
        # the executor's. This route is authenticated-only (middleware +
        # intake_dependency verified the principal and the sender is bound
        # server-side), so deterministic thread commands are enabled here;
        # other callers keep the service default (commands off).
        try:
            turn = await service.handle_message_turn(
                payload.message, sender, payload.context, commands_enabled=True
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
        if turn.agent is None and turn.status != "command":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No routed agent for this message.",
            )
        return MessageResponse(
            response=turn.text,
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
        "/v1/agents", response_model=list[AgentResponse], tags=["butler"], summary="List agents"
    )
    async def list_agents(
        request: Request,
        _peer: None = Depends(require_peer_authority),
    ) -> list[AgentResponse]:
        service = _get_service(request)
        return [
            AgentResponse(
                id=agent.id,
                name=agent.name,
                domain=agent.domain,
                trust_level=str(agent.trust_level.value),
                capabilities=[c.name for c in agent.capabilities],
            )
            for agent in service.router.list_agents()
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
    "app",
    "create_app",
    "lifespan",
]

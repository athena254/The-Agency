"""Local prototype API — same-origin FastAPI surface over :class:`ButlerService`.

This is the *local* prototype entry point. It binds loopback only when run
with the documented command and deliberately exposes a much smaller, safer
surface than :mod:`agency.butler.server`:

``GET  /``            Static UI shell (once the UI lane adds assets).
``GET  /assets/*``    Static UI assets from ``prototype/static``.
``GET  /api/health``  ``{status, butler, agents, version}``.
``GET  /api/agents``  ``{agents: [{id, name, domain}]}``.
``GET  /api/session`` ``{csrf_token}`` for accepted local requests.
``GET  /api/pilot/observe/*``
                      Read-only local observability (agents, tasks, evidence,
                      risk, memory, audit, owner, skills, tools) behind the same
                      owner boundary. Never a write, never a ``/v1`` route.
``POST /api/chat``    ``{message, session_id?}`` -> ``{response}`` via the
                      isolated, tool-free, memory-free, non-mirrored Butler
                      path (``502``/``504``/``503`` on failure).
``GET  /v1/governance/proposals[/{id}/decision]`` and
``POST /v1/governance/ballot``
                      Narrow proxy to the loopback main API
                      (``AGENCY_API_V1_UPSTREAM``, default
                      ``http://127.0.0.1:8000``); no other ``/v1`` path is
                      proxied. The pilot owner guard applies exactly as on
                      ``/api`` routes — a grant header alone never bypasses
                      it — and a down upstream is an honest ``503``.

Every ``/api`` request must carry a loopback ``Host``; ``POST /api/chat``
additionally requires a non-foreign ``Origin``, the per-process CSRF header
and a JSON content type. There is no CORS middleware, no caller-supplied
``sender``/``context``/tool grant, and no agent creation or thread access.
Chat runs only through the isolated read-only Butler path: no tool driver, no
memory read/write, and no Lattice task mirror of the private text.
With an optional client-generated ``session_id``, the server replays its own
bounded, in-memory record of earlier turns of that browser page session as
prompt context; the client never supplies conversation content, and the
record is never persisted or logged — it dies with the process.
Failures return an explicit non-2xx ``{"error": ...}`` without echoing the
inbound message, model output, or raw exception text.
"""

from __future__ import annotations

import ipaddress
import os
import re
import secrets
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
import structlog
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from agency import __version__
from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import PilotError
from agency.admission.service import OwnerPilotService
from agency.agents.assessment import ExecutionAssessment, bound_assessment
from agency.butler.service import ButlerAuditError, ButlerService
from agency.forge.repository_map_config import RepositoryMapConfigError
from agency.forge.repository_map_config import load_config as load_repository_map_config
from agency.gateway.bridge import ButlerGateway
from agency.gateway.contract import GatewayStore
from agency.orchestrator import AgencyOrchestrator
from agency.prototype.agent_capabilities_api import router as agent_capabilities_router
from agency.prototype.agent_intake_api import machine_router, review_router
from agency.prototype.calendar_api import router as calendar_router
from agency.prototype.channels_api import router as channels_router
from agency.prototype.forge_api import ForgeGateway, close_forge
from agency.prototype.forge_api import router as forge_router
from agency.prototype.forge_records_api import router as forge_records_router
from agency.prototype.inventories_api import router as inventories_router
from agency.prototype.memory_api import router as memory_router
from agency.prototype.observe import router as observe_router
from agency.prototype.owner_guard import guard_owner_bootstrap, guard_owner_request
from agency.prototype.pilot import pilot_error_response
from agency.prototype.pilot import router as pilot_router
from agency.prototype.planning_api import router as planning_router
from agency.prototype.work_api import router as work_router
from agency.prototype.workspaces_api import router as workspaces_router

log = structlog.get_logger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
# Fingerprinted Mission Control bundles (``index-<hash>.js`` etc.) are
# immutable by construction: a new build ships a new filename, so they may
# carry a long-lived immutable Cache-Control instead of ``no-store``.
_FINGERPRINTED_ASSET_RE = re.compile(
    r"^/assets/mission-control/assets/[^/]+-[A-Za-z0-9_-]{8,}\.[^/]+$"
)
CSRF_HEADER = "X-Prototype-CSRF"
LOCAL_SENDER = "local:prototype"
GOVERNANCE_PROXY_UPSTREAM_ENV = "AGENCY_API_V1_UPSTREAM"
_DEFAULT_GOVERNANCE_PROXY_UPSTREAM = "http://127.0.0.1:8000"
_DEFAULT_MAX_MESSAGE_LENGTH = 8000
_LOOPBACK_HOSTNAMES = frozenset({"localhost"})


# --------------------------------------------------------------------------- #
# Local-only request guards
# --------------------------------------------------------------------------- #


def _loopback_hostname(host_header: str) -> str | None:
    """Return the hostname from a Host/URL value when it is loopback, else None."""
    raw = (host_header or "").strip()
    if not raw:
        return None
    if raw.startswith("["):  # bracketed IPv6, e.g. "[::1]:8000"
        end = raw.find("]")
        if end == -1:
            return None
        candidate = raw[1:end]
    elif raw.count(":") == 1:  # host:port
        candidate = raw.rsplit(":", 1)[0]
    else:
        candidate = raw
    if candidate.lower() in _LOOPBACK_HOSTNAMES:
        return candidate.lower()
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return None
    return str(address) if address.is_loopback else None


def _is_loopback_host(host_header: str) -> bool:
    """Whether a ``Host`` header names the local machine."""
    return _loopback_hostname(host_header) is not None


def _is_loopback_peer(request: Request) -> bool:
    """Check the connection peer, not a caller-controlled HTTP header."""
    if request.client is None:
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def _is_local_origin(origin: str) -> bool:
    """Whether an ``Origin`` header is an http(s) loopback origin."""
    try:
        parts = urlsplit(origin.strip())
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    return _is_loopback_host(parts.hostname or "")


async def _require_local_host(request: Request) -> None:
    """Reject DNS-rebinding-style requests with a non-loopback ``Host``."""
    if not _is_loopback_peer(request) or not _is_loopback_host(request.headers.get("host", "")):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This API accepts loopback requests only.",
        )


async def _guard_chat_request(request: Request) -> None:
    """Validate Host, Origin, CSRF and content type before the Butler call."""
    await _require_local_host(request)

    origin = request.headers.get("origin")
    if origin is not None and not _is_local_origin(origin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request origin is not allowed.",
        )

    expected = getattr(request.app.state, "csrf_token", "")
    supplied = request.headers.get(CSRF_HEADER) or ""
    if (
        not isinstance(expected, str)
        or not expected
        or not secrets.compare_digest(supplied, expected)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid CSRF token.",
        )

    content_type = request.headers.get("content-type") or ""
    if content_type.split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Content-Type must be application/json.",
        )


async def _require_owner_for_governance_proxy(request: Request) -> None:
    """Apply the pilot owner guard to the /v1 governance proxy.

    The ``_local_only`` middleware owner-checks ``/api/*`` in pilot mode;
    ``/v1/*`` is outside that predicate, so the proxy routes replicate the
    same guard here. ``guard_owner_request`` authenticates the owner bearer
    only — an ``X-Agency-Grant`` header alone never bypasses it. In
    non-pilot mode the loopback-only middleware guard is the boundary,
    exactly as for non-pilot ``/api`` routes.
    """
    if getattr(request.app.state, "pilot_configured", False):
        await guard_owner_request(request, request.app.state.owner_authenticator, csrf_token=None)


def _governance_proxy_upstream_base() -> str | None:
    """Loopback upstream base for the governance proxy, else ``None``."""
    raw = (
        os.environ.get(GOVERNANCE_PROXY_UPSTREAM_ENV, "").strip()
        or _DEFAULT_GOVERNANCE_PROXY_UPSTREAM
    ).rstrip("/")
    parts = urlsplit(raw)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or _loopback_hostname(parts.hostname) is None
    ):
        return None
    return raw


async def _governance_proxy(request: Request) -> Response:
    """Forward one allowlisted governance call to the loopback main API."""
    await _require_owner_for_governance_proxy(request)
    base = _governance_proxy_upstream_base()
    if base is None:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Governance upstream unavailable."},
        )
    headers: dict[str, str] = {}
    for name in ("authorization", "x-agency-grant"):
        value = request.headers.get(name)
        if value is not None:
            headers[name] = value
    body = await request.body()
    if request.method == "POST":
        content_type = request.headers.get("content-type")
        if content_type is not None:
            headers["content-type"] = content_type
    transport = getattr(request.app.state, "governance_proxy_transport", None)
    client_kwargs: dict[str, Any] = {"base_url": base, "timeout": httpx.Timeout(30.0)}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        async with (
            httpx.AsyncClient(**client_kwargs) as client,
            client.stream(
                request.method,
                request.url.path,
                headers=headers,
                content=body or None,
                params=dict(request.query_params),
            ) as upstream,
        ):
            content = await upstream.aread()
            return Response(
                content=content,
                status_code=upstream.status_code,
                media_type=upstream.headers.get("content-type"),
            )
    except httpx.HTTPError:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Governance upstream unavailable."},
        )


def _get_butler(request: Request) -> Any:
    """Return the running Butler or fail with a sanitized error."""
    service = getattr(request.app.state, "butler", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Butler service is unavailable.",
        )
    return service


def _agent_view(agent: Any) -> AgentView:
    """Project a kernel Agent onto the public, minimal UI shape."""
    return AgentView(id=str(agent.id), name=str(agent.name), domain=str(agent.domain))


async def _collect_agents(service: Any) -> list[AgentView]:
    """Read the real roster from the Butler router, else the orchestrator."""
    views: dict[str, AgentView] = {}
    router = getattr(service, "router", None)
    if router is not None:
        for agent in router.list_agents():
            views[str(agent.id)] = _agent_view(agent)
    if not views:
        orchestrator = getattr(service, "orchestrator", None)
        if orchestrator is not None:
            try:
                listed = await orchestrator.list_agents()
            except Exception:  # noqa: BLE001 — roster read is best-effort.
                listed = []
            for agent in listed:
                views[str(agent.id)] = _agent_view(agent)
    return list(views.values())


# --------------------------------------------------------------------------- #
# Request / response models
# --------------------------------------------------------------------------- #


class ChatRequest(BaseModel):
    """Payload for ``POST /api/chat``; extra fields are rejected."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, description="User message text.")
    # Opaque client-generated key for this browser page session; it never
    # carries conversation content. Absent/None => the stateless single-turn
    # behavior (no session state is created or read).
    session_id: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9_-]{8,128}$")] = None


class ChatResponse(BaseModel):
    """Reply for ``POST /api/chat``."""

    model_config = ConfigDict(extra="forbid")

    response: str
    assessment: ExecutionAssessment | None = None


_CHAT_SESSION_LIMIT = 64  # LRU cap on tracked chat sessions
_CHAT_TURNS_PER_SESSION = 8  # most recent exchanges kept per session


class _ChatSessionHistory:
    """Bounded in-memory record of this process's own ``/api/chat`` turns.

    Keyed by the client's opaque page-session id. The client never supplies
    conversation content: the server records only turns it served itself.
    Nothing is persisted, logged or mirrored — the record dies with the
    process. Sessions are evicted LRU-first past ``max_sessions`` and each
    session keeps only its most recent ``turns_per_session`` exchanges.
    """

    def __init__(
        self,
        *,
        max_sessions: int = _CHAT_SESSION_LIMIT,
        turns_per_session: int = _CHAT_TURNS_PER_SESSION,
    ) -> None:
        self._max_sessions = max_sessions
        self._turns_per_session = turns_per_session
        self._sessions: OrderedDict[str, deque[dict[str, str]]] = OrderedDict()

    def history(self, session_id: str) -> list[dict[str, str]]:
        """Return copies of the recorded turns for ``session_id`` (oldest first)."""
        record = self._sessions.get(session_id)
        if record is None:
            return []
        self._sessions.move_to_end(session_id)
        return [dict(turn) for turn in record]

    def record(self, session_id: str, *, user: str, assistant: str) -> None:
        """Append one served exchange to ``session_id`` (creating/evicting as needed)."""
        record = self._sessions.get(session_id)
        if record is None:
            # Two entries per exchange (user + assistant reply).
            record = deque(maxlen=self._turns_per_session * 2)
            self._sessions[session_id] = record
            while len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)
        self._sessions.move_to_end(session_id)
        record.append({"role": "user", "content": user})
        record.append({"role": "assistant", "content": assistant})

    def clear(self) -> None:
        """Drop all recorded turns (process shutdown)."""
        self._sessions.clear()


class AgentView(BaseModel):
    """Public agent descriptor for ``GET /api/agents``."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    domain: str


class AgentsResponse(BaseModel):
    """Payload for ``GET /api/agents``."""

    model_config = ConfigDict(extra="forbid")

    agents: list[AgentView]


class HealthResponse(BaseModel):
    """Payload for ``GET /api/health``."""

    model_config = ConfigDict(extra="forbid")

    status: str
    butler: str
    agents: int
    version: str


class SessionResponse(BaseModel):
    """Payload for ``GET /api/session``."""

    model_config = ConfigDict(extra="forbid")

    csrf_token: str


# --------------------------------------------------------------------------- #
# Lifespan + application factory
# --------------------------------------------------------------------------- #


def _wire_butler_forge_gateway(application: FastAPI) -> None:
    """Compose the B-3 forge-draft gateway into the app's ButlerService.

    Only compositions that explicitly configure Forge storage
    (``forge_db``) get a :class:`ButlerGateway`; the draft ledger lives
    beside the Forge DB and the job gateway is the *same* instance the
    owner Forge submit routes use (``forge_api._gateway`` reuses
    ``app.state.forge_gateway``). A service the caller already wired is
    left untouched, and apps without Forge storage keep today's
    fail-closed draft behavior.
    """
    if not getattr(application.state, "forge_db_configured", False):
        return
    service = getattr(application.state, "butler", None)
    if not isinstance(service, ButlerService):
        return
    if getattr(application.state, "butler_gateway", None) is not None:
        return
    if getattr(service, "_forge_gateway", None) is not None:
        return
    db = getattr(application.state, "forge_db", None)
    base = db if isinstance(db, Path) else Path.cwd() / "forge_jobs.db"
    store = GatewayStore(str(base.with_name("butler_gateway.db")))
    gateway = ButlerGateway(store, service, service.thread_store)
    forge = getattr(application.state, "forge_gateway", None)
    if not isinstance(forge, ForgeGateway):
        repo = getattr(application.state, "forge_repo", None)
        if (
            isinstance(db, Path)
            and db.is_absolute()
            and isinstance(repo, Path)
            and repo.is_absolute()
            and repo.is_dir()
        ):
            forge = ForgeGateway(db, repo)
            application.state.forge_gateway = forge
        else:
            forge = None
    service.attach_forge_gateway(gateway, forge)
    if getattr(application.state, "board_enabled", False):
        gateway.enable_board()
    application.state.butler_gateway = gateway
    application.state.butler_gateway_store = store


def _close_butler_gateway(application: FastAPI) -> None:
    """Close the composed gateway ledger store, if this app built one."""
    store = getattr(application.state, "butler_gateway_store", None)
    if store is not None:
        store.close()
        application.state.butler_gateway_store = None


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    import asyncio

    pool = getattr(application.state, "human_work_queue", None)
    task = asyncio.create_task(pool.serve()) if pool else None
    try:
        async with _service_lifespan(application):
            yield
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def _service_lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Start only the selected lifecycle; owner mode never starts legacy services."""
    if getattr(application.state, "pilot_configured", False):
        pilot = application.state.pilot
        if (
            type(pilot) is not OwnerPilotService
            or type(application.state.owner_authenticator) is not OwnerAuthenticator
        ):
            raise PilotError("disabled")
        await pilot.start()
        application.state.pilot_started = True
        try:
            yield
        finally:
            try:
                await pilot.stop()
            finally:
                application.state.pilot_started = False
                close_forge(application)
                _close_butler_gateway(application)
        return
    service: ButlerService | None = getattr(application.state, "butler", None)
    if service is None:
        service = ButlerService(orchestrator=AgencyOrchestrator())
        application.state.butler = service
    _wire_butler_forge_gateway(application)
    await service.start()
    application.state.butler_started = True
    log.info("prototype.api_startup", version=__version__)
    try:
        yield
    finally:
        try:
            await service.stop()
        finally:
            application.state.butler_started = False
            close_forge(application)
            _close_butler_gateway(application)
        application.state.chat_history.clear()
        log.info("prototype.api_shutdown")


def create_app(
    butler: ButlerService | None = None,
    *,
    pilot: OwnerPilotService | None = None,
    authenticator: OwnerAuthenticator | None = None,
    forge_db: str | Path | None = None,
    forge_repo: str | Path | None = None,
    gateway_store: GatewayStore | None = None,
    workspace_dispatcher: Any = None,
) -> FastAPI:
    """Build the local prototype FastAPI application.

    ``butler`` may be injected (tests, or a pre-built service). When ``None``,
    startup builds the default real :class:`ButlerService`. ``gateway_store``
    overrides the gateway ledger the Pilot admits through (default: the store
    composed beside the Forge DB, when one is configured).
    """
    application = FastAPI(
        title="Agency Prototype API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.butler = butler
    application.state.pilot = pilot
    application.state.owner_authenticator = authenticator
    application.state.pilot_configured = pilot is not None or authenticator is not None
    application.state.pilot_started = False
    application.state.butler_started = False
    application.state.csrf_token = secrets.token_urlsafe(32)
    application.state.chat_history = _ChatSessionHistory()
    # Optional httpx transport for the /v1 governance proxy (tests inject a
    # MockTransport here); ``None`` uses the real loopback upstream client.
    application.state.governance_proxy_transport = None
    # Compress text responses (the 669 KB Mission Control bundle was served
    # uncompressed). No streaming/SSE routes exist on this surface.
    application.add_middleware(GZipMiddleware, minimum_size=1024)
    database = Path(forge_db) if forge_db is not None else Path.cwd() / "forge_jobs.db"
    repository = Path(forge_repo) if forge_repo is not None else Path(__file__).resolve().parents[2]
    application.state.forge_db = database if database.is_absolute() else None
    application.state.forge_repo = (
        repository if repository.is_absolute() and repository.is_dir() else None
    )
    application.state.forge_gateway = None
    application.state.forge_db_configured = forge_db is not None
    application.state.butler_gateway = None
    application.state.butler_gateway_store = None
    _wire_butler_forge_gateway(application)
    if type(pilot) is OwnerPilotService:
        # One admission ledger for every private entry: the Pilot admits
        # through the same GatewayStore the authenticated HTTP/Telegram
        # entries use. An injected store is caller-owned (never closed here).
        if gateway_store is not None:
            if type(gateway_store) is not GatewayStore:
                raise TypeError("gateway_store must be a GatewayStore")
            pilot.attach_gateway(gateway_store)
        elif application.state.butler_gateway_store is not None:
            pilot.attach_gateway(application.state.butler_gateway_store)
    try:
        application.state.forge_repository_map_enabled = load_repository_map_config().enabled
    except RepositoryMapConfigError:
        application.state.forge_repository_map_enabled = False
    application.include_router(pilot_router)
    application.include_router(agent_capabilities_router)
    application.include_router(machine_router)
    application.include_router(review_router)
    application.include_router(workspaces_router)
    application.include_router(planning_router)
    application.include_router(calendar_router)
    application.include_router(inventories_router)
    application.include_router(memory_router)
    application.include_router(observe_router)
    application.include_router(forge_router)
    application.include_router(forge_records_router)
    application.include_router(channels_router)
    application.state.board_enabled = (
        os.getenv("AGENCY_BOARD_ENABLED", "").strip() != ""
        and os.getenv("AGENCY_BOARD_ENABLED", "").strip() == "1"
    )
    application.state.board_forge_enabled = os.getenv("AGENCY_BOARD_FORGE") == "1"
    if pilot is not None and application.state.board_enabled:
        pilot._butler.board_enabled = True
    if workspace_dispatcher and application.state.board_enabled:
        application.state.human_work_queue = workspace_dispatcher
        application.state.workspaces_store = workspace_dispatcher.store
    application.include_router(work_router)

    @application.exception_handler(PilotError)
    async def _pilot_error_handler(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, PilotError)
        return pilot_error_response(exc)

    @application.middleware("http")
    async def _local_only(request: Request, call_next: Any) -> Any:
        # Covers the UI/assets as well as API routes if the server is ever
        # accidentally bound to a public interface. Host alone is forgeable.
        if not _is_loopback_peer(request) or not _is_loopback_host(request.headers.get("host", "")):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"error": "This prototype accepts loopback requests only."},
            )
        path = request.url.path
        configured = bool(request.app.state.pilot_configured)
        owner_surface = (
            configured or path.startswith(("/api/pilot/", "/assets/pilot.")) or path == "/pilot"
        )
        bootstrap = (configured and path == "/") or path in {
            "/pilot",
            "/assets/pilot.html",
            "/assets/pilot.js",
            "/assets/pilot.css",
            "/api/session",
        }
        try:
            if bootstrap and owner_surface:
                guard_owner_bootstrap(request)
            if configured:
                if path == "/api/chat":
                    raise PilotError("disabled")
                if (
                    path.startswith("/api/")
                    and not path.startswith("/api/pilot/")
                    and path != "/api/workspaces"
                    and not path.startswith("/api/workspaces/")
                    and path != "/api/agent-intake/v1"
                    and not path.startswith("/api/agent-intake/v1/")
                    and path != "/api/session"
                ):
                    await guard_owner_request(
                        request, request.app.state.owner_authenticator, csrf_token=None
                    )
            try:
                response = await call_next(request)
            except Exception as exc:
                if not path.startswith("/api/pilot/"):
                    raise
                log.error("prototype.pilot_unavailable", error_type=type(exc).__name__)
                response = pilot_error_response(
                    PilotError("disabled", uncertain=request.method == "POST")
                )
        except PilotError as exc:
            response = pilot_error_response(exc)
        if owner_surface:
            cache_control = (
                "public, max-age=31536000, immutable"
                if _FINGERPRINTED_ASSET_RE.match(path)
                else "no-store"
            )
            response.headers.update(
                {
                    "Cache-Control": cache_control,
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                }
            )
        return response

    @application.exception_handler(HTTPException)
    async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, HTTPException)
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc.detail)})

    @application.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"error": "Invalid request payload."},
        )

    @application.exception_handler(Exception)
    async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        log.error("prototype.api_unhandled", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": "Internal server error."},
        )

    @application.get("/api/health", response_model=HealthResponse, tags=["prototype"])
    async def health(
        request: Request, _host: None = Depends(_require_local_host)
    ) -> HealthResponse:
        service = getattr(request.app.state, "butler", None)
        # In pilot mode the pilot service owns the Butler and ``butler_started``
        # is never set; ``pilot_started`` is set only after pilot.start() succeeds
        # (the same state /readyz trusts), so it is the truthful running signal.
        running = bool(
            getattr(request.app.state, "butler_started", False)
            or getattr(request.app.state, "pilot_started", False)
        )
        agents = await _collect_agents(service)
        return HealthResponse(
            status="ok" if running else "starting",
            butler="running" if running else "starting",
            agents=len(agents),
            version=__version__,
        )

    @application.get("/api/agents", response_model=AgentsResponse, tags=["prototype"])
    async def list_agents(
        request: Request, _host: None = Depends(_require_local_host)
    ) -> AgentsResponse:
        service = getattr(request.app.state, "butler", None)
        return AgentsResponse(agents=await _collect_agents(service))

    @application.get("/api/session", response_model=SessionResponse, tags=["prototype"])
    async def session(
        request: Request, _host: None = Depends(_require_local_host)
    ) -> SessionResponse:
        return SessionResponse(csrf_token=str(request.app.state.csrf_token))

    @application.post("/api/chat", response_model=ChatResponse, tags=["prototype"])
    async def chat(
        payload: ChatRequest,
        request: Request,
        _guard: None = Depends(_guard_chat_request),
    ) -> ChatResponse:
        service = _get_butler(request)
        config = getattr(service, "config", None)
        limit = int(getattr(config, "max_message_length", _DEFAULT_MAX_MESSAGE_LENGTH))
        if len(payload.message) > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Message exceeds the maximum allowed length.",
            )
        # Fail closed: only the isolated, tool-free, memory-free path is used.
        # If the service cannot offer it, refuse instead of falling back to the
        # legacy tool/memory-capable ``handle_message``.
        isolated = getattr(service, "handle_isolated_message", None)
        if not callable(isolated):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Prototype chat is unavailable in this configuration.",
            )
        try:
            history = (
                request.app.state.chat_history.history(payload.session_id)
                if payload.session_id is not None
                else None
            )
            reply = await isolated(payload.message, LOCAL_SENDER, history=history)
        except ButlerAuditError:
            log.warning("prototype.audit_unavailable")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Audit unavailable; execution outcome unconfirmed. Do not automatically retry.",
            ) from None
        status_value = str(getattr(reply, "status", "failed"))
        if status_value == "timeout":
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="The Butler timed out before it could reply.",
            )
        if status_value != "completed":
            # A failed turn is never a 200; the raw model/error text is not echoed.
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="The Butler could not complete the request.",
            )
        text = getattr(reply, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="The Butler returned no reply.",
            )
        if payload.session_id is not None:
            request.app.state.chat_history.record(
                payload.session_id, user=payload.message, assistant=text
            )
        report = bound_assessment(
            getattr(reply, "assessment", None),
            task_id=getattr(reply, "task_id", None) or "",
            execution_status=status_value,
            output=text,
        )
        return ChatResponse(response=text, assessment=report)

    # Narrow /v1 governance proxy: exactly these three routes exist on this
    # surface; every other /v1 path 404s. See _governance_proxy.
    @application.get("/v1/governance/proposals", include_in_schema=False)
    async def governance_proposals(request: Request) -> Response:
        return await _governance_proxy(request)

    @application.get("/v1/governance/proposals/{proposal_id}/decision", include_in_schema=False)
    async def governance_decision(request: Request, proposal_id: str) -> Response:
        _ = proposal_id
        return await _governance_proxy(request)

    @application.post("/v1/governance/ballot", include_in_schema=False)
    async def governance_ballot(request: Request) -> Response:
        return await _governance_proxy(request)

    @application.get("/pilot", include_in_schema=False)
    async def owner_pilot_shell() -> FileResponse:
        return FileResponse(STATIC_DIR / "pilot.html")

    @application.get("/mission-control", include_in_schema=False)
    @application.get("/mission-control/{path:path}", include_in_schema=False)
    async def mission_control(path: str = "") -> FileResponse:
        """Serve the Mission Control SPA (built from gui/ into static/mission-control)."""
        index_file = STATIC_DIR / "mission-control" / "index.html"
        if not index_file.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Mission Control is not built. Run `npm run build` in gui/.",
            )
        return FileResponse(index_file)

    @application.get("/", include_in_schema=False)
    async def index() -> Any:
        if application.state.pilot_configured:
            return RedirectResponse(
                url="/mission-control", status_code=status.HTTP_307_TEMPORARY_REDIRECT
            )
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Prototype UI assets are not installed.",
            )
        return FileResponse(index_file)

    if STATIC_DIR.is_dir():
        application.mount(
            "/assets",
            StaticFiles(directory=str(STATIC_DIR), check_dir=False),
            name="assets",
        )

    return application


__all__ = [
    "AgentView",
    "AgentsResponse",
    "ChatRequest",
    "ChatResponse",
    "HealthResponse",
    "SessionResponse",
    "create_app",
    "lifespan",
]

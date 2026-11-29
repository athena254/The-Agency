"""Test-only uvicorn factory for the Mission Control Playwright suite."""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import tempfile
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.budget import OwnerBudgetAdapter
from agency.admission.service import OwnerPilotService
from agency.admission.store import OwnerPilotStore
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.kernel.audit import BetaAuditLog
from agency.kernel.identity import Agent, Capability, TrustLevel
from agency.kernel.policies import ActionClass
from agency.llm.adapter import LLMAdapter
from agency.llm.config import LLMConfig, ProviderKind
from agency.orchestrator import AgencyOrchestrator
from agency.prototype.app import create_app
from agency.telegram.budget_store import BetaBudgetStore

if TYPE_CHECKING:
    from fastapi import FastAPI

OWNER_ID = "owner"
SUBJECT_ID = "subject"
OWNER_TOKEN = "e2e-owner-token"

_TASK = re.compile(r"(?:^|\n)Task:\s*(.+)")
_PATCH_LOCK = threading.Lock()
_ORIGINAL_ECHO = LLMAdapter._echo_generate
_PATCH_COUNT = 0


def _e2e_echo(self: LLMAdapter, prompt: str) -> str:
    match = _TASK.search(prompt)
    task = match.group(1).strip() if match is not None else "owner request"
    return json.dumps({"final": f"E2E echo: {task[:120]}"}, ensure_ascii=False)


_ENV_KEYS = ("AGENCY_LLM_API_KEY", "AGENCY_LLM_BASE_URL", "NVIDIA_API_KEY")


@asynccontextmanager
async def _offline_provider() -> AsyncIterator[None]:
    global _PATCH_COUNT
    saved = {key: os.environ.get(key) for key in _ENV_KEYS}
    with _PATCH_LOCK:
        if _PATCH_COUNT == 0:
            LLMAdapter._echo_generate = _e2e_echo  # type: ignore[method-assign]
            for key in _ENV_KEYS:
                os.environ[key] = ""
        _PATCH_COUNT += 1
    try:
        yield
    finally:
        with _PATCH_LOCK:
            _PATCH_COUNT -= 1
            if _PATCH_COUNT == 0:
                LLMAdapter._echo_generate = _ORIGINAL_ECHO  # type: ignore[method-assign]
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


def _data_dir() -> Path:
    override = os.environ.get("AGENCY_E2E_DATA_DIR")
    if override:
        directory = Path(override).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    directory = Path(tempfile.mkdtemp(prefix="agency-e2e-")).resolve()
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _register_agents(orchestrator: AgencyOrchestrator) -> None:
    identities = (
        ("research", "Research", "research"),
        ("coding", "Coding", "engineering"),
        ("ops", "Ops", "operations"),
    )
    for agent_id, name, domain in identities:
        agent = Agent(
            id=agent_id,
            name=name,
            domain=domain,
            trust_level=TrustLevel.TRUSTED,
            capabilities=[
                Capability(name="inspect", max_level=ActionClass.L0_OBSERVATION),
            ],
        )
        orchestrator._identity_registry.register(agent)
        orchestrator._runtime_registry.register(agent)


def _routes(router: Any) -> Any:
    for route in router.routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            yield from _routes(nested)
        else:
            yield route


def _advertise_live_subsystems(app: FastAPI) -> None:
    for route in _routes(app):
        if getattr(route, "path", None) != "/api/pilot/capabilities":
            continue
        original = getattr(route, "endpoint", None)
        if not callable(original):
            continue

        async def capabilities(request: Request, _original: Any = original) -> JSONResponse:
            response = await _original(request)
            if not isinstance(response, Response):
                return JSONResponse(content=response.model_dump(mode="json"))
            body = json.loads(bytes(response.body))
            subsystems = body.setdefault("subsystems", {})
            subsystems["planning"] = {"available": True, "reason": "owner_planning_read"}
            subsystems["calendar"] = {"available": True, "reason": "owner_calendar_read"}
            subsystems["forge"] = {"available": True, "reason": "forge_database"}
            subsystems["forge_dispatch"] = {"available": True, "reason": "forge_gateway"}
            return JSONResponse(content=body, status_code=response.status_code)

        route.endpoint = capabilities
        return


def create_e2e_app() -> FastAPI:
    directory = _data_dir()
    database = directory / "owner.db"
    threads = ThreadStore(str(database))
    store = OwnerPilotStore(str(database))
    budget = OwnerBudgetAdapter(BetaBudgetStore(str(directory / "quota.db")), store)
    audit = BetaAuditLog(directory / "audit.db")
    config = LLMConfig(provider=ProviderKind.ECHO, model="echo", timeout=10.0)
    orchestrator = AgencyOrchestrator(
        llm=LLMAdapter(provider="echo", model="echo"), memory_db_path=":memory:"
    )
    _register_agents(orchestrator)
    butler = ButlerService(orchestrator=orchestrator, thread_store=threads)
    pilot = OwnerPilotService(
        butler=butler,
        store=store,
        budget=budget,
        audit=audit,
        provider_config=config,
        owner_id=OWNER_ID,
    )
    authenticator = OwnerAuthenticator(
        owner_id=OWNER_ID,
        subject_id=SUBJECT_ID,
        bearer_secret=SecretStr(OWNER_TOKEN),
    )
    repository = Path(__file__).resolve().parents[3]
    app = create_app(
        butler,
        pilot=pilot,
        authenticator=authenticator,
        forge_db=directory / "forge_jobs.db",
        forge_repo=repository,
    )
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def e2e_lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with _offline_provider(), original_lifespan(application):
            yield

    @app.middleware("http")
    async def health_probe(request: Request, call_next: Any) -> Response:
        if request.url.path == "/api/health" and not request.headers.get("authorization"):
            headers = list(request.scope["headers"])
            headers.append((b"authorization", f"Bearer {OWNER_TOKEN}".encode("ascii")))
            request.scope["headers"] = headers
        return cast(Response, await call_next(request))

    app.router.lifespan_context = e2e_lifespan
    app.state.e2e_data_dir = directory
    return app


__all__ = ["OWNER_ID", "OWNER_TOKEN", "SUBJECT_ID", "create_e2e_app"]

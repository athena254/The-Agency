"""Test-only uvicorn factory for the Mission Control Playwright suite."""

from __future__ import annotations

import atexit
import hashlib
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
from agency.admission.models import PilotError
from agency.admission.service import OwnerPilotService
from agency.admission.store import OwnerPilotStore
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.forge.repository_map import normalize_graph
from agency.forge.repository_map_jobs import map_scope_for, store_paths
from agency.forge.repository_map_store import (
    MAX_GRAPH_BYTES,
    RepositoryMapSnapshot,
    RepositoryMapStore,
    RepositoryMapStoreError,
)
from agency.kernel.audit import BetaAuditLog
from agency.kernel.identity import Agent, Capability, TrustLevel
from agency.kernel.policies import ActionClass
from agency.llm.adapter import LLMAdapter
from agency.llm.config import LLMConfig, ProviderKind
from agency.orchestrator import AgencyOrchestrator
from agency.prototype.app import create_app
from agency.prototype.owner_guard import guard_owner_request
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

# Small, valid Graphify-shaped snapshot for the Repository Map E2E journey.
# It is deliberately synthetic: no repository bytes or upstream paths leave
# this module. Every value passes the production normalize_graph contract.
_E2E_GRAPH: dict[str, Any] = {
    "graph": {"schema_version": 1, "graphify_version": "0.9.123"},
    "nodes": [
        {
            "id": "n1",
            "label": "AlphaSymbol",
            "file_type": "symbol",
            "source_file": "src/agency/forge/alpha.py",
            "source_location": "L12",
        },
        {
            "id": "n2",
            "label": "BetaModule",
            "file_type": "module",
            "source_file": "src/agency/forge/beta.py",
            "source_location": "L24",
        },
        {
            "id": "n3",
            "label": "GammaRoute",
            "file_type": "symbol",
            "source_file": "src/agency/prototype/gamma.py",
            "source_location": "L36",
        },
        {
            "id": "n4",
            "label": "DeltaStore",
            "file_type": "module",
            "source_file": "src/agency/forge/delta.py",
            "source_location": "L48",
        },
        {
            "id": "n5",
            "label": "EpsilonGate",
            "file_type": "symbol",
            "source_file": "src/agency/kernel/epsilon.py",
            "source_location": "L60",
        },
    ],
    "links": [
        {"source": "n1", "target": "n2", "relation": "calls", "confidence": "EXTRACTED"},
        {"source": "n2", "target": "n3", "relation": "imports", "confidence": "EXTRACTED"},
        {"source": "n2", "target": "n4", "relation": "reads", "confidence": "INFERRED"},
        {"source": "n3", "target": "n5", "relation": "gates", "confidence": "INFERRED"},
        {"source": "n4", "target": "n5", "relation": "calls", "confidence": "EXTRACTED"},
    ],
}
_JOB_ID_RE = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)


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
    # Test-only: the production factory decides this from extractor config;
    # here we flip the read flag and publish a fixture through the production
    # store so graph assertions exercise the real read path.
    app.state.forge_repository_map_enabled = True

    @app.post("/api/e2e/seed-repository-map")
    async def seed_repository_map(request: Request) -> JSONResponse:
        await guard_owner_request(
            request, getattr(app.state, "owner_authenticator", None), csrf_token=None
        )
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - malformed body must fail closed.
            raise PilotError("invalid_request") from None
        if not isinstance(body, dict) or set(body) != {
            "job_id",
            "attempt",
            "lease_generation",
            "view",
        }:
            raise PilotError("invalid_request")
        job_id, attempt = body["job_id"], body["attempt"]
        lease_generation, kind = body["lease_generation"], body["view"]
        if (
            not isinstance(job_id, str)
            or _JOB_ID_RE.fullmatch(job_id) is None
            or type(attempt) is not int
            or not 1 <= attempt <= 99
            or type(lease_generation) is not int
            or not 0 <= lease_generation <= 1_000_000
            or kind not in ("base", "candidate")
        ):
            raise PilotError("invalid_request")

        raw = json.dumps(_E2E_GRAPH, ensure_ascii=False, sort_keys=True).encode("utf-8")
        normalized = normalize_graph(_E2E_GRAPH)
        workspace_id, repo_id = map_scope_for(repository)
        source_digest = hashlib.sha256(f"e2e-map:{job_id}:{attempt}:{kind}".encode()).hexdigest()
        policy_hash = hashlib.sha256(
            json.dumps(
                {
                    "schema_version": 1,
                    "max_graph_bytes": MAX_GRAPH_BYTES,
                    "timeout_s": 30,
                    "max_workers": 1,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        version = "0.9.123"
        snapshot_id = hashlib.sha256(
            "|".join(
                (
                    workspace_id,
                    repo_id,
                    job_id,
                    str(attempt),
                    str(lease_generation),
                    kind,
                    source_digest,
                    str(normalized["digest"]),
                    version,
                    policy_hash,
                )
            ).encode("utf-8")
        ).hexdigest()[:32]
        snapshot = RepositoryMapSnapshot(
            snapshot_id=snapshot_id,
            workspace_id=workspace_id,
            repo_id=repo_id,
            job_id=job_id,
            attempt=attempt,
            lease_generation=lease_generation,
            kind=kind,
            source_digest=source_digest,
            extractor_version=version,
            schema_version=1,
            include_policy_hash=policy_hash,
            node_count=len(normalized["nodes"]),
            edge_count=len(normalized["edges"]),
            # Deterministic so repeated seeding of the same attempt is
            # idempotent under the production store's fingerprint check.
            created_at="2026-01-01T00:00:00+00:00",
            provenance=("forge:repository-map", "e2e-synthetic"),
            status="building",
        )
        store = RepositoryMapStore(*store_paths(directory / "forge_jobs.db"))
        try:
            published = store.publish(snapshot, normalized, raw, max_graph_bytes=MAX_GRAPH_BYTES)
        except RepositoryMapStoreError:
            raise PilotError("conflict") from None
        finally:
            store.close()
        return JSONResponse(
            content={
                "status": published.status,
                "snapshot_id": published.snapshot_id,
                "view": kind,
                "nodes": published.node_count,
                "edges": published.edge_count,
            }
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

"""Test-only uvicorn factory for the Mission Control Playwright suite."""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.budget import OwnerBudgetAdapter
from agency.admission.models import OwnerTaskRequest, PilotError
from agency.admission.service import OwnerPilotService
from agency.admission.store import OwnerPilotStore
from agency.agents.registry import AgentStatus
from agency.api.auth import ROLE_SCOPES, Principal, TokenRegistry
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.capability.adapters import SkillCapabilityAdapter
from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType
from agency.factory.service import AgentFactory, Blueprint, BlueprintStatus
from agency.factory.skill_profile import ProfileResolution, ResolvedSkillPin
from agency.forge.external_agent import ExternalAgentReport, ExternalAgentStore
from agency.forge.inspection import InspectionReport
from agency.forge.orchestration import BlacksmithOps, ForgeJob
from agency.forge.pipeline import ForgePipelineReport, ForgePipelineStore
from agency.forge.repository_map import normalize_graph
from agency.forge.repository_map_jobs import map_scope_for, store_paths
from agency.forge.repository_map_store import (
    MAX_GRAPH_BYTES,
    RepositoryMapSnapshot,
    RepositoryMapStore,
    RepositoryMapStoreError,
)
from agency.forge.security_scan import SecurityReport
from agency.ide.api import router as ide_router
from agency.ide.service import IdeService, RepositorySpec, SessionScope
from agency.ide.store import IdeStore
from agency.kernel.audit import BetaAuditLog
from agency.kernel.delegation_policy import delegation_replay_key
from agency.kernel.identity import (
    Agent,
    Capability,
    IdentitySource,
    Role,
    TaskBinding,
    TrustLevel,
    utcnow,
)
from agency.kernel.policies import ActionClass
from agency.llm.adapter import LLMAdapter
from agency.llm.config import LLMConfig, ProviderKind
from agency.orchestrator import AgencyOrchestrator
from agency.prototype import agent_intake_api, channels_api, workspaces_api
from agency.prototype.app import create_app
from agency.prototype.forge_api import ForgeGateway
from agency.prototype.owner_guard import guard_owner_request
from agency.prototype.pilot import _boundary
from agency.skills.executor import OperationRegistry
from agency.skills.registry import SkillSpec, SkillStatus
from agency.telegram.budget_store import BetaBudgetStore
from agency.work_dispatch import Executor, WorkspaceDispatcher

if TYPE_CHECKING:
    from fastapi import FastAPI


class _ClaimOnlyForgeOps(BlacksmithOps):
    """Exercise the real queue claim without running an external coding model."""

    def dispatch_next(self) -> ForgeJob | None:
        job = self._peek_next()
        return self._claim_job(job) if job is not None else None


OWNER_ID = "owner"
SUBJECT_ID = "subject"
OWNER_TOKEN = "e2e-owner-token"

_TASK = re.compile(r"(?:^|\n)Task:\s*(.+)")
_ACTOR = re.compile(r"Acting agent:\s*([A-Za-z0-9._:-]+)")
_CAPABILITY_MARKER = "E2E_CAPABILITY_JOURNEY"
_PATCH_LOCK = threading.Lock()
_ORIGINAL_ECHO = LLMAdapter._echo_generate
_ORIGINAL_GENERATE_BOUND = LLMAdapter.generate_bound
_PATCH_COUNT = 0

# Controlled hierarchy fixture: two typed hops plus one bounded Subagent leaf.
_CODING = "coding-domain"
_FRONTEND = "frontend-specialized"
_SUBAGENT = "a11y-subagent"
_DOMAIN = "engineering"
_SKILL = "e2e-count"
_SKILL_VERSION = "1.0.0"
_OPTIONAL_SKILL = "e2e-optional"
_OPTIONAL_VERSION = "2.0.0"
_HANDOFF_SCOPE = "a11y\nreview accessibility with approved pin"
_LEAF_SCOPE = "e2e count\ncount accessibility evidence"


def _e2e_echo(self: LLMAdapter, prompt: str) -> str:
    if _CAPABILITY_MARKER in prompt:
        # The current acting agent follows the last Task: header; earlier
        # occurrences are quoted transcript, never an instruction.
        actor = _ACTOR.search(prompt.rsplit("\nTask:", 1)[-1])
        if actor is not None:
            if actor.group(1) == _CODING:
                handoff = json.dumps(
                    {
                        "propose_handoff": {
                            "target_agent_id": _FRONTEND,
                            "summary": "review accessibility with the approved pin",
                        }
                    },
                    ensure_ascii=False,
                )
                return json.dumps({"final": handoff}, ensure_ascii=False)
            if actor.group(1) == _FRONTEND:
                return json.dumps({"final": "E2E capability journey complete"}, ensure_ascii=False)
    match = _TASK.search(prompt)
    task = match.group(1).strip() if match is not None else "owner request"
    return json.dumps({"final": f"E2E echo: {task[:120]}"}, ensure_ascii=False)


async def _e2e_generate_bound(self: LLMAdapter, prompt: str, *args: Any, **kwargs: Any) -> str:
    if "E2E_STOP_RUN_FIXTURE" in prompt:
        await asyncio.sleep(5)
    return await _ORIGINAL_GENERATE_BOUND(self, prompt, *args, **kwargs)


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
            LLMAdapter.generate_bound = _e2e_generate_bound  # type: ignore[method-assign]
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
                LLMAdapter.generate_bound = _ORIGINAL_GENERATE_BOUND  # type: ignore[method-assign]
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


_IDE_FIXTURE_LOCK = threading.Lock()


def _ensure_ide_repository(path: Path) -> None:
    """Create the disposable IDE git fixture once, on first seed.

    The twelve Playwright web servers start together; initializing a git
    repository in every one at import time competed for host resources. The
    fixture is only needed by the IDE journey, so it is built lazily and
    idempotently under a lock.
    """
    with _IDE_FIXTURE_LOCK:
        if (path / ".git").is_dir():
            head = subprocess.run(
                ["git", "-C", str(path), "rev-parse", "--verify", "HEAD"],
                capture_output=True,
                text=True,
                check=False,
            )
            if head.returncode == 0:
                return
        path.mkdir(parents=True, exist_ok=True)
        (path / "README.md").write_text("E2E IDE fixture repository\n", encoding="utf-8")
        (path / "app.py").write_text("value = 1\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(path),
                "-c",
                "user.name=E2E Fixture",
                "-c",
                "user.email=e2e@example.invalid",
                "commit",
                "-q",
                "-m",
                "E2E IDE fixture",
            ],
            check=True,
        )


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


def _journey_child_id(parent_id: str, target_id: str, scope: str) -> str:
    return f"delegation-{delegation_replay_key(parent_id, target_id, scope)[:32]}"


def _governed_pins(digest: str, optional_digest: str) -> tuple[ResolvedSkillPin, ResolvedSkillPin]:
    common: dict[str, Any] = {
        "form": "executable",
        "eligible_roles": (),
        "min_scope": "",
        "permissions": (),
        "profile_ref": "gov-profile@1.0.0",
        "approver": "human-approver",
        "provenance": "approved manifest",
    }
    return (
        ResolvedSkillPin(
            skill_id=_SKILL,
            version=_SKILL_VERSION,
            digest=digest,
            graph_digest=digest,
            required=True,
            native_status="PUBLISHED",
            available=True,
            **common,
        ),
        ResolvedSkillPin(
            skill_id=_OPTIONAL_SKILL,
            version=_OPTIONAL_VERSION,
            digest=optional_digest,
            graph_digest=optional_digest,
            required=False,
            native_status="RETIRED",
            available=False,
            unavailable_reason="skill_retired",
            **common,
        ),
    )


def _governed_blueprint(
    agent_id: str,
    role: Role,
    parent: str | None,
    digest: str,
    optional_digest: str,
    binding: TaskBinding | None = None,
) -> Blueprint:
    pins = _governed_pins(digest, optional_digest)
    manifest = CapabilityManifest(
        1,
        "gov-profile@1.0.0",
        role.value,
        _DOMAIN,
        (),
        tuple(
            CapabilityRef(CapabilityType.SKILL, pin.skill_id, pin.version, digest=pin.digest)
            for pin in pins
        ),
        tuple(pin.graph_digest for pin in pins),
        (),
    )
    return Blueprint(
        blueprint_id=agent_id,
        version="1.0.0",
        name=f"{role.value} capability fixture",
        domain=_DOMAIN,
        capabilities=("inspect",),
        role=role,
        owner_id=OWNER_ID,
        parent_id=parent,
        skill_refs=tuple((pin.skill_id, pin.version) for pin in pins),
        task_binding=binding,
        skill_profile_json=json.dumps(
            ProfileResolution(
                profile_id="gov-profile",
                version="1.0.0",
                role=role.value,
                profile_digest=manifest.digest,
                pins=pins,
            ).to_dict()
        ),
        capability_manifest_json=json.dumps(manifest.to_dict()),
        status=BlueprintStatus.ACTIVE,
    )


def _register_typed(
    orchestrator: AgencyOrchestrator,
    agent_id: str,
    role: Role,
    parent: str | None,
    metadata: dict[str, Any],
    binding: TaskBinding | None = None,
) -> Agent:
    agent = Agent(
        id=agent_id,
        name={
            "domain": "Domain Fixture",
            "specialized": "Specialist Fixture",
            "subagent": "Subagent Fixture",
        }.get(agent_id, agent_id),
        domain=_DOMAIN,
        role=role,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        owner_id=OWNER_ID,
        parent_id=parent,
        task_binding=binding,
        trust_level=TrustLevel.TRUSTED,
        capabilities=[Capability(name="inspect", max_level=ActionClass.L0_OBSERVATION)],
        metadata=metadata,
    )
    # Identity-only registration keeps typed fixtures out of Butler's general
    # routing pool; collaboration eligibility reads the identity registry.
    orchestrator._identity_registry.register(agent)
    return agent


def _routes(router: Any) -> Any:
    for route in router.routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            yield from _routes(nested)
        else:
            yield route


def create_e2e_app() -> FastAPI:
    directory = _data_dir()
    database = directory / "owner.db"
    threads = ThreadStore(str(database))
    store = OwnerPilotStore(str(database))
    budget = OwnerBudgetAdapter(BetaBudgetStore(str(directory / "quota.db")), store)
    audit = BetaAuditLog(directory / "audit.db")
    config = LLMConfig(provider=ProviderKind.ECHO, model="echo", timeout=10.0)
    operation_calls: list[dict[str, Any]] = []
    operations = OperationRegistry()

    def harmless_count(payload: dict[str, Any]) -> dict[str, int]:
        operation_calls.append(dict(payload))
        return {"count": len(str(payload.get("text", "")))}

    operations.register("e2e.count", harmless_count)
    orchestrator = AgencyOrchestrator(
        config={
            "max_delegation_depth": 2,
            "skill_authorizer": lambda _agent, _permission: True,
            # Declared permissions the Skills catalogue fixture may register.
            "skill_allowed_permissions": ("filesystem.read", "network.egress"),
        },
        llm=LLMAdapter(provider="echo", model="echo"),
        memory_db_path=":memory:",
        skill_db_path=str(directory / "e2e-skills.db"),
        skill_operations=operations,
    )
    _register_agents(orchestrator)
    journey: dict[str, Any] = {"operation_calls": operation_calls}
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
    forge_db = directory / "forge_jobs.db"
    app.state.forge_gateway = ForgeGateway(forge_db, repository, ops=_ClaimOnlyForgeOps(forge_db))
    # Keep the Butler forge handoff bound to this same gateway instance
    # (create_app wired the production one; the fixture replaces it).
    _butler_gateway = getattr(app.state, "butler_gateway", None)
    if _butler_gateway is not None:
        butler.attach_forge_gateway(_butler_gateway, app.state.forge_gateway)

    # Owner-only IDE service (R09): mount the production router on this fixture
    # app so Mission Control reads sessions, changed paths and bounded events
    # through the real contract. The approved repository is a disposable git
    # fixture created lazily by the seed endpoint (no source checkout is
    # registered, and app startup stays cheap for every Playwright project).
    ide_repository = directory / "ide-repository"
    app.state.ide_service = IdeService(
        IdeStore(directory / "ide.db"),
        repositories=[RepositorySpec("e2e-repository", ide_repository, "HEAD")],
        worktree_root=directory / "ide-worktrees",
    )
    app.state.token_registry = TokenRegistry(
        [(OWNER_TOKEN, Principal(OWNER_ID, "owner", ROLE_SCOPES["owner"]))]
    )
    # External-agent intake is a real owner surface: keep its durable store in
    # this run's disposable directory instead of the default data/ path.
    app.state.agent_intake_db = directory / "agent_intake.db"
    app.include_router(ide_router)

    # Test-only human workspace fixture (file-backed, same as production):
    # two workspaces so the selector renders, an Administrator + a Viewer in
    # workspace A, a not-yet-member operator account for the add-member
    # journey, seeded resources (task + forge job) and one share record. The
    # durable path is required by the human work/board routes, which resolve
    # their board database from the workspace store's db_path.
    ws_store = workspaces_api.WorkspaceStore(directory / "workspaces.db")
    app.state[workspaces_api.STORE_ATTR] = ws_store
    # Keep the owner-reviewed intake store inside this run's disposable data
    # directory: agent connections created through the Settings UI must never
    # land in the checkout's default data/agent_intake.sqlite3.
    app.state[agent_intake_api.DB_ATTR] = directory / "agent-intake.db"
    ws_store.add_human("e2e-admin", "e2e-admin-secret", "E2E Admin")
    ws_store.add_human("e2e-viewer", "e2e-viewer-secret", "E2E Viewer")
    ws_store.add_human("e2e-operator", "e2e-operator-secret", "E2E Operator")
    ws_store.add_workspace("e2e-workspace-a", "E2E Workspace A", "e2e-admin")
    ws_store.add_member("e2e-workspace-a", "e2e-admin", "Administrator")
    ws_store.add_member("e2e-workspace-a", "e2e-viewer", "Viewer")
    ws_store.add_workspace("e2e-workspace-b", "E2E Workspace B", "e2e-admin")
    ws_store.add_member("e2e-workspace-b", "e2e-admin", "Administrator")
    seeded_task = ws_store.add_resource(
        "e2e-workspace-a",
        "task",
        "E2E seeded task",
        owner_human_id="e2e-admin",
        visibility="workspace",
        payload={"pilot_id": "e2e-seeded-task"},
    )
    ws_store.add_resource(
        "e2e-workspace-a",
        "forge_job",
        "E2E seeded forge job",
        owner_human_id="e2e-admin",
        visibility="private",
        payload={"pilot_id": "e2e-seeded-job"},
    )
    # A second, deliberately similar job: same kind and near-identical title,
    # different server ID, owned by the other human in the same workspace.
    # Selectors and counts must disambiguate by ID, never by title prefix.
    ws_store.add_resource(
        "e2e-workspace-a",
        "forge_job",
        "E2E seeded forge job (retry)",
        owner_human_id="e2e-viewer",
        visibility="workspace",
        payload={"pilot_id": "e2e-seeded-job-retry"},
    )
    with ws_store.lock:
        share_id = workspaces_api.new_id("shr")
        ws_store.shares[share_id] = workspaces_api.ShareRecord(
            id=share_id,
            workspace_id="e2e-workspace-a",
            resource_id=seeded_task.id,
            kind="task",
            visibility="workspace",
            shared_with=(),
            reason="E2E seeded share",
            shared_by="e2e-admin",
            created_at=workspaces_api.now_iso(),
        )
    app.state.e2e_workspace_store = ws_store

    # Test-only human work queue: the workspace board admits work through the
    # real dispatcher contract, and nothing drains this queue in the fixture,
    # so admission stays deterministic and no model call happens. A fixed
    # local executor is enough for the admission row the board checks.
    async def _e2e_worker_model(_system: str, _prompt: str) -> str:
        return "e2e worker"

    app.state.human_work_queue = WorkspaceDispatcher(
        ws_store,
        lambda _binding: Executor("e2e-worker", _e2e_worker_model, "echo", 0.0),
    )

    @app.post("/api/e2e/seed-workspace-channel")
    async def seed_workspace_channel(request: Request) -> JSONResponse:
        # Test-only: create a real pilot thread, register a verified browser
        # channel for the owner in workspace A, bind the thread to it, and
        # add the workspace thread resource the human-authorize path needs.
        # ?variant=<slug> seeds a second independent binding so a journey can
        # prove one channel thread never shows another's transcript.
        _, principal, _ = await _boundary(request, write=True)
        variant = (request.query_params.get("variant") or "").strip()
        if variant and not re.fullmatch(r"[a-z0-9]{1,8}", variant):
            raise PilotError("invalid_request")
        suffix = f"-{variant}" if variant else ""
        title = f"E2E channel thread{' ' + variant if variant else ''}"
        _receipt, thread = await pilot.create_thread(
            principal, f"e2e-channel-thread-seed{suffix}", title
        )
        ch_store = channels_api.store_for(app)
        identity = ch_store.register_channel(
            "browser",
            "e2e-browser-account",
            owner_id=OWNER_ID,
            workspace_id="e2e-workspace-a",
        )
        binding = ch_store.bind_thread(
            identity.channel_id,
            shared_thread_id=f"e2e-shared-thread{suffix}",
            thread_id=thread.id,
            visibility="workspace",
            participant_names=("E2E Admin",),
        )
        with ws_store.lock:
            known = any(
                resource.workspace_id == "e2e-workspace-a"
                and resource.kind == "thread"
                and resource.payload.get("pilot_id") == thread.id
                for resource in ws_store.resources.values()
            )
        if not known:
            ws_store.add_resource(
                "e2e-workspace-a",
                "thread",
                title,
                owner_human_id="e2e-admin",
                visibility="workspace",
                payload={"pilot_id": thread.id},
            )
        return JSONResponse(
            content={
                "thread_id": thread.id,
                "shared_thread_id": binding.shared_thread_id,
                "channel_id": identity.channel_id,
            }
        )

    @app.post("/api/e2e/admit-owner-task", status_code=201)
    async def admit_owner_task(
        request: Request, payload: OwnerTaskRequest
    ) -> dict[str, str | None]:
        # Seed a real admission without starting execution so the cancellation
        # journey tests the pre-dispatch state on every host.
        _, principal, _ = await _boundary(request, write=True)
        row = await store.admit(
            principal,
            payload.request_id,
            operation="turn",
            payload={"thread_id": payload.thread_id, "message": payload.message},
        )
        return {"task_id": row.task_id, "state": row.state}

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

    @app.post("/api/e2e/seed-ide-session")
    async def seed_ide_session(request: Request) -> JSONResponse:
        # Test-only: create one real IDE session (real git worktree), write one
        # changed file and publish bounded output events through the production
        # fencing path. No turn or worker runs.
        await guard_owner_request(
            request, getattr(app.state, "owner_authenticator", None), csrf_token=None
        )
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - malformed body must fail closed.
            raise PilotError("invalid_request") from None
        if body is None:
            body = {}
        if not isinstance(body, dict) or set(body) - {"workspace_id", "output_events"}:
            raise PilotError("invalid_request")
        workspace_id = body.get("workspace_id", "default")
        if (
            not isinstance(workspace_id, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", workspace_id) is None
        ):
            raise PilotError("invalid_request")
        output_events = body.get("output_events", 0)
        if type(output_events) is not int or not 0 <= output_events <= 60:
            raise PilotError("invalid_request")
        service: IdeService = app.state.ide_service
        _ensure_ide_repository(ide_repository)
        scope = SessionScope(OWNER_ID, workspace_id)
        created, _replayed = service.create_session(
            scope,
            f"e2e-ide-{secrets.token_hex(8)}",
            repository_id="e2e-repository",
            profile_id="agency-coding",
        )
        row = created["session"]
        worktree = Path(row["worktree_ref"])
        changed = worktree / "app.py"
        changed.write_text("value = 2\n", encoding="utf-8")
        generation = int(row["generation"])
        published = 0
        for kind, payload in (
            ("output", {"text": "\u001b[31mE2E red output\u001b[0m\r\n"}),
            ("output", {"text": "\u001b]0;e2e-window\u0007plain output line\n"}),
            ("status", {"phase": "running", "exit_code": None}),
        ):
            seq = service.publish_output(
                row["id"], generation=generation, kind=kind, payload=payload
            )
            if seq is not None:
                published += 1
        for index in range(output_events):
            seq = service.publish_output(
                row["id"],
                generation=generation,
                kind="output",
                payload={"text": f"filler line {index + 1}\n"},
            )
            if seq is not None:
                published += 1
        return JSONResponse(
            {
                "session_id": row["id"],
                "workspace_id": workspace_id,
                "generation": generation,
                "file": "app.py",
                "events": published,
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
    app.state.e2e_journey = journey

    def journey_guard(request: Request) -> JSONResponse | None:
        if request.headers.get("authorization") != f"Bearer {OWNER_TOKEN}":
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return None

    @app.post("/api/pilot/e2e/capability-journey/start")
    async def capability_journey_start(request: Request) -> JSONResponse:
        denied = journey_guard(request)
        if denied is not None:
            return denied
        if journey.get("agents") is not None:
            return JSONResponse(journey["agents"])
        registry = orchestrator.skill_registry
        if registry is None:
            return JSONResponse({"detail": "skill_registry_unavailable"}, status_code=503)

        def publish(skill_id: str, version: str) -> str:
            registry.register(
                SkillSpec(
                    skill_id=skill_id,
                    version=version,
                    name=f"{skill_id} fixture",
                    description="Harmless governed capability fixture.",
                    inputs={},
                    outputs={},
                    permissions=(),
                    implementation="e2e.count",
                    provenance="approved manifest",
                    status=SkillStatus.DRAFT,
                )
            )
            registry.transition(skill_id, version, SkillStatus.TESTING, "e2e fixture")
            registry.transition(skill_id, version, SkillStatus.APPROVED, "e2e fixture")
            registry.publish(skill_id, version, "e2e fixture")
            return SkillCapabilityAdapter(registry).get(skill_id, version).content_digest

        digest = publish(_SKILL, _SKILL_VERSION)
        optional_digest = publish(_OPTIONAL_SKILL, _OPTIONAL_VERSION)
        registry.transition(
            _OPTIONAL_SKILL, _OPTIONAL_VERSION, SkillStatus.DEPRECATED, "e2e fixture"
        )
        registry.transition(_OPTIONAL_SKILL, _OPTIONAL_VERSION, SkillStatus.RETIRED, "e2e fixture")
        journey["digests"] = {"skill": digest, "optional": optional_digest}

        root = await orchestrator._task_manager.create_task(
            title="Butler a11y handoff",
            created_by=OWNER_ID,
            input={"description": "review accessibility", "agent_id": _CODING, "grants": {}},
        )
        frontend_task_id = _journey_child_id(root.task_id, _FRONTEND, _HANDOFF_SCOPE)
        leaf_binding = TaskBinding(
            task_id=_journey_child_id(frontend_task_id, _SUBAGENT, _LEAF_SCOPE),
            parent_task_id=frontend_task_id,
            deadline=utcnow() + timedelta(minutes=5),
            budget=2,
            scope="file:src/a.py",
        )
        coding_bp = _governed_blueprint(_CODING, Role.DOMAIN, None, digest, optional_digest)
        frontend_bp = _governed_blueprint(
            _FRONTEND, Role.SPECIALIZED, _CODING, digest, optional_digest
        )
        leaf_bp = _governed_blueprint(
            _SUBAGENT, Role.SUBAGENT, _FRONTEND, digest, optional_digest, leaf_binding
        )

        class _JourneyFactory:
            """Read-only blueprint source for the capability projection."""

            def get(self, blueprint_id: str, version: str) -> Blueprint:
                blueprint = {
                    _CODING: coding_bp,
                    _FRONTEND: frontend_bp,
                    _SUBAGENT: leaf_bp,
                }.get(blueprint_id)
                if blueprint is None or blueprint.version != version:
                    raise KeyError((blueprint_id, version))
                return blueprint

        orchestrator._factory = _JourneyFactory()
        _register_typed(
            orchestrator, _CODING, Role.DOMAIN, None, AgentFactory._typed_metadata(coding_bp)
        )
        _register_typed(
            orchestrator,
            _FRONTEND,
            Role.SPECIALIZED,
            _CODING,
            AgentFactory._typed_metadata(frontend_bp),
        )
        _register_typed(
            orchestrator,
            _SUBAGENT,
            Role.SUBAGENT,
            _FRONTEND,
            AgentFactory._typed_metadata(leaf_bp),
            leaf_binding,
        )
        journey["root_task_id"] = root.task_id
        journey["agents"] = {"coding": _CODING, "frontend": _FRONTEND, "subagent": _SUBAGENT}
        return JSONResponse(journey["agents"])

    @app.post("/api/pilot/e2e/capability-journey/evidence")
    async def capability_journey_evidence(request: Request) -> JSONResponse:
        denied = journey_guard(request)
        if denied is not None:
            return denied
        if journey.get("evidence") is not None:
            return JSONResponse(journey["evidence"])
        if not journey.get("agents"):
            return JSONResponse({"detail": "journey_not_started"}, status_code=409)
        body = await request.json()
        butler_task_id = body.get("butler_task_id") if isinstance(body, dict) else None
        if not isinstance(butler_task_id, str) or not butler_task_id:
            return JSONResponse({"detail": "invalid_butler_task"}, status_code=422)
        await orchestrator.start()
        if not orchestrator.has_dispatcher:
            await orchestrator.start_dispatcher()
        root = await orchestrator._task_manager.get_task(journey["root_task_id"])
        if root is None:
            return JSONResponse({"detail": "root_task_unavailable"}, status_code=409)
        try:
            frontend_task = await orchestrator.delegate_task(
                root.task_id,
                _FRONTEND,
                title="a11y",
                description="review accessibility with approved pin",
            )
            leaf_task = await orchestrator.delegate_task(
                frontend_task.task_id,
                _SUBAGENT,
                title="e2e count",
                description="count accessibility evidence",
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        if frontend_task.task_id != _journey_child_id(root.task_id, _FRONTEND, _HANDOFF_SCOPE):
            return JSONResponse({"detail": "handoff_child_mismatch"}, status_code=409)
        assignment = frontend_task.input.get("_capability_assignment")
        if not isinstance(assignment, dict):
            return JSONResponse({"detail": "assignment_not_persisted"}, status_code=409)
        result = orchestrator.execute_skill(
            _FRONTEND,
            _SKILL,
            _SKILL_VERSION,
            {"text": "accessibility"},
            task_id=frontend_task.task_id,
            assignment=assignment,
        )
        if not result.success:
            return JSONResponse({"detail": result.error or "skill_refused"}, status_code=409)
        leaf = orchestrator._identity_registry.get(_SUBAGENT)
        if leaf is None or leaf.task_binding is None:
            return JSONResponse({"detail": "subagent_unavailable"}, status_code=409)
        deadline = utcnow() + timedelta(seconds=2)
        leaf.task_binding = leaf.task_binding.model_copy(update={"deadline": deadline})
        journey["evidence"] = {
            "butler_task_id": butler_task_id,
            "parent_task_id": assignment["parent_task_id"],
            "frontend_task_id": frontend_task.task_id,
            "subagent_task_id": leaf_task.task_id,
            "assignment_digest": assignment["digest"],
            "manifest_digest": assignment["manifest_digest"],
            "executor_id": assignment["executor_id"],
            "operation_calls": len(operation_calls),
            "available_pins": [
                pin["skill_id"] + "@" + pin["version"] for pin in assignment["pins"]
            ],
            "unavailable_reason": assignment["unavailable"][0]["reason"],
            "expires_at": deadline.isoformat(),
        }
        return JSONResponse(journey["evidence"])

    @app.post("/api/pilot/e2e/capability-journey/expire")
    async def capability_journey_expire(request: Request) -> JSONResponse:
        denied = journey_guard(request)
        if denied is not None:
            return denied
        evidence = journey.get("evidence")
        if evidence is None:
            return JSONResponse({"detail": "journey_not_started"}, status_code=409)
        deadline = datetime.fromisoformat(evidence["expires_at"])
        await asyncio.sleep(max(0.0, (deadline - utcnow()).total_seconds()) + 0.1)
        before = len(await orchestrator._task_manager.list_tasks())
        try:
            await orchestrator.submit_task("e2e-post-expiry", "no work after lease", _SUBAGENT)
            refused, error = False, ""
        except ValueError as exc:
            refused, error = True, str(exc)
        after = len(await orchestrator._task_manager.list_tasks())
        return JSONResponse(
            {"refused": refused, "error": error, "tasks_before": before, "tasks_after": after}
        )

    @app.post("/api/pilot/e2e/skills/seed")
    async def e2e_skills_seed(request: Request) -> JSONResponse:
        """Test-only: register real skill versions for the Skills catalogue spec."""
        denied = journey_guard(request)
        if denied is not None:
            return denied
        if journey.get("skills_seeded") is not None:
            return JSONResponse({"skills": journey["skills_seeded"]})
        registry = orchestrator.skill_registry
        if registry is None:
            return JSONResponse({"detail": "skill_registry_unavailable"}, status_code=503)

        def register(
            skill_id: str,
            version: str,
            name: str,
            description: str,
            permissions: tuple[str, ...] = (),
        ) -> dict[str, Any]:
            registry.register(
                SkillSpec(
                    skill_id=skill_id,
                    version=version,
                    name=name,
                    description=description,
                    permissions=permissions,
                    implementation="e2e.count",
                    provenance="e2e seed manifest",
                    status=SkillStatus.DRAFT,
                )
            )
            return {
                "skill_id": skill_id,
                "version": version,
                "name": name,
                "description": description,
                "status": SkillStatus.DRAFT.value,
                "permissions": list(permissions),
            }

        long_name = (
            "Accessibility review with an extraordinarily long descriptive name that must wrap "
            "in the catalogue instead of hiding behind a hover tooltip"
        )
        long_description = (
            "Reviews one interface against the accessibility checklist and reports every "
            "finding with its evidence. "
        ) * 6
        seeded = [
            register("e2e-two-versions", "1.0.0", "Two versions one", "First registered version."),
            register("e2e-two-versions", "2.0.0", "Two versions two", "Second registered version."),
            register(
                "e2e-long-name",
                "1.0.0",
                long_name,
                long_description.strip(),
                ("filesystem.read", "network.egress"),
            ),
        ]
        # Real lifecycle writes: version one reaches PUBLISHED, version two
        # stops at APPROVED, so the catalogue has two versions of one ID in
        # different states. Publishing never means executable.
        registry.transition("e2e-two-versions", "1.0.0", SkillStatus.TESTING, "e2e seed")
        registry.transition("e2e-two-versions", "1.0.0", SkillStatus.APPROVED, "e2e seed")
        registry.publish("e2e-two-versions", "1.0.0", "e2e seed")
        registry.transition("e2e-two-versions", "2.0.0", SkillStatus.TESTING, "e2e seed")
        registry.transition("e2e-two-versions", "2.0.0", SkillStatus.APPROVED, "e2e seed")
        seeded[0]["status"] = SkillStatus.PUBLISHED.value
        seeded[1]["status"] = SkillStatus.APPROVED.value
        journey["skills_seeded"] = seeded
        return JSONResponse({"skills": seeded})

    @app.post("/api/pilot/e2e/agents/seed")
    async def e2e_agents_seed(request: Request) -> JSONResponse:
        """Test-only: register a 306-identity directory fixture.

        Exactly 306 real identities go into the kernel identity registry, with
        runtime records for all but one. The rows deliberately keep distinct
        states: one identity with no runtime record (Unknown), one with a stale
        heartbeat, one revoked, and a final agent whose name and capability are
        searchable from the far end of the list. Nothing here is a mock: the
        directory reads the same registries the production observe endpoint
        reads.
        """
        denied = journey_guard(request)
        if denied is not None:
            return denied
        if journey.get("agents_seeded") is not None:
            return JSONResponse(journey["agents_seeded"])
        identity = orchestrator._identity_registry
        runtime = orchestrator._runtime_registry
        now = datetime.now(UTC)
        capability_names = ("e2e-inspect", "e2e-plan", "e2e-review")
        statuses = (AgentStatus.IDLE, AgentStatus.BUSY, AgentStatus.OFFLINE)
        seeded = 0
        for index in range(302):
            agent = Agent(
                id=f"e2e-dir-{index:04d}",
                name=f"E2E Directory {index:04d}",
                domain=("research", "engineering", "operations")[index % 3],
                trust_level=TrustLevel.TRUSTED if index % 5 else TrustLevel.UNKNOWN,
                capabilities=[
                    Capability(
                        name=capability_names[index % len(capability_names)],
                        max_level=ActionClass.L0_OBSERVATION,
                    )
                ],
            )
            identity.register(agent)
            record = runtime.register(agent)
            record.status = statuses[index % len(statuses)]
            if index % 4 == 0:
                # Fresh runtime record, stale heartbeat: a stale snapshot.
                record.last_heartbeat = now - timedelta(minutes=10)
            seeded += 1

        unknown = Agent(
            id="e2e-dir-unknown",
            name="E2E Directory Unknown",
            domain="research",
        )
        identity.register(unknown)
        seeded += 1

        stale = Agent(id="e2e-dir-stale", name="E2E Directory Stale", domain="engineering")
        identity.register(stale)
        stale_record = runtime.register(stale)
        stale_record.last_heartbeat = now - timedelta(minutes=10)
        seeded += 1

        revoked = Agent(id="e2e-dir-revoked", name="E2E Directory Revoked", domain="operations")
        identity.register(revoked)
        runtime.register(revoked)
        identity.revoke(revoked.id)
        seeded += 1

        last = Agent(
            id="e2e-dir-last",
            name="Zeta Final Directory Agent",
            domain="research",
            capabilities=[
                Capability(name="e2e-unique-capability", max_level=ActionClass.L0_OBSERVATION)
            ],
        )
        identity.register(last)
        runtime.register(last)
        seeded += 1

        payload = {
            "seeded": seeded,
            "unknown": unknown.id,
            "stale": stale.id,
            "revoked": revoked.id,
            "last": last.id,
        }
        journey["agents_seeded"] = payload
        return JSONResponse(payload)

    @app.post("/api/e2e/seed-forge-evidence")
    async def seed_forge_evidence(request: Request) -> JSONResponse:
        """Publish synthetic Forge receipts through the production stores.

        Test-only, like seed-repository-map: it writes a real pipeline report and
        a real external-agent report, then binds them to an existing claimed job
        exactly as a completed worker would. No gate, verdict, state or approval
        changes, and no external model runs. Deterministic IDs make repeated
        seeding of the same job idempotent by readback.
        """
        await guard_owner_request(
            request, getattr(app.state, "owner_authenticator", None), csrf_token=None
        )
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - malformed body must fail closed.
            raise PilotError("invalid_request") from None
        if not isinstance(body, dict) or set(body) != {"job_id"}:
            raise PilotError("invalid_request")
        job_id = body["job_id"]
        if not isinstance(job_id, str) or _JOB_ID_RE.fullmatch(job_id) is None:
            raise PilotError("invalid_request")
        gateway = app.state.forge_gateway
        if gateway is None:
            raise PilotError("disabled")
        try:
            job = gateway.raw_job(job_id)
        except Exception:  # noqa: BLE001 - unknown job is a 404, not a traceback.
            raise PilotError("not_found") from None

        suffix = job_id[:24]
        now = datetime.now(UTC)
        root = str(repository)
        candidate_sha = hashlib.sha256(f"e2e-evidence-candidate:{job_id}".encode()).hexdigest()
        inspection_id = f"e2e-inspection-{suffix}"
        security_id = f"e2e-security-{suffix}"
        agent_run_id = f"e2e-agent-run-{suffix}"
        pipeline_id = f"e2e-pipeline-{suffix}"

        inspection = InspectionReport(
            report_id=inspection_id, created_at=now, root=root, gate="PASS"
        )
        security = SecurityReport(
            report_id=security_id,
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        )
        agent_run = ExternalAgentReport(
            report_id=agent_run_id,
            created_at=now,
            worktree_path=root,
            branch="e2e-evidence",
            inspection=inspection,
            security=security,
            gate="PASS",
            role="striker",
            route="standard",
        )
        # tests/review stay absent: the pipeline then reports them as not_run,
        # which the Evidence page must show as "Not run", never a pass.
        pipeline = ForgePipelineReport(
            report_id=pipeline_id,
            created_at=now,
            root=root,
            gate="PASS",
            inspection=inspection,
            security=security,
            tests=None,
            review=None,
        )
        database = directory / "forge_jobs.db"
        external_store = ExternalAgentStore(database)
        try:
            if external_store.load(agent_run_id) is None:
                external_store.save(agent_run)
        finally:
            external_store.close()
        pipeline_store = ForgePipelineStore(database)
        try:
            if pipeline_store.load(pipeline_id) is None:
                pipeline_store.save(pipeline)
        finally:
            pipeline_store.close()

        # Bind the records to the job exactly as the worker would record them.
        # This is test glue over the ops connection; state and lease are kept.
        updated = job.model_copy(
            update={"report_id": agent_run_id, "artifact_sha256": candidate_sha}
        )
        with gateway._ops._transaction() as conn:
            conn.execute(
                "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
                (updated.model_dump_json(), job_id),
            )
        return JSONResponse(
            content={
                "job_id": job_id,
                "pipeline_evidence_id": pipeline_id,
                "check_evidence_id": inspection_id,
                "agent_run_evidence_id": agent_run_id,
                "candidate_sha": candidate_sha,
            }
        )

    return app


__all__ = ["OWNER_ID", "OWNER_TOKEN", "SUBJECT_ID", "create_e2e_app"]

"""Cross-process governed-seeding parity (fin-execfix).

Live bug: Butler seeds factory-issued UUID agents into its orchestrator
kernel registry and routes turns to them, but the shared task queue is
claimed by the API-server process dispatcher, whose lifespan never seeded
the governed factory DB -- so dispatch validation refused every such task
with "assignment executor unavailable".

(a) orch A (fresh registries) builds real assignment facts for its factory
    research agent; orch B (fresh registries, shared task store + same
    factory.db) validates them after seeding via the API helper path.
(b) API lifespan seeds factory agents into the unified kernel registry.
(c) Butler lifespan bootstraps manifest agents into its kernel registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager
from agency.orchestrator import AgencyOrchestrator


def _orchestrator(
    tmp_path: Path, label: str, task_db: Path
) -> tuple[AgencyOrchestrator, TaskStore]:
    store = TaskStore(str(task_db))
    orch = AgencyOrchestrator(
        task_manager=TaskManager(store),
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / f"{label}-skills.db"),
        audit_db_path=":memory:",
        evidence_db_path=":memory:",
    )
    return orch, store


def _close_orch(orch: AgencyOrchestrator) -> None:
    if orch._skill_registry is not None:
        orch._skill_registry.close()


@pytest.mark.asyncio
async def test_cross_process_factory_assignment_validates_after_api_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.api.server import _seed_governed_defaults

    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "parity-governor")
    task_db = tmp_path / "tasks.db"

    orch_a, store_a = _orchestrator(tmp_path, "a", task_db)
    orch_b, store_b = _orchestrator(tmp_path, "b", task_db)
    try:
        await store_a.initialize()
        await store_b.initialize()

        # Orch A simulates the Butler process: factory seeded into its kernel.
        issued_a = _seed_governed_defaults(orch_a._identity_registry, orch_a._runtime_registry)
        research_a = issued_a["research"]
        assignment = orch_a._resolve_assignment(research_a, scope="research the parity bug")
        assert assignment is not None
        assert assignment["executor_id"] == research_a.id

        task_b = await orch_b._task_manager.create_task(
            title="parity check",
            created_by=research_a.id,
            input={
                "description": "research the parity bug",
                "agent_id": research_a.id,
                "_capability_assignment": assignment,
            },
        )

        # Reproduction: B has not seeded yet, so dispatch must refuse.
        assert await orch_b._validate_assignment_at_dispatch(task_b) == (
            "assignment executor unavailable"
        )

        # Orch B simulates the API process: NEW api-lifespan helper path,
        # same factory.db/prompts.db files, fresh registries.
        issued_b = _seed_governed_defaults(orch_b._identity_registry, orch_b._runtime_registry)
        assert issued_b["research"].id == research_a.id

        result = await orch_b._validate_assignment_at_dispatch(task_b)
        assert result != "assignment executor unavailable"
        assert result is None
    finally:
        await store_a.close()
        await store_b.close()
        _close_orch(orch_a)
        _close_orch(orch_b)


@pytest.fixture
async def _isolated_lattice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from agency.lattice import factory as lattice_factory
    from agency.lattice.models import LatticeConfig

    await lattice_factory.reset_lattice()
    config = LatticeConfig(sqlite_path=str(tmp_path / "lattice.db"))
    monkeypatch.setattr(lattice_factory, "get_config", lambda: config)
    import agency.orchestrator as orchestrator_module

    monkeypatch.setattr(orchestrator_module, "_DEFAULT_MEMORY_DB", ":memory:")
    yield
    await lattice_factory.reset_lattice()


@pytest.mark.asyncio
async def test_api_lifespan_seeds_governed_factory_agents_into_kernel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolated_lattice: Any
) -> None:
    from agency.api import server as server_module
    from agency.factory.default_agents import default_agent_blueprint_id
    from agency.factory.service import AgentFactory

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_MEMORY_DB", ":memory:")
    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(tmp_path / "skills.db"))
    monkeypatch.setenv("AGENCY_WORKFLOWS_DB", str(tmp_path / "workflows.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "parity-governor")
    monkeypatch.delenv("AGENCY_AGENT_REQUEST_DOMAINS", raising=False)

    app = server_module.create_app()
    async with server_module.lifespan(app):
        # Single registry per process: state registries ARE the orchestrator's.
        assert app.state.agent_registry is app.state.orchestrator._identity_registry
        assert app.state.runtime_registry is app.state.orchestrator._runtime_registry

        research = next(
            (
                a
                for a in app.state.agent_registry.list_agents()
                if a.domain == "research" and a.metadata.get("factory") == "agent-factory-v1"
            ),
            None,
        )
        assert research is not None

        factory = AgentFactory(
            str(tmp_path / "factory.db"),
            authorizer=lambda _actor, _permission: True,
        )
        try:
            bp = factory.get(default_agent_blueprint_id("research"), "1.0.0")
            assert bp.runtime_agent_id == research.id
        finally:
            factory.close()


@pytest.mark.asyncio
async def test_butler_lifespan_bootstraps_manifest_agents_into_kernel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.butler.server import create_app, lifespan

    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "butler-governor")

    app = create_app()
    app.state.orchestrator = AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "orch-skills.db"),
    )
    async with lifespan(app):
        kernel = app.state.orchestrator._identity_registry
        # Manifest (legacy canonical) agent present in the kernel Butler's
        # dispatcher validates against -- not only in the router.
        assert kernel.get("coding-agent") is not None
        # A true manifest DOMAIN agent (not only the coding canonical, which
        # bootstrap_coding_agent registers): proves bootstrap_agents ran.
        assert kernel.get("academic-department") is not None
        # Factory seeding still present (no regression from bootstrap order).
        assert any(
            a.domain == "research" and a.metadata.get("factory") == "agent-factory-v1"
            for a in kernel.list_agents()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("utilities_env", "expect_utilities"), [("1", True), ("0", False)])
async def test_api_and_butler_lifespans_agree_on_tools_and_claim_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _isolated_lattice: Any,
    utilities_env: str,
    expect_utilities: bool,
) -> None:
    """Both real lifespans on one factory/task/prompt store: same tools, one claim."""
    from agency.api import server as api_module
    from agency.butler import server as butler_module
    from agency.orchestrator import AgencyOrchestrator, service_tool_config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_MEMORY_DB", ":memory:")
    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(tmp_path / "skills.db"))
    monkeypatch.setenv("AGENCY_WORKFLOWS_DB", str(tmp_path / "workflows.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "parity-governor")
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_DOMAINS", "research")
    monkeypatch.setenv("AGENCY_TOOLS_ENABLE_UTILITIES", utilities_env)
    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "echo")  # offline: no live provider call
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", raising=False)

    executions: list[tuple[int, str]] = []
    original_execute = AgencyOrchestrator.execute_task

    async def recording(self, *args, **kwargs):
        claimed = args[0] if args else kwargs["task_id"]
        # The dispatcher hands the claimed Task object, not the id string.
        executions.append((id(self), getattr(claimed, "task_id", claimed)))
        return await original_execute(self, *args, **kwargs)

    monkeypatch.setattr(AgencyOrchestrator, "execute_task", recording)

    api_app = api_module.create_app()
    butler_app = butler_module.create_app()
    butler_app.state.orchestrator = AgencyOrchestrator(
        config=service_tool_config(),
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "butler-skills.db"),
    )
    async with api_module.lifespan(api_app), butler_module.lifespan(butler_app):
        api_orch = api_app.state.orchestrator
        butler_orch = butler_app.state.orchestrator
        butler_orch._build_tool_layer()  # idempotent; the API one started already
        research = next(
            a
            for a in api_app.state.agent_registry.list_agents()
            if a.domain == "research" and a.metadata.get("factory") == "agent-factory-v1"
        )
        api_tools = api_orch._tool_context(research.id, "parity").metadata["allowed_tools"]
        butler_tools = butler_orch._tool_context(research.id, "parity").metadata["allowed_tools"]
        assert api_tools is not None
        assert api_tools == butler_tools
        assert {"memory_query", "memory_write"} <= api_tools
        api_specs = {s.name for s in api_orch._tool_registry.list_specs(api_tools)}
        butler_specs = {s.name for s in butler_orch._tool_registry.list_specs(butler_tools)}
        assert api_specs == butler_specs
        assert ("calculator" in api_specs) is expect_utilities
        assert ("utc_time" in api_specs) is expect_utilities

        task = await api_orch.submit_task(
            "Parity claim", "execute exactly once", agent_id=research.id
        )
        final = await api_orch.wait_task_result(task.task_id, timeout=120)
        assert final.status.value in {"completed", "failed"}
        claimants = [owner for owner, task_id in executions if task_id == task.task_id]
        assert len(claimants) == 1
        assert claimants[0] in {id(api_orch), id(butler_orch)}

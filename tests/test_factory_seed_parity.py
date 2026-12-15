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

"""Capability index is projected once at API startup from native registries."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

import agency.api.server as server_module
from agency.capability.contract import CapabilityRef, CapabilityType
from agency.capability.index import CapabilityIndex, CapabilityQuery, build_capability_index
from agency.factory.prompts import PromptKind, PromptRegistry, PromptSpec, PromptStatus
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus
from agency.tools.builtin.utc_time import UtcTimeTool
from agency.tools.registry import ToolRegistry


def _skill_spec() -> SkillSpec:
    return SkillSpec(
        skill_id="summarize-docs",
        version="1.0.0",
        name="Summarize Docs",
        description="Summarize a document deterministically",
        permissions=(),
        implementation="documentation-only",
        provenance="test",
        status=SkillStatus.PUBLISHED,
    )


def _prompt_spec() -> PromptSpec:
    return PromptSpec(
        prompt_id="tone-guide",
        version="1.0.0",
        name="Tone Guide",
        description="Style and tone guide",
        domain="general",
        kind=PromptKind.BASE,
        body="Be clear.",
        provenance="builtin:test",
        status=PromptStatus.PUBLISHED,
    )


def _seed_skill(skills: SkillRegistry) -> None:
    skills.register(replace(_skill_spec(), status=SkillStatus.DRAFT))
    skills.transition("summarize-docs", "1.0.0", SkillStatus.TESTING, evidence="test")
    skills.transition("summarize-docs", "1.0.0", SkillStatus.APPROVED, evidence="test")
    skills.publish("summarize-docs", "1.0.0", evidence="test")


def _registries() -> tuple[SkillRegistry, PromptRegistry, ToolRegistry]:
    skills = SkillRegistry(":memory:")
    _seed_skill(skills)
    prompts = PromptRegistry(":memory:")
    prompts.seed_builtin(_prompt_spec(), evidence="test")
    tools = ToolRegistry()
    tools.register(UtcTimeTool())
    return skills, prompts, tools


@pytest.fixture
async def _isolated_lattice(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from agency.lattice import factory as lattice_factory
    from agency.lattice.models import LatticeConfig

    await lattice_factory.reset_lattice()
    config = LatticeConfig(sqlite_path=str(tmp_path / "lattice.db"))
    monkeypatch.setattr(lattice_factory, "get_config", lambda: config)
    import agency.orchestrator as orchestrator_module

    monkeypatch.setattr(orchestrator_module, "_DEFAULT_MEMORY_DB", ":memory:")
    yield
    await lattice_factory.reset_lattice()


def test_build_capability_index_projects_all_three_registries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skills, prompts, tools = _registries()
    builds = 0
    original = CapabilityIndex.rebuild

    def counted(self: CapabilityIndex) -> Any:
        nonlocal builds
        builds += 1
        return original(self)

    monkeypatch.setattr(CapabilityIndex, "rebuild", counted)

    index = build_capability_index(skills=skills, prompts=prompts, tools=tools)

    assert builds == 1
    assert len(index) == 3
    assert index.get(CapabilityRef(CapabilityType.SKILL, "summarize-docs", "1.0.0")) is not None
    assert index.get(CapabilityRef(CapabilityType.PROMPT, "tone-guide", "1.0.0")) is not None
    assert index.get(CapabilityRef(CapabilityType.TOOL_ADAPTER, "utc_time", "1.0.0")) is not None
    by_type = index.search(CapabilityQuery(include_unverified=True, limit=50))
    assert {hit.contract.ref.capability_type for hit in by_type} == {
        CapabilityType.SKILL,
        CapabilityType.PROMPT,
        CapabilityType.TOOL_ADAPTER,
    }


def test_build_capability_index_passes_ttl_through() -> None:
    skills, prompts, tools = _registries()
    index = build_capability_index(skills=skills, prompts=prompts, tools=tools, ttl_s=7)
    assert index.ttl_s == 7


def test_build_capability_index_propagates_registry_failure() -> None:
    skills, prompts, _ = _registries()

    class BrokenTools:
        def list_specs(self) -> list[Any]:
            raise RuntimeError("tool registry unavailable")

    with pytest.raises(RuntimeError, match="tool registry unavailable"):
        build_capability_index(skills=skills, prompts=prompts, tools=BrokenTools())


async def test_api_lifespan_stores_capability_index(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    _isolated_lattice: Any,  # type: ignore[no-untyped-def]
) -> None:
    skills_path = tmp_path / "skills.db"
    skills = SkillRegistry(str(skills_path))
    _seed_skill(skills)
    skills.close()
    prompts_path = tmp_path / "prompts.db"
    prompts = PromptRegistry(str(prompts_path))
    prompts.seed_builtin(_prompt_spec(), evidence="test")
    prompts.close()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_MEMORY_DB", ":memory:")
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(skills_path))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(prompts_path))
    monkeypatch.delenv("AGENCY_AGENT_REQUEST_DOMAINS", raising=False)

    app = server_module.create_app()
    async with server_module.lifespan(app):
        manager = app.state.capability_manager
        assert manager.skills is app.state.orchestrator._skill_registry
        assert manager.tools is app.state.orchestrator._tool_registry
        assert manager.workflows is app.state.workflow_registry
        index = app.state.capability_index
        assert isinstance(index, CapabilityIndex)
        assert index.get(CapabilityRef(CapabilityType.SKILL, "summarize-docs", "1.0.0")) is not None
        assert index.get(CapabilityRef(CapabilityType.PROMPT, "tone-guide", "1.0.0")) is not None
        tool_hits = index.search(
            CapabilityQuery(capability_type=CapabilityType.TOOL_ADAPTER, include_unverified=True)
        )
        assert tool_hits
    assert app.state.capability_index is None


async def test_api_lifespan_fails_closed_when_capability_index_fails(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    _isolated_lattice: Any,  # type: ignore[no-untyped-def]
) -> None:
    def broken(**kwargs: Any) -> CapabilityIndex:
        raise RuntimeError("construction failed")

    monkeypatch.setattr("agency.capability.manager.build_capability_index", broken)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_MEMORY_DB", ":memory:")
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(tmp_path / "skills.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.delenv("AGENCY_AGENT_REQUEST_DOMAINS", raising=False)

    app = server_module.create_app()
    async with server_module.lifespan(app):
        assert app.state.capability_index is None
        assert app.state.task_manager is not None
    assert app.state.capability_index is None


async def test_api_lifespan_constructs_workflow_registry(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    _isolated_lattice: Any,  # type: ignore[no-untyped-def]
) -> None:
    from agency.workflows.registry import WorkflowRegistry

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_MEMORY_DB", ":memory:")
    monkeypatch.setenv("AGENCY_WORKFLOWS_DB", str(tmp_path / "workflows.db"))
    monkeypatch.delenv("AGENCY_AGENT_REQUEST_DOMAINS", raising=False)

    app = server_module.create_app()
    async with server_module.lifespan(app):
        assert isinstance(app.state.workflow_registry, WorkflowRegistry)
        assert app.state.workflow_registry.db_path == str(tmp_path / "workflows.db")
    assert app.state.workflow_registry is None

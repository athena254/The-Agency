"""Orchestrator skill execution uses explicit blueprint pins and host grants."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agency.capability.adapters import SkillCapabilityAdapter
from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType
from agency.factory.skill_profile import ResolvedSkillPin
from agency.kernel.identity import Agent, Role
from agency.orchestrator import AgencyOrchestrator
from agency.skills.executor import OperationRegistry
from agency.skills.registry import SkillSpec, SkillStatus
from agency.tools.base import ToolContext


def _published_skill(orch: AgencyOrchestrator, *, permissions: tuple[str, ...] = ()) -> None:
    assert orch.skill_registry is not None
    orch.skill_registry.register(
        SkillSpec(
            skill_id="text-count",
            version="1.2.3",
            name="Text count",
            description="Count provided text.",
            permissions=permissions,
            implementation="text.count",
            provenance="test fixture",
            status=SkillStatus.DRAFT,
        )
    )
    registry = orch.skill_registry
    registry.transition("text-count", "1.2.3", SkillStatus.TESTING)
    registry.transition("text-count", "1.2.3", SkillStatus.APPROVED, "review evidence")
    registry.publish("text-count", "1.2.3", "publication evidence")


def _pinned_agent(*, skill_refs: tuple[tuple[str, str], ...] = (("text-count", "1.2.3"),)) -> Agent:
    return Agent(
        id="factory-agent-1",
        name="Factory agent",
        metadata={
            "factory": "agent-factory-v1",
            "skill_refs": [list(ref) for ref in skill_refs],
        },
    )


# --------------------------------------------------------------------------- #
# Task 3 fixtures: an approved manifest with exact, call-time-checked pins.
# --------------------------------------------------------------------------- #


def _publish_governed_skill(
    orch: AgencyOrchestrator,
    *,
    skill_id: str = "text-count",
    version: str = "1.2.3",
    permissions: tuple[str, ...] = (),
    implementation: str = "text.count",
) -> str:
    """Publish one native skill and return its live content digest."""
    assert orch.skill_registry is not None
    registry = orch.skill_registry
    registry.register(
        SkillSpec(
            skill_id=skill_id,
            version=version,
            name=f"{skill_id} name",
            description=f"Governed {skill_id} fixture.",
            permissions=permissions,
            implementation=implementation,
            provenance="task3 fixture",
            status=SkillStatus.DRAFT,
        )
    )
    registry.transition(skill_id, version, SkillStatus.TESTING)
    registry.transition(skill_id, version, SkillStatus.APPROVED, "review evidence")
    registry.publish(skill_id, version, "publication evidence")
    return SkillCapabilityAdapter(registry).get(skill_id, version).content_digest


def _pin(
    skill_id: str,
    version: str,
    digest: str,
    *,
    form: str = "executable",
    required: bool = True,
    permissions: tuple[str, ...] = (),
    profile_ref: str = "gov-profile@1.0.0",
) -> dict[str, object]:
    """Build one approved pin in the Phase 4 persisted-pin shape."""
    return ResolvedSkillPin(
        skill_id=skill_id,
        version=version,
        digest=digest,
        required=required,
        form=form,
        eligible_roles=(),
        min_scope="",
        permissions=permissions,
        native_status="PUBLISHED",
        available=True,
        graph_digest=digest,
        profile_ref=profile_ref,
        approver="human-approver",
        provenance="approved manifest",
    ).to_dict()


def _governed_agent(
    orch: AgencyOrchestrator,
    pins: list[dict[str, object]],
    *,
    permissions: tuple[str, ...] = (),
    grants: dict[str, bool] | None = None,
    agent_id: str = "factory-agent-1",
    role: Role = Role.UNCLASSIFIED,
    domain: str = "research",
    parent_id: str | None = None,
    binding: object = None,
) -> Agent:
    """Register a factory-issued identity with a digest-bound manifest."""
    manifest = CapabilityManifest(
        1,
        "gov-profile@1.0.0",
        role.value,
        domain,
        (),
        tuple(
            CapabilityRef(
                CapabilityType.SKILL,
                str(pin["skill_id"]),
                str(pin["version"]),
                digest=str(pin["digest"]),
            )
            for pin in pins
        ),
        tuple(str(pin["graph_digest"]) for pin in pins),
        permissions,
    )
    agent = Agent(
        id=agent_id,
        name=f"Governed {agent_id}",
        domain=domain,
        role=role,
        owner_id="owner-1",
        parent_id=parent_id,
        task_binding=binding,  # type: ignore[arg-type]
        metadata={
            "factory": "agent-factory-v1",
            "skill_refs": [[pin["skill_id"], pin["version"]] for pin in pins],
            "skills": pins,
            "grants": dict(grants or {}),
            "capability_manifest": manifest.to_dict(),
            "skill_profile": {
                "profile_id": "gov-profile",
                "version": "1.0.0",
                "profile_digest": "sha256:" + "1" * 64,
            },
        },
    )
    orch._identity_registry.register(agent)
    return agent


def _capture_skill_call(
    orch: AgencyOrchestrator,
    args: dict[str, object],
    *,
    results: list[object] | None = None,
    prompts: list[str] | None = None,
):
    """Run one tool-loop turn that invokes agency_skill exactly once."""

    async def run_tool(*, task, system_prompt, ctx, **_kwargs):
        if prompts is not None:
            prompts.append(system_prompt)
        outcome = await orch._tool_registry.call("agency_skill", args, ctx)  # type: ignore[union-attr]
        if results is not None:
            results.append(outcome)
        step = SimpleNamespace(
            tool="agency_skill",
            args=args,
            ok=outcome.ok,
            evidence={"skill_id": args["skill_id"], "version": args["version"]},
        )
        return SimpleNamespace(status="completed", steps=[step], final_answer="done", llm_calls=1)

    return run_tool


def test_orchestrator_executes_only_explicitly_pinned_published_skill(tmp_path) -> None:
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: {"count": len(payload["text"])})
    orch = AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    try:
        _published_skill(orch)
        agent = _pinned_agent()
        orch._identity_registry.register(agent)

        result = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "hello"})

        assert result.success is True
        assert result.skill_id == "text-count"
        assert result.version == "1.2.3"
        assert result.output == {"count": 5}
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


def test_orchestrator_refuses_unpinned_skill_without_running_operation(tmp_path) -> None:
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload))
    orch = AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    try:
        _published_skill(orch)
        agent = _pinned_agent(skill_refs=())
        orch._identity_registry.register(agent)

        result = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "x"})

        assert result.success is False
        assert result.error == "skill is not pinned to this agent"
        assert calls == []
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


def test_orchestrator_uses_trusted_authorizer_for_skill_permissions(tmp_path) -> None:
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload))
    orch = AgencyOrchestrator(
        config={
            "skill_authorizer": lambda actor, permission: False,
            "skill_allowed_permissions": {"text.read"},
        },
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    try:
        _published_skill(orch, permissions=("text.read",))
        agent = _pinned_agent()
        orch._identity_registry.register(agent)

        result = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "x"})

        assert result.success is False
        assert result.error == "permission denied"
        assert calls == []
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


def test_orchestrator_fails_closed_without_skill_authorizer(tmp_path) -> None:
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload))
    orch = AgencyOrchestrator(
        config={"skill_allowed_permissions": {"text.read"}},
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    try:
        _published_skill(orch, permissions=("text.read",))
        agent = _pinned_agent()
        orch._identity_registry.register(agent)

        result = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "x"})

        assert result.success is False
        assert result.error == "permission denied"
        assert calls == []
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_ordinary_agent_tool_loop_can_invoke_only_pinned_skill(tmp_path) -> None:
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    await orch.start()
    try:
        _published_skill(orch)
        agent = _pinned_agent()
        orch._identity_registry.register(agent)
        assert orch._tool_registry is not None

        result = await orch._tool_registry.call(
            "agency_skill",
            {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}},
            ToolContext(agent_id=agent.id, task_id="task-1"),
        )

        assert result.ok is True
        assert result.output == {"count": 5}
        assert calls == [{"text": "hello"}]
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_successful_skill_use_proposes_successor_without_mutating_published_version(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: {"count": len(payload["text"])})
    orch = AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    await orch.start()
    try:
        _published_skill(orch)
        agent = _pinned_agent()
        orch._identity_registry.register(agent)
        assert orch._tool_registry is not None
        assert orch._tool_driver is not None

        async def run_tool(*, ctx, **_kwargs):
            outcome = await orch._tool_registry.call(
                "agency_skill",
                {
                    "skill_id": "text-count",
                    "version": "1.2.3",
                    "inputs": {"text": "hello"},
                },
                ctx,
            )
            step = SimpleNamespace(
                tool="agency_skill",
                args={
                    "skill_id": "text-count",
                    "version": "1.2.3",
                    "inputs": {"text": "hello"},
                },
                ok=outcome.ok,
                evidence=outcome.evidence,
            )
            return SimpleNamespace(
                status="completed",
                steps=[step],
                final_answer="Counted five characters.",
                llm_calls=1,
            )

        monkeypatch.setattr(orch._tool_driver, "run", AsyncMock(side_effect=run_tool))
        task = await orch.submit_task("Count text", "Count hello", agent.id)

        await orch.execute_task(task.task_id)

        assert orch.skill_registry is not None
        versions = orch.skill_registry.list_versions("text-count")
        assert [(spec.version, spec.status) for spec in versions] == [
            ("1.2.3", SkillStatus.PUBLISHED),
            ("1.2.4", SkillStatus.DRAFT),
        ]
        assert "Count hello" in versions[-1].description
    finally:
        await orch.stop()
        if orch.skill_registry is not None:
            orch.skill_registry.close()


@pytest.mark.asyncio
async def test_instruction_pin_is_scoped_context_and_not_callable(tmp_path, monkeypatch) -> None:
    """An instruction-only pin is prompt context; no operation may be offered."""
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = AgencyOrchestrator(
        config={"skill_authorizer": lambda _actor, _permission: True},
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    await orch.start()
    try:
        digest = _publish_governed_skill(orch)
        agent = _governed_agent(orch, [_pin("text-count", "1.2.3", digest, form="instructions")])
        results: list[object] = []
        prompts: list[str] = []
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver,
            "run",
            AsyncMock(
                side_effect=_capture_skill_call(orch, args, results=results, prompts=prompts)
            ),
        )

        task = await orch.submit_task("Count", "Count hello", agent.id)
        result = await orch.execute_task(task.task_id)

        assert calls == []
        assert len(results) == 1
        assert results[0].ok is False  # type: ignore[union-attr]
        assert "form_not_executable" in (results[0].error or "")  # type: ignore[union-attr]
        assert any(
            "text-count@1.2.3" in prompt and "instruction-only" in prompt for prompt in prompts
        ), prompts
        assert result.status.value == "completed"
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_executable_pin_requires_grant_on_parent_task(tmp_path, monkeypatch) -> None:
    """Identity grants alone are insufficient: the parent task must carry them."""
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = AgencyOrchestrator(
        config={
            "skill_authorizer": lambda _actor, _permission: True,
            "skill_allowed_permissions": {"text.write"},
        },
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    await orch.start()
    await orch.start_dispatcher()
    try:
        digest = _publish_governed_skill(orch, permissions=("text.write",))
        agent = _governed_agent(
            orch,
            [_pin("text-count", "1.2.3", digest, permissions=("text.write",))],
            permissions=("text.write",),
            grants={"text.write": True},
        )
        results: list[object] = []
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver,
            "run",
            AsyncMock(side_effect=_capture_skill_call(orch, args, results=results)),
        )
        parent = await orch.submit_task("parent", "parent work", agent.id)
        # The intake stamps task grants server-side; none were granted here.
        parent.input["grants"] = {}

        child = await orch.delegate_task(parent.task_id, agent.id, description="write once")

        assert calls == []
        assert results and results[0].ok is False  # type: ignore[union-attr]
        assert "permission_denied" in (results[0].error or "")  # type: ignore[union-attr]
        assert child.parent_id == parent.task_id
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_skill_revoked_after_assignment_refuses_dispatch(tmp_path, monkeypatch) -> None:
    """A live revocation between assignment and dispatch produces zero calls."""
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = AgencyOrchestrator(
        config={"skill_authorizer": lambda _actor, _permission: True},
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    await orch.start()
    try:
        digest = _publish_governed_skill(orch)
        agent = _governed_agent(orch, [_pin("text-count", "1.2.3", digest)])
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver, "run", AsyncMock(side_effect=_capture_skill_call(orch, args))
        )
        task = await orch.submit_task("Count", "Count hello", agent.id)

        assert orch.skill_registry is not None
        orch.skill_registry.transition("text-count", "1.2.3", SkillStatus.DEPRECATED)
        orch.skill_registry.transition("text-count", "1.2.3", SkillStatus.RETIRED)

        result = await orch.execute_task(task.task_id)
        stored = await orch.get_task(task.task_id)

        assert result.status.value == "failed"
        assert calls == []
        assert "skill_retired" in (stored.error or "")
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()

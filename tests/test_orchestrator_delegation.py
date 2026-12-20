"""Agent-to-agent delegation: delegate_task + the delegate_task tool."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agency.consensus.fencing import FencingStateStore
from agency.consensus.fencing_commit import GrantFencingCommit
from agency.kernel.identity import Agent, IdentitySource, Role, TaskBinding, utcnow
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator
from agency.skills.executor import OperationRegistry
from agency.skills.registry import SkillStatus
from tests.test_orchestrator_skills import (
    _capture_skill_call,
    _governed_agent,
    _pin,
    _publish_governed_skill,
)


def _orchestrator() -> AgencyOrchestrator:
    return AgencyOrchestrator(
        config={"max_delegation_depth": 1},
        memory_db_path=":memory:",
        skill_db_path=":memory:",
    )


@pytest.mark.asyncio
async def test_delegate_task_executes_child_on_target_agent() -> None:
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        worker = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "parent work"}
        )
        child = await orch.delegate_task(
            parent.task_id,
            worker.id,
            title="child",
            description="Summarise the Agency architecture in one paragraph.",
        )
        assert child.status is TaskStatus.COMPLETED
        assert child.parent_id == parent.task_id
        assert child.created_by == worker.id
        assert child.output.get("summary")
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_delegate_task_rejects_unknown_target() -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        agent = await orch.register_agent("coordinator", "general", ["inspect"])
        parent = await orch._task_manager.create_task(
            title="parent", created_by=agent.id, input={"description": "work"}
        )
        with pytest.raises(ValueError, match="unknown or revoked target agent"):
            await orch.delegate_task(parent.task_id, "ghost-agent", description="work")
        with pytest.raises(ValueError, match="unknown parent task"):
            await orch.delegate_task("no-such-parent", agent.id, description="work")
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_delegation_depth_guard() -> None:
    orch = _orchestrator()  # max_delegation_depth=1
    await orch.start()
    await orch.start_dispatcher()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        worker = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "work"}
        )
        child = await orch.delegate_task(parent.task_id, worker.id, description="first hop")
        with pytest.raises(ValueError, match="delegation depth limit"):
            await orch.delegate_task(child.task_id, domain.id, description="second hop")
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_delegate_task_tool_registered_and_runs() -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        specs = {spec.name: spec for spec in orch._tool_registry.list_specs()}
        assert "delegate_task" in specs
        caller = await orch.register_agent("caller", "research", ["inspect"])
        ctx = orch._tool_context(caller.id, "no-parent")
        result = await orch._tool_registry.call(
            "delegate_task",
            {"target_agent_id": "ghost", "task": "do something"},
            ctx,
        )
        assert result.ok is False
        assert "unknown or revoked target agent" in (result.error or "")
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_list_agents_tool_discovers_delegation_targets() -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        specs = {spec.name for spec in orch._tool_registry.list_specs()}
        assert {"list_agents", "delegate_task"} <= specs
        alpha = await orch.register_agent("alpha-worker", "alpha-domain", ["inspect"])
        beta = await orch.register_agent("beta-worker", "beta-domain", ["inspect"])
        ctx = orch._tool_context(alpha.id, "no-parent")

        everything = await orch._tool_registry.call("list_agents", {}, ctx)
        assert everything.ok is True
        ids = {row["id"] for row in everything.output["agents"]}
        assert {alpha.id, beta.id} <= ids

        filtered = await orch._tool_registry.call("list_agents", {"domain": "beta-domain"}, ctx)
        assert [row["id"] for row in filtered.output["agents"]] == [beta.id]

        bounded = await orch._tool_registry.call("list_agents", {"limit": 1}, ctx)
        assert len(bounded.output["agents"]) == 1
        assert bounded.output["truncated"] is True
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_delegated_result_is_recorded_on_the_parent_task() -> None:
    """Return-to-submitter (task-lifecycle gap d): the parent record carries
    the child's terminal result as a child_result message."""
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        worker = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "parent work"}
        )
        child = await orch.delegate_task(
            parent.task_id, worker.id, description="produce a paragraph"
        )
        assert child.status is TaskStatus.COMPLETED
        parent_after = await orch.get_task(parent.task_id)
        results = [m for m in parent_after.messages if m.type == "child_result"]
        assert len(results) == 1
        assert results[0].content["child_task_id"] == child.task_id
        assert results[0].content["status"] == "completed"
        assert results[0].content["summary"] == child.output.get("summary")
    finally:
        await orch.stop()


# --------------------------------------------------------------------------- #
# Phase 3: enforced delegation before work starts
# --------------------------------------------------------------------------- #


async def _typed_agent(
    orch: AgencyOrchestrator,
    name: str,
    role: Role,
    *,
    domain: str = "research",
    owner: str = "owner-1",
    parent: str | None = None,
    blueprint: str | None = None,
    binding: TaskBinding | None = None,
):
    """Register a Factory-style typed identity through the admission gate."""
    return await orch.register_agent(
        name,
        domain,
        ["inspect"],
        role=role,
        owner_id=owner,
        parent_id=parent,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        task_binding=binding,
        metadata={"blueprint_id": blueprint or name},
    )


def _binding(parent_task_id: str) -> TaskBinding:
    return TaskBinding(
        task_id="subagent-task",
        parent_task_id=parent_task_id,
        deadline=utcnow() + timedelta(minutes=5),
        budget=3,
        scope="file:src/a.py",
    )


@pytest.mark.asyncio
async def test_domain_delegates_to_its_specialized_agent() -> None:
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "parent work"}
        )
        child = await orch.delegate_task(
            parent.task_id, spec.id, description="Summarise the Agency architecture."
        )
        assert child.status is TaskStatus.COMPLETED
        assert child.created_by == spec.id
        assert child.parent_id == parent.task_id
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_specialized_delegates_to_one_subagent_leaf() -> None:
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=spec.id, input={"description": "review accessibility"}
        )
        leaf = await _typed_agent(
            orch,
            "a11y-leaf",
            Role.SUBAGENT,
            parent="spec-frontend",
            binding=_binding(parent.task_id),
        )
        before = len(await orch._task_manager.list_tasks())
        child = await orch.delegate_task(
            parent.task_id, leaf.id, description="Check one form's keyboard behaviour."
        )
        after = len(await orch._task_manager.list_tasks())
        assert child.status is TaskStatus.COMPLETED
        assert child.created_by == leaf.id
        assert after == before + 1  # exactly one leaf
        assert child.input["_delegation"]["target_agent_id"] == leaf.id
    finally:
        await orch.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("at_dispatch", [False, True])
async def test_subagent_cannot_cross_parent_task_binding(at_dispatch: bool) -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        bound = await orch._task_manager.create_task(title="bound assignment", created_by=spec.id)
        other = await orch._task_manager.create_task(title="other assignment", created_by=spec.id)
        leaf = await _typed_agent(
            orch, "leaf", Role.SUBAGENT, parent="spec-frontend", binding=_binding(bound.task_id)
        )
        if at_dispatch:
            child = await orch._task_manager.create_task(
                title="child",
                created_by=leaf.id,
                parent_id=other.task_id,
                input={
                    "_delegation": {
                        "parent_agent_id": spec.id,
                        "target_agent_id": leaf.id,
                        "parent_task_id": other.task_id,
                        "typed": True,
                    }
                },
            )
            refusal = await orch._validate_delegation_at_dispatch(child)
            assert refusal is not None and "subagent_wrong_parent_task" in refusal
        else:
            with pytest.raises(ValueError, match="subagent_wrong_parent_task"):
                await orch.delegate_task(other.task_id, leaf.id, description="do work")
            assert all(
                task.parent_id != other.task_id for task in await orch._task_manager.list_tasks()
            )
    finally:
        await orch.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["extra_level", "cross_domain", "revoked_parent"])
async def test_denied_delegation_creates_no_child(case: str) -> None:
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        if case == "extra_level":
            parent = await orch._task_manager.create_task(
                title="parent", created_by=spec.id, input={"description": "work"}
            )
            leaf = await _typed_agent(
                orch,
                "leaf",
                Role.SUBAGENT,
                parent="spec-frontend",
                binding=_binding(parent.task_id),
            )
            grandparent = await orch._task_manager.create_task(
                title="gp", created_by=leaf.id, input={"description": "leaf parent"}
            )
            executor, target = grandparent, spec.id
        elif case == "cross_domain":
            other_domain = await _typed_agent(
                orch, "work-domain", Role.DOMAIN, domain="work", blueprint="dom-work"
            )
            other_spec = await _typed_agent(
                orch,
                "work-spec",
                Role.SPECIALIZED,
                domain="work",
                parent="dom-work",
                blueprint="spec-work",
            )
            parent = await orch._task_manager.create_task(
                title="parent", created_by=domain.id, input={"description": "work"}
            )
            executor, target = parent, other_spec.id
            assert other_domain.id  # setup proves a valid cross-domain parent exists
        else:
            parent = await orch._task_manager.create_task(
                title="parent", created_by=domain.id, input={"description": "work"}
            )
            domain.revoked = True
            executor, target = parent, spec.id
        before = len(await orch._task_manager.list_tasks())
        with pytest.raises(ValueError):
            await orch.delegate_task(executor.task_id, target, description="do work")
        assert len(await orch._task_manager.list_tasks()) == before
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_replayed_delegation_yields_one_child_and_one_outcome() -> None:
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "work"}
        )
        first = await orch.delegate_task(
            parent.task_id, spec.id, description="one bounded scope", title="child"
        )
        second = await orch.delegate_task(
            parent.task_id, spec.id, description="one bounded scope", title="child"
        )
        children = [
            t for t in await orch._task_manager.list_tasks() if t.parent_id == parent.task_id
        ]
        assert len(children) == 1
        assert second.task_id == first.task_id
        assert second.status is TaskStatus.COMPLETED
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_clean_expiry_blocks_child_without_fabricating_completion(monkeypatch) -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        domain = await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "work"}
        )

        async def _timeout(*_args, **_kwargs):
            raise TimeoutError("synthetic wait timeout")

        monkeypatch.setattr(orch, "wait_task_result", _timeout)
        child = await orch.delegate_task(
            parent.task_id, spec.id, description="never started", timeout=0.001
        )
        assert child.status is TaskStatus.BLOCKED
        assert "expired" in (child.error or "")
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_grant_replay_produces_one_terminal_outcome() -> None:
    fencer = GrantFencingCommit(store=FencingStateStore(db_path=":memory:"))
    orch = AgencyOrchestrator(
        config={"max_delegation_depth": 1},
        memory_db_path=":memory:",
        skill_db_path=":memory:",
        grant_fencing=fencer,
    )
    await orch.start()
    try:
        digest = "a" * 64
        first = await orch._task_manager.create_task(
            title="fenced",
            created_by="external",
            input={"description": "noop", "grant_digest": digest},
        )
        assert (await orch.execute_task(first.task_id)).status.value == "completed"
        replay = await orch._task_manager.create_task(
            title="fenced-again",
            created_by="external",
            input={"description": "noop", "grant_digest": digest},
        )
        result = await orch.execute_task(replay.task_id)
        assert result.status.value == "completed"
        assert len(fencer.receipts) == 1
        replayed = await orch.get_task(replay.task_id)
        assert replayed.output.get("fencing_replayed") is True
    finally:
        await orch.stop()
        await fencer.close()


# --------------------------------------------------------------------------- #
# Task 3: the approved manifest is resolved at assignment and enforced anew.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_missing_required_pin_blocks_fresh_assignment(tmp_path) -> None:
    """An unavailable required pin creates no child and starts no operation."""
    orch = AgencyOrchestrator(
        config={"max_delegation_depth": 1},
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
    )
    await orch.start()
    await orch.start_dispatcher()
    try:
        digest = _publish_governed_skill(orch)
        agent = _governed_agent(
            orch,
            [
                _pin("text-count", "1.2.3", digest),
                _pin("missing-skill", "1.0.0", "sha256:" + "0" * 64),
            ],
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=agent.id, input={"description": "work"}
        )
        before = len(await orch._task_manager.list_tasks())

        with pytest.raises(ValueError, match="missing_required_pin"):
            await orch.delegate_task(parent.task_id, agent.id, description="bounded scope")

        assert len(await orch._task_manager.list_tasks()) == before
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_optional_unavailable_pin_has_bounded_reason(tmp_path, monkeypatch) -> None:
    """An optional unavailable pin is reported explicitly; available work still runs."""
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = AgencyOrchestrator(
        config={"max_delegation_depth": 1, "skill_authorizer": lambda _a, _p: True},
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )
    await orch.start()
    await orch.start_dispatcher()
    try:
        digest = _publish_governed_skill(orch)
        optional_id = "optional-skill"
        optional_digest = _publish_governed_skill(
            orch, skill_id=optional_id, version="2.0.0", implementation="text.count"
        )
        agent = _governed_agent(
            orch,
            [
                _pin("text-count", "1.2.3", digest),
                _pin(optional_id, "2.0.0", optional_digest, required=False),
            ],
        )
        parent = await orch._task_manager.create_task(
            title="parent", created_by=agent.id, input={"description": "work"}
        )
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        results: list[object] = []
        invoke_once = _capture_skill_call(orch, args, results=results)

        async def run_tool(*, task, system_prompt, ctx, **kwargs):
            if ctx.task_id == parent.task_id:
                return SimpleNamespace(
                    status="completed", steps=[], final_answer="parent", llm_calls=0
                )
            return await invoke_once(task=task, system_prompt=system_prompt, ctx=ctx, **kwargs)

        monkeypatch.setattr(orch._tool_driver, "run", AsyncMock(side_effect=run_tool))
        assert orch.skill_registry is not None
        orch.skill_registry.transition(optional_id, "2.0.0", SkillStatus.DEPRECATED)
        orch.skill_registry.transition(optional_id, "2.0.0", SkillStatus.RETIRED)

        child = await orch.delegate_task(parent.task_id, agent.id, description="bounded scope")
        assignment = child.input["_capability_assignment"]

        assert calls == [{"text": "hello"}]
        assert results and results[0].ok is True  # type: ignore[union-attr]
        assert any(
            item["skill_id"] == optional_id and item["reason"] == "skill_retired"
            for item in assignment["unavailable"]
        )
        assert [pin["skill_id"] for pin in assignment["pins"]] == ["text-count"]
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_direct_targeting_of_expired_subagent_refused(tmp_path) -> None:
    """A direct submission cannot bypass the Subagent lease check."""
    orch = _orchestrator()
    await orch.start()
    try:
        await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch._task_manager.create_task(title="bound assignment", created_by=spec.id)
        leaf = await _typed_agent(
            orch, "leaf", Role.SUBAGENT, parent="spec-frontend", binding=_binding(parent.task_id)
        )
        leaf.task_binding = leaf.task_binding.model_copy(  # type: ignore[union-attr]
            update={"deadline": utcnow() - timedelta(seconds=1)}
        )
        before = len(await orch._task_manager.list_tasks())

        with pytest.raises(ValueError, match="lease expired"):
            await orch.submit_task("direct", "expired leaf", leaf.id)

        assert len(await orch._task_manager.list_tasks()) == before
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_delegation_replay_after_restart_yields_one_child(tmp_path) -> None:
    """The task store, not process memory, is the durable replay authority."""
    db_path = str(tmp_path / "tasks.db")
    store1 = TaskStore(db_path, owner_id="orch-1", lease_seconds=60)
    manager1 = TaskManager(store=store1)
    orch1 = AgencyOrchestrator(
        config={"max_delegation_depth": 1},
        task_manager=manager1,
        memory_db_path=":memory:",
        skill_db_path=":memory:",
    )
    await orch1.start()
    await orch1.start_dispatcher()
    try:
        agent = await orch1.register_agent("worker", "research", ["inspect"])
        parent = await orch1._task_manager.create_task(
            title="parent", created_by=agent.id, input={"description": "work"}
        )
        first = await orch1.delegate_task(
            parent.task_id, agent.id, title="child", description="one bounded scope"
        )
    finally:
        await orch1.stop()
        await store1.close()

    store2 = TaskStore(db_path, owner_id="orch-2", lease_seconds=60)
    manager2 = TaskManager(store=store2)
    orch2 = AgencyOrchestrator(
        config={"max_delegation_depth": 1},
        task_manager=manager2,
        memory_db_path=":memory:",
        skill_db_path=":memory:",
    )
    await orch2.start()
    await orch2.start_dispatcher()
    try:
        orch2._identity_registry.register(
            Agent(
                id=agent.id,
                name="worker",
                domain="research",
                metadata={"blueprint_id": "worker"},
            )
        )
        second = await orch2.delegate_task(
            parent.task_id, agent.id, title="child", description="one bounded scope"
        )
        children = [
            task for task in await manager2.list_tasks() if task.parent_id == parent.task_id
        ]

        assert len(children) == 1
        assert second.task_id == first.task_id
        assert second.status is TaskStatus.COMPLETED
        assert "replay_key" in second.input["_delegation"]
    finally:
        await orch2.stop()
        await store2.close()

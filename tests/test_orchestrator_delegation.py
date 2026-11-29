"""Agent-to-agent delegation: delegate_task + the delegate_task tool."""

from __future__ import annotations

from datetime import timedelta

import pytest

from agency.consensus.fencing import FencingStateStore
from agency.consensus.fencing_commit import GrantFencingCommit
from agency.kernel.identity import IdentitySource, Role, TaskBinding, utcnow
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator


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
        ctx = orch._tool_context("system", "no-parent")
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

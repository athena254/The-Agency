"""H-3 proof tests: admission & dispatch (gaps.md:597).

(a) A Subagent targeted outside typed delegation receives NO work, even
    when its lease binding is otherwise valid.
(b) Typed delegation replayed after a restart produces exactly ONE child
    (durable task-store authority, not a process-local dict).
(c) A Forge worker whose runner kind mismatches the role binding never
    launches (see test_forge_h3_proof.py).
"""

from __future__ import annotations

import pytest

from agency.kernel.identity import Agent, Role
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator
from tests.test_orchestrator_delegation import _binding, _orchestrator, _typed_agent


@pytest.mark.asyncio
async def test_bound_subagent_targeted_outside_typed_delegation_is_refused() -> None:
    """Direct submission to a validly-bound leaf is refused at dispatch: the
    leaf may only receive work through a typed delegation admission."""
    orch = _orchestrator()
    await orch.start()
    await orch.start_dispatcher()
    try:
        await _typed_agent(orch, "research-domain", Role.DOMAIN, blueprint="dom-research")
        spec = await _typed_agent(
            orch, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        bound_parent = await orch._task_manager.create_task(
            title="bound assignment", created_by=spec.id, input={"description": "parent work"}
        )
        leaf = await _typed_agent(
            orch,
            "leaf",
            Role.SUBAGENT,
            parent="spec-frontend",
            binding=_binding(bound_parent.task_id),
        )

        task = await orch.submit_task("direct", "work outside delegation", leaf.id)
        result = await orch.wait_task_result(task.task_id, timeout=10.0)

        assert result.status is TaskStatus.FAILED
        assert "delegation" in (result.error or "")
        assert "_delegation" not in (result.input or {})
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_typed_delegation_replay_after_restart_yields_one_child(tmp_path) -> None:
    """A restarted orchestrator over the same task store replays the same
    typed delegation to the same single durable child."""
    db_path = str(tmp_path / "tasks.db")

    store1 = TaskStore(db_path, owner_id="orch-1", lease_seconds=60)
    orch1 = AgencyOrchestrator(
        config={"max_delegation_depth": 1},
        task_manager=TaskManager(store=store1),
        memory_db_path=":memory:",
        skill_db_path=":memory:",
    )
    await orch1.start()
    await orch1.start_dispatcher()
    try:
        domain = await _typed_agent(orch1, "research-domain", Role.DOMAIN, blueprint="dom-research")
        worker = await _typed_agent(
            orch1, "frontend", Role.SPECIALIZED, parent="dom-research", blueprint="spec-frontend"
        )
        parent = await orch1._task_manager.create_task(
            title="parent", created_by=domain.id, input={"description": "parent work"}
        )
        first = await orch1.delegate_task(
            parent.task_id, worker.id, title="child", description="one bounded scope"
        )
        assert first.status is TaskStatus.COMPLETED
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
        for original in (domain, worker):
            orch2._identity_registry.register(
                Agent(
                    id=original.id,
                    name=original.name,
                    domain=original.domain,
                    role=original.role,
                    owner_id=original.owner_id,
                    parent_id=original.parent_id,
                    identity_source=original.identity_source,
                    metadata=dict(original.metadata),
                )
            )
        second = await orch2.delegate_task(
            parent.task_id, worker.id, title="child", description="one bounded scope"
        )
        children = [
            task for task in await manager2.list_tasks() if task.parent_id == parent.task_id
        ]
        assert len(children) == 1
        assert second.task_id == first.task_id
        assert second.status is TaskStatus.COMPLETED
    finally:
        await orch2.stop()
        await store2.close()

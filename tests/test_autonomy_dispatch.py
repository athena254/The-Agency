"""Gap #20: engine assignments materialise as delegated child tasks.

Covers the general agent->agent leg: ``run_autonomous`` assigns, then
``dispatch_assignments`` dispatches each assigned subtask through a delegate
(the orchestrator binds ``delegate_task``), records the durable lifecycle in
the A5 assignment journal, and never re-dispatches progressed records.
"""

from __future__ import annotations

import asyncio

import pytest

from agency.agents.planner import AgentPlanner, Subtask, SubtaskSpec, SubtaskStatus
from agency.agents.registry import AgentRegistry
from agency.autonomy.assignment_journal import AssignmentJournal
from agency.autonomy.engine import (
    DispatchOutcome,
    RunResult,
    _journal_id,
    dispatch_assignments,
    run_autonomous,
)
from agency.autonomy.proof import verify_chain
from agency.kernel.identity import Agent, Capability
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator


def _strategy(_task: str) -> list[SubtaskSpec]:
    return [
        SubtaskSpec(title="research step", required_capabilities=["research"]),
        SubtaskSpec(title="plain step", required_capabilities=[]),
    ]


def _registry() -> AgentRegistry:
    reg = AgentRegistry()
    reg.register(
        Agent(id="a1", name="a1", domain="general", capabilities=[Capability(name="research")])
    )
    return reg


def _engine_run() -> tuple[AgentPlanner, RunResult]:
    reg = _registry()
    planner = AgentPlanner(reg, strategy=_strategy)
    result = run_autonomous("Step 1: research. Step 2: plain.", reg, planner, available_tools=set())
    return planner, result


class _Recorder:
    """Fake delegate: records calls, returns scripted outcomes."""

    def __init__(self, outcomes: list[DispatchOutcome]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, subtask: Subtask, agent_id: str) -> DispatchOutcome:
        self.calls.append((subtask.title, agent_id))
        if self.outcomes:
            return self.outcomes.pop(0)
        return DispatchOutcome(status="completed", child_task_id="child-x", detail="ok")


def _dispatch_actions(result: RunResult) -> list[str]:
    return [e.action for e in result.proof.events if e.actor == "dispatch"]


@pytest.mark.asyncio
async def test_dispatch_materialises_children_and_journals_terminal() -> None:
    planner, result = _engine_run()
    graph = planner.get_plan(result.plan_id)
    assert graph is not None
    targets = [s.assigned_agent_id for s in graph.subtasks]
    assert all(targets)
    delegate = _Recorder(
        [
            DispatchOutcome(status="completed", child_task_id="child-1", detail="done"),
            DispatchOutcome(status="completed", child_task_id="child-2", detail="done"),
        ]
    )
    with AssignmentJournal() as journal:
        dispatched = await dispatch_assignments(result, planner, delegate=delegate, journal=journal)
        assert [d["status"] for d in dispatched.dispatches] == ["completed", "completed"]
        assert [d["child_task_id"] for d in dispatched.dispatches] == ["child-1", "child-2"]
        assert [d["agent_id"] for d in dispatched.dispatches] == targets
        assert all(d["assignment_id"] for d in dispatched.dispatches)
        # The delegate saw one call per assigned subtask, in plan order.
        assert len(delegate.calls) == 2
        # Journal: every assignment reached COMPLETED with a result digest.
        for d in dispatched.dispatches:
            record = journal.get(str(d["assignment_id"]))
            assert record.state == "COMPLETED"
            assert record.result_digest is not None
        # Outbox recorded the full lifecycle, proof chain still verifies.
        states = [e.state for e in journal.outbox()]
        assert states.count("ASSIGNED") == 2 and states.count("COMPLETED") == 2
        assert _dispatch_actions(dispatched) == ["dispatched", "dispatched"]
        assert verify_chain(dispatched.proof.events) is True


@pytest.mark.asyncio
async def test_dispatch_failed_and_uncertain_recorded_honestly() -> None:
    planner, result = _engine_run()
    # §20 dep-aware dispatch: a failed/uncertain dependency skips its
    # dependents, so this honest-outcomes case uses independent subtasks.
    graph0 = planner.get_plan(result.plan_id)
    assert graph0 is not None
    for sub in graph0.subtasks:
        sub.depends_on = []
    delegate = _Recorder(
        [
            DispatchOutcome(status="failed", child_task_id=None, detail="unknown target agent"),
            DispatchOutcome(status="uncertain", child_task_id="child-2", detail="wait timed out"),
        ]
    )
    with AssignmentJournal() as journal:
        dispatched = await dispatch_assignments(result, planner, delegate=delegate, journal=journal)
        assert [d["status"] for d in dispatched.dispatches] == ["failed", "uncertain"]
        failed = journal.get(str(dispatched.dispatches[0]["assignment_id"]))
        assert failed.state == "FAILED"
        uncertain = journal.get(str(dispatched.dispatches[1]["assignment_id"]))
        assert uncertain.state == "UNCERTAIN"  # never auto-resumed
        assert _dispatch_actions(dispatched) == ["dispatch_failed", "dispatch_uncertain"]
        # A second pass must not re-dispatch progressed (e.g. UNCERTAIN) records.
        again = _Recorder([])
        redone = await dispatch_assignments(dispatched, planner, delegate=again, journal=journal)
        assert again.calls == []
        assert [d["status"] for d in redone.dispatches] == ["skipped", "skipped"]
        # The proof bundle is shared, so the second pass appends after pass one.
        assert _dispatch_actions(redone)[-2:] == ["dispatch_skipped", "dispatch_skipped"]


@pytest.mark.asyncio
async def test_delegate_exception_maps_to_uncertain() -> None:
    planner, result = _engine_run()
    graph0 = planner.get_plan(result.plan_id)
    assert graph0 is not None
    for sub in graph0.subtasks:
        sub.depends_on = []  # independent: see failed/uncertain case above

    async def broken(subtask: Subtask, agent_id: str) -> DispatchOutcome:
        raise RuntimeError("delegate exploded")

    with AssignmentJournal() as journal:
        dispatched = await dispatch_assignments(result, planner, delegate=broken, journal=journal)
        assert all(d["status"] == "uncertain" for d in dispatched.dispatches)
        for d in dispatched.dispatches:
            assert journal.get(str(d["assignment_id"])).state == "UNCERTAIN"


@pytest.mark.asyncio
async def test_dispatch_without_journal_still_records_proof() -> None:
    planner, result = _engine_run()
    delegate = _Recorder([])
    dispatched = await dispatch_assignments(result, planner, delegate=delegate)
    assert [d["status"] for d in dispatched.dispatches] == ["completed", "completed"]
    assert all(d["assignment_id"] is None for d in dispatched.dispatches)
    assert _dispatch_actions(dispatched) == ["dispatched", "dispatched"]
    assert verify_chain(dispatched.proof.events) is True


@pytest.mark.asyncio
async def test_journal_ids_follow_journal_scheme() -> None:
    planner, result = _engine_run()
    graph = planner.get_plan(result.plan_id)
    assert graph is not None
    sub = graph.subtasks[0]
    assignment_id = _journal_id("assign", result.plan_id, sub.subtask_id)
    delegate = _Recorder(
        [DispatchOutcome(status="completed", child_task_id="child-1", detail="ok")]
    )
    with AssignmentJournal() as journal:
        await dispatch_assignments(result, planner, delegate=delegate, journal=journal)
        stored = journal.get(assignment_id)
        assert stored.task_id.startswith("task_")
        assert stored.worker_id.startswith("worker_")


@pytest.mark.asyncio
async def test_submit_autonomous_task_dispatches_children(tmp_path) -> None:
    orch = AgencyOrchestrator(
        config={"assignment_journal_path": str(tmp_path / "journal.db")},
        memory_db_path=str(tmp_path / "memory.db"),
    )
    await orch.start()
    await orch.start_dispatcher()
    try:
        await orch.register_agent("researcher", "general", ["research"])
        task_text = "Step 1: research things. Step 2: wrap up."
        result = await orch.submit_autonomous_task(task_text)
        assert result.dispatches
        for d in result.dispatches:
            assert d["status"] == "completed", d
            child = await orch.get_task(str(d["child_task_id"]))
            assert child.status is TaskStatus.COMPLETED
            assert child.parent_id
            assert child.created_by == d["agent_id"]
            parent = await orch.get_task(child.parent_id)
            assert parent.title == task_text[:80]
        journal = orch._assignment_journal
        assert journal is not None
        for d in result.dispatches:
            record = journal.get(str(d["assignment_id"]))
            assert record.state == "COMPLETED"
    finally:
        await orch.stop()


# --------------------------------------------------------------------------- #
# §20 bounded parallel dispatch


def _strategy_n(count: int):
    def strategy(_task: str) -> list[SubtaskSpec]:
        return [
            SubtaskSpec(title=f"step-{i}", required_capabilities=["research"]) for i in range(count)
        ]

    return strategy


def _engine_run_n(count: int, *, independent: bool = True):
    reg = _registry()
    planner = AgentPlanner(reg, strategy=_strategy_n(count))
    result = run_autonomous("parallel probe", reg, planner, available_tools=set())
    graph = planner.get_plan(result.plan_id)
    assert graph is not None
    # The planner claims its one agent for step-0 only; dispatch tests assign
    # the rest explicitly (the engine contract is assigned subtasks).
    for sub in graph.subtasks:
        sub.assigned_agent_id = "a1"
        sub.status = SubtaskStatus.ASSIGNED
        if independent:
            sub.depends_on = []
    return planner, result, graph


class _TrackingDelegate:
    def __init__(self, delays: dict[str, float] | None = None) -> None:
        self.delays = delays or {}
        self.in_flight = 0
        self.max_in_flight = 0
        self.started: list[str] = []
        self.finished: list[str] = []

    async def __call__(self, subtask: Subtask, agent_id: str) -> DispatchOutcome:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        self.started.append(subtask.title)
        try:
            await asyncio.sleep(self.delays.get(subtask.title, 0.01))
            return DispatchOutcome(
                status="completed", child_task_id=f"child-{subtask.title}", detail="ok"
            )
        finally:
            self.in_flight -= 1
            self.finished.append(subtask.title)


@pytest.mark.asyncio
async def test_parallel_cap_bounds_in_flight_and_orders_dispatches() -> None:
    planner, result, graph = _engine_run_n(4)
    delegate = _TrackingDelegate(
        {f"step-{i}": 0.05 - i * 0.01 for i in range(4)}  # later steps finish first
    )
    dispatched = await dispatch_assignments(result, planner, delegate=delegate, max_parallel=2)
    assert delegate.max_in_flight == 2
    assert [d["status"] for d in dispatched.dispatches] == ["completed"] * 4
    # dispatches are ordered by subtask index, not completion order.
    assert [d["subtask_id"] for d in dispatched.dispatches] == [
        s.subtask_id for s in graph.subtasks
    ]


@pytest.mark.asyncio
async def test_dependency_order_respected_under_parallel_cap() -> None:
    planner, result, _graph = _engine_run_n(3, independent=False)  # planner chain
    delegate = _TrackingDelegate()
    dispatched = await dispatch_assignments(result, planner, delegate=delegate, max_parallel=3)
    assert delegate.started == ["step-0", "step-1", "step-2"]
    assert delegate.max_in_flight == 1  # chain: each level is a singleton
    assert [d["status"] for d in dispatched.dispatches] == ["completed"] * 3


@pytest.mark.asyncio
async def test_default_cap_is_sequential_equivalence() -> None:
    planner, result, _graph = _engine_run_n(3)
    delegate = _TrackingDelegate()
    dispatched = await dispatch_assignments(result, planner, delegate=delegate)
    assert delegate.max_in_flight == 1
    assert delegate.started == ["step-0", "step-1", "step-2"]
    assert _dispatch_actions(dispatched) == ["dispatched"] * 3


@pytest.mark.asyncio
async def test_claim_phase_precedes_any_delegate_await(tmp_path) -> None:
    planner, result, graph = _engine_run_n(3)
    journal_path = str(tmp_path / "journal.db")
    seen_states: list[list[str]] = []

    class CheckingDelegate:
        async def __call__(self, subtask: Subtask, agent_id: str) -> DispatchOutcome:
            # Every assignment in the ready level is already RUNNING in the
            # journal before the first delegate runs (ASSIGNED⇒never-started).
            states = [
                journal.get(_journal_id("assign", result.plan_id, s.subtask_id)).state
                for s in graph.subtasks
            ]
            seen_states.append(states)
            return DispatchOutcome(status="completed", child_task_id="c", detail="ok")

    with AssignmentJournal(journal_path) as journal:
        dispatched = await dispatch_assignments(
            result, planner, delegate=CheckingDelegate(), journal=journal, max_parallel=3
        )
        assert [d["status"] for d in dispatched.dispatches] == ["completed"] * 3
        # The first delegate call already sees the whole level RUNNING;
        # later calls may legitimately see finished siblings COMPLETED.
        assert seen_states and all(s == "RUNNING" for s in seen_states[0])
        for d in dispatched.dispatches:
            assert journal.get(str(d["assignment_id"])).state == "COMPLETED"
    # Journal recovery: reopening never re-dispatches progressed records.
    recorder = _Recorder([])
    with AssignmentJournal(journal_path) as reopened:
        again = await dispatch_assignments(
            dispatched, planner, delegate=recorder, journal=reopened, max_parallel=3
        )
        assert recorder.calls == []
        assert [d["status"] for d in again.dispatches] == ["skipped"] * 3


@pytest.mark.asyncio
async def test_failed_dependency_skips_dependent_but_not_independent() -> None:
    planner, result, graph = _engine_run_n(3, independent=False)
    # step-2 becomes independent of the chain; step-1 depends on step-0.
    graph.subtasks[2].depends_on = []
    calls: list[str] = []

    async def delegate(subtask: Subtask, agent_id: str) -> DispatchOutcome:
        calls.append(subtask.title)
        if subtask.title == "step-0":
            return DispatchOutcome(status="failed", child_task_id=None, detail="boom")
        return DispatchOutcome(status="completed", child_task_id="c2", detail="ok")

    dispatched = await dispatch_assignments(result, planner, delegate=delegate, max_parallel=2)
    assert calls == ["step-0", "step-2"]
    by_title = {s.title: d for s, d in zip(graph.subtasks, dispatched.dispatches)}
    assert by_title["step-0"]["status"] == "failed"
    assert by_title["step-1"]["status"] == "skipped"
    assert "dependency" in str(by_title["step-1"]["detail"])
    assert by_title["step-2"]["status"] == "completed"


@pytest.mark.asyncio
async def test_submit_autonomous_task_parent_is_container_not_executed(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executed: list[str] = []
    original = AgencyOrchestrator.execute_task

    async def spy(self: AgencyOrchestrator, task_id: object, context: object = None, **kw: object):  # type: ignore[no-untyped-def]
        executed.append(str(getattr(task_id, "task_id", task_id)))
        return await original(self, task_id, context, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(AgencyOrchestrator, "execute_task", spy)
    orch = AgencyOrchestrator(
        config={"autonomy_max_parallel": 2},
        memory_db_path=str(tmp_path / "memory.db"),
    )
    await orch.start()
    await orch.start_dispatcher()
    try:
        await orch.register_agent("researcher", "general", ["research"])
        result = await orch.submit_autonomous_task("Step 1: research things. Step 2: wrap up.")
        assert [d["status"] for d in result.dispatches] == ["completed", "completed"]
        child = await orch.get_task(str(result.dispatches[0]["child_task_id"]))
        parent = await orch.get_task(str(child.parent_id))
        # The umbrella parent was held BLOCKED (dispatcher claims PENDING
        # only), never executed, then terminalized from dispatch outcomes.
        assert str(parent.task_id) not in executed
        assert parent.status is TaskStatus.COMPLETED
        assert parent.output.get("all_completed") is True
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_submit_autonomous_task_without_dispatcher_fails_honestly(tmp_path) -> None:
    orch = AgencyOrchestrator(memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    try:
        await orch.register_agent("researcher", "general", ["research"])
        result = await orch.submit_autonomous_task("Step 1: research things.")
        assert result.dispatches
        # First subtask fails honestly (no dispatcher); its chained dependent
        # is recorded skipped under §20 dep-aware dispatch, never dispatched.
        assert result.dispatches[0]["status"] == "failed"
        assert all(d["status"] in ("failed", "skipped") for d in result.dispatches)
        assert all(d["child_task_id"] is None for d in result.dispatches)
        assert "no dispatcher" in str(result.dispatches[0]["detail"])
    finally:
        await orch.stop()

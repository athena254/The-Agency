"""Phase 3 engine seams: governed spawn requests and honest expiry outcomes."""

from __future__ import annotations

import pytest

from agency.agents.planner import AgentPlanner, Subtask, SubtaskSpec
from agency.agents.registry import AgentRegistry
from agency.autonomy.assignment_journal import AssignmentJournal
from agency.autonomy.engine import (
    DispatchOutcome,
    GovernedSpawnRequest,
    _journal_id,
    dispatch_assignments,
    run_autonomous,
)
from agency.kernel.delegation_policy import classify_delegation_expiry
from agency.kernel.identity import Agent, Capability, IdentitySource, Role
from agency.kernel.tasks import TaskStatus


def _strategy(_task: str) -> list[SubtaskSpec]:
    return [SubtaskSpec(title="quantum step", required_capabilities=["quantum-compute"])]


def test_autonomy_spawn_is_a_typed_governed_request() -> None:
    reg = AgentRegistry()
    reg.register(
        Agent(id="a1", name="a1", domain="general", capabilities=[Capability(name="research")])
    )
    planner = AgentPlanner(reg, strategy=_strategy)
    seen: list[GovernedSpawnRequest] = []

    def requester(request: GovernedSpawnRequest) -> str:
        seen.append(request)
        return "issued-apprentice"

    result = run_autonomous(
        "Step 1: quantum.", reg, planner, available_tools=set(), spawn_requester=requester
    )
    assert len(result.spawns) == 1
    spawn = result.spawns[0]
    assert spawn["agent_id"] == "issued-apprentice"
    request = spawn["request"]
    assert isinstance(request, dict)
    assert request["kind"] == "governed_spawn_request"
    assert request["role"] == Role.APPRENTICE.value
    assert request["identity_source"] == IdentitySource.FACTORY_BLUEPRINT.value
    assert len(seen) == 1
    # The engine never mints a live identity; issuance belongs to the Factory.
    assert reg.get_agent("issued-apprentice") is None
    assert reg.get_agent(str(spawn["agent_id"])) is None


def test_clean_expiry_is_classified_from_running_work() -> None:
    assert classify_delegation_expiry(TaskStatus.PENDING) == "expired"
    # Once the child reached RUNNING the same timeout is uncertain, not a
    # clean expiry, and must never be auto-resumed.
    assert classify_delegation_expiry(TaskStatus.RUNNING) == "uncertain"


class _Recorder:
    def __init__(self, status: str) -> None:
        self.status = status
        self.calls = 0

    async def __call__(self, subtask: Subtask, agent_id: str) -> DispatchOutcome:
        self.calls += 1
        return DispatchOutcome(
            status=self.status,  # type: ignore[arg-type]
            child_task_id="child-1",
            detail="honest outcome",
        )


@pytest.mark.asyncio
async def test_expired_journal_state_differs_from_uncertain() -> None:
    reg = AgentRegistry()
    reg.register(
        Agent(id="a1", name="a1", domain="general", capabilities=[Capability(name="research")])
    )
    planner = AgentPlanner(
        reg, strategy=lambda _t: [SubtaskSpec(title="research", required_capabilities=["research"])]
    )
    result = run_autonomous("Step 1: research.", reg, planner, available_tools=set())

    with AssignmentJournal() as journal:
        expired_delegate = _Recorder("expired")
        expired = await dispatch_assignments(
            result,
            planner,
            delegate=expired_delegate,
            journal=journal,  # type: ignore[arg-type]
        )
        assert expired.dispatches[0]["status"] == "expired"
        assignment_id = _journal_id(
            "assign", result.plan_id, str(result.assignments[0]["subtask_id"])
        )
        record = journal.get(assignment_id)
        assert record.state == "EXPIRED"
        assert record.result_digest is None
        assert any(e.action == "dispatch_expired" for e in expired.proof.events)

    reg2 = AgentRegistry()
    reg2.register(
        Agent(id="a2", name="a2", domain="general", capabilities=[Capability(name="research")])
    )
    planner2 = AgentPlanner(
        reg2,
        strategy=lambda _t: [SubtaskSpec(title="research", required_capabilities=["research"])],
    )
    result2 = run_autonomous("Step 1: research.", reg2, planner2, available_tools=set())
    with AssignmentJournal() as journal2:
        uncertain = await dispatch_assignments(
            result2,
            planner2,
            delegate=_Recorder("uncertain"),  # type: ignore[arg-type]
            journal=journal2,
        )
        assert uncertain.dispatches[0]["status"] == "uncertain"
        assignment_id2 = _journal_id(
            "assign", result2.plan_id, str(result2.assignments[0]["subtask_id"])
        )
        assert journal2.get(assignment_id2).state == "UNCERTAIN"

"""Lattice escalation slice: an overdue open decision escalates once to its owner.

A decision that is still open past its deadline is escalated exactly once:
the record is bounded to one per proposal, attributed to the owner and the
proposer, and surfaced through an owner-scoped read. An answered proposal is
never escalated, and a repeated tick never duplicates the record.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from agency.lattice.governance import DecisionEscalation, GovernanceEngine, SignedBallot
from agency.lattice.models import utc_now
from agency.lattice.reputation import ReputationEngine
from tests.test_lattice.test_governance import FakeLatticeBackend


@pytest.fixture
def backend() -> FakeLatticeBackend:
    return FakeLatticeBackend()


@pytest.fixture
def engine(backend: FakeLatticeBackend) -> GovernanceEngine:
    return GovernanceEngine(backend, ReputationEngine(backend))  # type: ignore[arg-type]


def _ballot(decision_id: str, voter: str, decision: str, seq: int = 1) -> SignedBallot:
    return SignedBallot(
        voter_id=voter,
        proposal_id=decision_id,
        policy_version="lattice-policy/1",
        proposal_version=1,
        decision=decision,
        sequence=seq,
        idempotency_key=f"{voter}:{seq}",
        signature=f"sig:{voter}:{seq}",
    )


async def test_overdue_open_decision_escalates_once_to_its_owner(
    engine: GovernanceEngine, backend: FakeLatticeBackend
) -> None:
    deadline = utc_now() - timedelta(minutes=5)
    decision_id = await engine.open_decision(
        "butler",
        kind="memory_access",
        affected={"owner": "owns the record", "consumer": "reads the record"},
        owner_id="owner",
        consumers=["consumer"],
        deadline=deadline,
    )

    tick = utc_now()
    first = await engine.sweep_escalations(now=tick)
    assert len(first) == 1
    escalation = first[0]
    assert isinstance(escalation, DecisionEscalation)
    assert escalation.decision_id == decision_id
    assert escalation.owner_id == "owner"
    assert escalation.proposer_id == "butler"
    assert escalation.deadline == deadline
    assert escalation.raised_at == tick
    assert escalation.reason

    # Surfaced to the owner, and only to the owner.
    assert await engine.list_escalations(owner_id="owner") == [escalation]
    assert await engine.list_escalations(owner_id="someone-else") == []
    assert await engine.list_escalations() == [escalation]

    # A repeated tick never duplicates the record.
    assert await engine.sweep_escalations(now=tick + timedelta(hours=1)) == []
    assert await engine.list_escalations() == [escalation]

    # One attributed escalation event reached the backend log.
    mirrored = [
        node
        for node in backend.nodes.values()
        if node["properties"].get("event_type") == "decision_escalated"
    ]
    assert len(mirrored) == 1
    assert mirrored[0]["properties"]["decision_id"] == decision_id
    assert mirrored[0]["properties"]["owner_id"] == "owner"
    assert [event for event in backend.events if event["actor"] == "lattice-escalation"] == [
        {
            "event_type": "node_created",
            "actor": "lattice-escalation",
            "target_id": mirrored[0]["id"],
        }
    ]


async def test_decision_within_deadline_does_not_escalate(engine: GovernanceEngine) -> None:
    deadline = utc_now() + timedelta(minutes=5)
    await engine.open_decision(
        "butler", kind="general", affected={"a": "reason"}, deadline=deadline
    )

    assert await engine.sweep_escalations(now=deadline - timedelta(seconds=1)) == []
    assert await engine.list_escalations() == []

    # The deadline is the expiry boundary: at it, the decision is overdue.
    assert len(await engine.sweep_escalations(now=deadline)) == 1


@pytest.mark.parametrize("decision", ["approve", "deny"])
async def test_answered_proposal_never_escalates(engine: GovernanceEngine, decision: str) -> None:
    decision_id = await engine.open_decision(
        "butler",
        kind="general",
        affected={"a": "reason", "b": "reason", "c": "reason"},
        deadline=utc_now() + timedelta(hours=1),
    )
    for voter in ("a", "b", "c"):
        await engine.cast_ballot(decision_id, _ballot(decision_id, voter, decision))

    status = (await engine.get_proposal_status(decision_id)).status
    assert status == ("passed" if decision == "approve" else "denied")

    assert await engine.sweep_escalations(now=utc_now() + timedelta(days=1)) == []
    assert await engine.list_escalations() == []


async def test_resolved_expired_decision_does_not_escalate(engine: GovernanceEngine) -> None:
    decision_id = await engine.open_decision(
        "butler",
        kind="general",
        affected={"a": "reason"},
        deadline=utc_now() - timedelta(seconds=1),
    )
    assert await engine.resolve_decision(decision_id) == "expired"

    # Escalation applies only to a decision still open past its deadline.
    assert await engine.sweep_escalations() == []


async def test_each_overdue_decision_escalates_independently_once(
    engine: GovernanceEngine,
) -> None:
    past = utc_now() - timedelta(minutes=1)
    first = await engine.open_decision(
        "butler", kind="general", affected={"a": "reason"}, deadline=past
    )
    second = await engine.open_decision(
        "butler", kind="general", affected={"b": "reason"}, deadline=past
    )

    escalations = await engine.sweep_escalations()
    assert [escalation.decision_id for escalation in escalations] == [first, second]
    assert await engine.sweep_escalations() == []
    assert len(await engine.list_escalations()) == 2


async def test_owner_falls_back_to_proposer_without_a_policy_owner(
    engine: GovernanceEngine,
) -> None:
    decision_id = await engine.open_decision(
        "butler",
        kind="general",
        affected={"a": "reason"},
        deadline=utc_now() - timedelta(seconds=1),
    )

    [escalation] = await engine.sweep_escalations()
    assert escalation.owner_id == "butler"
    assert [e.decision_id for e in await engine.list_escalations(owner_id="butler")] == [
        decision_id
    ]


async def test_answer_after_escalation_keeps_the_single_record(
    engine: GovernanceEngine,
) -> None:
    decision_id = await engine.open_decision(
        "butler",
        kind="general",
        affected={"a": "reason", "b": "reason"},
        deadline=utc_now() - timedelta(seconds=1),
    )
    [first] = await engine.sweep_escalations()

    await engine.cast_ballot(decision_id, _ballot(decision_id, "a", "approve"))

    assert await engine.sweep_escalations() == []
    assert await engine.list_escalations() == [first]

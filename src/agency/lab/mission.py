"""One mission per directory. Pass the trusted pins outside the queue."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from agency.board_scope import WorkScope
from agency.lab.comet_agency_net import AgencyNetRunner
from agency.lab.mission_decision import (
    COUNT,
    DRAFT,
    AgentProposal,
    mission_scope,
    prepare_decision,
    recover_decision,
)
from agency.lab.mission_effect import execute_once, verify_receipt
from agency.lab.mission_quorum import (
    record_approval,
    register_roster,
    replay_registration,
    require_approval,
    validator_root,
)
from agency.lattice.governance import SignedBallot
from agency.peers.identities import PeerIdentity
from agency.work_queue import WorkAssignment, WorkQueue


@dataclass(frozen=True)
class Handoff:
    decision_id: str
    membership_root: str
    registration_hash: str
    requires_commit: bool
    sequence_base: int = 0
    action: str = COUNT


def _scope(decision_id: str, action: str = COUNT) -> WorkScope:
    return WorkScope(
        realm="owner",
        workspace_id="lab",
        human_id="fixture",
        thread_id=mission_scope(action)[0],
        work_id=decision_id,
    )


def prepare(
    root: Path,
    *,
    missing_input: bool = False,
    participant_count: int = 4,
    votes: tuple[str | None, ...] | None = None,
    approvals: int = 3,
    registration_approvals: int = 3,
    validators: list[PeerIdentity] | None = None,
    participants: list[PeerIdentity] | None = None,
    signed: tuple[AgentProposal, list[SignedBallot]] | None = None,
    sequence_base: int = 0,
) -> Handoff:
    """Reserve three successive ballot sequences per mission on a shared chain."""
    if type(sequence_base) is not int or sequence_base < 0 or sequence_base % 3:
        raise ValueError("sequence_base must be a nonnegative multiple of three")
    requires_commit = validators is not None or signed is not None
    if signed is not None:
        if validators is not None or approvals != 3 or registration_approvals != 3:
            raise ValueError("signed missions require separate validator reviews")
        membership = signed[0].membership
    else:
        if validators is None:
            validators = [PeerIdentity.generate() for _ in range(4)]
        membership = validator_root(validators)

    def register(decision_id: str) -> str:
        if validators is None:
            return replay_registration(root, decision_id, membership)
        return register_roster(
            root, decision_id, validators, registration_approvals, sequence=sequence_base + 1
        )

    decision_id, registration_hash = asyncio.run(
        prepare_decision(
            root,
            register,
            missing_input=missing_input,
            requires_commit=requires_commit,
            participant_count=participant_count,
            participants=participants,
            votes=votes,
            signed=signed,
        )
    )
    action = signed[0].action if signed else COUNT
    pins = Handoff(
        decision_id, membership, registration_hash, requires_commit, sequence_base, action
    )
    decision, _, _, specialist = asyncio.run(
        recover_decision(root, decision_id, requires_commit=requires_commit, action=action)
    )
    if validators is None:
        require_approval(root, decision_id, expected_root=membership)
    elif decision.granted:
        record_approval(
            root, decision_id, validators, approvals=approvals, sequence=sequence_base + 2
        )
    queue = WorkQueue(root / "queue.db")
    queue.initialize()
    if not queue.enqueue(
        WorkAssignment(mission_scope(action)[0], _scope(decision_id, action), specialist)
    ):
        raise ValueError("mission already queued")
    return pins


def resume(
    root: Path, pins: Handoff, *, runner: AgencyNetRunner | None = None, height: int | None = None
) -> int:
    """Replacement worker. Recheck both votes before claiming a protected effect."""
    if replay_registration(root, pins.decision_id, pins.membership_root) != pins.registration_hash:
        raise ValueError("registration hash mismatch")
    decision, policy, affected, specialist = asyncio.run(
        recover_decision(
            root, pins.decision_id, requires_commit=pins.requires_commit, action=pins.action
        )
    )
    if not decision.granted:
        raise ValueError(f"community decision is {decision.status}")
    require_approval(root, pins.decision_id, expected_root=pins.membership_root)
    if pins.requires_commit:
        if runner is None or type(height) is not int or height < 1:
            raise ValueError("committed mission evidence required")
        from agency.lab.mission_comet import verify_committed_mission

        verify_committed_mission(runner, pins, height)
    elif runner is not None or height is not None:
        raise ValueError("unexpected commit for disposable replay")
    queue = WorkQueue(root / "queue.db")
    queue.recover_expired_leases()
    job = queue.claim_next(worker_id=uuid4().hex)
    if job is None:
        if queue.counts() == {"completed": 1}:
            return verify_receipt(root, pins.decision_id, pins.action)
        raise RuntimeError("mission is not available")
    if (job.task_id, job.scope, job.agent_id) != (
        mission_scope(pins.action)[0],
        _scope(pins.decision_id, pins.action),
        specialist,
    ):
        raise ValueError("assignment differs from the approved mission")
    count = execute_once(root, decision, policy, affected, pins=pins, runner=runner, height=height)
    result = {
        "decision_id": pins.decision_id,
        ("drafts_created" if pins.action == DRAFT else "count"): count,
    }
    if not queue.complete_fenced(
        task_id=job.task_id,
        lease_owner=job.lease_owner,
        lease_gen=job.lease_gen,
        result=result,
        outbox_source=pins.decision_id,
        outbox_payload=result,
    ):
        raise RuntimeError("lease lost before publication")
    return count

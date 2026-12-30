"""Peer decision replication on one machine (ADR-005 staging).

A signed event history is replayed into each peer store. Every store derives
its own outcome from the evidence it persisted, and a decision is accepted
only when all stores agree. Nothing is tallied from a central dict or an
orchestrator vote; broken chains, conflicting and replayed events fail closed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from agency.lattice.audit_chain import GENESIS_HASH, chain_event, verify_chain
from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.governance import (
    DecisionOutcome,
    DecisionPolicy,
    SignedBallot,
    evaluate_decision,
)
from agency.lattice.models import LatticeEvent, ensure_utc, utc_now

DECISION_OPENED = "decision_opened"
BALLOT_CAST = "ballot_cast"

BallotVerifier = Callable[[SignedBallot], bool]


@dataclass(frozen=True)
class ReplicaOutcome:
    """The unanimous decision derived independently by every peer store."""

    decision_id: str
    outcome: DecisionOutcome
    peer_count: int


def _decision_payload(
    policy: DecisionPolicy, affected: Mapping[str, str], deadline: datetime
) -> dict[str, object]:
    return {
        "kind": policy.kind,
        "policy_version": policy.policy_version,
        "proposal_version": policy.proposal_version,
        "approve_threshold": policy.approve_threshold,
        "owner_id": policy.owner_id,
        "consumers": list(policy.consumers),
        "affected": dict(affected),
        "deadline": ensure_utc(deadline).isoformat(),
    }


def _ballot_payload(ballot: SignedBallot) -> dict[str, object]:
    return {
        "voter_id": ballot.voter_id,
        "proposal_id": ballot.proposal_id,
        "policy_version": ballot.policy_version,
        "proposal_version": ballot.proposal_version,
        "decision": ballot.decision,
        "sequence": ballot.sequence,
        "idempotency_key": ballot.idempotency_key,
        "signature": ballot.signature,
        "evidence": list(ballot.evidence),
    }


def _chained_event(
    event_id: str,
    event_type: str,
    target_id: str,
    payload: dict[str, object],
    now: datetime,
    prev_hash: str,
) -> LatticeEvent:
    timestamp = ensure_utc(now)
    raw = {
        "event_id": event_id,
        "event_type": event_type,
        "actor": "lattice-replication",
        "target_id": target_id,
        "payload": payload,
        "prior_state": None,
        "timestamp": timestamp.isoformat(),
    }
    chained = chain_event(prev_hash, raw)
    return LatticeEvent(
        event_id=event_id,
        timestamp=timestamp,
        event_type=event_type,
        actor="lattice-replication",
        target_id=target_id,
        payload=payload,
        prev_hash=chained["prev_hash"],
        event_hash=chained["event_hash"],
    )


def build_history(
    decision_id: str,
    *,
    policy: DecisionPolicy,
    affected: Mapping[str, str],
    deadline: datetime,
    ballots: Sequence[SignedBallot],
    now: datetime | None = None,
) -> list[LatticeEvent]:
    """Chain a decision snapshot and its signed ballots into one signed history."""
    timestamp = ensure_utc(now) if now is not None else utc_now()
    events = [
        _chained_event(
            f"{decision_id}:decision",
            DECISION_OPENED,
            decision_id,
            _decision_payload(policy, affected, deadline),
            timestamp,
            GENESIS_HASH,
        )
    ]
    for index, ballot in enumerate(ballots):
        if ballot.proposal_id != decision_id:
            raise ValueError("ballot proposal_id does not match the decision.")
        events.append(
            _chained_event(
                f"{decision_id}:ballot:{index}",
                BALLOT_CAST,
                decision_id,
                _ballot_payload(ballot),
                timestamp,
                events[-1].event_hash,
            )
        )
    return events


def _ballot_from_payload(event: LatticeEvent) -> SignedBallot:
    payload = event.payload
    return SignedBallot(
        voter_id=str(payload["voter_id"]),
        proposal_id=str(payload["proposal_id"]),
        policy_version=str(payload["policy_version"]),
        proposal_version=int(payload["proposal_version"]),
        decision=str(payload["decision"]),
        sequence=int(payload["sequence"]),
        idempotency_key=str(payload["idempotency_key"]),
        signature=str(payload["signature"]),
        evidence=tuple(payload.get("evidence") or ()),
    )


def verify_history(history: Sequence[LatticeEvent], *, ballot_verifier: BallotVerifier) -> None:
    """Validate the hash chain and every ballot signature; raise on any break."""
    if not history:
        raise ValueError("event history is empty")
    if not verify_chain(list(history)):
        raise ValueError("event hash chain is broken")
    if history[0].event_type != DECISION_OPENED:
        raise ValueError("event history must start with a decision")
    opening = history[0]
    for event in history[1:]:
        if event.event_type != BALLOT_CAST:
            raise ValueError(f"unexpected event type: {event.event_type}")
        ballot = _ballot_from_payload(event)
        if (
            event.target_id != opening.target_id
            or ballot.proposal_id != opening.target_id
            or ballot.policy_version != opening.payload["policy_version"]
            or ballot.proposal_version != opening.payload["proposal_version"]
            or ballot.voter_id not in opening.payload["affected"]
        ):
            raise ValueError("ballot outside decision snapshot")
        if not ballot_verifier(ballot):
            raise ValueError("ballot signature rejected")


async def replay(store: SQLiteLattice, history: Sequence[LatticeEvent]) -> None:
    """Append an already verified history. This storage helper does not verify signatures."""
    for event in history:
        await store.append_signed_event(event)


async def derive_all(
    stores: Sequence[SQLiteLattice], decision_id: str, *, now: datetime | None = None
) -> DecisionOutcome:
    """Derive from each store independently; refuse a split-brain outcome."""
    if len(stores) < 3:
        raise ValueError("replication requires at least three peer stores")
    # Equal counts can hide different voters, evidence or governing policies.
    records = [await store.get_decision_record(decision_id) for store in stores]
    if any(record != records[0] for record in records[1:]):
        raise ValueError("split-brain: peer stores have different decision records")
    instant = now if now is not None else utc_now()
    outcomes = [
        evaluate_decision(policy, affected, ballots, deadline, now=instant, decision_id=decision_id)
        for policy, affected, deadline, ballots in records
    ]
    if len(set(outcomes)) != 1:
        raise ValueError("split-brain: peer stores derived different outcomes")
    return outcomes[0]


async def replicate(
    stores: Sequence[SQLiteLattice],
    history: Sequence[LatticeEvent],
    decision_id: str,
    *,
    now: datetime | None = None,
    ballot_verifier: BallotVerifier,
) -> ReplicaOutcome:
    """Replay a signed history into >=3 stores and accept only unanimity."""
    if len(stores) < 3:
        raise ValueError("replication requires at least three peer stores")
    if history and history[0].target_id != decision_id:
        raise ValueError("history does not match requested decision")
    verify_history(history, ballot_verifier=ballot_verifier)
    for store in stores:
        await replay(store, history)
    return ReplicaOutcome(
        decision_id=decision_id,
        outcome=await derive_all(stores, decision_id, now=now),
        peer_count=len(stores),
    )


__all__ = [
    "BALLOT_CAST",
    "DECISION_OPENED",
    "ReplicaOutcome",
    "build_history",
    "derive_all",
    "replay",
    "replicate",
    "verify_history",
]

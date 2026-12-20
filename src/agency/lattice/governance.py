"""Consensus protocol for multi-agent governance (Lattice Brief 3).

Implements SPEC_LATTICE.md section 7.1: proposals are opened, agents cast
reputation-weighted votes, and the engine resolves a proposal as soon as
quorum is reached. The in-memory store is the source of truth; every
mutation is serialized through an ``asyncio.Lock`` (one atomic step per
vote/cast) and mirrored best-effort to the lattice backend via
``create_node`` / ``add_edge`` so the event log stays complete.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import structlog

from agency.lattice.backends.base import LatticeBackend
from agency.lattice.models import (
    ConsensusProposal,
    EdgeType,
    NodeType,
    Vote,
    ensure_utc,
    utc_now,
)
from agency.lattice.reputation import ReputationEngine

#: Proposal kinds supported by :meth:`GovernanceEngine.submit_proposal`.
PROPOSAL_TYPES: frozenset[str] = frozenset(
    {"spawn_agent", "replace_agent", "policy_change", "agent_restart"}
)

#: Vote decisions accepted by :meth:`GovernanceEngine.cast_vote`.
VOTE_DECISIONS: frozenset[str] = frozenset({"approve", "deny", "abstain"})

#: ADR-005 combined decision rule defaults.
DEFAULT_APPROVE_THRESHOLD: float = 0.66
DEFAULT_POLICY_VERSION: str = "lattice-policy/1"
DECISION_KINDS: frozenset[str] = frozenset({"general", "memory_access"})

log = structlog.get_logger(__name__)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


@dataclass(frozen=True)
class DecisionPolicy:
    """Version-bound policy snapshot for one consequential decision (ADR-005)."""

    policy_version: str
    proposal_version: int
    approve_threshold: float
    kind: str
    owner_id: str = ""
    consumers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.policy_version:
            raise ValueError("policy_version must not be empty.")
        if self.proposal_version < 1:
            raise ValueError("proposal_version must be >= 1.")
        if not 0.0 < self.approve_threshold <= 1.0:
            raise ValueError("approve_threshold must be within (0.0, 1.0].")
        if self.kind not in DECISION_KINDS:
            raise ValueError(f"kind {self.kind!r} must be general|memory_access.")


@dataclass(frozen=True)
class SignedBallot:
    """Attributed, version-bound ballot with monotonic sequence and idempotency key."""

    voter_id: str
    proposal_id: str
    policy_version: str
    proposal_version: int
    decision: str
    sequence: int
    idempotency_key: str
    signature: str
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.voter_id:
            raise ValueError("voter_id must not be empty.")
        if not self.proposal_id:
            raise ValueError("proposal_id must not be empty.")
        if not self.policy_version:
            raise ValueError("policy_version must not be empty.")
        if self.decision not in VOTE_DECISIONS:
            raise ValueError(f"decision {self.decision!r} must be approve|deny|abstain.")
        if self.sequence < 1:
            raise ValueError("sequence must be >= 1.")
        if not self.idempotency_key:
            raise ValueError("idempotency_key must not be empty.")
        if not self.signature:
            raise ValueError("signature must not be empty.")


@dataclass(frozen=True)
class DecisionOutcome:
    """Deterministic result derived only from a recorded decision's evidence."""

    status: str
    granted: bool
    approve_count: int
    deny_count: int
    abstain_count: int
    affected_count: int
    missing_voters: tuple[str, ...]
    reasons: tuple[str, ...]
    decision_id: str = ""


def evaluate_decision(
    policy: DecisionPolicy,
    affected: Mapping[str, str],
    ballots: Iterable[SignedBallot],
    deadline: datetime,
    *,
    now: datetime | None = None,
    decision_id: str = "",
) -> DecisionOutcome:
    """Tally a decision from recorded evidence only; never from caller input."""
    voter_ids = tuple(affected)
    recorded: dict[str, SignedBallot] = {}
    for ballot in ballots:
        if ballot.voter_id not in affected:
            continue
        previous = recorded.get(ballot.voter_id)
        if previous is None or ballot.sequence > previous.sequence:
            recorded[ballot.voter_id] = ballot

    missing = tuple(voter for voter in voter_ids if voter not in recorded)
    approve = sum(1 for ballot in recorded.values() if ballot.decision == "approve")
    deny = sum(1 for ballot in recorded.values() if ballot.decision == "deny")
    abstain = sum(1 for ballot in recorded.values() if ballot.decision == "abstain")
    affected_count = len(voter_ids)
    majority = approve * 2 > affected_count
    threshold_ok = affected_count > 0 and approve / affected_count >= policy.approve_threshold

    reasons: list[str] = []
    veto = False
    if policy.kind == "memory_access":
        for voter, ballot in recorded.items():
            if ballot.decision != "deny":
                continue
            if voter == policy.owner_id:
                veto = True
                reasons.append("owner deny veto")
            elif voter in policy.consumers:
                veto = True
                reasons.append("consumer deny veto")

    counts = (approve, deny, abstain, affected_count, missing)
    expired = (now if now is not None else utc_now()) >= ensure_utc(deadline)
    if missing and not expired:
        return DecisionOutcome("open", False, *counts, ("missing affected input",), decision_id)
    if expired:
        return DecisionOutcome(
            "expired", False, *counts, (*reasons, "deadline exceeded"), decision_id
        )
    if veto:
        return DecisionOutcome("denied", False, *counts, tuple(reasons), decision_id)
    if majority and threshold_ok:
        return DecisionOutcome(
            "passed", True, *counts, ("majority and approve threshold met",), decision_id
        )
    if not majority:
        reasons.append("no simple majority")
    if not threshold_ok:
        reasons.append("approve threshold not met")
    return DecisionOutcome("denied", False, *counts, tuple(reasons), decision_id)


@dataclass(frozen=True)
class DecisionEscalation:
    """One bounded escalation for an overdue decision, attributed to its owner."""

    decision_id: str
    owner_id: str
    proposer_id: str
    deadline: datetime
    raised_at: datetime
    reason: str = "decision deadline passed while open"


@dataclass
class _DecisionRecord:
    policy: DecisionPolicy
    affected: dict[str, str]
    deadline: datetime
    proposal: ConsensusProposal
    ballots: list[SignedBallot] = field(default_factory=list)
    result: dict[str, Any] | None = None
    escalation: DecisionEscalation | None = None


class GovernanceEngine:
    """Consensus protocol for multi-agent governance."""

    def __init__(
        self,
        lattice: LatticeBackend,
        reputation: ReputationEngine | None = None,
        ballot_verifier: Callable[[SignedBallot], bool] | None = None,
    ) -> None:
        self.lattice = lattice
        self.reputation = reputation if reputation is not None else ReputationEngine(lattice)
        self._proposals: dict[str, ConsensusProposal] = {}
        self._payloads: dict[str, dict[str, Any]] = {}
        self._decisions: dict[str, _DecisionRecord] = {}
        self._ballot_keys: dict[tuple[str, str], tuple[str, str, int]] = {}
        self._ballot_seq: dict[tuple[str, str], int] = {}
        self._ballot_verifier = ballot_verifier
        self._lock = asyncio.Lock()

    async def submit_proposal(
        self,
        proposer_id: str,
        proposal_type: str,
        payload: dict[str, Any],
        quorum: float = 0.66,
        ttl_seconds: int = 3600,
        eligible_voters: list[str] | None = None,
    ) -> str:
        """Submit a governance proposal and return its proposal ID."""
        if not proposer_id:
            raise ValueError("proposer_id must not be empty.")
        if proposal_type not in PROPOSAL_TYPES:
            raise ValueError(
                f"proposal_type {proposal_type!r} must be one of {sorted(PROPOSAL_TYPES)}."
            )
        if not 0.0 < quorum <= 1.0:
            raise ValueError("quorum must be within (0.0, 1.0].")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0.")
        proposal_id = _new_id("prop")
        now = utc_now()
        proposal = ConsensusProposal(
            proposal_id=proposal_id,
            proposer_id=proposer_id,
            proposal_type=proposal_type,
            quorum_required=float(quorum),
            votes=[],
            eligible_voters=list(eligible_voters or []),
            status="open",
            expires_at=ensure_utc(now + timedelta(seconds=ttl_seconds)),
        )
        async with self._lock:
            self._proposals[proposal_id] = proposal
            self._payloads[proposal_id] = dict(payload)
        await self._mirror_proposal(proposal, dict(payload))
        return proposal_id

    async def cast_vote(
        self,
        voter_id: str,
        proposal_id: str,
        decision: str,  # 'approve', 'deny', 'abstain'
        evidence: list[str] | None = None,
    ) -> dict[str, Any]:
        """Cast a vote; auto-resolves the proposal when quorum is reached.

        Returns ``{'status': ..., 'quorum_reached': bool}``. No voter
        (including ``user``) resolves immediately; resolution is by
        quorum only. Voting on an expired proposal marks it expired;
        voting on an already resolved proposal raises ``ValueError``.
        """
        if not voter_id:
            raise ValueError("voter_id must not be empty.")
        if decision not in VOTE_DECISIONS:
            raise ValueError(f"decision {decision!r} must be approve|deny|abstain.")
        weight = await self.reputation.vote_weight(voter_id)
        async with self._lock:
            proposal = self._require_locked(proposal_id)
            if proposal.status != "open":
                if proposal.status == "expired" or self._is_expired_locked(proposal):
                    self._mark_locked(proposal, "expired")
                    already_expired = True
                else:
                    raise ValueError(f"proposal {proposal_id} is already {proposal.status}.")
            elif self._is_expired_locked(proposal):
                self._mark_locked(proposal, "expired")
                already_expired = True
            else:
                already_expired = False
            if already_expired:
                await self._mirror_resolution_locked(proposal)
                return {"status": "expired", "quorum_reached": False}
            # One vote per voter: a re-vote replaces the earlier ballot.
            votes = [v for v in proposal.votes if v.voter_id != voter_id]
            votes.append(
                Vote(
                    voter_id=voter_id,
                    proposal_id=proposal_id,
                    decision=decision,
                    evidence=list(evidence or []),
                    weight=float(weight),
                    timestamp=utc_now(),
                )
            )
            proposal.votes = votes
            # No voter (including "user") resolves immediately: quorum only.
            resolved = await self._apply_quorum_locked(proposal)
            status = proposal.status
        await self._mirror_vote(proposal_id, voter_id, decision, weight, list(evidence or []))
        if status != "open":
            await self._mirror_resolution(proposal_id)
        return {"status": status, "quorum_reached": resolved and status == "passed"}

    async def resolve_proposal(self, proposal_id: str) -> str:
        """Tally reputation-weighted votes and resolve the proposal.

        Returns ``'passed'``, ``'denied'``, or ``'expired'``. An explicit
        resolve is decisive: a non-expired proposal without approve-quorum
        is denied.
        """
        async with self._lock:
            proposal = self._require_locked(proposal_id)
            if proposal.status != "open":
                return proposal.status
            if self._is_expired_locked(proposal):
                self._mark_locked(proposal, "expired")
            elif await self._meets_quorum_locked(proposal):
                self._mark_locked(proposal, "passed")
            else:
                self._mark_locked(proposal, "denied")
            status = proposal.status
        await self._mirror_resolution(proposal_id)
        return status

    async def check_quorum(self, proposal_id: str) -> bool:
        """Return True when approve-quorum is reached (auto-resolves).

        Eligible-set: approve_weight / total_eligible_weight >= quorum
        (abstain excluded from numerator; denominator is eligible weight,
        not cast votes). Legacy fallback (no eligible set): approve /
        (approve + deny). Expired proposals are marked expired.
        """
        async with self._lock:
            proposal = self._require_locked(proposal_id)
            if proposal.status != "open":
                return proposal.status == "passed"
            if self._is_expired_locked(proposal):
                self._mark_locked(proposal, "expired")
                expired = True
            else:
                expired = False
                reached = await self._meets_quorum_locked(proposal)
                if reached:
                    self._mark_locked(proposal, "passed")
            status = proposal.status
        if expired or status != "open":
            await self._mirror_resolution(proposal_id)
        return status == "passed"

    async def get_proposal_status(self, proposal_id: str) -> ConsensusProposal:
        """Return a copy of the full proposal with all votes."""
        async with self._lock:
            proposal = self._require_locked(proposal_id)
            return ConsensusProposal.from_dict(proposal.to_dict())

    async def list_open_proposals(self) -> list[ConsensusProposal]:
        """List all proposals with status ``'open'``."""
        async with self._lock:
            return [
                ConsensusProposal.from_dict(p.to_dict())
                for p in self._proposals.values()
                if p.status == "open"
            ]

    # -- ADR-005 combined decision rule ---------------------------------- #

    def _require_decision(self, decision_id: str) -> _DecisionRecord:
        try:
            return self._decisions[decision_id]
        except KeyError:
            raise KeyError(f"unknown decision: {decision_id}") from None

    async def open_decision(
        self,
        proposer_id: str,
        *,
        kind: str,
        affected: Mapping[str, str],
        policy_version: str = DEFAULT_POLICY_VERSION,
        proposal_version: int = 1,
        approve_threshold: float = DEFAULT_APPROVE_THRESHOLD,
        owner_id: str | None = None,
        consumers: Iterable[str] = (),
        ttl_seconds: int = 3600,
        deadline: datetime | None = None,
    ) -> str:
        """Snapshot the affected set, policy version and threshold for a decision."""
        if not proposer_id:
            raise ValueError("proposer_id must not be empty.")
        if kind not in DECISION_KINDS:
            raise ValueError(f"kind {kind!r} must be general|memory_access.")
        if not affected:
            raise ValueError("affected set must not be empty.")
        if any(not member or not reason for member, reason in affected.items()):
            raise ValueError("affected members and reasons must not be empty.")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0.")

        policy = DecisionPolicy(
            policy_version=policy_version,
            proposal_version=proposal_version,
            approve_threshold=approve_threshold,
            kind=kind,
            owner_id=owner_id or "",
            consumers=tuple(consumers),
        )
        if kind == "memory_access":
            if not policy.owner_id or policy.owner_id not in affected:
                raise ValueError("owner_id must be a member of the affected set.")
            if any(consumer not in affected for consumer in policy.consumers):
                raise ValueError("consumers must be members of the affected set.")

        expires = (
            ensure_utc(deadline)
            if deadline is not None
            else ensure_utc(utc_now() + timedelta(seconds=ttl_seconds))
        )
        proposal = ConsensusProposal(
            proposal_id=_new_id("prop"),
            proposer_id=proposer_id,
            proposal_type=kind,
            quorum_required=policy.approve_threshold,
            votes=[],
            eligible_voters=list(affected),
            status="open",
            expires_at=expires,
        )
        record = _DecisionRecord(policy, dict(affected), expires, proposal)
        async with self._lock:
            self._decisions[proposal.proposal_id] = record
            self._proposals[proposal.proposal_id] = proposal
        await self._mirror_proposal(
            proposal,
            {
                "kind": kind,
                "policy_version": policy.policy_version,
                "proposal_version": policy.proposal_version,
                "affected": dict(affected),
            },
        )
        return proposal.proposal_id

    async def cast_ballot(self, decision_id: str, ballot: SignedBallot) -> dict[str, Any]:
        """Record a signed, version-bound ballot; resolve only from recorded evidence."""
        if ballot.proposal_id != decision_id:
            raise ValueError("ballot proposal_id does not match the decision.")
        record = self._require_decision(decision_id)
        if ballot.policy_version != record.policy.policy_version:
            raise ValueError("ballot policy_version does not match the recorded policy.")
        if ballot.proposal_version != record.policy.proposal_version:
            raise ValueError("ballot proposal_version does not match the recorded policy.")
        if ballot.voter_id not in record.affected:
            raise ValueError("ballot voter is not in the affected set.")
        if self._ballot_verifier is not None and not self._ballot_verifier(ballot):
            raise ValueError("ballot signature rejected.")

        key = (decision_id, ballot.idempotency_key)
        async with self._lock:
            if key in self._ballot_keys:
                if self._ballot_keys[key] != (ballot.voter_id, ballot.decision, ballot.sequence):
                    raise ValueError("idempotency key reused for a different ballot.")
                assert record.result is not None
                return dict(record.result)
            seq_key = (decision_id, ballot.voter_id)
            if ballot.sequence <= self._ballot_seq.get(seq_key, 0):
                raise ValueError("ballot sequence must be strictly monotonic per voter.")
            record.ballots.append(ballot)
            self._ballot_keys[key] = (ballot.voter_id, ballot.decision, ballot.sequence)
            self._ballot_seq[seq_key] = ballot.sequence
            outcome = evaluate_decision(
                record.policy,
                record.affected,
                record.ballots,
                record.deadline,
                decision_id=decision_id,
            )
            record.proposal.status = outcome.status
            record.result = {
                "status": outcome.status,
                "outcome": outcome,
                "quorum_reached": outcome.granted,
            }
            result = dict(record.result)
        await self._mirror_vote(
            decision_id, ballot.voter_id, ballot.decision, 1.0, list(ballot.evidence)
        )
        if result["status"] != "open":
            await self._mirror_resolution(decision_id)
        return result

    async def resolve_decision(self, decision_id: str) -> str:
        """Resolve a decision from its recorded ballots; blocked decisions stay open."""
        record = self._require_decision(decision_id)
        async with self._lock:
            outcome = evaluate_decision(
                record.policy,
                record.affected,
                record.ballots,
                record.deadline,
                decision_id=decision_id,
            )
            record.proposal.status = outcome.status
            status = outcome.status
        if status != "open":
            await self._mirror_resolution(decision_id)
        return status

    async def get_decision_outcome(self, decision_id: str) -> DecisionOutcome:
        """Compute the current outcome without mutating the decision."""
        record = self._require_decision(decision_id)
        async with self._lock:
            return evaluate_decision(
                record.policy,
                record.affected,
                record.ballots,
                record.deadline,
                decision_id=decision_id,
            )

    async def get_decision_snapshot(self, decision_id: str) -> dict[str, Any]:
        """Return the recorded policy, affected set with reasons, deadline and ballots."""
        record = self._require_decision(decision_id)
        async with self._lock:
            return {
                "policy": record.policy,
                "affected": dict(record.affected),
                "deadline": record.deadline,
                "ballots": list(record.ballots),
            }

    # -- owner escalation ------------------------------------------------ #

    async def sweep_escalations(self, *, now: datetime | None = None) -> list[DecisionEscalation]:
        """Record at most one escalation per decision still open past its deadline.

        An answered (passed/denied) or already closed decision is never
        escalated, and repeating the sweep returns ``[]`` for decisions that
        were already escalated.
        """
        moment = ensure_utc(now) if now is not None else utc_now()
        raised: list[DecisionEscalation] = []
        async with self._lock:
            for decision_id, record in self._decisions.items():
                if record.escalation is not None or record.proposal.status != "open":
                    continue
                deadline = ensure_utc(record.deadline)
                if moment < deadline:
                    continue
                escalation = DecisionEscalation(
                    decision_id=decision_id,
                    owner_id=record.policy.owner_id or record.proposal.proposer_id,
                    proposer_id=record.proposal.proposer_id,
                    deadline=deadline,
                    raised_at=moment,
                )
                record.escalation = escalation
                raised.append(escalation)
        for escalation in raised:
            await self._mirror_escalation(escalation)
        return raised

    async def list_escalations(self, owner_id: str | None = None) -> list[DecisionEscalation]:
        """Escalations surfaced to ``owner_id`` (every owner when omitted)."""
        async with self._lock:
            records = [
                record.escalation
                for record in self._decisions.values()
                if record.escalation is not None
            ]
        if owner_id is not None:
            records = [record for record in records if record.owner_id == owner_id]
        return records

    # -- tally helpers (call with self._lock held) ---------------------- #

    def _require_locked(self, proposal_id: str) -> ConsensusProposal:
        try:
            return self._proposals[proposal_id]
        except KeyError:
            raise KeyError(f"unknown proposal: {proposal_id}") from None

    @staticmethod
    def _is_expired_locked(proposal: ConsensusProposal) -> bool:
        return utc_now() >= ensure_utc(proposal.expires_at)

    @staticmethod
    def _mark_locked(proposal: ConsensusProposal, status: str) -> None:
        proposal.status = status

    @staticmethod
    def _tally_locked(proposal: ConsensusProposal) -> tuple[float, float]:
        approve = sum(v.weight for v in proposal.votes if v.decision == "approve")
        deny = sum(v.weight for v in proposal.votes if v.decision == "deny")
        return approve, deny

    def _approve_ratio_locked(self, proposal: ConsensusProposal) -> float | None:
        approve, deny = self._tally_locked(proposal)
        total = approve + deny
        if total <= 0.0:
            return None
        return approve / total

    async def _total_eligible_weight_locked(self, proposal: ConsensusProposal) -> float | None:
        """Total live weight of the eligible set; None when unset (legacy)."""
        if not proposal.eligible_voters:
            return None
        total = 0.0
        for voter_id in proposal.eligible_voters:
            try:
                total += float(await self.reputation.vote_weight(voter_id))
            except Exception:  # noqa: BLE001
                total += 0.5
        return total

    async def _meets_quorum_locked(self, proposal: ConsensusProposal) -> bool:
        approve, _deny = self._tally_locked(proposal)
        eligible_total = await self._total_eligible_weight_locked(proposal)
        if eligible_total is not None:
            # Eligible-set quorum: approve / eligible >= quorum.
            # Abstain excluded from numerator; denominator is eligible
            # weight (not cast votes), so participation is implicit.
            if eligible_total <= 0.0 or approve <= 0.0:
                return False
            return approve / eligible_total >= proposal.quorum_required
        ratio = self._approve_ratio_locked(proposal)
        if ratio is None:
            return False
        return ratio >= proposal.quorum_required

    async def _apply_quorum_locked(self, proposal: ConsensusProposal) -> bool:
        """Resolve on approve-quorum; return True when resolved to passed."""
        if await self._meets_quorum_locked(proposal):
            self._mark_locked(proposal, "passed")
            return True
        return False

    # -- backend mirroring (best-effort, never raises) ------------------ #

    async def _mirror_proposal(self, proposal: ConsensusProposal, payload: dict[str, Any]) -> None:
        create_node = getattr(self.lattice, "create_node", None)
        if create_node is None:
            return
        try:
            await create_node(
                NodeType.DECISION,
                {
                    "proposal_id": proposal.proposal_id,
                    "proposer_id": proposal.proposer_id,
                    "proposal_type": proposal.proposal_type,
                    "quorum_required": proposal.quorum_required,
                    "eligible_voters": list(proposal.eligible_voters),
                    "status": proposal.status,
                    "expires_at": proposal.expires_at.isoformat(),
                    "payload": payload,
                },
                actor=proposal.proposer_id,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort backend mirror
            log.debug("lattice.governance.mirror_proposal_skipped", error=str(exc))

    async def _mirror_vote(
        self,
        proposal_id: str,
        voter_id: str,
        decision: str,
        weight: float,
        evidence: list[str],
    ) -> None:
        """Mirror a vote as an edge so every vote creates a backend event."""
        add_edge = getattr(self.lattice, "add_edge", None)
        if add_edge is None:
            return
        try:
            await add_edge(
                voter_id,
                proposal_id,
                EdgeType.VOTED_ON,
                {"decision": decision, "weight": float(weight), "evidence": evidence},
                actor=voter_id,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort backend mirror
            log.debug("lattice.governance.mirror_vote_skipped", error=str(exc))

    async def _mirror_resolution(self, proposal_id: str) -> None:
        async with self._lock:
            proposal = self._proposals.get(proposal_id)
            snapshot = ConsensusProposal.from_dict(proposal.to_dict()) if proposal else None
        if snapshot is not None:
            await self._mirror_resolution_locked(snapshot)

    async def _mirror_resolution_locked(self, proposal: ConsensusProposal) -> None:
        create_node = getattr(self.lattice, "create_node", None)
        if create_node is None:
            return
        approve, deny = self._tally_locked(proposal)
        try:
            await create_node(
                NodeType.DECISION,
                {
                    "proposal_id": proposal.proposal_id,
                    "resolution": proposal.status,
                    "approve_weight": approve,
                    "deny_weight": deny,
                    "vote_count": len(proposal.votes),
                },
                actor="governance",
            )
        except Exception as exc:  # noqa: BLE001 - best-effort backend mirror
            log.debug("lattice.governance.mirror_resolution_skipped", error=str(exc))

    async def _mirror_escalation(self, escalation: DecisionEscalation) -> None:
        """Mirror an escalation as an attributed event; best-effort."""
        create_node = getattr(self.lattice, "create_node", None)
        if create_node is None:
            return
        try:
            await create_node(
                NodeType.EVENT,
                {
                    "event_type": "decision_escalated",
                    "decision_id": escalation.decision_id,
                    "owner_id": escalation.owner_id,
                    "proposer_id": escalation.proposer_id,
                    "deadline": escalation.deadline.isoformat(),
                    "raised_at": escalation.raised_at.isoformat(),
                    "reason": escalation.reason,
                },
                actor="lattice-escalation",
            )
        except Exception as exc:  # noqa: BLE001 - best-effort backend mirror
            log.debug("lattice.governance.mirror_escalation_skipped", error=str(exc))


__all__ = [
    "DECISION_KINDS",
    "DEFAULT_APPROVE_THRESHOLD",
    "DEFAULT_POLICY_VERSION",
    "PROPOSAL_TYPES",
    "VOTE_DECISIONS",
    "DecisionEscalation",
    "DecisionOutcome",
    "DecisionPolicy",
    "GovernanceEngine",
    "SignedBallot",
    "evaluate_decision",
]

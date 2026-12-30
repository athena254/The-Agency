"""Lab-only count and factory draft missions. The caller retains the trusted decision ID."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from agency.lab.mission_dependencies import discover_consumers, record_dependencies
from agency.lab.mission_registry import rebuild_registry
from agency.lattice.api import RelationshipGraph
from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.ballot_verifier import BallotVerifier, sign_ballot
from agency.lattice.governance import (
    DecisionOutcome,
    DecisionPolicy,
    SignedBallot,
    evaluate_decision,
)
from agency.lattice.models import utc_now
from agency.lattice.replication import build_history, replicate
from agency.lattice.resource_guard import resource_digest
from agency.peers.canonical import MAX_AFFECTED_CONSUMERS, digest_json
from agency.peers.identities import PeerIdentity, PeerPublicKey
from agency.skills import SkillSpec, SkillStatus

TASK_ID = "mission:character-count"
TEXT = "Lattice peers"
RESOURCE = "resource_character_count"
_POLICY = DecisionPolicy("lattice-policy/1", 1, 0.66, "general")


def count_skill() -> SkillSpec:
    """Fixed local fixture. No catalog entry or external code is installed."""
    return SkillSpec(
        skill_id="character-count",
        version="1.0.0",
        name="Character count",
        description="Count characters in a local fixture",
        implementation="count",
        permissions=("fixture.count",),
        status=SkillStatus.PUBLISHED,
    )


def count_digest() -> str:
    return resource_digest(
        "skill.execute", {"skill": count_skill().to_dict(), "inputs": {"text": TEXT}}
    )


COUNT = "skill.execute"
DRAFT = "factory.create"


def mission_scope(action: str) -> tuple[str, str]:
    if action == COUNT:
        return TASK_ID, RESOURCE
    if action == DRAFT:
        return "mission:factory-create", "resource_factory_create"
    raise ValueError("unsupported lab action")


def _terms(action: str) -> dict[str, object]:
    if action == COUNT:
        return {"text": TEXT, "skill_execution": count_digest()}
    if action == DRAFT:
        from agency.lab.mission_factory import draft_digest, draft_payload

        return {"action": DRAFT, "blueprint": draft_payload(), "factory_creation": draft_digest()}
    raise ValueError("unsupported lab action")


def _project(
    keys: dict[str, PeerPublicKey], specialist: str, consumers: list[str], action: str = COUNT
) -> dict[str, str]:
    """Only this fixture's specialist owns the result. Every other voter consumes it."""
    if (
        not 2 <= len(keys) <= MAX_AFFECTED_CONSUMERS
        or len(consumers) != len(keys) - 1
        or {specialist, *consumers} != set(keys)
    ):
        raise ValueError("incomplete or unregistered mission relationships")
    task, resource = mission_scope(action)
    graph = RelationshipGraph()
    graph.record(
        resource,
        specialist,
        "owner",
        "character-count specialist" if action == COUNT else "draft proposer",
    )
    for consumer in consumers:
        graph.record(
            resource,
            consumer,
            "consumer",
            f"consumes count from {specialist}"
            if action == COUNT
            else f"reviews draft from {specialist}",
        )
    snapshot = graph.snapshot_for(resource, task)
    return {member.identity: member.reason for member in snapshot.members}


def _snapshot(
    keys: dict[str, PeerPublicKey],
    deadline: datetime,
    specialist: str,
    consumers: list[str],
    requires_commit: bool,
    context: str | None = None,
    action: str = COUNT,
) -> tuple[str, dict[str, str]]:
    task, resource = mission_scope(action)
    if action == DRAFT and (not requires_commit or not context):
        raise ValueError("factory drafts require a signed committed mission")
    affected = _project(keys, specialist, consumers, action)
    evidence = digest_json(
        {
            **({"request_context": context} if context is not None else {}),
            "task_id": task,
            "requires_commit": requires_commit,
            **_terms(action),
            "resource": resource,
            "keys": sorted(key.fingerprint for key in keys.values()),
            "owner": specialist,
            "consumers": sorted(consumers),
            "affected": affected,
            "deadline": deadline.isoformat(),
            "policy_version": _POLICY.policy_version,
            "proposal_version": _POLICY.proposal_version,
            "kind": _POLICY.kind,
            "threshold": str(_POLICY.approve_threshold),
        }
    )
    return evidence, affected


@dataclass(frozen=True)
class AgentProposal:
    fingerprints: tuple[str, ...]
    deadline: datetime
    request: str
    membership: str
    action: str = COUNT

    def context(self) -> str:
        return digest_json({"request": self.request, "membership": self.membership})

    def keys(self) -> dict[str, PeerPublicKey]:
        public = [PeerPublicKey.from_fingerprint(fp) for fp in self.fingerprints]
        keys = {key.peer_id: key for key in public}
        if not 2 <= len(keys) <= MAX_AFFECTED_CONSUMERS or len(keys) != len(public):
            raise ValueError("invalid agent roster")
        return keys

    def evidence(self) -> str:
        keys = self.keys()
        owner, *consumers = keys
        return _snapshot(keys, self.deadline, owner, consumers, True, self.context(), self.action)[
            0
        ]

    def payload(self) -> dict[str, object]:
        evidence = self.evidence()
        return {
            **asdict(self),
            "fingerprints": list(self.fingerprints),
            "deadline": self.deadline.isoformat(),
            **_terms(self.action),
            "proposal_id": "prop_" + evidence[:32],
            "evidence": [evidence],
            "policy": asdict(_POLICY),
        }

    def verify(self, ballots: list[SignedBallot]) -> None:
        keys = self.keys()
        evidence = self.evidence()
        verify = BallotVerifier(keys, _POLICY.policy_version, _POLICY.proposal_version)
        if utc_now() >= self.deadline:
            raise ValueError("expired proposal")
        for ballot in ballots:
            if (
                ballot.proposal_id != "prop_" + evidence[:32]
                or ballot.evidence != (evidence,)
                or ballot.sequence != 1
                or ballot.idempotency_key != f"{ballot.voter_id}:1"
                or not verify(ballot)
            ):
                raise ValueError("invalid agent ballot")


async def prepare_decision(
    root: Path,
    register: Callable[[str], str],
    *,
    requires_commit: bool,
    missing_input: bool = False,
    participant_count: int = 4,
    participants: list[PeerIdentity] | None = None,
    votes: tuple[str | None, ...] | None = None,
    signed: tuple[AgentProposal, list[SignedBallot]] | None = None,
) -> tuple[str, str]:
    """Create one disposable mission and leave only public voter keys on disk."""
    if type(participant_count) is not int or not 2 <= participant_count <= MAX_AFFECTED_CONSUMERS:
        raise ValueError("invalid mission participant count")
    root.mkdir(parents=True, exist_ok=True)
    action = signed[0].action if signed else COUNT
    task, resource = mission_scope(action)
    context = None
    if signed is not None:
        proposal, ballots = signed
        if not requires_commit or missing_input or votes is not None or participants is not None:
            raise ValueError("cannot mix signed and simulated voting")
        keys = proposal.keys()
        if (
            len(keys) != participant_count
            or len(ballots) != len(keys)
            or {b.voter_id for b in ballots} != set(keys)
        ):
            raise ValueError("incomplete signed roster")
        proposal.verify(ballots)
        specialist, *consumers = keys
        deadline = proposal.deadline
        context = proposal.context()
        evidence, projected = _snapshot(
            keys, deadline, specialist, consumers, True, context, action
        )
        decision_id = "prop_" + evidence[:32]
    else:
        if votes is None:
            votes = ("approve",) * participant_count
            if missing_input:
                votes = (*votes[:-1], None)
        elif (
            missing_input
            or len(votes) != participant_count
            or any(vote not in ("approve", "deny", "abstain", None) for vote in votes)
        ):
            raise ValueError("invalid mission votes")
        voters = (
            [PeerIdentity.generate() for _ in range(participant_count)]
            if participants is None
            else list(participants)
        )
        if (
            len(voters) != participant_count
            or len({v.peer_id for v in voters}) != participant_count
        ):
            raise ValueError("expected distinct mission voters matching participant count")
        specialist = voters[0].peer_id
        consumers = [v.peer_id for v in voters[1:]]
        keys = {v.peer_id: v.public for v in voters}
        deadline = utc_now() + timedelta(minutes=15)
        evidence, projected = _snapshot(keys, deadline, specialist, consumers, requires_commit)
        decision_id = "prop_" + evidence[:32]
        ballots = [
            sign_ballot(
                voter,
                proposal_id=decision_id,
                policy_version=_POLICY.policy_version,
                proposal_version=_POLICY.proposal_version,
                decision=vote,
                sequence=1,
                idempotency_key=f"{voter.peer_id}:1",
                evidence=(evidence,),
            )
            for voter, vote in zip(voters, votes, strict=True)
            if vote is not None
        ]
    registration_hash = register(decision_id)
    history = build_history(
        decision_id,
        policy=_POLICY,
        affected=projected,
        deadline=deadline,
        ballots=ballots,
    )
    with (root / "mission-keys.json").open("x", encoding="utf-8") as file:
        json.dump(sorted(key.fingerprint for key in keys.values()), file)
    with (root / "mission-roles.json").open("x", encoding="utf-8") as file:
        json.dump(
            {
                "owner": specialist,
                "consumers": consumers,
                **({"context": context} if context else {}),
            },
            file,
        )
    async with AsyncExitStack() as stack:
        stores = [SQLiteLattice(str(root / f"peer-{i}.db")) for i in range(4)]
        for store in stores:
            await store.initialize()
            stack.push_async_callback(store.close)
        await replicate(stores, history, decision_id, ballot_verifier=BallotVerifier(keys))
        for store in stores:
            await record_dependencies(store, task, resource, specialist, consumers)
    return decision_id, registration_hash


async def recover_decision(
    root: Path, decision_id: str, *, requires_commit: bool, action: str = COUNT
) -> tuple[DecisionOutcome, DecisionPolicy, dict[str, str], str]:
    """Recheck the exact persisted ballots before evaluating the recovered vote."""
    task, resource = mission_scope(action)
    fingerprints = json.loads((root / "mission-keys.json").read_text(encoding="utf-8"))
    if not isinstance(fingerprints, list) or not 2 <= len(fingerprints) <= MAX_AFFECTED_CONSUMERS:
        raise ValueError("invalid number of distinct mission voters")
    public = [PeerPublicKey.from_fingerprint(fp) for fp in fingerprints]
    keys = {key.peer_id: key for key in public}
    if len(keys) != len(public):
        raise ValueError("expected distinct mission voters")
    roles = json.loads((root / "mission-roles.json").read_text(encoding="utf-8"))
    context = roles.pop("context", None) if isinstance(roles, dict) else None
    if not isinstance(roles, dict) or set(roles) != {"owner", "consumers"}:
        raise ValueError("invalid mission roles")
    specialist, consumers = roles["owner"], roles["consumers"]
    if (
        not isinstance(specialist, str)
        or not isinstance(consumers, list)
        or not all(isinstance(c, str) for c in consumers)
    ):
        raise ValueError("invalid mission roles")
    records = []
    for i in range(4):
        path = root / f"peer-{i}.db"
        if not path.is_file():
            raise FileNotFoundError(path)
        store = SQLiteLattice(str(path))
        await store.initialize()
        try:
            consumers = await discover_consumers(store, task, resource, specialist, consumers)
            records.append(await store.get_decision_record(decision_id))
        finally:
            await store.close()
    if any(record != records[0] for record in records[1:]):
        raise ValueError("split-brain: mission records differ")
    policy, affected, deadline, ballots = records[0]
    evidence, projected = _snapshot(
        keys, deadline, specialist, consumers, requires_commit, context, action
    )
    if policy != _POLICY or affected != projected or decision_id != "prop_" + evidence[:32]:
        raise ValueError("mission snapshot mismatch")
    verify = BallotVerifier(keys, policy.policy_version, policy.proposal_version)
    for ballot in ballots:
        if (
            ballot.proposal_id != decision_id
            or ballot.evidence != (evidence,)
            or not verify(ballot)
        ):
            raise ValueError("invalid mission ballot")
    outcome = evaluate_decision(policy, affected, ballots, deadline, decision_id=decision_id)
    rebuild_registry(root, decision_id, keys, affected)
    return outcome, policy, affected, specialist

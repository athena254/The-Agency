"""Single-mission fixture. Only offline replay uses disposable issuer keys and synthetic time."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from agency.consensus.fencing import FencingStateStore
from agency.consensus.fencing_commit import GrantFencingCommit
from agency.consensus.grants import ExecutionGrant, GrantLedger
from agency.lab.comet_agency_net import AgencyNetRunner, agency_members
from agency.lab.mission_decision import (
    COUNT,
    DRAFT,
    TASK_ID,
    TEXT,
    count_digest,
    count_skill,
    mission_scope,
    recover_decision,
)
from agency.lab.mission_quorum import replay_registration, require_approval
from agency.lattice.actuator_bridge import DecisionActuatorBridge
from agency.lattice.governance import DecisionOutcome, DecisionPolicy
from agency.lattice.resource_guard import GuardedEffect, ResourceGuard
from agency.peers.canonical import digest_json
from agency.peers.identities import PeerIdentity
from agency.peers.log import PeerLog
from agency.peers.membership import derive_genesis_membership
from agency.skills.executor import OperationRegistry, SkillExecutor

if TYPE_CHECKING:
    from agency.lab.mission import Handoff


def _outcome(decision_id: str, count: int, action: str = COUNT) -> str:
    if action == DRAFT:
        from agency.lab.mission_factory import draft_digest

        return digest_json(
            {
                "decision": decision_id,
                "task": mission_scope(action)[0],
                "factory_creation": draft_digest(),
                "drafts_created": count,
            }
        )
    return digest_json({"decision": decision_id, "task": TASK_ID, "text": TEXT, "count": count})


def verify_receipt(root: Path, decision_id: str, action: str = COUNT) -> int:
    """Reopen both durable stores and independently check the materialized result."""
    if not all((root / name).is_file() for name in ("effect.claim", "fencing.db", "peer.log")):
        raise RuntimeError("uncertain mission, missing durable execution records")
    with FencingStateStore(db_path=root / "fencing.db") as store:
        if len(store.receipts) != 1 or len(store.intents) != 1:
            raise RuntimeError("uncertain mission, expected one intent and one receipt")
        receipt = store.receipts[0]
        intent = store.intents[0]
    _, resource = mission_scope(action)
    if action == DRAFT:
        from agency.lab.mission_factory import verify_draft

        count = verify_draft(root)
    else:
        count = len(TEXT.encode("ascii"))
    if (
        receipt.resource_id != resource
        or receipt.outcome != _outcome(decision_id, count, action)
        or intent.grant_digest != receipt.grant_digest
        or intent.state != "RECEIPTED"
        or intent.token != receipt.fencing_token
        or intent.resource_id != resource
        or (action == COUNT and (root / "count.txt").read_bytes() != str(count).encode("ascii"))
    ):
        raise ValueError("mission receipt or count mismatch")

    claim = json.loads((root / "effect.claim").read_bytes())
    with PeerLog(
        root / "peer.log", peer_id=claim["issuer"], expected_genesis_root=claim["root"]
    ) as log:
        records = log.records()
        if not log.is_healthy or [r.kind for r in records] != [
            "genesis",
            "intent",
            "outcome",
            "executed_grant",
        ]:
            raise RuntimeError("uncertain mission, incomplete execution log")
        if (
            any(r.payload.get("grant_digest") != receipt.grant_digest for r in records[1:])
            or records[2].payload.get("receipt_digest") != receipt.digest()
            or records[2].payload.get("status") != "EXECUTED"
        ):
            raise ValueError("execution log and mission receipt disagree")
    return count


def execute_once(
    root: Path,
    decision: DecisionOutcome,
    policy: DecisionPolicy,
    affected: dict[str, str],
    *,
    pins: Handoff,
    runner: AgencyNetRunner | None,
    height: int | None,
) -> int:
    """Act only after both community approval and independent validator approval."""
    if not decision.granted or decision.status != "passed" or decision.missing_voters:
        raise ValueError("mission decision has not passed")
    if decision.decision_id != pins.decision_id:
        raise ValueError("mission differs from handoff")
    if replay_registration(root, pins.decision_id, pins.membership_root) != pins.registration_hash:
        raise ValueError("registration hash mismatch")
    current, current_policy, current_affected, _ = asyncio.run(
        recover_decision(
            root, pins.decision_id, requires_commit=pins.requires_commit, action=pins.action
        )
    )
    if not current.granted or current_policy != policy or current_affected != affected:
        raise ValueError("mission decision changed before execution")
    decision = current
    require_approval(root, decision.decision_id, expected_root=pins.membership_root)
    _, resource = mission_scope(pins.action)
    if pins.action == DRAFT:
        from agency.lab.mission_factory import draft_digest

        if runner is None or runner.identities or not pins.requires_commit:
            raise ValueError("factory creation requires signed runtime")
        approved = draft_digest()
    else:
        approved = count_digest()
    issuer: PeerIdentity | ExecutionGrant
    if pins.requires_commit:
        if runner is None or type(height) is not int or height < 1:
            raise ValueError("committed mission evidence required")
        from agency.lab.mission_comet import committed_time_ms, verify_committed_mission

        verify_committed_mission(runner, pins, height)
        membership = runner.pinned_membership
        if runner.identities:
            issuer = runner.identities[0]
        else:
            from agency.lab.local_issuer import request_grant

            if (root / "effect.claim").exists():
                return verify_receipt(root, decision.decision_id, pins.action)
            issuer = request_grant(root, pins)
        bft_time_ms = committed_time_ms(runner, height)

        def current_time() -> int:
            return committed_time_ms(runner, runner.rpc(0).latest_height())

    else:
        peers = [PeerIdentity.generate() for _ in range(4)]
        membership = derive_genesis_membership(
            agency_members(peers), policy_version=policy.policy_version
        )
        issuer = peers[0]
        bft_time_ms = 1000

        def current_time() -> int:
            return bft_time_ms

    issuer_id = issuer.issuer_peer_id if isinstance(issuer, ExecutionGrant) else issuer.peer_id
    # Reserve the effect before opening the fencing store or invoking the skill.
    try:
        claim = (root / "effect.claim").open("x", encoding="ascii")
    except FileExistsError:
        return verify_receipt(root, decision.decision_id, pins.action)
    with claim:
        json.dump({"issuer": issuer_id, "root": membership.root}, claim)
        claim.flush()
        os.fsync(claim.fileno())

    def execute_fixture(guard: ResourceGuard) -> str:
        if isinstance(issuer, ExecutionGrant):
            from agency.lab.local_issuer import ready_dispatch

            if ready_dispatch(root) != (pins, height):
                raise ValueError("signed dispatch changed before execution")
        if pins.action == DRAFT:
            from agency.lab.mission_factory import create_draft, verify_draft

            create_draft(root, guard)
            return _outcome(decision.decision_id, verify_draft(root), pins.action)
        operations = OperationRegistry()
        operations.register("count", lambda inputs: len(inputs["text"]))
        executor = SkillExecutor(operations, frozenset({"fixture.count"}), resource_guard=guard)
        result = executor.run(count_skill(), {"text": TEXT})
        if not result.success or type(result.output) is not int:
            raise RuntimeError("count skill failed")
        count = result.output
        with (root / "count.txt").open("xb") as output:
            output.write(str(count).encode("ascii"))
            output.flush()
            os.fsync(output.fileno())
        return _outcome(decision.decision_id, count)

    ledger = GrantLedger(membership=membership)
    genesis = {
        "epoch": membership.epoch,
        "membership_root": membership.root,
        "policy_version": membership.policy_version,
    }
    with (
        FencingStateStore(db_path=root / "fencing.db") as store,
        PeerLog(
            root / "peer.log",
            peer_id=issuer_id,
            genesis=genesis,
            expected_genesis_root=membership.root,
        ) as log,
    ):
        bridge = DecisionActuatorBridge(
            ledger=ledger,
            fencer=GrantFencingCommit(store=store, ledger=ledger),
            log=log,
            issuer=issuer,
        )
        outcome = bridge.execute(
            decision,
            policy,
            affected,
            bft_time_ms=bft_time_ms,
            resource_id=resource,
            executor=GuardedEffect(approved, current_time, execute_fixture),
        )
        if not outcome.ok:
            raise RuntimeError(f"mission execution refused: {outcome.refusal}")
    return verify_receipt(root, decision.decision_id, pins.action)

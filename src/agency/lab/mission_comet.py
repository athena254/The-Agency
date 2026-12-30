"""Commit missions to a four-node Agency lab network."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from pathlib import Path
from time import time_ns
from typing import TYPE_CHECKING

from agency.consensus.app_state import BlockResult
from agency.lab.comet_agency_net import (
    AgencyNetRunner,
    ballot_bytes,
    bft_time_ms_from_header,
    proposal_id,
)
from agency.lab.mission_decision import recover_decision
from agency.lab.mission_quorum import (
    _FILE,
    _load,
    _proposal,
    _registration,
    replay_registration,
    require_approval,
)

if TYPE_CHECKING:
    from agency.lab.mission import Handoff


def _commit(runner: AgencyNetRunner, root: Path, filename: str) -> int:
    authority, ballots, _ = _load(root, filename)
    if authority.membership.root != runner.pinned_membership.root or len(ballots) < 3:
        raise ValueError("invalid mission validator ballots")
    hashes = [runner.broadcast_tx(0, wire.encode("utf-8"))[0] for wire in ballots]
    return max(runner.commit_height(0, item, filename) for item in hashes)


def _verify(runner: AgencyNetRunner, height: int, proposals: tuple[str, ...]) -> BlockResult:
    # Header H+1 commits the application result of H.
    runner.compare_app_hash("mission", height + 1, range(4))
    result: BlockResult = runner.app_hash_oracle("mission", 0, height)
    passed = {
        vote.proposal_id
        for vote in result.decisions
        if vote.outcome == "passed" and vote.approve >= 3
    }
    if result.rejected or not passed.issuperset(proposals):
        raise ValueError("missing committed mission quorum")
    return result


def verify_committed_mission(runner: AgencyNetRunner, pins: Handoff, height: int) -> BlockResult:
    """Check all four live headers and replay the committed application decisions."""
    if runner.pinned_membership.root != pins.membership_root:
        raise ValueError("validator membership changed")
    if type(height) is not int or height < 1:
        raise ValueError("invalid mission height")
    registration = _registration(pins.decision_id)
    execution = _proposal(pins.decision_id)
    result = _verify(runner, height, (registration, execution))
    if height == 1:
        raise ValueError("registration must precede execution")
    previous = _verify(runner, height - 1, (registration,))
    if any(
        vote.proposal_id == execution and vote.outcome == "passed" for vote in previous.decisions
    ):
        raise ValueError("mission already approved before supplied height")
    return result


def _check_inputs(runner: AgencyNetRunner, root: Path, pins: Handoff) -> None:
    if runner.pinned_membership.root != pins.membership_root:
        raise ValueError("validator membership changed")
    if replay_registration(root, pins.decision_id, pins.membership_root) != pins.registration_hash:
        raise ValueError("registration hash mismatch")
    decision, _, _, _ = asyncio.run(
        recover_decision(root, pins.decision_id, requires_commit=True, action=pins.action)
    )
    if pins.requires_commit is not True or not decision.granted:
        raise ValueError("committed mission requires community approval")
    require_approval(root, pins.decision_id, expected_root=pins.membership_root)


def recover_commit_height(runner: AgencyNetRunner, root: Path, pins: Handoff) -> int:
    """Recover a lost journal height from indexed votes without submitting anything."""
    _check_inputs(runner, root, pins)
    rpc = runner.rpc(0)

    def lookup(filename: str) -> int:
        _, ballots, _ = _load(root, filename)
        heights = []
        for ballot in ballots:
            wire = ballot.encode("utf-8")
            result = rpc.tx(hashlib.sha256(wire).hexdigest().upper())
            height = int(result["height"])
            if (
                result["tx_result"]["code"] != 0
                or result["tx"] != base64.b64encode(wire).decode("ascii")
                or height < 1
            ):
                raise ValueError("invalid committed mission transaction")
            heights.append(height)
        return max(heights)

    registration = lookup("registration.json")
    execution = lookup(_FILE)
    if execution <= registration:
        raise ValueError("execution must follow registration")
    verify_committed_mission(runner, pins, execution)
    return execution


def _reviewed_marker(root: Path, pins: Handoff) -> bytes:
    """Only the first selected reviewer may supply the post-execution abstention."""
    authority, ballots, _ = _load(root, _FILE)
    if authority.membership.root != pins.membership_root or not ballots:
        raise ValueError("unexpected marker membership")
    reviewer = authority.submit_ballot(ballots[0].encode("utf-8"))
    wire = (root / "mission-end.json").read_bytes()
    marker = authority.submit_ballot(wire)
    now = time_ns() // 1_000_000
    if (
        marker.sender_peer_id != reviewer.sender_peer_id
        or marker.monotonic_seq != pins.sequence_base + 3
        or marker.payload["proposal_id"] != proposal_id(f"mission-end:{pins.decision_id}")
        or marker.payload["proposal_version"] != 1
        or marker.payload["ballot_seq"] != 1
        or marker.payload["decision"] != "abstain"
        or not marker.envelope["issued_at_ms"] <= now < marker.envelope["expires_at_ms"]
    ):
        raise ValueError("invalid mission marker")
    return wire


def commit_mission(runner: AgencyNetRunner, root: Path, pins: Handoff) -> int:
    """Submit registration then execution on the pinned lab chain."""
    _check_inputs(runner, root, pins)
    marker = (
        ballot_bytes(
            runner.identities[0],
            runner.pinned_membership,
            proposal_id(f"mission-end:{pins.decision_id}"),
            "abstain",
            pins.sequence_base + 3,
        )
        if runner.identities
        else _reviewed_marker(root, pins)
    )
    registration = _commit(runner, root, "registration.json")
    execution = _commit(runner, root, _FILE)
    if execution <= registration:
        raise ValueError("execution must follow registration")
    _verify(runner, registration, (_registration(pins.decision_id),))
    # Empty blocks are off. Force the next header with a distinct abstention.
    tx_hash, _ = runner.broadcast_tx(0, marker)
    if runner.commit_height(0, tx_hash, "mission end") <= execution:
        raise ValueError("missing post-execution header")
    verify_committed_mission(runner, pins, execution)
    return execution


def committed_time_ms(runner: AgencyNetRunner, height: int) -> int:
    """Return the BFT timestamp at a verified mission execution height."""
    block = runner.rpc(0).result("/block", {"height": str(height)})["block"]
    if int(block["header"]["height"]) != height:
        raise ValueError("mission block height mismatch")
    return bft_time_ms_from_header(str(block["header"]["time"]))

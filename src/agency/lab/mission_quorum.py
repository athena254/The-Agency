"""Disposable local validator ballots, separate from affected votes and BFT finality."""

from __future__ import annotations

import json
from pathlib import Path
from time import time_ns

from agency.consensus.app import AgencyApplication
from agency.consensus.app_state import BlockContext
from agency.lab.mission_decision import RESOURCE, TASK_ID, TEXT
from agency.peers.authority import PeerAuthority, PeerRegistry
from agency.peers.canonical import digest_json, validate_proposal_id_format
from agency.peers.identities import PeerIdentity, PeerPublicKey
from agency.peers.membership import derive_genesis_membership

_FILE = "validator-approval.json"


def _proposal(decision_id: str) -> str:
    digest = digest_json(
        {
            "decision_id": validate_proposal_id_format(decision_id),
            "task_id": TASK_ID,
            "resource": RESOURCE,
            "text": TEXT,
        }
    )
    return "prop_" + digest[:32]


def _authority(fingerprints: list[str]) -> PeerAuthority:
    if len(fingerprints) != 4 or len(set(fingerprints)) != 4:
        raise ValueError("expected four distinct validators")
    registry = PeerRegistry()
    members = []
    for fingerprint in fingerprints:
        key = PeerPublicKey.from_fingerprint(fingerprint)
        registry.register_public_key(key.peer_id, fingerprint)
        members.append(
            {
                "peer_id": key.peer_id,
                "public_key": fingerprint,
                "roles": ["validator"],
                "joined_epoch": 1,
            }
        )
    return PeerAuthority(
        derive_genesis_membership(members, policy_version="peer-policy/1"), registry
    )


def _sign(
    validators: list[PeerIdentity], proposal: str, approvals: int, sequence: int
) -> dict[str, object]:
    if type(approvals) is not int or not 0 <= approvals <= 4:
        raise ValueError("expected zero to four approvals")
    keys = [v.fingerprint for v in validators]
    authority = _authority(keys)
    now = time_ns() // 1_000_000
    ballots = [
        authority.make_ballot(
            validator,
            proposal,
            "approve",
            monotonic_seq=sequence,
            issued_at_ms=now,
            expires_at_ms=now + 900_000,
        ).decode("utf-8")
        for validator in validators[:approvals]
    ]
    return {"keys": keys, "ballots": ballots, "time_ms": now}


def _registration(decision_id: str) -> str:
    # The decision ID commits to public keys, roles, scope, policy and deadline.
    return (
        "prop_"
        + digest_json({"register_mission_roster": validate_proposal_id_format(decision_id)})[:32]
    )


def replay_registration(root: Path, decision_id: str, expected_root: str) -> str:
    """Replay the disposable registration block. This does not prove BFT finality."""
    authority, ballots, timestamp = _load(root, "registration.json")
    membership = authority.membership
    if membership.root != expected_root:
        raise ValueError("validator membership changed")
    ctx = BlockContext(1, "lab-mission", timestamp, membership.epoch, membership.root)
    app = AgencyApplication(membership)
    txs = [wire.encode("utf-8") for wire in ballots]
    if app.process_proposal(txs, ctx) != "ACCEPT":
        raise ValueError("invalid registration block")
    result = app.finalize_block(txs, ctx)
    if result.rejected or len(result.decisions) != 1:
        raise ValueError("invalid registration votes")
    decision = result.decisions[0]
    if decision.proposal_id != _registration(decision_id) or decision.outcome != "passed":
        raise ValueError("registration quorum missing")
    return app.commit()


def register_roster(
    root: Path, decision_id: str, validators: list[PeerIdentity], approvals: int, *, sequence: int
) -> str:
    record = _sign(validators, _registration(decision_id), approvals, sequence)
    with (root / "registration.json").open("x", encoding="utf-8") as file:
        json.dump(record, file)
    return replay_registration(root, decision_id, validator_root(validators))


def record_approval(
    root: Path, decision_id: str, validators: list[PeerIdentity], *, approvals: int, sequence: int
) -> None:
    record = _sign(validators, _proposal(decision_id), approvals, sequence)
    with (root / _FILE).open("x", encoding="utf-8") as file:
        json.dump(record, file)


def _load(root: Path, filename: str) -> tuple[PeerAuthority, list[str], int]:
    try:
        data = json.loads((root / filename).read_text(encoding="utf-8"))
        keys, ballots = data["keys"], data["ballots"]
        if not isinstance(keys, list) or not isinstance(ballots, list):
            raise TypeError("invalid validator record")
        if len(ballots) > 4 or not all(isinstance(item, str) for item in keys + ballots):
            raise ValueError("invalid validator keys or ballots")
        if type(data["time_ms"]) is not int:
            raise ValueError("invalid block time")
        return _authority(keys), ballots, data["time_ms"]
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError("unreadable validator record") from exc


def validator_root(validators: list[PeerIdentity]) -> str:
    return _authority([v.fingerprint for v in validators]).membership.root


def require_approval(root: Path, decision_id: str, *, expected_root: str) -> None:
    """Replay signed ballots against the pinned membership before local execution."""
    authority, ballots, _ = _load(root, _FILE)
    if authority.membership.root != expected_root:
        raise ValueError("validator membership changed")
    proposal = _proposal(decision_id)
    now = time_ns() // 1_000_000
    for wire in ballots:
        try:
            message = authority.submit_ballot(wire.encode("utf-8"))
        except (KeyError, TypeError) as exc:
            raise ValueError("invalid validator ballot") from exc
        if message.payload["proposal_id"] != proposal or message.payload["proposal_version"] != 1:
            raise ValueError("validator ballot targets another proposal")
        if not message.envelope["issued_at_ms"] <= now < message.envelope["expires_at_ms"]:
            raise ValueError("validator ballot outside its validity period")
    if not authority.quorum_met(proposal):
        raise ValueError("validator quorum missing")

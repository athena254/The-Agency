"""Sign one local count or factory draft proposal using an agent-owned test key and policy."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.lab.mission_decision import _POLICY, COUNT, DRAFT, AgentProposal
from agency.lattice.ballot_verifier import sign_ballot
from agency.lattice.governance import VOTE_DECISIONS, SignedBallot
from agency.lattice.models import utc_now
from agency.peer_envelope import _unique_pairs
from agency.peers.canonical import validate_digest
from agency.peers.identities import PeerIdentity


def _read(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique_pairs)
    if not isinstance(data, dict):
        raise TypeError("expected JSON object")
    return data


def review(key: Path, policy: Path, proposal: Path) -> SignedBallot:
    """Recover the expected proposal from local pins and the offered deadline."""
    pins = _read(policy)
    offered = _read(proposal)
    # Policies without an action predate factory drafts and only authorize counts.
    action = pins.pop("action", COUNT)
    if action not in (COUNT, DRAFT):
        raise ValueError("invalid agent policy action")
    digest_field = "factory_creation" if action == DRAFT else "skill_execution"
    if set(pins) != {
        "voter_id",
        "membership",
        "fingerprints",
        "request",
        digest_field,
        "decision",
    } or not (
        isinstance(pins["fingerprints"], list)
        and isinstance(pins["request"], str)
        and pins["request"].strip()
        and len(pins["request"]) <= 128
        and isinstance(pins["decision"], str)
        and pins["decision"] in VOTE_DECISIONS
    ):
        raise ValueError("invalid agent policy")
    if not isinstance(offered.get("deadline"), str):
        raise TypeError("invalid deadline")
    deadline = datetime.fromisoformat(offered["deadline"])
    now = utc_now()
    if deadline.tzinfo is None or not now < deadline <= now + timedelta(minutes=15):
        raise ValueError("deadline outside voting window")
    item = AgentProposal(
        tuple(pins["fingerprints"]),
        deadline,
        pins["request"],
        validate_digest(pins["membership"]),
        action=action,
    )
    expected = item.payload()
    if pins[digest_field] != expected[digest_field]:
        raise ValueError("invalid agent policy digest")
    if json.dumps(offered, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("proposal differs from agent policy")
    agent = PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(key.read_bytes()))
    if agent.peer_id != pins["voter_id"] or agent.fingerprint not in item.fingerprints:
        raise ValueError("agent key does not match eligible voter")
    return sign_ballot(
        agent,
        proposal_id=offered["proposal_id"],
        policy_version=_POLICY.policy_version,
        proposal_version=_POLICY.proposal_version,
        decision=pins["decision"],
        sequence=1,
        idempotency_key=agent.peer_id + ":1",
        evidence=tuple(offered["evidence"]),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True, help="raw 32-byte Ed25519 test key")
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("proposal", type=Path)
    args = parser.parse_args()
    ballot = review(args.key, args.policy, args.proposal)
    print(json.dumps(asdict(ballot)))


if __name__ == "__main__":
    main()

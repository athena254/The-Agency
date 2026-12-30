"""One-shot grant issuance by a reviewer of a committed local lab mission."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from agency.consensus.genesis import load_genesis
from agency.consensus.grants import ExecutionGrant, GrantLedger, grant_from_payload
from agency.lab.comet_agency_net import AGENCY_GENESIS_NAME, AgencyNetRunner
from agency.lab.comet_smoke import load_toml
from agency.lab.local_network import read_identity
from agency.lab.mission import Handoff
from agency.lab.mission_comet import committed_time_ms, recover_commit_height
from agency.lab.mission_decision import recover_decision
from agency.lab.mission_quorum import _FILE, _load
from agency.lattice.actuator_bridge import derive_decision_grant


def _reader(network: Path) -> AgencyNetRunner:
    """Attach read-only RPC clients to the existing homes without reconfiguring them."""
    reader = AgencyNetRunner(Path(sys.executable), network, 60.0)
    reader.membership = load_genesis(network / AGENCY_GENESIS_NAME)
    ports = set()
    for index in range(4):
        config = load_toml(network / f"node{index}/config/config.toml")
        address = re.fullmatch(r"tcp://127\.0\.0\.1:([1-9][0-9]{0,4})", config["rpc"]["laddr"])
        if not address or int(address[1]) > 65535 or address[1] in ports:
            raise ValueError("expected distinct local validator endpoints")
        ports.add(address[1])
        reader.rpcs[index] = reader.hooks.make_rpc(
            "http://127.0.0.1:" + address[1], reader.deadline
        )
    return reader


def _reviewer(path: Path, pins: Handoff) -> str:
    authority, wires, _ = _load(path, _FILE)
    if authority.membership.root != pins.membership_root or len(wires) != 3:
        raise ValueError("invalid issuer committee")
    reviewers = [authority.submit_ballot(wire.encode()).sender_peer_id for wire in wires]
    return reviewers[(pins.sequence_base // 3) % len(reviewers)]


def ready_dispatch(path: Path) -> tuple[Handoff, int]:
    """Recheck current affected agents against the committed signed proposal."""
    from agency.lab.local_runtime import journal, proposal

    root = path.parent.parent
    if path != root / "missions" / str(int(path.name)):
        raise ValueError("invalid mission directory")
    with journal(root) as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT request, pins, height, ordinal FROM missions JOIN dispatches USING(request)
               WHERE number=? AND state='ready'""",
            (int(path.name),),
        ).fetchone()
        if not row:
            raise ValueError("mission is not ready for issuance")
        pins = Handoff(**json.loads(row["pins"]))
        item = proposal(db, row["request"])
        if (
            pins.decision_id != "prop_" + item.evidence()[:32]
            or pins.action != item.action
            or pins.membership_root != item.membership
            or pins.sequence_base != (row["ordinal"] - 1) * 3
        ):
            raise ValueError("issuer dispatch mismatch")
    return pins, row["height"]


def issue(path: Path) -> ExecutionGrant:
    pins, expected_height = ready_dispatch(path)
    network = path.parent.parent / "network"
    reader = _reader(network)
    height = recover_commit_height(reader, path, pins)
    if height != expected_height:
        raise ValueError("issuer commit height mismatch")
    decision, policy, affected, _ = asyncio.run(
        recover_decision(path, pins.decision_id, requires_commit=True, action=pins.action)
    )
    if not decision.granted or decision.missing_voters:
        raise ValueError("issuer requires community approval")
    selected = _reviewer(path, pins)
    members = json.loads((network / AGENCY_GENESIS_NAME).read_bytes())["members"]
    index = [m["peer_id"] for m in members].index(selected)
    signer = read_identity(network / f"node{index}")
    if signer.peer_id != selected:
        raise ValueError("issuer key mismatch")
    return derive_decision_grant(
        GrantLedger(membership=reader.pinned_membership),
        decision,
        policy,
        affected,
        issuer=signer,
        bft_time_ms=committed_time_ms(reader, height),
    )


def _payload(grant: ExecutionGrant) -> dict[str, Any]:
    if grant.attestation is None or grant.is_format:
        raise ValueError("expected a signed count grant")
    return {
        "proposal_id": grant.proposal_id,
        "task_id": grant.task_id,
        "issuer_peer_id": grant.issuer_peer_id,
        "membership_epoch": grant.membership_epoch,
        "membership_root": grant.membership_root,
        "nonce": grant.nonce,
        "issued_at_ms": grant.issued_at_ms,
        "expires_at_ms": grant.expires_at_ms,
        "affected_consumers": grant.affected_consumers,
        "attestation": {
            "attestor_peer_id": grant.attestation.attestor_peer_id,
            "signature": grant.attestation.signature.hex(),
        },
        "signature": grant.signature.hex(),
    }


def request_grant(path: Path, pins: Handoff) -> ExecutionGrant:
    result = subprocess.run(
        [sys.executable, "-m", "agency.lab.local_issuer", str(path.resolve())],
        capture_output=True,
        check=True,
        timeout=75,
    )
    grant = grant_from_payload(json.loads(result.stdout))
    if grant.issuer_peer_id != _reviewer(path, pins):
        raise ValueError("unexpected issuer")
    return grant


if __name__ == "__main__":
    print(json.dumps(_payload(issue(Path(sys.argv[1])))))

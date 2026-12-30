"""Keyless supervisor accepts only the designated reviewer's signed marker."""

from dataclasses import replace
from pathlib import Path

import pytest

from agency.lab.comet_agency_net import proposal_id
from agency.lab.mission import Handoff
from agency.lab.mission_comet import _reviewed_marker
from agency.lab.mission_quorum import _authority, record_approval
from agency.peers.identities import PeerIdentity


def test_reviewed_marker(tmp_path: Path) -> None:
    validators = [PeerIdentity.generate() for _ in range(4)]
    authority = _authority([v.fingerprint for v in validators])
    decision = proposal_id("count")
    pins = Handoff(decision, authority.membership.root, "", True)
    record_approval(tmp_path, decision, validators, approvals=3, sequence=2)
    path = tmp_path / "mission-end.json"
    target = proposal_id(f"mission-end:{decision}")
    sign = authority.make_ballot
    signer = validators[0]
    valid = sign(signer, target, "abstain", monotonic_seq=3)
    path.write_bytes(valid)
    assert _reviewed_marker(tmp_path, pins) == valid
    with pytest.raises(ValueError, match="membership"):
        _reviewed_marker(tmp_path, replace(pins, membership_root="other"))
    for invalid in (
        sign(validators[1], target, "abstain", monotonic_seq=3),
        sign(signer, proposal_id("another"), "abstain", monotonic_seq=3),
        sign(signer, target, "approve", monotonic_seq=3),
        sign(signer, target, "abstain", monotonic_seq=4),
        sign(signer, target, "abstain", monotonic_seq=3, expires_at_ms=2000),
        valid[:-1],
    ):
        path.write_bytes(invalid)
        with pytest.raises(ValueError):
            _reviewed_marker(tmp_path, pins)

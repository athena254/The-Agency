"""Hermetic membership/revocation handler tests."""

from __future__ import annotations

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.consensus.grants import GrantLedger, revoke_grant
from agency.peers.authority import PeerAuthority
from agency.peers.identities import PeerIdentity
from agency.peers.log import PeerLog
from agency.peers.membership import derive_genesis_membership
from agency.peers.membership_handler import apply_membership_update, record_revocation


def setup(tmp_path):
    ids = [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(4)]
    members = [
        {
            "peer_id": i.peer_id,
            "public_key": i.fingerprint,
            "roles": ["validator"],
            "joined_epoch": 1,
        }
        for i in ids
    ]
    mem = derive_genesis_membership(members, policy_version="peer-policy/1")
    log = PeerLog(
        tmp_path / "peer.log",
        peer_id=ids[0].peer_id,
        genesis={
            "epoch": mem.epoch,
            "membership_root": mem.root,
            "policy_version": mem.policy_version,
        },
        expected_genesis_root=mem.root,
    )
    log.open()
    return ids, mem, log


def test_apply_membership_update(tmp_path):
    _ids, mem, log = setup(tmp_path)
    auth = PeerAuthority(mem)
    assert (
        apply_membership_update(
            auth, log, new_membership=mem, reason_digest="0" * 64, epoch=mem.epoch, ts=1000
        )
        is True
    )
    assert any(r.kind == "reconciliation" for r in log.records())


def test_record_revocation(tmp_path):
    ids, mem, log = setup(tmp_path)
    ledger = GrantLedger(membership=mem)
    grant = ledger.issue(
        ids[0],
        proposal_id="prop_" + "a" * 32,
        task_id="t",
        issued_at_ms=1000,
        expires_at_ms=61000,
        affected_consumers=[],
    )
    rev = revoke_grant(ids[0], grant, reason_digest="0" * 64)
    ok = record_revocation(
        log,
        grant_digest=grant.digest,
        revocation=rev,
        pinned_issuers=ledger.pinned_issuers,
        epoch=mem.epoch,
        membership_root=mem.root,
        ts=1000,
    )
    assert ok is True
    assert any(r.kind == "outcome" for r in log.records())


def test_rotation_requires_current_quorum_and_durable_record(tmp_path, monkeypatch):
    import pytest

    from agency.peers.authority import AuthorityError
    from agency.peers.membership import derive_next_membership
    from agency.peers.membership_handler import membership_proposal_id

    ids, current, log = setup(tmp_path)
    auth = PeerAuthority(current)
    newcomer = PeerIdentity.generate()
    reason = "b" * 64
    replacement = derive_next_membership(
        current,
        members=[m.to_record() for m in current.members[:3]]
        + [
            {
                "peer_id": newcomer.peer_id,
                "public_key": newcomer.fingerprint,
                "roles": ["validator"],
                "joined_epoch": 2,
            }
        ],
        removed=[{"peer_id": ids[3].peer_id, "removed_epoch": 2, "reason_digest": reason}],
    )
    proposal = membership_proposal_id(replacement, reason)

    def apply(ts=1500, why=reason):
        return apply_membership_update(
            auth, log, new_membership=replacement, reason_digest=why, epoch=2, ts=ts
        )

    def vote(peer, seq=1):
        auth.submit_ballot(
            auth.make_ballot(
                peer, proposal, "approve", monotonic_seq=seq, issued_at_ms=1000, expires_at_ms=2000
            )
        )

    try:
        assert not apply()
        with pytest.raises(AuthorityError):
            vote(newcomer)
        vote(ids[0])
        vote(ids[1])
        assert not apply()
        vote(ids[2])
        assert not apply(ts=2000)
        assert not apply(why="a" * 64)
        assert len(log.records()) == 1
        with monkeypatch.context() as patch:

            def fail(*args, **kwargs):
                raise OSError("disk full")

            patch.setattr(log, "append", fail)
            assert not apply()
        assert auth.membership == current
        assert apply()
        assert auth.membership == replacement
        assert len(log.records()[-1].payload["ballots"]) == 3
        assert not auth.quorum_met(proposal)
        with pytest.raises(AuthorityError):
            vote(ids[3])
        vote(newcomer)
        assert auth.tally(proposal)["approve"] == 1
        assert not apply_membership_update(
            auth, log, new_membership=current, reason_digest=reason, epoch=1, ts=1500
        )
    finally:
        log.close()

"""Real Ed25519 signed-ballot verification for lattice governance (ADR-005)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agency.lattice.ballot_verifier import BallotVerifier, sign_ballot
from agency.lattice.governance import (
    DEFAULT_POLICY_VERSION,
    GovernanceEngine,
    SignedBallot,
)
from agency.lattice.reputation import ReputationEngine
from agency.peers.identities import PeerIdentity
from tests.test_lattice.test_governance import FakeLatticeBackend

POLICY = DEFAULT_POLICY_VERSION
PROPOSAL_ID = "prop_" + "a" * 32


def _signer() -> PeerIdentity:
    return PeerIdentity.generate()


def _ballot(
    identity: PeerIdentity,
    *,
    decision: str = "approve",
    sequence: int = 1,
    key: str | None = None,
    policy_version: str = POLICY,
    proposal_version: int = 1,
    proposal_id: str = PROPOSAL_ID,
) -> SignedBallot:
    return sign_ballot(
        identity,
        proposal_id=proposal_id,
        policy_version=policy_version,
        proposal_version=proposal_version,
        decision=decision,
        sequence=sequence,
        idempotency_key=key or f"{identity.peer_id}:{sequence}",
    )


def _verifier(*identities: PeerIdentity) -> BallotVerifier:
    return BallotVerifier(
        signers={identity.peer_id: identity.public for identity in identities},
        bound_policy_version=POLICY,
        bound_proposal_version=1,
    )


def test_valid_ballot_is_accepted() -> None:
    identity = _signer()
    assert _verifier(identity)(_ballot(identity)) is True


def test_forged_ballot_is_rejected() -> None:
    signer = _signer()
    claimed = _signer()
    forged = replace(_ballot(signer), voter_id=claimed.peer_id)
    assert _verifier(signer, claimed)(forged) is False


def test_tampered_field_is_rejected() -> None:
    identity = _signer()
    signed = _ballot(identity)
    for tampered in (
        replace(signed, decision="deny"),
        replace(signed, sequence=2),
        replace(signed, idempotency_key="other-key"),
        replace(signed, evidence=("extra",)),
        replace(signed, policy_version="lattice-policy/2"),
        replace(signed, proposal_version=2),
    ):
        assert _verifier(identity)(tampered) is False


def test_unknown_signer_is_rejected() -> None:
    identity = _signer()
    assert _verifier()(_ballot(identity)) is False
    assert _verifier(_signer())(_ballot(identity)) is False


def test_wrong_policy_or_proposal_version_is_rejected() -> None:
    identity = _signer()
    verifier = _verifier(identity)
    assert verifier(_ballot(identity, policy_version="lattice-policy/2")) is False
    assert verifier(_ballot(identity, proposal_version=2)) is False


def test_malformed_voter_id_is_rejected() -> None:
    identity = _signer()
    assert _verifier(identity)(replace(_ballot(identity), voter_id="user")) is False


def test_stale_sequence_replay_is_rejected() -> None:
    identity = _signer()
    verifier = _verifier(identity)
    assert verifier(_ballot(identity, sequence=2, key="fresh")) is True
    assert verifier(_ballot(identity, sequence=1, key="stale")) is False


def test_idempotency_key_reuse_for_different_ballot_is_rejected() -> None:
    identity = _signer()
    verifier = _verifier(identity)
    assert verifier(_ballot(identity, key="shared")) is True
    assert verifier(_ballot(identity, decision="deny", key="shared")) is False
    assert verifier(_ballot(identity, sequence=2, key="shared")) is False


def test_exact_replay_is_idempotent() -> None:
    identity = _signer()
    verifier = _verifier(identity)
    ballot = _ballot(identity)
    assert verifier(ballot) is True
    assert verifier(ballot) is True


async def test_governance_engine_accepts_real_signed_ballots() -> None:
    alice, bob = _signer(), _signer()
    backend = FakeLatticeBackend()
    engine = GovernanceEngine(
        backend,  # type: ignore[arg-type]
        ReputationEngine(backend),  # type: ignore[arg-type]
        ballot_verifier=_verifier(alice, bob),
    )
    decision_id = await engine.open_decision(
        alice.peer_id,
        kind="general",
        affected={alice.peer_id: "r", bob.peer_id: "r"},
    )
    first = await engine.cast_ballot(
        decision_id, _ballot(alice, proposal_id=decision_id, key="alice:1")
    )
    assert first["status"] == "open"
    result = await engine.cast_ballot(
        decision_id, _ballot(bob, proposal_id=decision_id, key="bob:1")
    )
    assert result["status"] == "passed"
    assert result["outcome"].granted is True

    # An exact replay is a no-op: it returns the current result and records no new ballot.
    replay = await engine.cast_ballot(
        decision_id, _ballot(alice, proposal_id=decision_id, key="alice:1")
    )
    assert replay["status"] == "passed"
    assert len((await engine.get_decision_snapshot(decision_id))["ballots"]) == 2


async def test_governance_engine_rejects_forged_and_wrong_version_ballots() -> None:
    alice, bob = _signer(), _signer()
    backend = FakeLatticeBackend()
    engine = GovernanceEngine(
        backend,  # type: ignore[arg-type]
        ReputationEngine(backend),  # type: ignore[arg-type]
        ballot_verifier=_verifier(alice, bob),
    )
    decision_id = await engine.open_decision(
        alice.peer_id,
        kind="general",
        affected={alice.peer_id: "r", bob.peer_id: "r"},
    )
    forged = replace(_ballot(alice, proposal_id=decision_id, key="alice:1"), voter_id=bob.peer_id)
    with pytest.raises(ValueError, match="signature"):
        await engine.cast_ballot(decision_id, forged)
    with pytest.raises(ValueError, match="proposal_version"):
        await engine.cast_ballot(
            decision_id,
            _ballot(alice, proposal_id=decision_id, proposal_version=2, key="alice:v2"),
        )

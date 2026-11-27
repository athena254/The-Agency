"""Ed25519 verification of ADR-005 signed ballots.

A ballot is accepted only when it comes from a pinned voter key, its signature
covers every signed field (including the proposal/policy version), its sequence
is strictly increasing per voter and proposal, and its idempotency key maps to
the same ballot. An exact replay is idempotent; stale sequences and keys reused
for different ballots are rejected. Verification is not authority: the
GovernanceEngine still binds the ballot to its recorded decision.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.exceptions import InvalidSignature

from agency.lattice.governance import SignedBallot
from agency.peers.canonical import (
    canonical_json,
    validate_peer_id,
    validate_proposal_id_format,
    validate_string,
)
from agency.peers.identities import PeerIdentity, PeerPublicKey

__all__ = ["BallotVerifier", "ballot_signing_bytes", "sign_ballot"]

DOMAIN = b"agency-lattice-ballot/1|"


def _signature_bytes(encoded: Any) -> bytes:
    if type(encoded) is not str:
        raise ValueError("invalid signature encoding")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("invalid signature encoding") from exc
    if len(raw) != 64 or base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError("invalid signature length or noncanonical base64")
    return raw


def _signing_payload(
    *,
    voter_id: str,
    proposal_id: str,
    policy_version: str,
    proposal_version: int,
    decision: str,
    sequence: int,
    idempotency_key: str,
    evidence: tuple[str, ...],
) -> dict[str, Any]:
    return {
        "voter_id": voter_id,
        "proposal_id": proposal_id,
        "policy_version": policy_version,
        "proposal_version": proposal_version,
        "decision": decision,
        "sequence": sequence,
        "idempotency_key": idempotency_key,
        "evidence": list(evidence),
    }


def ballot_signing_bytes(ballot: SignedBallot) -> bytes:
    """Canonical bytes signed by the voter; excludes the signature itself."""

    return DOMAIN + canonical_json(
        _signing_payload(
            voter_id=ballot.voter_id,
            proposal_id=ballot.proposal_id,
            policy_version=ballot.policy_version,
            proposal_version=ballot.proposal_version,
            decision=ballot.decision,
            sequence=ballot.sequence,
            idempotency_key=ballot.idempotency_key,
            evidence=ballot.evidence,
        )
    )


def sign_ballot(
    identity: PeerIdentity,
    *,
    proposal_id: str,
    policy_version: str,
    proposal_version: int,
    decision: str,
    sequence: int,
    idempotency_key: str,
    evidence: tuple[str, ...] = (),
) -> SignedBallot:
    """Sign one ballot with the voter's own key; no identity is fabricated."""

    payload = _signing_payload(
        voter_id=identity.peer_id,
        proposal_id=proposal_id,
        policy_version=policy_version,
        proposal_version=proposal_version,
        decision=decision,
        sequence=sequence,
        idempotency_key=idempotency_key,
        evidence=tuple(evidence),
    )
    signature = base64.b64encode(identity.key.sign(DOMAIN + canonical_json(payload))).decode(
        "ascii"
    )
    return SignedBallot(
        voter_id=identity.peer_id,
        proposal_id=proposal_id,
        policy_version=policy_version,
        proposal_version=proposal_version,
        decision=decision,
        sequence=sequence,
        idempotency_key=idempotency_key,
        signature=signature,
        evidence=tuple(evidence),
    )


@dataclass
class BallotVerifier:
    """Fail-closed ``ballot_verifier`` for GovernanceEngine."""

    signers: Mapping[str, PeerPublicKey]
    bound_policy_version: str | None = None
    bound_proposal_version: int | None = None
    _seen: dict[tuple[str, str], bytes] = field(default_factory=dict, repr=False)
    _sequences: dict[tuple[str, str], int] = field(default_factory=dict, repr=False)

    def __call__(self, ballot: SignedBallot) -> bool:
        if not isinstance(ballot, SignedBallot):
            return False
        try:
            return self._verify(ballot)
        except (ValueError, TypeError, InvalidSignature):
            return False

    def _verify(self, ballot: SignedBallot) -> bool:
        validate_peer_id(ballot.voter_id, "voter_id")
        validate_proposal_id_format(ballot.proposal_id, "proposal_id")
        validate_string(ballot.policy_version, "policy_version")
        validate_string(ballot.idempotency_key, "idempotency_key")
        if type(ballot.proposal_version) is not int or ballot.proposal_version < 1:
            return False
        if type(ballot.sequence) is not int or ballot.sequence < 1:
            return False
        if type(ballot.evidence) is not tuple or any(
            type(item) is not str for item in ballot.evidence
        ):
            return False

        public = self.signers.get(ballot.voter_id)
        if public is None or public.peer_id != ballot.voter_id:
            return False
        if (
            self.bound_policy_version is not None
            and ballot.policy_version != self.bound_policy_version
        ):
            return False
        if (
            self.bound_proposal_version is not None
            and ballot.proposal_version != self.bound_proposal_version
        ):
            return False

        signature = _signature_bytes(ballot.signature)
        public.public_key().verify(signature, ballot_signing_bytes(ballot))

        content = ballot_signing_bytes(ballot) + signature
        key = (ballot.proposal_id, ballot.idempotency_key)
        seen = self._seen.get(key)
        if seen is not None:
            return seen == content

        sequence_key = (ballot.proposal_id, ballot.voter_id)
        if ballot.sequence <= self._sequences.get(sequence_key, 0):
            return False
        self._seen[key] = content
        self._sequences[sequence_key] = ballot.sequence
        return True

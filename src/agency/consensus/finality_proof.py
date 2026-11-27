"""Application-level quorum attestation for staged committed state.

A finality proof here is an Ed25519 attestation by the pinned Agency validators
that a given height and ABCI app hash were committed. It is cryptographic
evidence from the four local staging peers, NOT CometBFT light-client finality,
host-independent resilience or peer authority.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.peers.canonical import canonical_json, validate_digest
from agency.peers.genesis import Genesis, load_pinned_genesis
from agency.peers.identities import PeerPublicKey

ATTESTATION_SCHEMA = 1


@dataclass(frozen=True, slots=True)
class AttestationSignature:
    peer_id: str
    signature: str


@dataclass(frozen=True, slots=True)
class FinalityAttestation:
    schema_version: int
    chain_id: str
    policy_version: str
    height: int
    app_hash: str
    signatures: tuple[AttestationSignature, ...]

    def to_json(self) -> str:
        return canonical_json(
            {
                "schema_version": self.schema_version,
                "chain_id": self.chain_id,
                "policy_version": self.policy_version,
                "height": self.height,
                "app_hash": self.app_hash,
                "signatures": [
                    {"peer_id": item.peer_id, "signature": item.signature}
                    for item in self.signatures
                ],
            }
        ).decode("utf-8")


def attestation_payload(*, chain_id: str, policy_version: str, height: int, app_hash: str) -> bytes:
    if type(height) is not int or height < 1:
        raise ValueError("height must be a positive integer")
    validate_digest(app_hash, "app_hash")
    return canonical_json(
        {
            "chain_id": chain_id,
            "policy_version": policy_version,
            "height": height,
            "app_hash": app_hash,
        }
    )


def sign_attestation(
    *,
    genesis: Genesis,
    height: int,
    app_hash: str,
    signers: Mapping[str, Ed25519PrivateKey],
) -> FinalityAttestation:
    """Sign one committed state with owner-held validator keys."""
    payload = attestation_payload(
        chain_id=genesis.chain_id,
        policy_version=genesis.policy_version,
        height=height,
        app_hash=app_hash,
    )
    signatures: list[AttestationSignature] = []
    power_by_fingerprint = {
        item.public.fingerprint: item.voting_power for item in genesis.validators
    }
    for fingerprint, key in signers.items():
        if fingerprint not in power_by_fingerprint:
            raise ValueError("signer is not a pinned validator")
        signatures.append(
            AttestationSignature(
                peer_id=PeerPublicKey.from_key(key.public_key()).peer_id,
                signature=key.sign(payload).hex(),
            )
        )
    return FinalityAttestation(
        schema_version=ATTESTATION_SCHEMA,
        chain_id=genesis.chain_id,
        policy_version=genesis.policy_version,
        height=height,
        app_hash=app_hash,
        signatures=tuple(signatures),
    )


def parse_attestation(value: str | bytes) -> FinalityAttestation:
    try:
        document = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("attestation is not valid JSON") from exc
    if not isinstance(document, dict):
        raise ValueError("attestation must be an object")  # noqa: TRY004
    signatures = document.get("signatures")
    if not isinstance(signatures, list):
        raise ValueError("attestation signatures must be a list")  # noqa: TRY004
    parsed_signatures: list[AttestationSignature] = []
    for item in signatures:
        if not isinstance(item, dict):
            raise ValueError("attestation signature must be an object")  # noqa: TRY004
        parsed_signatures.append(
            AttestationSignature(
                peer_id=str(item.get("peer_id", "")), signature=str(item.get("signature", ""))
            )
        )
    return FinalityAttestation(
        schema_version=int(document.get("schema_version", -1)),
        chain_id=str(document.get("chain_id", "")),
        policy_version=str(document.get("policy_version", "")),
        height=int(document.get("height", 0)),
        app_hash=str(document.get("app_hash", "")),
        signatures=tuple(parsed_signatures),
    )


def verify_attestation(attestation: FinalityAttestation, genesis: Genesis) -> bool:
    """Verify distinct validator signatures totalling more than 2/3 power."""
    if attestation.schema_version != ATTESTATION_SCHEMA:
        return False
    if attestation.chain_id != genesis.chain_id:
        return False
    if attestation.policy_version != genesis.policy_version:
        return False
    if type(attestation.height) is not int or attestation.height < 1:
        return False
    try:
        payload = attestation_payload(
            chain_id=attestation.chain_id,
            policy_version=attestation.policy_version,
            height=attestation.height,
            app_hash=attestation.app_hash,
        )
    except ValueError:
        return False

    power_by_peer = {item.peer_id: item.voting_power for item in genesis.validators}
    seen: set[str] = set()
    signed_power = 0
    for item in attestation.signatures:
        power = power_by_peer.get(item.peer_id)
        if power is None or item.peer_id in seen:
            return False
        seen.add(item.peer_id)
        try:
            signature = bytes.fromhex(item.signature)
            validator = next(v for v in genesis.validators if v.peer_id == item.peer_id)
            validator.public.public_key().verify(signature, payload)
        except Exception:  # noqa: BLE001 - any invalid signature fails closed
            return False
        signed_power += power
    total_power = sum(item.voting_power for item in genesis.validators)
    return total_power > 0 and signed_power * 3 > total_power * 2


def load_attestation_verifier(
    proof_path: str | Path, genesis_path: str | Path
) -> Callable[[str], bool]:
    """Return the owner-installable verifier used by the gated intake route."""
    genesis = load_pinned_genesis(genesis_path)
    proof = parse_attestation(Path(proof_path).read_text(encoding="utf-8"))
    if not verify_attestation(proof, genesis):
        raise ValueError("finality attestation does not verify against pinned genesis")

    def verify(supplied: str) -> bool:
        try:
            candidate = parse_attestation(supplied)
        except ValueError:
            return False
        if candidate.to_json() != proof.to_json():
            return False
        return verify_attestation(candidate, genesis)

    return verify


__all__ = [
    "ATTESTATION_SCHEMA",
    "AttestationSignature",
    "FinalityAttestation",
    "attestation_payload",
    "load_attestation_verifier",
    "parse_attestation",
    "sign_attestation",
    "verify_attestation",
]

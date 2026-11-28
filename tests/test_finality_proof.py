"""Owner-installable finality attestation tests (single-host staging only)."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.consensus.finality_proof import (
    load_attestation_verifier,
    parse_attestation,
    sign_attestation,
    verify_attestation,
)
from agency.peers.canonical import digest_json
from agency.peers.genesis import genesis_payload, load_pinned_genesis
from agency.peers.identities import PeerIdentity

APP_HASH = "ab" * 32


def _genesis(tmp_path: Path) -> tuple[object, list[Ed25519PrivateKey], list[PeerIdentity]]:
    keys = [Ed25519PrivateKey.generate() for _ in range(4)]
    identities = [PeerIdentity.from_private_key(key) for key in keys]
    validators = [
        {"public_key": identity.fingerprint, "voting_power": 1} for identity in identities
    ]
    payload = genesis_payload(
        chain_id="agency-staging", policy_version="peer-policy/1", validators=validators
    )
    path = tmp_path / "genesis.json"
    path.write_text(
        __import__("json").dumps({**payload, "digest": digest_json(payload)}), encoding="utf-8"
    )
    return load_pinned_genesis(path), keys, identities


def test_three_of_four_attestation_verifies(tmp_path: Path) -> None:
    genesis, keys, identities = _genesis(tmp_path)
    proof = sign_attestation(
        genesis=genesis,
        height=3,
        app_hash=APP_HASH,
        signers={identities[i].fingerprint: keys[i] for i in range(3)},
    )
    assert verify_attestation(proof, genesis)


def test_two_of_four_and_tampered_attestation_fail(tmp_path: Path) -> None:
    genesis, keys, identities = _genesis(tmp_path)
    weak = sign_attestation(
        genesis=genesis,
        height=3,
        app_hash=APP_HASH,
        signers={identities[i].fingerprint: keys[i] for i in range(2)},
    )
    assert not verify_attestation(weak, genesis)

    full = sign_attestation(
        genesis=genesis,
        height=3,
        app_hash=APP_HASH,
        signers={identity.fingerprint: key for identity, key in zip(identities, keys)},
    )
    tampered = parse_attestation(full.to_json().replace(APP_HASH, "cd" * 32))
    assert not verify_attestation(tampered, genesis)


def test_installed_verifier_accepts_only_the_pinned_proof(tmp_path: Path) -> None:
    genesis, keys, identities = _genesis(tmp_path)
    proof = sign_attestation(
        genesis=genesis,
        height=3,
        app_hash=APP_HASH,
        signers={identities[i].fingerprint: keys[i] for i in range(3)},
    )
    proof_path = tmp_path / "proof.json"
    proof_path.write_text(proof.to_json(), encoding="utf-8")
    genesis_path = tmp_path / "genesis.json"

    verifier = load_attestation_verifier(proof_path, genesis_path)
    assert verifier(proof.to_json()) is True
    assert not verifier("{}")
    assert not verifier(
        parse_attestation(proof.to_json()).to_json().replace('"height":3', '"height":4')
    )


def test_bad_proof_is_refused_at_load(tmp_path: Path) -> None:
    genesis, keys, identities = _genesis(tmp_path)
    weak = sign_attestation(
        genesis=genesis,
        height=3,
        app_hash=APP_HASH,
        signers={identities[i].fingerprint: keys[i] for i in range(2)},
    )
    proof_path = tmp_path / "weak.json"
    proof_path.write_text(weak.to_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="does not verify"):
        load_attestation_verifier(proof_path, tmp_path / "genesis.json")


def test_owner_proof_script_signs_without_embedding_keys(tmp_path: Path) -> None:
    import importlib.util
    import json as _json

    from cryptography.hazmat.primitives import serialization

    genesis, keys, identities = _genesis(tmp_path)
    mapping: dict[str, str] = {}
    for index in range(3):
        key_path = tmp_path / f"key{index}.pem"
        key_path.write_bytes(
            keys[index].private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        mapping[identities[index].fingerprint] = str(key_path)
    keys_path = tmp_path / "keys.json"
    keys_path.write_text(_json.dumps(mapping), encoding="utf-8")

    spec = importlib.util.spec_from_file_location(
        "make_finality_proof", Path("scripts/make_finality_proof.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    proof = module.build_proof(
        genesis_path=tmp_path / "genesis.json",
        keys_json=keys_path,
        height=3,
        app_hash=APP_HASH,
    )
    assert verify_attestation(proof, genesis)
    assert "BEGIN PRIVATE KEY" not in proof.to_json()

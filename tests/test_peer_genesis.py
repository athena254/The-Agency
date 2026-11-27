"""Strict pinned-genesis loader tests (ADR-001 D-01). No authority is claimed."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.peers.canonical import digest_json
from agency.peers.genesis import (
    VALIDATOR_COUNT,
    GenesisError,
    genesis_payload,
    load_genesis_from_env,
    load_pinned_genesis,
)
from agency.peers.identities import PeerIdentity

CHAIN_ID = "agency-beta-1"
POLICY_VERSION = "peer-policy/1"
VOTING_POWER = 7


def _identities(count: int = VALIDATOR_COUNT) -> list[PeerIdentity]:
    return [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(count)]


def _document(
    identities: list[PeerIdentity] | None = None,
    *,
    chain_id: str = CHAIN_ID,
    power: int = VOTING_POWER,
) -> dict[str, Any]:
    keys = identities if identities is not None else _identities()
    payload = genesis_payload(
        chain_id=chain_id,
        policy_version=POLICY_VERSION,
        validators=[
            {"public_key": identity.fingerprint, "voting_power": power} for identity in keys
        ],
    )
    return {**payload, "digest": digest_json(payload)}


def _write(path: Path, document: Mapping[str, Any]) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_valid_document_loads_four_distinct_keys_equal_power_and_membership(tmp_path: Path) -> None:
    identities = _identities()
    genesis = load_pinned_genesis(_write(tmp_path / "genesis.json", _document(identities)))

    assert genesis.chain_id == CHAIN_ID
    assert genesis.policy_version == POLICY_VERSION
    assert genesis.digest == digest_json(
        genesis_payload(
            chain_id=CHAIN_ID,
            policy_version=POLICY_VERSION,
            validators=[
                {"public_key": identity.fingerprint, "voting_power": VOTING_POWER}
                for identity in identities
            ],
        )
    )
    assert len(genesis.validators) == VALIDATOR_COUNT
    assert (
        len({validator.public.fingerprint for validator in genesis.validators}) == VALIDATOR_COUNT
    )
    assert [validator.peer_id for validator in genesis.validators] == [
        identity.peer_id for identity in identities
    ]
    assert {validator.voting_power for validator in genesis.validators} == {VOTING_POWER}

    membership = genesis.membership
    assert membership.epoch == 1
    assert membership.member_count == VALIDATOR_COUNT
    assert [member.peer_id for member in membership.members] == [
        identity.peer_id for identity in identities
    ]
    assert all(member.roles == ("validator",) for member in membership.members)
    assert membership.root == digest_json(membership.to_projection())

    # The keys come from the document and verify real signatures; nothing is
    # generated, substituted or claimed by the loader.
    for validator, identity in zip(genesis.validators, identities, strict=True):
        message = b"genesis-binding"
        validator.public.public_key().verify(identity.key.sign(message), message)


@pytest.mark.parametrize("count", [0, 1, 3, 5])
def test_rejects_wrong_validator_count(tmp_path: Path, count: int) -> None:
    document = _document(_identities(count) if count else [])
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_duplicate_validator_public_key(tmp_path: Path) -> None:
    identities = _identities(VALIDATOR_COUNT)
    identities[-1] = identities[0]
    path = _write(tmp_path / "genesis.json", _document(identities))
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_unequal_voting_power(tmp_path: Path) -> None:
    identities = _identities()
    document = _document(identities)
    document["validators"][-1]["voting_power"] = VOTING_POWER + 1
    document["digest"] = digest_json(
        genesis_payload(
            chain_id=document["chain_id"],
            policy_version=document["policy_version"],
            validators=document["validators"],
        )
    )
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


@pytest.mark.parametrize("power", [0, -1])
def test_rejects_non_positive_voting_power(tmp_path: Path, power: int) -> None:
    path = _write(tmp_path / "genesis.json", _document(power=power))
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_digest_mismatch(tmp_path: Path) -> None:
    document = _document()
    document["validators"][0]["public_key"] = _identities(1)[0].fingerprint
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


@pytest.mark.parametrize("field", ["chain_id", "digest", "policy_version", "validators"])
def test_rejects_missing_required_field(tmp_path: Path, field: str) -> None:
    document = _document()
    document.pop(field)
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_legacy_members_only_document(tmp_path: Path) -> None:
    identities = _identities()
    document = {
        "policy_version": POLICY_VERSION,
        "members": [
            {
                "peer_id": identity.peer_id,
                "public_key": identity.fingerprint,
                "roles": ["validator"],
                "joined_epoch": 1,
            }
            for identity in identities
        ],
    }
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_unknown_field(tmp_path: Path) -> None:
    document = _document()
    document["quorum"] = "3-of-4"
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_unknown_validator_field(tmp_path: Path) -> None:
    document = _document()
    document["validators"][0]["peer_id"] = document["validators"][0]["public_key"]
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


@pytest.mark.parametrize("bad_key", ["deadbeef", "A" * 64, "z" * 64, "0" * 63])
def test_rejects_malformed_public_key(tmp_path: Path, bad_key: str) -> None:
    document = _document()
    document["validators"][0]["public_key"] = bad_key
    document["digest"] = digest_json(
        genesis_payload(
            chain_id=document["chain_id"],
            policy_version=document["policy_version"],
            validators=document["validators"],
        )
    )
    path = _write(tmp_path / "genesis.json", document)
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_empty_chain_id(tmp_path: Path) -> None:
    path = _write(tmp_path / "genesis.json", _document(chain_id=""))
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_malformed_json(tmp_path: Path) -> None:
    path = tmp_path / "genesis.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_non_object_document(tmp_path: Path) -> None:
    path = _write(tmp_path / "genesis.json", [])
    with pytest.raises(GenesisError):
        load_pinned_genesis(path)


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(GenesisError):
        load_pinned_genesis(tmp_path / "absent.json")


def test_env_loader_returns_none_when_path_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENCY_GENESIS_PATH", raising=False)
    assert load_genesis_from_env() is None


def test_env_loader_returns_none_when_path_is_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENCY_GENESIS_PATH", "   ")
    assert load_genesis_from_env() is None


def test_env_loader_reads_owner_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path / "genesis.json", _document())
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(path))
    loaded = load_genesis_from_env()
    assert loaded is not None
    assert loaded.chain_id == CHAIN_ID
    assert loaded.digest == digest_json(loaded.to_payload())


def test_env_loader_propagates_invalid_genesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = _document()
    document["digest"] = "0" * 64
    path = _write(tmp_path / "genesis.json", document)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(path))
    with pytest.raises(GenesisError):
        load_genesis_from_env()

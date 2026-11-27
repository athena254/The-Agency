"""Strict, owner-pinned genesis document loader (ADR-001, D-01).

This is configuration validation, not authority. It reads a genesis document
from the owner-provided path in ``AGENCY_GENESIS_PATH`` and accepts it only if
it carries exactly four distinct Ed25519 validator public keys with equal
voting power, a chain ID, and a digest that matches the canonical document.

It derives the epoch-1 membership set that the existing grant seams already
consume. It does not generate keys or certificates, does not start a consensus
engine, and makes no quorum or finality claim: a verified genesis pins who may
sign, never that any ballot or block was committed.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from agency.peer_envelope import EnvelopeError
from agency.peers.canonical import (
    SchemaError,
    digest_json,
    validate_closed,
    validate_digest,
    validate_integer,
    validate_list,
    validate_string,
)
from agency.peers.identities import PeerPublicKey
from agency.peers.membership import Membership, derive_genesis_membership

__all__ = [
    "GENESIS_PATH_ENV",
    "VALIDATOR_COUNT",
    "Genesis",
    "GenesisError",
    "Validator",
    "genesis_payload",
    "load_genesis_from_env",
    "load_pinned_genesis",
]

GENESIS_PATH_ENV: Final = "AGENCY_GENESIS_PATH"
VALIDATOR_COUNT: Final = 4

_GENESIS_KEYS: Final = frozenset({"chain_id", "policy_version", "validators", "digest"})
_VALIDATOR_KEYS: Final = frozenset({"public_key", "voting_power"})
_MAX_CHAIN_ID_LENGTH: Final = 64
_MAX_POLICY_VERSION_LENGTH: Final = 128
_MAX_VOTING_POWER: Final = 1 << 32


class GenesisError(ValueError):
    """A genesis document is absent, unreadable or fails strict validation."""


@dataclass(frozen=True, slots=True)
class Validator:
    """One pinned validator: a derived identity and its declared voting power."""

    public: PeerPublicKey
    voting_power: int

    @property
    def peer_id(self) -> str:
        return self.public.peer_id


@dataclass(frozen=True, slots=True)
class Genesis:
    """A validated pinned genesis document and its derived membership set."""

    chain_id: str
    policy_version: str
    digest: str
    validators: tuple[Validator, ...]
    membership: Membership

    def to_payload(self) -> dict[str, Any]:
        """The canonical projection pinned by :attr:`digest` (digest excluded)."""

        return genesis_payload(
            chain_id=self.chain_id,
            policy_version=self.policy_version,
            validators=[
                {"public_key": item.public.fingerprint, "voting_power": item.voting_power}
                for item in self.validators
            ],
        )


def genesis_payload(
    *,
    chain_id: str,
    policy_version: str,
    validators: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build the canonical payload whose digest pins the genesis document."""

    return {
        "chain_id": chain_id,
        "policy_version": policy_version,
        "validators": [dict(item) for item in validators],
    }


def _validate_document(data: Any) -> Genesis:
    document = validate_closed(data, _GENESIS_KEYS, "genesis")
    chain_id = validate_string(
        document["chain_id"], "chain_id", minimum=1, maximum=_MAX_CHAIN_ID_LENGTH
    )
    policy_version = validate_string(
        document["policy_version"],
        "policy_version",
        minimum=1,
        maximum=_MAX_POLICY_VERSION_LENGTH,
    )
    declared_digest = validate_digest(document["digest"], "digest")

    raw_validators = validate_list(document["validators"], "validators", maximum=VALIDATOR_COUNT)
    if len(raw_validators) != VALIDATOR_COUNT:
        raise SchemaError(f"genesis requires exactly {VALIDATOR_COUNT} validators")

    validators: list[Validator] = []
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_validators):
        label = f"validators[{index}]"
        if not isinstance(raw, Mapping):
            raise SchemaError(f"{label} must be an object")
        entry = validate_closed(raw, _VALIDATOR_KEYS, label)
        fingerprint = validate_digest(entry["public_key"], f"{label}.public_key")
        power = validate_integer(
            entry["voting_power"], 1, _MAX_VOTING_POWER, f"{label}.voting_power"
        )
        public = PeerPublicKey.from_fingerprint(fingerprint)
        if public.fingerprint in seen:
            raise SchemaError("genesis validators must be distinct")
        seen.add(public.fingerprint)
        validators.append(Validator(public=public, voting_power=power))
        records.append({"public_key": public.fingerprint, "voting_power": power})

    if len({item.voting_power for item in validators}) != 1:
        raise SchemaError("genesis validators must have equal voting power")

    payload = genesis_payload(chain_id=chain_id, policy_version=policy_version, validators=records)
    if digest_json(payload) != declared_digest:
        raise SchemaError("genesis digest does not match its contents")

    members = [
        {
            "peer_id": item.peer_id,
            "public_key": item.public.fingerprint,
            "roles": ["validator"],
            "joined_epoch": 1,
        }
        for item in validators
    ]
    membership = derive_genesis_membership(members, policy_version=policy_version)
    return Genesis(
        chain_id=chain_id,
        policy_version=policy_version,
        digest=declared_digest,
        validators=tuple(validators),
        membership=membership,
    )


def load_pinned_genesis(path: str | Path) -> Genesis:
    """Load and strictly validate one owner-provided genesis document."""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise GenesisError("genesis file is unreadable") from exc
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise GenesisError("genesis is not valid JSON") from exc
    try:
        return _validate_document(data)
    except (EnvelopeError, ValueError) as exc:
        raise GenesisError(str(exc)) from exc


def load_genesis_from_env(environ: Mapping[str, str] | None = None) -> Genesis | None:
    """Return the pinned genesis named by env, or ``None`` when not provided.

    A configured but missing or invalid path raises :class:`GenesisError`; it
    is never silently downgraded to an implicit or locally generated genesis.
    """

    source = os.environ if environ is None else environ
    raw_path = source.get(GENESIS_PATH_ENV, "").strip()
    if not raw_path:
        return None
    return load_pinned_genesis(raw_path)

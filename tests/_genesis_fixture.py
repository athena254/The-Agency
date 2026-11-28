"""Shared helper: write an owner-pinned genesis document for grant tests."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agency.peers.canonical import digest_json
from agency.peers.genesis import genesis_payload


def write_strict_genesis(
    path: Path,
    members: Sequence[Mapping[str, Any]],
    policy_version: str,
    *,
    chain_id: str = "agency-beta-test",
) -> Path:
    validators = [{"public_key": member["public_key"], "voting_power": 1} for member in members]
    payload = genesis_payload(
        chain_id=chain_id, policy_version=policy_version, validators=validators
    )
    document = {**payload, "digest": digest_json(payload)}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path

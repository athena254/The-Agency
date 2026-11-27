"""authority.py attaches grant authority only from a valid pinned genesis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from agency.api.authority import (
    attach_grant_authority,
    detach_grant_authority,
    require_peer_authority,
)
from agency.peers.canonical import digest_json
from agency.peers.genesis import GENESIS_PATH_ENV, genesis_payload
from agency.peers.identities import PeerIdentity

CHAIN_ID = "agency-beta-1"
POLICY_VERSION = "peer-policy/1"
POWER = 1
STATE_NAMES = ("peer_authority", "peer_membership", "grant_ledger", "grant_bft_time_ms")


def _write_genesis(path: Path, *, valid: bool = True) -> tuple[Path, list[PeerIdentity]]:
    identities = [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(4)]
    payload = genesis_payload(
        chain_id=CHAIN_ID,
        policy_version=POLICY_VERSION,
        validators=[
            {"public_key": identity.fingerprint, "voting_power": POWER} for identity in identities
        ],
    )
    document: dict[str, Any] = dict(payload)
    document["digest"] = digest_json(payload) if valid else "0" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    return path, identities


def _gated_app() -> FastAPI:
    app = FastAPI()

    @app.get("/v1/agents", dependencies=[Depends(require_peer_authority)])
    def gated() -> dict[str, str]:
        return {"ok": "yes"}

    return app


def _assert_state_cleared(app: FastAPI) -> None:
    for name in STATE_NAMES:
        assert getattr(app.state, name) is None


def test_genesis_absent_gated_route_stays_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(GENESIS_PATH_ENV, raising=False)
    app = _gated_app()
    attach_grant_authority(app)
    _assert_state_cleared(app)
    with TestClient(app) as client:
        response = client.get("/v1/agents")
    assert response.status_code == 503
    assert response.json() == {"detail": "Peer authorization is unavailable."}


def test_invalid_genesis_gated_route_stays_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = _write_genesis(tmp_path / "genesis.json", valid=False)
    monkeypatch.setenv(GENESIS_PATH_ENV, str(path))
    app = _gated_app()
    attach_grant_authority(app)
    _assert_state_cleared(app)
    with TestClient(app) as client:
        response = client.get("/v1/agents")
    assert response.status_code == 503


def test_valid_genesis_attaches_authority_but_no_implicit_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, identities = _write_genesis(tmp_path / "genesis.json")
    monkeypatch.setenv(GENESIS_PATH_ENV, str(path))
    app = _gated_app()
    attach_grant_authority(app)
    try:
        assert app.state.peer_membership.member_count == 4
        assert app.state.grant_ledger is not None
        assert app.state.grant_bft_time_ms is not None
        registry = app.state.peer_authority.registry
        for identity in identities:
            registered = registry.get(identity.peer_id)
            assert registered is not None
            assert registered.fingerprint == identity.fingerprint
        # A pinned validator set is not a grant: the gated route still refuses
        # a request that presents no signed, task-scoped grant.
        with TestClient(app) as client:
            response = client.get("/v1/agents")
        assert response.status_code == 503
        assert response.json() == {"detail": "Signed grant is required."}
    finally:
        detach_grant_authority(app)
    _assert_state_cleared(app)

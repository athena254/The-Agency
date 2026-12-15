"""LE-12 (Option B): bearer gets a redacted roster; grant keeps full shape.

LT-13 carve-out: an owner bearer is NOT peer authority, so it never sees
``trust_level``/``capabilities``. ``X-Agency-Grant`` still takes the peer
path unchanged. No auth stays 503 (peer unavailable).
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.consensus.grants import GrantLedger
from agency.orchestrator import AgencyOrchestrator
from agency.peers.identities import PeerIdentity

READ_TOKEN = "sk-reader-token-with-at-least-24-chars"
WRITE_ONLY_TOKEN = "sk-writer-token-with-at-least-24-chars"


def _tokens_file(tmp_path: Path) -> Path:
    path = tmp_path / "tokens.json"
    path.write_text(
        json.dumps(
            [
                {"token": READ_TOKEN, "caller_id": "reader", "role": "owner"},
                {
                    "token": WRITE_ONLY_TOKEN,
                    "caller_id": "writer",
                    "role": "owner",
                    "scopes": ["chat:send"],
                },
            ]
        ),
        encoding="utf-8",
    )
    return path


async def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AGENCY_API_TOKENS", str(_tokens_file(tmp_path)))
    app = create_app(ButlerConfig())
    app.state.butler = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        llm=None,
    )
    await app.state.butler.start()
    return app


def _grant_header(ledger: GrantLedger, issuer: PeerIdentity, task_id: str) -> str:
    grant = ledger.issue(
        issuer,
        proposal_id="prop_" + "a" * 32,
        task_id=task_id,
        issued_at_ms=1000,
        expires_at_ms=61000,
        affected_consumers=[],
    )
    payload = {
        "proposal_id": grant.proposal_id,
        "task_id": grant.task_id,
        "issuer_peer_id": grant.issuer_peer_id,
        "membership_epoch": grant.membership_epoch,
        "membership_root": grant.membership_root,
        "nonce": grant.nonce,
        "issued_at_ms": grant.issued_at_ms,
        "expires_at_ms": grant.expires_at_ms,
        "affected_consumers": list(grant.affected_consumers),
        "attestation": {
            "attestor_peer_id": grant.attestation.attestor_peer_id,
            "signature": grant.attestation.signature.hex(),
        },
        "signature": grant.signature.hex(),
    }
    return base64.b64encode(json.dumps(payload).encode()).decode()


@pytest.mark.asyncio
async def test_bearer_gets_redacted_roster_matching_health_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = await _app(tmp_path, monkeypatch)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/v1/health")
            assert health.status_code == 200
            response = await client.get(
                "/v1/agents", headers={"Authorization": f"Bearer {READ_TOKEN}"}
            )
            assert response.status_code == 200, response.text
            roster = response.json()
            assert len(roster) == health.json()["agents"] > 0
            for row in roster:
                assert set(row) == {"id", "name", "domain"}, row
    finally:
        await app.state.butler.stop()


@pytest.mark.asyncio
async def test_no_auth_stays_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = await _app(tmp_path, monkeypatch)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/v1/agents")
            assert response.status_code == 503
            assert response.json() == {"detail": "Peer authorization is unavailable."}
    finally:
        await app.state.butler.stop()


@pytest.mark.asyncio
async def test_wrong_scope_bearer_is_403(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = await _app(tmp_path, monkeypatch)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/v1/agents", headers={"Authorization": f"Bearer {WRITE_ONLY_TOKEN}"}
            )
            assert response.status_code == 403, response.text
    finally:
        await app.state.butler.stop()


@pytest.mark.asyncio
async def test_peer_read_grant_still_gets_full_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.peers.membership import derive_genesis_membership
    from tests._genesis_fixture import write_strict_genesis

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
    _mem = derive_genesis_membership(members, policy_version="peer-policy/1")
    genesis = write_strict_genesis(
        tmp_path / "genesis.json", members, policy_version="peer-policy/1"
    )
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))

    app = await _app(tmp_path, monkeypatch)
    from agency.api.authority import attach_grant_authority

    attach_grant_authority(app)
    assert app.state.grant_ledger is not None
    header = _grant_header(app.state.grant_ledger, ids[0], "GET /v1/agents")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/v1/agents", headers={"X-Agency-Grant": header})
            assert response.status_code == 200, response.text
            roster = response.json()
            assert roster, "peer roster must not be empty"
            for row in roster:
                assert set(row) == {"id", "name", "domain", "trust_level", "capabilities"}, row
    finally:
        await app.state.butler.stop()

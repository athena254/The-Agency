"""Verifier-swap enablement path for ``POST /v1/agents`` (gaps.md #21e).

Default stays 503. The route may only be opened by an explicit owner flag, a
valid pinned genesis and a real finality verifier installed by the owner. A
bearer token is never a switch and no principal is fabricated: authority comes
only from a grant scoped to this exact route.

The tests mount the agents router on a bare app (no create_app middleware) so
they exercise the swapped verifier itself, the piece this change adds.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.api.authority import attach_grant_authority
from agency.api.routers.agents import router as agents_router
from agency.consensus.grants import GrantLedger
from agency.kernel.registry import AgentRegistry
from agency.peers.identities import PeerIdentity
from agency.peers.membership import derive_genesis_membership
from tests._genesis_fixture import write_strict_genesis

ENABLE_ENV = "AGENCY_AGENT_INTAKE_ENABLED"
FINALITY_STATE = "agent_intake_finality_verifier"
AGENT_SCOPE = "POST /v1/agents"
FINALITY_PROOF = '{"height": 1, "app_hash": "abc"}'


def _genesis(tmp_path: Path):  # type: ignore[no-untyped-def]
    ids = [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(4)]
    members = [
        {
            "peer_id": identity.peer_id,
            "public_key": identity.fingerprint,
            "roles": ["validator"],
            "joined_epoch": 1,
        }
        for identity in ids
    ]
    membership = derive_genesis_membership(members, policy_version="peer-policy/1")
    path = write_strict_genesis(tmp_path / "genesis.json", members, policy_version="peer-policy/1")
    return ids, membership, path


def _grant_header(ledger: GrantLedger, issuer: PeerIdentity, task_id: str = AGENT_SCOPE) -> str:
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


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(agents_router, prefix="/v1/agents")
    app.state.agent_registry = AgentRegistry()
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_default_503_without_owner_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.delenv(ENABLE_ENV, raising=False)
    app = _app()
    attach_grant_authority(app)
    header = _grant_header(app.state.grant_ledger, ids[0])

    async with _client(app) as client:
        response = await client.post(
            "/v1/agents",
            json={"name": "gated-agent"},
            headers={"X-Agency-Grant": header, "X-Agency-Finality": FINALITY_PROOF},
        )
    assert response.status_code == 503
    assert response.json() == {"detail": "Peer authorization is unavailable."}


@pytest.mark.asyncio
async def test_missing_genesis_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENABLE_ENV, "1")
    monkeypatch.delenv("AGENCY_GENESIS_PATH", raising=False)
    app = _app()
    attach_grant_authority(app)
    setattr(app.state, FINALITY_STATE, lambda proof: True)

    async with _client(app) as client:
        response = await client.post(
            "/v1/agents",
            json={"name": "gated-agent"},
            headers={"X-Agency-Finality": FINALITY_PROOF},
        )
    assert response.status_code == 503
    assert "pinned genesis" in response.json()["detail"]


@pytest.mark.asyncio
async def test_invalid_finality_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv(ENABLE_ENV, "1")
    app = _app()
    attach_grant_authority(app)
    setattr(app.state, FINALITY_STATE, lambda proof: False)
    header = _grant_header(app.state.grant_ledger, ids[0])

    async with _client(app) as client:
        response = await client.post(
            "/v1/agents",
            json={"name": "gated-agent"},
            headers={"X-Agency-Grant": header, "X-Agency-Finality": FINALITY_PROOF},
        )
    assert response.status_code == 503
    assert "Finality verification failed" in response.json()["detail"]


@pytest.mark.asyncio
async def test_gated_happy_path_with_stubbed_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv(ENABLE_ENV, "1")
    app = _app()
    attach_grant_authority(app)
    setattr(app.state, FINALITY_STATE, lambda proof: True)
    # Intake now requires a typed proposal under an approved domain parent.
    from agency.kernel.identity import Agent, IdentitySource, Role

    app.state.agent_registry.register(
        Agent(
            id="research-agent",
            name="research-agent",
            domain="research",
            role=Role.DOMAIN,
            owner_id="owner-default",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "research-agent"},
        )
    )
    header = _grant_header(app.state.grant_ledger, ids[0])

    async with _client(app) as client:
        response = await client.post(
            "/v1/agents",
            json={
                "name": "intake-agent",
                "domain": "research",
                "role": "specialized",
                "identity_source": "factory_blueprint",
                "owner_id": "owner-default",
                "parent_id": "research-agent",
            },
            headers={"X-Agency-Grant": header, "X-Agency-Finality": FINALITY_PROOF},
        )
    assert response.status_code == 201
    created = response.json()
    assert created["name"] == "intake-agent"
    assert created["role"] == "specialized"
    assert app.state.agent_registry.get(created["id"]) is not None


@pytest.mark.asyncio
async def test_bearer_token_is_not_an_intake_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv(ENABLE_ENV, "1")
    app = _app()
    attach_grant_authority(app)
    setattr(app.state, FINALITY_STATE, lambda proof: True)

    async with _client(app) as client:
        response = await client.post(
            "/v1/agents",
            json={"name": "gated-agent"},
            headers={
                "Authorization": "Bearer owner-token-local",
                "X-Agency-Finality": FINALITY_PROOF,
            },
        )
    assert response.status_code == 503
    assert "Signed grant is required" in response.json()["detail"]


@pytest.mark.asyncio
async def test_wrong_scope_grant_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv(ENABLE_ENV, "1")
    app = _app()
    attach_grant_authority(app)
    setattr(app.state, FINALITY_STATE, lambda proof: True)
    header = _grant_header(app.state.grant_ledger, ids[0], "POST /v1/tasks")

    async with _client(app) as client:
        response = await client.post(
            "/v1/agents",
            json={"name": "gated-agent"},
            headers={"X-Agency-Grant": header, "X-Agency-Finality": FINALITY_PROOF},
        )
    assert response.status_code == 503
    assert "not scoped" in response.json()["detail"]


@pytest.mark.asyncio
async def test_replayed_grant_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv(ENABLE_ENV, "1")
    app = _app()
    attach_grant_authority(app)
    setattr(app.state, FINALITY_STATE, lambda proof: True)
    from agency.kernel.identity import Agent, IdentitySource, Role

    app.state.agent_registry.register(
        Agent(
            id="research-agent",
            name="research-agent",
            domain="research",
            role=Role.DOMAIN,
            owner_id="owner-default",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "research-agent"},
        )
    )
    header = _grant_header(app.state.grant_ledger, ids[0])

    typed_payload = {
        "domain": "research",
        "role": "specialized",
        "identity_source": "factory_blueprint",
        "owner_id": "owner-default",
        "parent_id": "research-agent",
    }
    async with _client(app) as client:
        first = await client.post(
            "/v1/agents",
            json={"name": "first-agent", **typed_payload},
            headers={"X-Agency-Grant": header, "X-Agency-Finality": FINALITY_PROOF},
        )
        second = await client.post(
            "/v1/agents",
            json={"name": "second-agent", **typed_payload},
            headers={"X-Agency-Grant": header, "X-Agency-Finality": FINALITY_PROOF},
        )
    assert first.status_code == 201
    assert second.status_code == 503
    assert "Grant rejected" in second.json()["detail"]

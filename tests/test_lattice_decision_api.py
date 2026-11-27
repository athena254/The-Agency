"""Read-only HTTP exposure of ADR-005 decision snapshots.

The GUI/operator needs the recorded affected set, the signed ballot/evidence
trail, missing affected inputs and the honest outcome of a lattice decision.
Every case here proves the route reads existing decision state only: it never
casts a ballot, never invents a user/Butler vote, and never changes policy.
"""

from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.api.routers.governance import router
from agency.consensus.grants import GrantLedger
from agency.lattice.api import Lattice
from agency.lattice.governance import SignedBallot
from agency.lattice.models import LatticeConfig
from agency.peers.identities import PeerIdentity
from agency.peers.membership import derive_genesis_membership

READ_SCOPE = "GET /v1/governance/proposals"
DECISION_PATH = "/v1/governance/proposals/{proposal_id}/decision"


def _membership():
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
    return ids, derive_genesis_membership(members, policy_version="peer-policy/1")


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


def _ballot(
    decision_id: str, voter: str, decision: str, evidence: tuple[str, ...] = ()
) -> SignedBallot:
    return SignedBallot(
        voter_id=voter,
        proposal_id=decision_id,
        policy_version="lattice-policy/1",
        proposal_version=1,
        decision=decision,
        sequence=1,
        idempotency_key=f"{voter}:1",
        signature=f"sig:{voter}:1",
        evidence=evidence,
    )


def _app(lattice: Lattice, membership, ledger: GrantLedger) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.lattice = lattice
    app.state.peer_membership = membership
    app.state.grant_ledger = ledger
    app.state.grant_bft_time_ms = 1000
    return app


@pytest.mark.asyncio
async def test_decision_snapshot_without_grant_fails_closed() -> None:
    _ids, membership = _membership()
    ledger = GrantLedger(membership=membership)
    lattice = Lattice(LatticeConfig(backend="memory"))
    await lattice.initialize()
    try:
        decision_id = await lattice.governance.open_decision(
            "butler", kind="general", affected={"a": "owner", "b": "consumer"}
        )
        app = _app(lattice, membership, ledger)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(DECISION_PATH.format(proposal_id=decision_id))
            assert response.status_code == 503
    finally:
        await lattice.close()


@pytest.mark.asyncio
async def test_decision_snapshot_with_wrong_scope_grant_fails_closed() -> None:
    ids, membership = _membership()
    ledger = GrantLedger(membership=membership)
    lattice = Lattice(LatticeConfig(backend="memory"))
    await lattice.initialize()
    try:
        decision_id = await lattice.governance.open_decision(
            "butler", kind="general", affected={"a": "owner", "b": "consumer"}
        )
        app = _app(lattice, membership, ledger)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            wrong = _grant_header(ledger, ids[0], "GET /v1/agents")
            response = await client.get(
                DECISION_PATH.format(proposal_id=decision_id),
                headers={"X-Agency-Grant": wrong},
            )
            assert response.status_code == 503
    finally:
        await lattice.close()


@pytest.mark.asyncio
async def test_decision_snapshot_exposes_affected_ballots_and_missing_inputs() -> None:
    ids, membership = _membership()
    ledger = GrantLedger(membership=membership)
    lattice = Lattice(LatticeConfig(backend="memory"))
    await lattice.initialize()
    try:
        decision_id = await lattice.governance.open_decision(
            "butler",
            kind="general",
            affected={"a": "owner", "b": "recorded consumer", "c": "consumer"},
        )
        await lattice.governance.cast_ballot(
            decision_id, _ballot(decision_id, "a", "approve", ("finding-1",))
        )
        await lattice.governance.cast_ballot(
            decision_id, _ballot(decision_id, "b", "deny", ("cost", "latency"))
        )
        stored = await lattice.governance.get_decision_snapshot(decision_id)
        outcome = await lattice.governance.get_decision_outcome(decision_id)

        app = _app(lattice, membership, ledger)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                DECISION_PATH.format(proposal_id=decision_id),
                headers={
                    "X-Agency-Grant": _grant_header(
                        ledger, ids[0], READ_SCOPE + "/" + decision_id + "/decision"
                    )
                },
            )
            assert response.status_code == 200, response.text
            body = response.json()

            assert body["decision_id"] == decision_id
            assert body["policy"] == {
                "policy_version": "lattice-policy/1",
                "proposal_version": 1,
                "approve_threshold": 0.66,
                "kind": "general",
                "owner_id": "",
                "consumers": [],
            }
            assert body["affected"] == [
                {"identity": "a", "reason": "owner"},
                {"identity": "b", "reason": "recorded consumer"},
                {"identity": "c", "reason": "consumer"},
            ]
            assert [b["voter_id"] for b in body["ballots"]] == ["a", "b"]
            assert body["ballots"][0]["decision"] == "approve"
            assert body["ballots"][0]["evidence"] == ["finding-1"]
            assert body["ballots"][1]["decision"] == "deny"
            assert body["ballots"][1]["evidence"] == ["cost", "latency"]
            assert body["ballots"][0]["sequence"] == 1
            assert body["ballots"][0]["signature"] == stored["ballots"][0].signature

            assert body["missing_affected"] == ["c"]
            assert body["outcome"] == {
                "status": "open",
                "granted": False,
                "approve_count": 1,
                "deny_count": 1,
                "abstain_count": 0,
                "affected_count": 3,
                "reasons": ["missing affected input"],
            }
            assert body["deadline"] == stored["deadline"].isoformat()
            assert outcome.status == "open"
    finally:
        await lattice.close()


@pytest.mark.asyncio
async def test_decision_snapshot_is_read_only_and_reports_passed_outcome() -> None:
    ids, membership = _membership()
    ledger = GrantLedger(membership=membership)
    lattice = Lattice(LatticeConfig(backend="memory"))
    await lattice.initialize()
    try:
        decision_id = await lattice.governance.open_decision(
            "butler", kind="general", affected={"a": "r", "b": "r", "c": "r"}
        )
        for voter in ("a", "b", "c"):
            await lattice.governance.cast_ballot(
                decision_id, _ballot(decision_id, voter, "approve")
            )

        before = await lattice.governance.get_decision_snapshot(decision_id)
        before_ballots = [(b.voter_id, b.decision, b.sequence) for b in before["ballots"]]

        app = _app(lattice, membership, ledger)
        scope = READ_SCOPE + "/" + decision_id + "/decision"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                DECISION_PATH.format(proposal_id=decision_id),
                headers={"X-Agency-Grant": _grant_header(ledger, ids[0], scope)},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["outcome"]["status"] == "passed"
            assert body["outcome"]["granted"] is True
            assert body["missing_affected"] == []

        after = await lattice.governance.get_decision_snapshot(decision_id)
        after_ballots = [(b.voter_id, b.decision, b.sequence) for b in after["ballots"]]
        assert after_ballots == before_ballots
        assert after["policy"] == before["policy"]
        assert after["affected"] == before["affected"]
        assert after["deadline"] == before["deadline"]
        # No route may synthesize a user/Butler ballot.
        assert not {"user", "butler"} & {b["voter_id"] for b in body["ballots"]}
    finally:
        await lattice.close()


@pytest.mark.asyncio
async def test_unknown_decision_fails_closed_with_404() -> None:
    ids, membership = _membership()
    ledger = GrantLedger(membership=membership)
    lattice = Lattice(LatticeConfig(backend="memory"))
    await lattice.initialize()
    try:
        unknown = "prop_" + "f" * 32
        app = _app(lattice, membership, ledger)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                DECISION_PATH.format(proposal_id=unknown),
                headers={
                    "X-Agency-Grant": _grant_header(
                        ledger, ids[0], READ_SCOPE + "/" + unknown + "/decision"
                    )
                },
            )
            assert response.status_code == 404
    finally:
        await lattice.close()


@pytest.mark.asyncio
async def test_decision_snapshot_without_engine_fails_closed_with_503() -> None:
    ids, membership = _membership()
    ledger = GrantLedger(membership=membership)
    lattice = Lattice(LatticeConfig(backend="memory"))
    await lattice.initialize()
    try:
        decision_id = "prop_" + "d" * 32
        lattice.governance = object()  # Managed Lattices lack the decision seam.
        app = _app(lattice, membership, ledger)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                DECISION_PATH.format(proposal_id=decision_id),
                headers={
                    "X-Agency-Grant": _grant_header(
                        ledger, ids[0], READ_SCOPE + "/" + decision_id + "/decision"
                    )
                },
            )
            assert response.status_code == 503
    finally:
        await lattice.close()

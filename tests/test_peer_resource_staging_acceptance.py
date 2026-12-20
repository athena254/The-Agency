"""Peer/resource staging proof, offline (single-host daily-driver plan §7 step 1).

Section 7 asks for the admitted path to be driven through the real peer and
resource path on the single-host staging topology. This module proves the
hermetic core of that proof - no CometBFT binary, no socket, no wall clock:

* peer staging: the ABCI application stages one monotonic sequence per verified
  peer and commits it once (``AgencyApplication`` over ``LatticeAppState``,
  which verifies every ballot through ``PeerAuthority``);
* resource staging: a grant verified against the pinned peer set reserves one
  fencing token and records one idempotent finality receipt
  (``FencedActuator`` over ``FencingStateStore``).

Acceptance statements (one group each):
1. a staged peer grant is honored only from its verified peer;
2. a foreign or unsigned peer is refused;
3. resource staging is bounded and idempotent;
4. nothing executes before the peer is verified.

Every refusal also asserts the effect counter, so "refused" can never hide an
executed effect. Any mocks are of the resource itself (a spy actuator), never
of the verification under test.
"""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.consensus.app import AgencyApplication
from agency.consensus.app_state import BlockContext, RejectionReason
from agency.consensus.fencing import (
    FencedActuator,
    FencingInput,
    FencingRejection,
    FencingStateStore,
)
from agency.consensus.grants import (
    ExecutionGrant,
    GrantLedger,
    GrantRejection,
    issue_grant,
)
from agency.peers.canonical import MAX_U64, SchemaError, canonical_json, digest_json
from agency.peers.envelope import build_envelope
from agency.peers.identities import PeerIdentity
from agency.peers.membership import Membership, derive_genesis_membership

POLICY = "peer-policy/1"
FAR_FUTURE = 9999999999999
BFT_TIME_MS = 2000
RESOURCE = "resource-alpha"
PROPOSAL = "prop_" + "a" * 32


# --------------------------------------------------------------------------- #
# Shared staging topology: one pinned four-peer genesis, no network
# --------------------------------------------------------------------------- #


def _members(identities: list[PeerIdentity]) -> list[dict[str, object]]:
    return [
        {
            "peer_id": identity.peer_id,
            "public_key": identity.fingerprint,
            "roles": ["validator"],
            "joined_epoch": 1,
        }
        for identity in identities
    ]


def _membership_for(identities: list[PeerIdentity], *, policy_version: str = POLICY) -> Membership:
    return derive_genesis_membership(_members(identities), policy_version=policy_version)


def _genesis() -> tuple[list[PeerIdentity], Membership]:
    identities = [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(4)]
    return identities, _membership_for(identities)


def _proposal(letter: str) -> str:
    return "prop_" + letter * 32


def _context(membership: Membership, *, height: int = 1) -> BlockContext:
    return BlockContext(
        height=height,
        chain_id="staging-chain",
        bft_time_ms=BFT_TIME_MS,
        membership_epoch=membership.epoch,
        membership_root=membership.root,
    )


def _ballot(
    identity: PeerIdentity,
    membership: Membership,
    proposal_id: str,
    monotonic_seq: int,
    *,
    decision: str = "approve",
    ballot_seq: int = 1,
) -> bytes:
    payload = {
        "proposal_id": proposal_id,
        "proposal_version": 1,
        "voter_peer_id": identity.peer_id,
        "decision": decision,
        "affected_role": "peer-voter",
        "evidence_cited": [],
        "human_input_ref": None,
        "ballot_seq": ballot_seq,
        "expires_at_ms": FAR_FUTURE,
    }
    return build_envelope(
        kind="ballot",
        sender=identity,
        membership_epoch=membership.epoch,
        membership_root=membership.root,
        monotonic_seq=monotonic_seq,
        issued_at_ms=1000,
        expires_at_ms=FAR_FUTURE,
        correlation_id=f"{identity.peer_id}:{monotonic_seq}",
        payload=payload,
    )


def _tamper_signature(wire: bytes) -> bytes:
    """Flip the first signature byte but keep the envelope canonical and decodable."""

    envelope = json.loads(wire)
    signature = base64.b64decode(envelope["signature"]["sig"], validate=True)
    flipped = bytes([signature[0] ^ 0xFF]) + signature[1:]
    envelope["signature"]["sig"] = base64.b64encode(flipped).decode("ascii")
    return canonical_json(envelope)


# --------------------------------------------------------------------------- #
# Peer staging: AgencyApplication -> LatticeAppState -> PeerAuthority
# --------------------------------------------------------------------------- #


def test_staged_peer_ballot_is_honored_only_from_its_verified_peer() -> None:
    identities, membership = _genesis()
    app = AgencyApplication(membership)
    proposal = _proposal("a")
    verified = [_ballot(identities[index], membership, proposal, 1) for index in range(3)]

    result = app.finalize_block(verified, _context(membership))
    app.commit()

    assert result.rejected == ()
    assert len(result.accepted) == 3
    assert result.decisions[0].outcome == "passed"
    assert app.info().last_block_height == 1

    # The staged sequence was committed: the same signed ballot cannot stage twice.
    replay = app.finalize_block([verified[0]], _context(membership, height=2))
    app.commit()
    assert replay.accepted == ()
    assert [item.reason for item in replay.rejected] == [RejectionReason.REPLAY.value]


def test_foreign_or_unsigned_peer_ballot_is_refused_before_staging() -> None:
    identities, membership = _genesis()
    app = AgencyApplication(membership)
    proposal = _proposal("b")
    outsider = PeerIdentity.generate()
    foreign = _ballot(outsider, membership, proposal, 1)
    unsigned = _tamper_signature(_ballot(identities[0], membership, proposal, 1))
    malformed = b"\x00\x01not-a-canonical-envelope"

    result = app.finalize_block([foreign, unsigned, malformed], _context(membership))

    assert result.accepted == ()
    assert result.decisions == ()
    assert [item.reason for item in result.rejected] == [
        RejectionReason.UNKNOWN_PEER.value,
        RejectionReason.INVALID_SIGNATURE.value,
        RejectionReason.MALFORMED.value,
    ]

    # A refused peer consumed no replay state: the honest peer's first ballot still stages.
    honored = app.finalize_block(
        [_ballot(identities[0], membership, proposal, 1)], _context(membership, height=2)
    )
    assert len(honored.accepted) == 1
    assert honored.rejected == ()


def test_peer_staging_is_bounded_and_idempotent() -> None:
    identities, membership = _genesis()
    app = AgencyApplication(membership)
    proposal_x, proposal_y, proposal_z, proposal_w = (_proposal(letter) for letter in "cdef")

    first = app.finalize_block(
        [
            _ballot(identities[0], membership, proposal_x, 2),
            _ballot(identities[0], membership, proposal_y, 5),
            _ballot(identities[1], membership, proposal_z, 1),
        ],
        _context(membership),
    )
    committed = app.commit()
    assert len(first.accepted) == 3
    # Commit is idempotent: a second commit advances nothing.
    assert app.commit() == committed
    assert app.info().last_block_height == 1

    # Staging kept the highest accepted sequence per peer (5, not 2), so an
    # older sequence is refused at the boundary and the next one is honored.
    stale = app.finalize_block(
        [_ballot(identities[0], membership, proposal_w, 4)], _context(membership, height=2)
    )
    app.commit()
    assert stale.accepted == ()
    assert [item.reason for item in stale.rejected] == [RejectionReason.REPLAY.value]

    fresh = app.finalize_block(
        [_ballot(identities[0], membership, proposal_w, 6)], _context(membership, height=3)
    )
    app.commit()
    assert len(fresh.accepted) == 1
    assert fresh.rejected == ()


# --------------------------------------------------------------------------- #
# Resource staging: FencedActuator -> grant_guard -> GrantLedger
# --------------------------------------------------------------------------- #


class _SpyActuator:
    """Records each effect instead of touching a real resource (the effect counter)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, grant: ExecutionGrant) -> str:
        self.calls.append(grant.task_id)
        return f"executed:{grant.task_id}"


def _issue(
    ledger: GrantLedger,
    issuer: PeerIdentity,
    *,
    task_id: str = "task-1",
    expires_at_ms: int = 61_000,
) -> ExecutionGrant:
    return ledger.issue(
        issuer,
        proposal_id=PROPOSAL,
        task_id=task_id,
        issued_at_ms=1000,
        expires_at_ms=expires_at_ms,
        affected_consumers=(),
    )


def _foreign_grant(identities: list[PeerIdentity]) -> ExecutionGrant:
    outsider = PeerIdentity.generate()
    foreign_membership = _membership_for([outsider, *identities[1:]])
    return issue_grant(
        outsider,
        membership=foreign_membership,
        proposal_id=PROPOSAL,
        task_id="task-foreign",
        issued_at_ms=1000,
        expires_at_ms=61_000,
        affected_consumers=(),
    )


def test_staged_peer_grant_is_honored_only_from_its_verified_peer() -> None:
    identities, membership = _genesis()
    ledger = GrantLedger(membership=membership)
    spy = _SpyActuator()
    actuator = FencedActuator(ledger, actuator=spy)

    honored = actuator.execute(
        _issue(ledger, identities[0]),
        bft_time_ms=BFT_TIME_MS,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=0, next_token=1),
    )

    assert honored.executed
    assert honored.verification is not None and honored.verification.accepted
    assert spy.calls == ["task-1"]
    assert actuator.token(RESOURCE) == 1

    # A perfectly signed grant from a peer this host does not pin is foreign.
    refused = actuator.execute(
        _foreign_grant(identities),
        bft_time_ms=BFT_TIME_MS,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=1, next_token=2),
    )

    assert not refused.accepted
    assert not refused.executed
    assert refused.verification is not None
    assert refused.verification.reason is GrantRejection.UNAUTHORIZED_ISSUER
    assert spy.calls == ["task-1"]
    assert actuator.token(RESOURCE) == 1
    assert len(actuator.receipts) == 1


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("zeroed_signature", GrantRejection.INVALID_SIGNATURE),
        ("missing_attestation", GrantRejection.MISSING_ATTESTATION),
        ("tampered_task", GrantRejection.INVALID_SIGNATURE),
    ],
)
def test_unsigned_or_tampered_peer_grant_is_refused(case: str, reason: GrantRejection) -> None:
    identities, membership = _genesis()
    ledger = GrantLedger(membership=membership)
    spy = _SpyActuator()
    actuator = FencedActuator(ledger, actuator=spy)
    grant = _issue(ledger, identities[0])
    unsigned = {
        "zeroed_signature": replace(grant, signature=b"\x00" * 64),
        "missing_attestation": replace(grant, attestation=None),
        "tampered_task": replace(grant, task_id="task-tampered"),
    }[case]

    attempt = actuator.execute(
        unsigned,
        bft_time_ms=BFT_TIME_MS,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=0, next_token=1),
    )

    assert not attempt.accepted
    assert not attempt.executed
    assert attempt.verification is not None
    assert attempt.verification.reason is reason
    assert spy.calls == []
    assert actuator.receipts == ()
    assert actuator.token(RESOURCE) == 0


def test_resource_staging_is_bounded_and_monotonic() -> None:
    identities, membership = _genesis()
    ledger = GrantLedger(membership=membership)
    spy = _SpyActuator()
    actuator = FencedActuator(ledger, actuator=spy)

    first = actuator.execute(
        _issue(ledger, identities[0], task_id="task-1"),
        bft_time_ms=BFT_TIME_MS,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=0, next_token=1),
    )
    assert first.executed
    assert actuator.token(RESOURCE) == 1

    stale = actuator.execute(
        _issue(ledger, identities[1], task_id="task-2"),
        bft_time_ms=BFT_TIME_MS,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=0, next_token=1),
    )
    assert stale.rejection is FencingRejection.STALE_TOKEN
    assert actuator.token(RESOURCE) == 1  # a refused attempt never advances the token

    second = actuator.execute(
        _issue(ledger, identities[2], task_id="task-3"),
        bft_time_ms=BFT_TIME_MS,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=1, next_token=2),
    )
    assert second.executed
    assert actuator.token(RESOURCE) == 2  # exactly one token per executed grant
    assert spy.calls == ["task-1", "task-3"]

    # The staging boundaries are closed, not clamped.
    with pytest.raises(SchemaError):
        FencingInput(expected_current=0, next_token=2)
    with pytest.raises(SchemaError):
        FencingInput(expected_current=MAX_U64, next_token=MAX_U64 + 1)
    with pytest.raises(SchemaError):
        actuator.execute(
            _issue(ledger, identities[3], task_id="task-4"),
            bft_time_ms=BFT_TIME_MS,
            resource_id="r" * 129,
            fencing=FencingInput(expected_current=2, next_token=3),
        )
    assert spy.calls == ["task-1", "task-3"]


def test_resource_staging_is_idempotent(tmp_path: Path) -> None:
    identities, membership = _genesis()
    ledger = GrantLedger(membership=membership)
    spy = _SpyActuator()
    fencing = FencingInput(expected_current=0, next_token=1)
    grant = _issue(ledger, identities[0])
    path = tmp_path / "fencing.db"

    with FencingStateStore(db_path=path) as store:
        actuator = FencedActuator(ledger, actuator=spy, store=store)
        first = actuator.execute(
            grant, bft_time_ms=BFT_TIME_MS, resource_id=RESOURCE, fencing=fencing
        )
        replay = actuator.execute(
            grant, bft_time_ms=BFT_TIME_MS, resource_id=RESOURCE, fencing=fencing
        )

        assert first.executed
        assert not replay.executed
        assert replay.receipt == first.receipt
        assert spy.calls == ["task-1"]
        assert actuator.token(RESOURCE) == 1

    # The durable receipt - not this process or its nonce set - prevents re-execution.
    restarted_spy = _SpyActuator()
    with FencingStateStore(db_path=path) as reopened:
        restarted = FencedActuator(
            GrantLedger(membership=membership),
            actuator=restarted_spy,
            store=reopened,
        )
        after_restart = restarted.execute(
            grant, bft_time_ms=BFT_TIME_MS, resource_id=RESOURCE, fencing=fencing
        )

        assert not after_restart.executed
        assert after_restart.receipt == first.receipt
        assert restarted_spy.calls == []
        assert restarted.token(RESOURCE) == 1


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("foreign_peer", GrantRejection.UNAUTHORIZED_ISSUER),
        ("unsigned", GrantRejection.INVALID_SIGNATURE),
        ("expired", GrantRejection.EXPIRED),
        ("wrong_epoch", GrantRejection.WRONG_EPOCH),
        ("revoked", GrantRejection.REVOKED),
    ],
)
def test_nothing_executes_before_the_peer_is_verified(case: str, reason: GrantRejection) -> None:
    identities, membership = _genesis()
    ledger = GrantLedger(membership=membership)
    spy = _SpyActuator()
    actuator = FencedActuator(ledger, actuator=spy)
    bft_time_ms = BFT_TIME_MS

    if case == "foreign_peer":
        grant = _foreign_grant(identities)
    elif case == "unsigned":
        grant = replace(_issue(ledger, identities[0]), signature=b"\x00" * 64)
    elif case == "expired":
        grant = _issue(ledger, identities[0], expires_at_ms=BFT_TIME_MS)
    elif case == "wrong_epoch":
        grant = issue_grant(
            identities[0],
            membership=_membership_for(identities, policy_version="peer-policy/2"),
            proposal_id=PROPOSAL,
            task_id="task-other-epoch",
            issued_at_ms=1000,
            expires_at_ms=61_000,
            affected_consumers=(),
        )
    else:  # revoked
        grant = _issue(ledger, identities[0])
        ledger.revoke(identities[1], grant, reason_digest=digest_json({"reason": "superseded"}))

    attempt = actuator.execute(
        grant,
        bft_time_ms=bft_time_ms,
        resource_id=RESOURCE,
        fencing=FencingInput(expected_current=0, next_token=1),
    )

    assert not attempt.accepted
    assert not attempt.executed
    assert attempt.verification is not None
    assert attempt.verification.reason is reason
    assert spy.calls == []
    assert actuator.receipts == ()
    assert actuator.token(RESOURCE) == 0

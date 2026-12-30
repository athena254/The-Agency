"""Durable, independently derivable peer decisions across SQLite stores."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.ballot_verifier import BallotVerifier, sign_ballot
from agency.lattice.governance import DecisionPolicy, SignedBallot
from agency.lattice.models import LatticeEvent, utc_now
from agency.lattice.replication import (
    ReplicaOutcome,
    build_history,
    derive_all,
    replay,
    replicate,
    verify_history,
)
from agency.peers.identities import PeerIdentity

DECISION_ID = "prop_" + "ab" * 16
POLICY_VERSION = "lattice-policy/1"


async def _open(path: str) -> SQLiteLattice:
    store = SQLiteLattice(path)
    await store.initialize()
    return store


async def _close_all(stores: Sequence[SQLiteLattice]) -> None:
    for store in stores:
        await store.close()


def _policy(*, threshold: float = 0.66) -> DecisionPolicy:
    return DecisionPolicy(
        policy_version=POLICY_VERSION,
        proposal_version=1,
        approve_threshold=threshold,
        kind="general",
    )


def _peers(count: int = 3) -> list[PeerIdentity]:
    return [PeerIdentity.generate() for _ in range(count)]


def _affected(peers: Sequence[PeerIdentity]) -> dict[str, str]:
    return {peer.peer_id: "consumer" for peer in peers}


def _verifier(peers: Sequence[PeerIdentity]) -> BallotVerifier:
    return BallotVerifier({peer.peer_id: peer.public for peer in peers})


def _ballots(
    peers: Sequence[PeerIdentity], decisions: Sequence[str], *, sequence: int = 1
) -> list[SignedBallot]:
    return [
        sign_ballot(
            peer,
            proposal_id=DECISION_ID,
            policy_version=POLICY_VERSION,
            proposal_version=1,
            decision=decision,
            sequence=sequence,
            idempotency_key=f"{peer.peer_id}:{sequence}",
        )
        for peer, decision in zip(peers, decisions)
    ]


def _history(
    peers: Sequence[PeerIdentity],
    decisions: Sequence[str],
    *,
    deadline: datetime,
    now: datetime,
) -> list[LatticeEvent]:
    return build_history(
        DECISION_ID,
        policy=_policy(),
        affected=_affected(peers),
        deadline=deadline,
        ballots=_ballots(peers, decisions),
        now=now,
    )


async def test_three_stores_derive_identical_outcome(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    deadline = now + timedelta(hours=1)
    history = _history(peers, ["approve", "approve", "approve"], deadline=deadline, now=now)
    stores = [await _open(str(tmp_path / f"peer-{i}.db")) for i in range(3)]
    try:
        result = await replicate(
            stores, history, DECISION_ID, now=now, ballot_verifier=_verifier(peers)
        )
        assert isinstance(result, ReplicaOutcome)
        assert result.peer_count == 3
        assert result.outcome.status == "passed"
        assert result.outcome.granted is True
        assert result.outcome.approve_count == 3
        per_store = [await store.derive_outcome(DECISION_ID, now=now) for store in stores]
        assert all(outcome == result.outcome for outcome in per_store)
    finally:
        await _close_all(stores)


async def test_restart_preserves_ballots(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    deadline = now + timedelta(hours=1)
    history = _history(peers, ["approve", "approve", "approve"], deadline=deadline, now=now)
    path = str(tmp_path / "peer.db")
    first = await _open(path)
    try:
        await replay(first, history)
    finally:
        await first.close()

    reopened = await _open(path)
    try:
        _policy_snapshot, affected, _deadline, ballots = await reopened.get_decision_record(
            DECISION_ID
        )
        assert len(ballots) == 3
        assert {ballot.voter_id for ballot in ballots} == set(affected)
        outcome = await reopened.derive_outcome(DECISION_ID, now=now)
        assert outcome.status == "passed"
        assert outcome.granted is True
    finally:
        await reopened.close()


@pytest.mark.parametrize(
    ("votes", "expected"),
    [
        (["approve"] * 3 + ["deny"], "passed"),
        (["approve"] * 2 + ["deny"] * 2, "denied"),
        (["approve"] * 3, "open"),
    ],
)
async def test_four_stores_recover_decision_without_coordinator(
    tmp_path: Path, votes: list[str], expected: str
) -> None:
    peers = _peers(4)
    now = utc_now()
    deadline = now + timedelta(hours=1)
    history = _history(peers, votes, deadline=deadline, now=now)
    paths = [str(tmp_path / f"peer-{i}.db") for i in range(4)]
    stores = [await _open(path) for path in paths]
    try:
        result = await replicate(
            stores, history, DECISION_ID, now=now, ballot_verifier=_verifier(peers)
        )
        assert result.outcome.status == expected
    finally:
        await _close_all(stores)

    reopened = [await _open(path) for path in paths]
    try:
        assert await derive_all(reopened, DECISION_ID, now=now) == result.outcome
        if expected == "open":
            expired = await derive_all(reopened, DECISION_ID, now=deadline)
            assert expired.status == "expired" and not expired.granted
    finally:
        await _close_all(reopened)


async def test_wrong_decision_is_rejected_before_writing(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    history = _history(peers, ["approve"] * 3, deadline=now + timedelta(hours=1), now=now)
    stores = [await _open(str(tmp_path / f"peer-{i}.db")) for i in range(3)]
    try:
        with pytest.raises(ValueError, match="requested decision"):
            await replicate(stores, history, "prop_" + "cd" * 16, ballot_verifier=_verifier(peers))
        for store in stores:
            with pytest.raises(KeyError):
                await store.get_decision_record(DECISION_ID)
    finally:
        await _close_all(stores)


async def test_matching_tallies_with_different_dissenters_are_rejected(tmp_path: Path) -> None:
    peers = _peers(4)
    now = utc_now()
    deadline = now + timedelta(hours=1)
    stores = [await _open(str(tmp_path / f"peer-{i}.db")) for i in range(4)]
    try:
        for i, store in enumerate(stores):
            votes = ["approve"] * 4
            votes[i] = "deny"
            history = _history(peers, votes, deadline=deadline, now=now)
            verify_history(history, ballot_verifier=_verifier(peers))
            await replay(store, history)
        with pytest.raises(ValueError, match="split-brain"):
            await derive_all(stores, DECISION_ID, now=now)
    finally:
        await _close_all(stores)


async def test_replayed_events_fail_closed(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    history = _history(
        peers, ["approve", "approve", "approve"], deadline=now + timedelta(hours=1), now=now
    )
    store = await _open(str(tmp_path / "peer.db"))
    try:
        await replay(store, history)
        with pytest.raises(ValueError, match="replay"):
            await replay(store, history)
    finally:
        await store.close()


async def test_conflicting_ballot_fails_closed(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    deadline = now + timedelta(hours=1)
    first = _ballots(peers, ["approve", "approve", "approve"])
    conflicting = replace(first[0], decision="deny")
    history = build_history(
        DECISION_ID,
        policy=_policy(),
        affected=_affected(peers),
        deadline=deadline,
        ballots=[first[0], conflicting, *first[1:]],
        now=now,
    )
    store = await _open(str(tmp_path / "peer.db"))
    try:
        with pytest.raises(ValueError, match="idempotency"):
            await replay(store, history)
        # A rejected event must not advance the chain past the last valid ballot.
        valid = _history(peers, ["approve"] * 3, deadline=deadline, now=now)
        assert valid[1] == history[1]
        await replay(store, valid[2:])
        assert (await store.derive_outcome(DECISION_ID, now=now)).granted
    finally:
        await store.close()


def test_valid_signature_for_old_policy_is_rejected() -> None:
    peers = _peers()
    history = build_history(
        DECISION_ID,
        policy=replace(_policy(), policy_version="lattice-policy/2"),
        affected=_affected(peers),
        deadline=utc_now() + timedelta(hours=1),
        ballots=_ballots(peers, ["approve"] * 3),
    )
    with pytest.raises(ValueError, match="outside decision snapshot"):
        verify_history(history, ballot_verifier=_verifier(peers))


def test_tampered_signature_fails_closed() -> None:
    peers = _peers()
    now = utc_now()
    ballots = _ballots(peers, ["approve", "approve", "approve"])
    tampered = [replace(ballots[0], signature="forged"), *ballots[1:]]
    history = build_history(
        DECISION_ID,
        policy=_policy(),
        affected=_affected(peers),
        deadline=now + timedelta(hours=1),
        ballots=tampered,
        now=now,
    )
    with pytest.raises(ValueError, match="signature"):
        verify_history(history, ballot_verifier=_verifier(peers))


def test_tampered_event_chain_fails_closed() -> None:
    peers = _peers()
    now = utc_now()
    history = _history(
        peers, ["approve", "approve", "approve"], deadline=now + timedelta(hours=1), now=now
    )
    broken = list(history)
    broken[1] = replace(broken[1], payload={"tampered": True})
    with pytest.raises(ValueError, match="chain"):
        verify_history(broken, ballot_verifier=_verifier(peers))


async def test_split_brain_outcome_is_rejected(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    deadline = now + timedelta(hours=1)
    passed = _history(peers, ["approve", "approve", "approve"], deadline=deadline, now=now)
    denied = _history(peers, ["approve", "deny", "deny"], deadline=deadline, now=now)
    stores = [await _open(str(tmp_path / f"peer-{i}.db")) for i in range(3)]
    try:
        await replay(stores[0], passed)
        await replay(stores[1], passed)
        await replay(stores[2], denied)
        with pytest.raises(ValueError, match="split-brain"):
            await derive_all(stores, DECISION_ID, now=now)
    finally:
        await _close_all(stores)


async def test_butler_ballot_cannot_decide(tmp_path: Path) -> None:
    peers = _peers()
    now = utc_now()
    butler = SignedBallot(
        voter_id="butler",
        proposal_id=DECISION_ID,
        policy_version=POLICY_VERSION,
        proposal_version=1,
        decision="approve",
        sequence=1,
        idempotency_key="butler:1",
        signature="sig:butler:1",
    )
    ballots = [*_ballots(peers[:2], ["approve", "approve"]), butler]
    history = build_history(
        DECISION_ID,
        policy=_policy(),
        affected=_affected(peers),
        deadline=now + timedelta(hours=1),
        ballots=ballots,
        now=now,
    )
    store = await _open(str(tmp_path / "peer.db"))
    try:
        await replay(store, history)
        outcome = await store.derive_outcome(DECISION_ID, now=now)
        assert outcome.status == "open"
        assert outcome.granted is False
        assert outcome.approve_count == 2
        assert outcome.missing_voters == (peers[2].peer_id,)
    finally:
        await store.close()

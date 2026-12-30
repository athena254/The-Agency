"""Process handoff and recovery for a disposable, local-only specialist mission."""

from __future__ import annotations

import json
import multiprocessing
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from agency.lab.mission import prepare, resume
from agency.lab.mission_decision import TASK_ID
from agency.lab.mission_effect import verify_receipt
from agency.peers.identities import PeerIdentity
from agency.work_queue import WorkQueue


def test_coordinator_exits_before_worker_and_retry(tmp_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(1, mp_context=context) as coordinator:
        pins = coordinator.submit(prepare, tmp_path).result(timeout=60)
    assert not (tmp_path / "effect.claim").exists()
    with ProcessPoolExecutor(1, mp_context=context) as worker:
        assert worker.submit(resume, tmp_path, pins).result(timeout=60) == 13
    assert resume(tmp_path, pins) == 13
    assert verify_receipt(tmp_path, pins.decision_id) == 13
    messages = WorkQueue(tmp_path / "queue.db").pending_outbox()
    assert [m["payload"] for m in messages] == [{"decision_id": pins.decision_id, "count": 13}]
    (tmp_path / "count.txt").write_bytes(b"14")
    with pytest.raises(ValueError, match="count mismatch"):
        resume(tmp_path, pins)


@pytest.mark.parametrize(
    ("missing", "approvals", "error"),
    [(True, 4, "community decision is open"), (False, 2, "validator quorum missing")],
)
def test_each_vote_is_required(tmp_path: Path, missing: bool, approvals: int, error: str) -> None:
    pins = prepare(tmp_path, missing_input=missing, approvals=approvals)
    with pytest.raises(ValueError, match=error):
        resume(tmp_path, pins)
    assert WorkQueue(tmp_path / "queue.db").counts() == {"pending": 1}
    assert not (tmp_path / "effect.claim").exists()


def test_recheck_pinned_membership_and_persisted_signatures(tmp_path: Path) -> None:
    pins = prepare(tmp_path)
    with pytest.raises(ValueError, match="membership changed"):
        resume(tmp_path, replace(pins, membership_root="wrong"))
    for path in tmp_path.glob("peer-*.db"):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE ballots SET signature='invalid'")
    with pytest.raises(ValueError, match="ballot"):
        resume(tmp_path, pins)
    assert not (tmp_path / "effect.claim").exists()


def test_retry_after_receipt_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins = prepare(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(WorkQueue, "complete_fenced", lambda *args, **kwargs: False)
        with pytest.raises(RuntimeError, match="lease lost"):
            resume(tmp_path, pins)
    assert verify_receipt(tmp_path, pins.decision_id) == 13
    queue = WorkQueue(tmp_path / "queue.db")
    assert not queue.pending_outbox()
    queue.expire_lease_for_test(TASK_ID)
    assert resume(tmp_path, pins) == 13
    assert len(queue.pending_outbox()) == 1


def test_expired_worker_and_uncertain_effect(tmp_path: Path) -> None:
    pins = prepare(tmp_path)
    queue = WorkQueue(tmp_path / "queue.db")
    assert queue.claim_next(worker_id="lost") is not None
    queue.expire_lease_for_test(TASK_ID)
    (tmp_path / "effect.claim").touch()
    with pytest.raises(RuntimeError, match="uncertain"):
        resume(tmp_path, pins)
    assert not (tmp_path / "count.txt").exists()
    assert not queue.pending_outbox()


@pytest.mark.parametrize("change", ["omit", "swap", "child", "duplicate", "extra_key"])
def test_roles_cannot_change_after_approval(tmp_path: Path, change: str) -> None:
    pins = prepare(tmp_path)
    path = tmp_path / "mission-roles.json"
    roles = json.loads(path.read_text())
    consumers = roles["consumers"]
    if change == "omit":
        consumers.pop()
    elif change == "swap":
        roles["owner"], consumers[0] = consumers[0], roles["owner"]
    elif change == "child":
        consumers[0] = PeerIdentity.generate().peer_id
    elif change == "duplicate":
        consumers[0] = consumers[1]
    else:
        keys = tmp_path / "mission-keys.json"
        keys.write_text(
            json.dumps([*json.loads(keys.read_text()), PeerIdentity.generate().public.fingerprint])
        )
    path.write_text(json.dumps(roles))
    with pytest.raises(ValueError, match="relationships|snapshot mismatch|distinct mission voters"):
        resume(tmp_path, pins)
    assert WorkQueue(tmp_path / "queue.db").counts() == {"pending": 1}
    assert not (tmp_path / "effect.claim").exists()


def test_role_order_does_not_assign_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generate = PeerIdentity.generate
    voters = sorted([generate() for _ in range(4)], key=lambda v: v.peer_id)
    remaining = voters + [generate() for _ in range(4)]
    monkeypatch.setattr(
        PeerIdentity, "generate", staticmethod(lambda: remaining.pop() if remaining else generate())
    )
    pins = prepare(tmp_path)
    path = tmp_path / "mission-roles.json"
    roles = json.loads(path.read_text())
    assert roles["owner"] == voters[-1].peer_id
    roles["consumers"].reverse()
    path.write_text(json.dumps(roles))
    with closing(sqlite3.connect(tmp_path / "queue.db")) as db:
        assert db.execute("SELECT agent_id FROM wq_assignments").fetchone() == (roles["owner"],)
    assert resume(tmp_path, pins) == 13


def test_failed_registration_creates_no_voting_or_work_state(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="registration quorum missing"):
        prepare(tmp_path, registration_approvals=2)
    assert {p.name for p in tmp_path.iterdir()} == {"registration.json"}


@pytest.mark.parametrize("change", ["missing", "duplicate", "time", "execution", "pin"])
def test_registration_required_on_handoff(tmp_path: Path, change: str) -> None:
    pins = prepare(tmp_path)
    path = tmp_path / "registration.json"
    record = json.loads(path.read_text())
    if change == "missing":
        path.unlink()
    elif change == "pin":
        pins = replace(pins, registration_hash="wrong")
    elif change == "execution":
        path.write_bytes((tmp_path / "validator-approval.json").read_bytes())
    else:
        if change == "duplicate":
            record["ballots"][1] = record["ballots"][0]
        else:
            record["time_ms"] += 1
        path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="registration|unreadable validator"):
        resume(tmp_path, pins)
    assert WorkQueue(tmp_path / "queue.db").counts() == {"pending": 1}
    assert not (tmp_path / "effect.claim").exists()


def test_network_mission_cannot_fall_back_to_local_replay(tmp_path: Path) -> None:
    pins = prepare(tmp_path, validators=[PeerIdentity.generate() for _ in range(4)])
    with pytest.raises(ValueError, match="committed mission evidence required"):
        resume(tmp_path, pins)
    with pytest.raises(ValueError, match="snapshot mismatch"):
        resume(tmp_path, replace(pins, requires_commit=False))
    assert WorkQueue(tmp_path / "queue.db").counts() == {"pending": 1}
    assert not (tmp_path / "effect.claim").exists()


def test_lost_dependency_after_claim_blocks_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins = prepare(tmp_path)
    claim = WorkQueue.claim_next

    def lose_dependencies(queue: WorkQueue, *, worker_id: str) -> object:
        job = claim(queue, worker_id=worker_id)
        with closing(sqlite3.connect(tmp_path / "peer-2.db")) as db, db:
            db.execute("DELETE FROM edges WHERE edge_type='depends_on'")
        return job

    monkeypatch.setattr(WorkQueue, "claim_next", lose_dependencies)
    with pytest.raises(ValueError, match="relationships"):
        resume(tmp_path, pins)
    assert not (tmp_path / "effect.claim").exists()
    assert not WorkQueue(tmp_path / "queue.db").pending_outbox()


@pytest.mark.parametrize("count", [0, 1, 1001, True])
def test_invalid_community_size_does_not_register(tmp_path: Path, count: int) -> None:
    with pytest.raises(ValueError, match="participant count"):
        prepare(tmp_path, participant_count=count)
    assert not (tmp_path / "registration.json").exists()


@pytest.mark.parametrize(
    ("votes", "expected"),
    [
        (("approve", "approve"), "passed"),
        (("approve",) * 4 + ("deny",), "passed"),
        (("approve",) * 3 + ("deny", "abstain"), "denied"),
        (("approve",) * 9 + (None,), "open"),
        (("approve",) * 33 + ("deny",) * 17, "passed"),
        (("approve",) * 32 + ("abstain",) * 18, "denied"),
    ],
)
def test_dynamic_participation(
    tmp_path: Path, votes: tuple[str | None, ...], expected: str
) -> None:
    pins = prepare(tmp_path, participant_count=len(votes), votes=votes)
    if expected == "passed":
        assert resume(tmp_path, pins) == 13
        assert resume(tmp_path, pins) == 13
        assert len(WorkQueue(tmp_path / "queue.db").pending_outbox()) == 1
    else:
        with pytest.raises(ValueError, match=f"community decision is {expected}"):
            resume(tmp_path, pins)
        assert not (tmp_path / "validator-approval.json").exists()
        assert not (tmp_path / "effect.claim").exists()


def test_invalid_votes_fail_before_registration(tmp_path: Path) -> None:
    for votes in [("approve",), ("approve", "override")]:
        with pytest.raises(ValueError, match="invalid mission votes"):
            prepare(tmp_path, participant_count=2, votes=votes)
    assert not (tmp_path / "registration.json").exists()

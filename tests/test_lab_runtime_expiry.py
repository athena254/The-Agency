from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from agency.lab import local_runtime as runtime
from agency.peers.identities import PeerIdentity
from tests.test_lab_signed_runtime import vote


@pytest.fixture
def agents(tmp_path: Path) -> list[PeerIdentity]:
    peers = [PeerIdentity.generate() for _ in range(2)]
    runtime.initialize(tmp_path, tuple(p.public.fingerprint for p in peers))
    with runtime.journal(tmp_path) as db, db:
        db.execute("INSERT INTO installation VALUES (1,'test')")
    runtime.submit(tmp_path, "count")
    return peers


def test_late_vote_and_retry(
    tmp_path: Path, agents: list[PeerIdentity], monkeypatch: pytest.MonkeyPatch
) -> None:
    with runtime.journal(tmp_path) as db:
        item = runtime.proposal(db, "count")
    first, second = [vote(peer, item) for peer in agents]
    runtime.cast(tmp_path, "count", first)
    monkeypatch.setattr(runtime, "utc_now", lambda: item.deadline)
    with pytest.raises(ValueError, match="expired proposal"):
        runtime.cast(tmp_path, "count", second)
    with runtime.journal(tmp_path) as db:
        assert db.execute("SELECT state FROM missions").fetchone()[0] == "blocked"
    runtime.cast(tmp_path, "count", first)
    runtime.submit(tmp_path, "count")
    with runtime.journal(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM votes").fetchone()[0] == 1
        assert db.execute("SELECT state FROM missions").fetchone()[0] == "blocked"


def test_expiry_between_scan_and_claim(
    tmp_path: Path, agents: list[PeerIdentity], monkeypatch: pytest.MonkeyPatch
) -> None:
    with runtime.journal(tmp_path) as db:
        item = runtime.proposal(db, "count")
        for peer in agents:
            runtime.cast(tmp_path, "count", vote(peer, item))
        now = Mock(side_effect=[item.deadline - timedelta(microseconds=1), item.deadline])
        monkeypatch.setattr(runtime, "utc_now", now)
        collect = Mock()
        monkeypatch.setattr(runtime, "collect", collect)
        runtime._dispatch(tmp_path, db, Mock(), Mock(), 1)
        collect.assert_not_called()
        assert db.execute("SELECT count(*) FROM dispatches").fetchone()[0] == 0
        assert tuple(db.execute("SELECT state,error FROM missions").fetchone()) == (
            "blocked",
            "expired proposal",
        )


def test_expired_pending_releases_capacity_but_preserves_recovery(
    tmp_path: Path, agents: list[PeerIdentity], monkeypatch: pytest.MonkeyPatch
) -> None:
    with runtime.journal(tmp_path) as db, db:
        item = runtime.proposal(db, "count")
        db.execute("UPDATE missions SET state='pending'")
        for state in ("committing", "ready", "complete"):
            db.execute(
                "INSERT INTO missions(request,participants,state) VALUES (?,2,?)", (state, state)
            )
            db.execute("INSERT INTO proposals VALUES (?,?)", (state, item.deadline.isoformat()))
        db.executemany(
            "INSERT INTO missions(request,participants,state) VALUES (?,2,'waiting')",
            [(str(i),) for i in range(199)],
        )
    monkeypatch.setattr(runtime, "utc_now", lambda: item.deadline)
    runtime.submit(tmp_path, "new")
    with runtime.journal(tmp_path) as db:
        assert [
            row[0] for row in db.execute("SELECT state FROM missions ORDER BY number LIMIT 4")
        ] == ["blocked", "committing", "ready", "complete"]

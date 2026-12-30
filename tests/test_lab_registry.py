"""The lab directory can be rebuilt without resurrecting historical access."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from agency.lab.mission import prepare, resume
from agency.lab.mission_registry import rebuild_registry
from agency.peers.authority import PeerRegistry
from agency.peers.identities import PeerIdentity

DECISION = "prop_" + "a" * 32


@pytest.mark.parametrize("size", [2, 1000])
def test_new_peers_need_approval_even_when_history_exists(tmp_path: Path, size: int) -> None:
    peers = [PeerIdentity.generate() for _ in range(size)]
    keys = {peer.peer_id: peer.public for peer in peers}
    affected = dict.fromkeys(keys, "consumer")
    affected[peers[0].peer_id] = "owner"
    retired = PeerIdentity.generate()
    rebuild_registry(
        tmp_path, DECISION, keys, affected, historical_ids=[retired.peer_id, peers[0].peer_id]
    )

    path = tmp_path / "mission-registry.db"
    with closing(PeerRegistry(path)) as directory:
        assert all(directory.get(peer_id) == key for peer_id, key in keys.items())
        assert directory.get(retired.peer_id) is None
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT count(*) FROM reconciliation WHERE historical=0 AND status='approved'"
        ).fetchone() == (size - 1,)


def test_reconcile_history_and_discard_stale_entries(tmp_path: Path) -> None:
    voter, child = PeerIdentity.generate(), PeerIdentity.generate()
    keys = {voter.peer_id: voter.public}
    affected = {voter.peer_id: "consumer"}
    history = [child.peer_id, "legacy-agent", voter.peer_id, child.peer_id]
    source = tmp_path / "mission-history.json"
    source.write_text(json.dumps(history), encoding="utf-8")
    path = tmp_path / "mission-registry.db"
    with closing(PeerRegistry(path)) as stale:
        stale.register(child)

    for _ in range(2):
        rebuild_registry(tmp_path, DECISION, keys, affected)
        with closing(PeerRegistry(path)) as directory:
            assert directory.get(voter.peer_id) == voter.public
            assert directory.get(child.peer_id) is None
            assert directory.get("legacy-agent") is None
        with closing(sqlite3.connect(path)) as db:
            assert dict(
                db.execute(
                    "SELECT identity,status FROM reconciliation WHERE decision_id=? AND historical=1",
                    (DECISION,),
                )
            ) == {
                child.peer_id: "historical_only",
                "legacy-agent": "historical_only",
                voter.peer_id: "approved",
            }
        path.unlink()
    assert json.loads(source.read_text(encoding="utf-8")) == history


def test_invalid_roster_cannot_publish_partial_directory(tmp_path: Path) -> None:
    voter, child = PeerIdentity.generate(), PeerIdentity.generate()
    keys = {voter.peer_id: voter.public}
    affected = {voter.peer_id: "consumer"}
    rebuild_registry(tmp_path, DECISION, keys, affected)
    path = tmp_path / "mission-registry.db"
    original = path.read_bytes()
    with pytest.raises(ValueError, match="approved roster"):
        rebuild_registry(tmp_path, DECISION, keys | {child.peer_id: child.public}, affected)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        rebuild_registry(
            tmp_path,
            DECISION,
            keys | {child.peer_id: voter.public},
            affected | {child.peer_id: "consumer"},
        )
    assert path.read_bytes() == original


def test_resume_rebuilds_deleted_registry_from_verified_records(tmp_path: Path) -> None:
    pins = prepare(tmp_path)
    path = tmp_path / "mission-registry.db"
    with closing(sqlite3.connect(path)) as db:
        roster = dict(db.execute("SELECT peer_id,fingerprint FROM peer_registry"))
    assert len(roster) == 4
    path.unlink()

    child = PeerIdentity.generate()
    (tmp_path / "mission-history.json").write_text(json.dumps([child.peer_id]), encoding="utf-8")
    assert resume(tmp_path, pins) == 13
    with closing(sqlite3.connect(path)) as db:
        assert dict(db.execute("SELECT peer_id,fingerprint FROM peer_registry")) == roster
        assert db.execute(
            "SELECT status FROM reconciliation WHERE identity=? AND decision_id=?",
            (child.peer_id, pins.decision_id),
        ).fetchone() == ("historical_only",)

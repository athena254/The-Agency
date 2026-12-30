"""A signed lab draft needs its own decision and survives a lost completion update."""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from agency.lab.local_runtime import cast, initialize, journal, proposal, run, submit
from agency.peers.identities import PeerIdentity
from agency.work_queue import WorkQueue
from tests.test_lab_signed_runtime import vote

_BINARY = Path(os.environ.get("AGENCY_LIVE_COMETBFT", ""))


def test_draft_refuses_simulated_approval(tmp_path: Path) -> None:
    initialize(tmp_path)
    with pytest.raises(ValueError):
        submit(tmp_path, "draft", action="factory.create")
    with journal(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM missions").fetchone()[0] == 0


def test_draft_pins_action_before_votes(tmp_path: Path) -> None:
    agents = [PeerIdentity.generate() for _ in range(2)]
    initialize(tmp_path, tuple(agent.fingerprint for agent in agents))
    with journal(tmp_path) as db, db:
        db.execute("INSERT INTO installation VALUES (1,?)", ("a" * 64,))
    submit(tmp_path, "draft", action="factory.create")
    submit(tmp_path, "draft", action="factory.create")
    with pytest.raises(ValueError):
        submit(tmp_path, "draft", action="skill.execute")
    with pytest.raises(ValueError):
        submit(tmp_path, "activate", action="factory.activate")
    with journal(tmp_path) as db:
        item = proposal(db, "draft")
    assert item.action == "factory.create"
    count = replace(item, action="skill.execute")
    assert count.evidence() != item.evidence()
    with pytest.raises(ValueError, match="invalid"):
        cast(tmp_path, "draft", vote(agents[0], count))
    cast(tmp_path, "draft", vote(agents[1], item))
    with journal(tmp_path) as db:
        assert [row[0] for row in db.execute("SELECT state FROM missions")] == ["waiting"]
        assert db.execute("SELECT count(*) FROM votes").fetchone()[0] == 1


@pytest.mark.skipif(
    os.environ.get("AGENCY_LIVE_SLICE_C") != "1" or not _BINARY.is_file(),
    reason="opt-in local CometBFT runtime",
)
def test_signed_factory_draft_recovers_once(tmp_path: Path) -> None:
    from agency.lab.mission_factory import verify_draft

    agents = [PeerIdentity.generate() for _ in range(3)]
    run(tmp_path, _BINARY, create=True, roster=tuple(agent.fingerprint for agent in agents))
    for decision in ("deny", "approve"):
        submit(tmp_path, decision, action="factory.create")
        with journal(tmp_path) as db:
            item = proposal(db, decision)
        for agent in agents:
            cast(tmp_path, decision, vote(agent, item, decision))

    run(tmp_path, _BINARY)
    denied = tmp_path / "missions" / "1"
    approved = tmp_path / "missions" / "2"
    with journal(tmp_path) as db, db:
        assert [
            tuple(row) for row in db.execute("SELECT state,result FROM missions ORDER BY number")
        ] == [("blocked", None), ("complete", 1)]
        assert not (denied / "factory.db").exists()
        assert not (denied / "effect.claim").exists()
        assert verify_draft(approved) == 1
        claim = (approved / "effect.claim").read_bytes()
        # Simulate losing only the supervisor's last update after durable publication.
        db.execute("UPDATE missions SET state='ready',result=NULL WHERE request='approve'")

    run(tmp_path, _BINARY)
    with journal(tmp_path) as db:
        assert tuple(
            db.execute("SELECT state,result,error FROM missions WHERE request='approve'").fetchone()
        ) == ("complete", 1, None)
    assert (approved / "effect.claim").read_bytes() == claim
    assert verify_draft(approved) == 1
    assert len(WorkQueue(approved / "queue.db").pending_outbox()) == 1
    assert not list((tmp_path / "missions").glob("*/count.txt"))


def test_existing_count_journal_keeps_signed_votes(tmp_path: Path) -> None:
    agents = [PeerIdentity.generate() for _ in range(2)]
    initialize(tmp_path, tuple(agent.fingerprint for agent in agents))
    with journal(tmp_path) as db, db:
        db.execute("INSERT INTO installation VALUES (1,?)", ("b" * 64,))
    submit(tmp_path, "count")
    with journal(tmp_path) as db, db:
        item = proposal(db, "count")
        db.execute("ALTER TABLE missions DROP COLUMN action")
    cast(tmp_path, "count", vote(agents[0], item))
    submit(tmp_path, "new", action="factory.create")
    cast(tmp_path, "count", vote(agents[1], item))
    with journal(tmp_path) as db:
        assert proposal(db, "count") == item
        assert [
            tuple(r) for r in db.execute("SELECT action,state FROM missions ORDER BY number")
        ] == [("skill.execute", "pending"), ("factory.create", "waiting")]


def test_draft_discovers_its_own_consumers(tmp_path: Path) -> None:
    import asyncio

    from agency.lab.mission_decision import RESOURCE
    from agency.lab.mission_dependencies import record_dependencies
    from agency.lattice.backends.sqlite import SQLiteLattice

    agents = [PeerIdentity.generate() for _ in range(3)]
    source = tmp_path / "dependencies.db"

    async def seed() -> None:
        store = SQLiteLattice(str(source))
        await store.initialize()
        try:
            await record_dependencies(
                store, "same", RESOURCE, agents[0].peer_id, [agents[1].peer_id]
            )
            await record_dependencies(
                store, "same", "resource_factory_create", agents[0].peer_id, [agents[2].peer_id]
            )
        finally:
            await store.close()

    asyncio.run(seed())
    root = tmp_path / "runtime"
    initialize(root, tuple(agent.fingerprint for agent in agents), dependencies=source)
    with journal(root) as db, db:
        db.execute("INSERT INTO installation VALUES (1,?)", ("a" * 64,))
    submit(root, "same", action="factory.create")
    with journal(root) as db:
        item = proposal(db, "same")
    assert item.fingerprints == (agents[0].fingerprint, agents[2].fingerprint)
    with pytest.raises(ValueError, match="invalid"):
        cast(root, "same", vote(agents[1], item))

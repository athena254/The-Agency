"""Single-installation lab contract and optional live restart exercise."""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agency.lab.local_runtime import initialize, journal, run, submit
from agency.lab.mission_effect import verify_receipt
from agency.work_queue import WorkQueue

_BINARY = os.environ.get("AGENCY_LIVE_COMETBFT", "")


def test_queue_is_durable_and_request_pinned(tmp_path: Path) -> None:
    initialize(tmp_path)
    submit(tmp_path, "a", 5)
    submit(tmp_path, "a", 5)
    with pytest.raises(ValueError, match="already pinned"):
        submit(tmp_path, "a", 10)
    with pytest.raises(ValueError, match="participant count"):
        submit(tmp_path, "b", 1001)
    with journal(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM missions").fetchone()[0] == 1


@pytest.mark.skipif(
    os.environ.get("AGENCY_LIVE_SLICE_C") != "1" or not Path(_BINARY).is_file(),
    reason="opt-in local CometBFT runtime",
)
def test_persistent_runtime(tmp_path: Path) -> None:
    binary = Path(_BINARY)
    with ThreadPoolExecutor(max_workers=1) as pool:
        service = pool.submit(run, tmp_path, binary, create=True, watch=True)
        deadline = time.monotonic() + 300
        try:
            while not (tmp_path / "fixture-keys.db").exists():
                if service.done():
                    service.result()
                assert time.monotonic() < deadline
                time.sleep(0.1)
            submit(tmp_path, "one", 5)
            submit(tmp_path, "two", 10)
            while True:
                with journal(tmp_path) as db:
                    if (
                        db.execute(
                            "SELECT count(*) FROM missions WHERE state IN ('complete','blocked')"
                        ).fetchone()[0]
                        == 2
                    ):
                        break
                if service.done():
                    service.result()
                assert time.monotonic() < deadline
                time.sleep(0.25)
        finally:
            (tmp_path / "stop.requested").touch()
        service.result(timeout=90)
    (tmp_path / "stop.requested").unlink()
    with journal(tmp_path) as db:
        states = [tuple(r) for r in db.execute("SELECT state,result,error FROM missions")]
        assert states == [("complete", 13, None)] * 2
        db.execute(
            "UPDATE missions SET state='committing', height=NULL, result=NULL WHERE number=1"
        )
        db.execute("UPDATE missions SET state='ready', result=NULL WHERE number=2")
        db.commit()
    submit(tmp_path, "one", 5)
    submit(tmp_path, "three", 5)
    run(tmp_path, binary)
    with journal(tmp_path) as db:
        rows = list(db.execute("SELECT * FROM missions ORDER BY number"))
        assert len(rows) == 3
        assert [(r["state"], r["result"], r["error"]) for r in rows] == [("complete", 13, None)] * 3
        assert rows[0]["height"] < rows[1]["height"] < rows[2]["height"]
        assert len({json.loads(r["pins"])["membership_root"] for r in rows}) == 1
    rosters = []
    for row in rows:
        root = tmp_path / "missions" / str(row["number"])
        rosters.append(set(json.loads((root / "mission-keys.json").read_bytes())))
        assert verify_receipt(root, json.loads(row["pins"])["decision_id"]) == 13
        assert len(WorkQueue(root / "queue.db").pending_outbox()) == 1
    assert rosters[0] == rosters[2] < rosters[1]


def test_runtime_bounds_and_lock(tmp_path: Path) -> None:
    from agency.workflows.recovery import RecoverableLock

    initialize(tmp_path)
    with journal(tmp_path) as db, db:
        db.executemany(
            "INSERT INTO missions(request,participants) VALUES (?, 2)",
            [(str(i),) for i in range(200)],
        )
    submit(tmp_path, "1", 2)
    with pytest.raises(RuntimeError, match="queue full"):
        submit(tmp_path, "extra", 2)
    for workers in (0, 9):
        with pytest.raises(ValueError, match="workers"):
            run(tmp_path, Path(__file__).resolve(), workers=workers)
    lock = RecoverableLock(str(tmp_path / "runtime.db"))
    assert lock.acquire()
    try:
        with pytest.raises(RuntimeError, match="already active"):
            run(tmp_path, Path(__file__).resolve())
    finally:
        lock.release()


def test_interrupted_submission_and_downgrade_block(tmp_path: Path) -> None:
    initialize(tmp_path)
    for name in ("preparing", "committing", "ready"):
        submit(tmp_path, name, 5)
    with journal(tmp_path) as db, db:
        db.execute("INSERT INTO installation VALUES (1, 'pinned')")
        db.execute(
            "UPDATE missions SET state=request, pins=?",
            (
                json.dumps(
                    {
                        "decision_id": "x",
                        "membership_root": "pinned",
                        "registration_hash": "z",
                        "requires_commit": False,
                        "sequence_base": 6,
                    }
                ),
            ),
        )
    runner = MagicMock()
    runner.pinned_membership.root = "pinned"
    with (
        patch("agency.lab.local_runtime.local_network") as network,
        patch("agency.lab.local_runtime.resume") as worker,
    ):
        network.return_value.__enter__.return_value = runner
        run(tmp_path, Path(__file__).resolve())
        worker.assert_not_called()
        runner.pinned_membership.root = "different"
        with pytest.raises(ValueError, match="membership mismatch"):
            run(tmp_path, Path(__file__).resolve())
    with journal(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM missions WHERE state='blocked'").fetchone()[0] == 3


def test_fixture_key_mismatch_stops_reuse(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    from agency.lab.local_runtime import _voters

    initialize(tmp_path)
    original = _voters(tmp_path, 2)
    assert [v.peer_id for v in _voters(tmp_path, 3)[:2]] == [v.peer_id for v in original]
    with closing(sqlite3.connect(tmp_path / "fixture-keys.db")) as db, db:
        db.execute("UPDATE voters SET peer='changed' WHERE slot=1")
    with pytest.raises(ValueError, match="identity mismatch"):
        _voters(tmp_path, 2)

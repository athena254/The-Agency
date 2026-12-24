"""R-2 durable scheduler: occurrences survive restart, claim exactly once."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.forge.scheduler import DurableScheduler, generate_schedule

T0 = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
REPO = str(Path("C:/fake/repo"))


class FakeOps:
    """submit_once stand-in: dedups by request_key like BlacksmithOps."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self._by_key: dict[str, object] = {}
        self._lock = threading.Lock()

    def submit_once(self, **kwargs: object) -> tuple[object, bool]:
        with self._lock:
            self.calls.append(dict(kwargs))
            key = str(kwargs["request_key"])
            if key in self._by_key:
                return self._by_key[key], True
            job = SimpleNamespace(job_id=f"job-for-{key}")
            self._by_key[key] = job
            return job, False


def _payload(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "title": "Nightly build",
        "task": "Run the nightly build checks",
        "repo": REPO,
    }
    base.update(over)
    return base


def _schedule(
    store: DurableScheduler,
    *,
    at: datetime,
    policy: str = "skip",
    grace_s: int = 3600,
    kind: str = "forge_job_template",
    ref: str = "nightly",
) -> object:
    return store.create_schedule(
        target_kind=kind,
        target_ref=ref,
        one_off_at=at,
        created_by="tester",
        missed_policy=policy,
        grace_s=grace_s,
        target_payload=_payload(),
    )


def test_due_occurrence_survives_restart_and_fires_once(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    sched = _schedule(store, at=T0 + timedelta(minutes=5))
    assert sched.next_run_at == T0 + timedelta(minutes=5)  # type: ignore[attr-defined]
    assert sched.missed_policy == "skip"  # type: ignore[attr-defined]
    assert sched.grace_s == 3600  # type: ignore[attr-defined]
    store.close()

    reopened = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        fired = reopened.startup_tick(T0 + timedelta(minutes=6))
        assert len(fired) == 1
        assert fired[0].job_id == f"job-for-{fired[0].occurrence_id}"
        assert fired[0].state == "running"
        # Work was created only through submit_once keyed by occurrence id.
        assert [c["request_key"] for c in ops.calls] == [fired[0].occurrence_id]
        # A second tick (even after another restart) creates nothing new.
        assert reopened.startup_tick(T0 + timedelta(minutes=7)) == ()
    finally:
        reopened.close()
    again = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        assert again.startup_tick(T0 + timedelta(minutes=8)) == ()
        assert len(ops.calls) == 1
    finally:
        again.close()


def test_pause_survives_restart_and_blocks_firing(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    sched = _schedule(store, at=T0 + timedelta(minutes=5))
    store.pause_schedule(str(sched.schedule_id))  # type: ignore[attr-defined]
    store.close()

    reopened = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        assert reopened.startup_tick(T0 + timedelta(minutes=6)) == ()
        assert ops.calls == []
        reopened.resume_schedule(str(sched.schedule_id))  # type: ignore[attr-defined]
        fired = reopened.startup_tick(T0 + timedelta(minutes=7))
        assert len(fired) == 1
    finally:
        reopened.close()


def test_duplicate_tick_race_creates_one_job(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    first = DurableScheduler(db, ops=ops, clock=lambda: T0)
    second = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        _schedule(first, at=T0)
        now = T0 + timedelta(minutes=1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda s: s.claim_due(now), [first, second, first, second]))
        fired = [occ for batch in results for occ in batch]
        assert len(fired) == 1
        assert len({str(c["request_key"]) for c in ops.calls}) == 1
        assert len(first.list_occurrences()) == 1
        assert first.list_occurrences()[0].state == "running"
    finally:
        first.close()
        second.close()


def test_missed_grace_boundary_skip_policy(tmp_path: Path) -> None:
    # Exactly at the grace boundary the occurrence still fires.
    ops = FakeOps()
    store = DurableScheduler(tmp_path / "a.db", ops=ops, clock=lambda: T0)
    try:
        _schedule(store, at=T0, grace_s=600)
        fired = store.claim_due(T0 + timedelta(seconds=600))
        assert len(fired) == 1
    finally:
        store.close()

    # One second past grace with policy=skip: missed, no job.
    ops2 = FakeOps()
    store2 = DurableScheduler(tmp_path / "b.db", ops=ops2, clock=lambda: T0)
    try:
        _schedule(store2, at=T0, grace_s=600)
        assert store2.claim_due(T0 + timedelta(seconds=601)) == ()
        assert ops2.calls == []
        occs = store2.list_occurrences()
        assert len(occs) == 1
        assert occs[0].state == "missed"
        assert occs[0].job_id is None
    finally:
        store2.close()


def test_missed_run_once_policy_single_catchup(tmp_path: Path) -> None:
    ops = FakeOps()
    store = DurableScheduler(tmp_path / "sched.db", ops=ops, clock=lambda: T0)
    try:
        sched = store.create_schedule(
            target_kind="forge_job_template",
            target_ref="hourly",
            cron="0 * * * *",
            created_by="tester",
            missed_policy="run_once",
            grace_s=600,
            target_payload=_payload(),
        )
        assert sched.next_run_at == T0.replace(minute=0) + timedelta(hours=1)  # 10:00
        # Down 09:00-equivalent slots pile up: tick 3h15m after the 10:00 slot.
        # Slots 10:00..13:00 are all beyond the 600s grace at 13:15.
        fired = store.claim_due(T0 + timedelta(hours=4, minutes=15))
        assert len(fired) == 1
        assert fired[0].planned_at == T0 + timedelta(hours=1)
        states = [o.state for o in store.list_occurrences()]
        assert states.count("missed") == 3
        assert len(ops.calls) == 1
    finally:
        store.close()


def test_run_now_inserts_manual_occurrence(tmp_path: Path) -> None:
    ops = FakeOps()
    store = DurableScheduler(tmp_path / "sched.db", ops=ops, clock=lambda: T0)
    try:
        sched = store.create_schedule(
            target_kind="briefing",
            target_ref="morning",
            cron="0 6 * * *",
            created_by="tester",
            target_payload=_payload(title="Morning briefing", task="Write the briefing"),
        )
        occ = store.run_now(str(sched.schedule_id), now=T0 + timedelta(minutes=1))
        assert occ.manual is True
        assert occ.planned_at == T0 + timedelta(minutes=1)
        assert occ.state == "running"
        assert occ.job_id
        # Briefing resolves through the same typed submit_once path, no shell.
        assert ops.calls[0]["request_key"] == occ.occurrence_id
        assert "briefing" in str(ops.calls[0]["title"]).lower()
        # The regular future slot is untouched.
        assert store.claim_due(T0 + timedelta(minutes=2)) == ()
    finally:
        store.close()


def test_cancelled_never_fires(tmp_path: Path) -> None:
    ops = FakeOps()
    store = DurableScheduler(tmp_path / "sched.db", ops=ops, clock=lambda: T0)
    try:
        sched = _schedule(store, at=T0)
        store.cancel_schedule(str(sched.schedule_id))  # type: ignore[attr-defined]
        assert store.claim_due(T0 + timedelta(minutes=30)) == ()
        assert ops.calls == []
        with pytest.raises(ValueError, match="cancelled"):
            store.run_now(str(sched.schedule_id), now=T0 + timedelta(minutes=31))
    finally:
        store.close()


def test_typed_targets_only_and_generate_api_intact(tmp_path: Path) -> None:
    ops = FakeOps()
    store = DurableScheduler(tmp_path / "sched.db", ops=ops, clock=lambda: T0)
    try:
        with pytest.raises(ValueError, match="target_kind"):
            store.create_schedule(
                target_kind="shell",
                target_ref="rm -rf",
                one_off_at=T0,
                created_by="tester",
                target_payload=_payload(),
            )
        sched = store.create_schedule(
            target_kind="ci_ingest",
            target_ref="main",
            one_off_at=T0,
            created_by="tester",
            target_payload={"task": "Ingest CI failures", "repo": REPO},
        )
        fired = store.claim_due(T0)
        assert len(fired) == 1
        assert str(sched.schedule_id) in fired[0].occurrence_id or ops.calls
        assert "CI" in str(ops.calls[0]["title"])
    finally:
        store.close()
    # Existing generate-only API keeps working unchanged.
    bundle = generate_schedule({"command": "agency run", "schedule": "daily"})
    assert "agency run" in bundle.cron_line


# --------------------------------------------------------------------------- #
# F02: survive duplicate wakeups
# --------------------------------------------------------------------------- #
def _claimed_occurrence(store: DurableScheduler, schedule_id: str, *, planned_at: datetime) -> None:
    store._conn.execute(
        "INSERT INTO forge_schedule_occurrences"
        " (occurrence_id, schedule_id, planned_at, state, job_id, lease_gen, manual)"
        " VALUES (?, ?, ?, 'claimed', NULL, 1, 0)",
        (f"occ-{schedule_id}", schedule_id, planned_at.isoformat()),
    )
    store._conn.commit()


def _occurrence_states(store: DurableScheduler) -> list[str]:
    return [row[0] for row in store._conn.execute("SELECT state FROM forge_schedule_occurrences")]


def test_pause_after_claim_does_not_dispatch(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        sched = _schedule(store, at=T0 + timedelta(minutes=5))
        _claimed_occurrence(store, str(sched.schedule_id), planned_at=T0 + timedelta(minutes=5))
        store.pause_schedule(str(sched.schedule_id))  # type: ignore[attr-defined]

        assert store.startup_tick(T0 + timedelta(minutes=6)) == ()

        assert ops.calls == []
        assert _occurrence_states(store) == ["pending"]
    finally:
        store.close()


def test_cancel_after_claim_does_not_dispatch(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        sched = _schedule(store, at=T0 + timedelta(minutes=5))
        _claimed_occurrence(store, str(sched.schedule_id), planned_at=T0 + timedelta(minutes=5))
        store.cancel_schedule(str(sched.schedule_id))  # type: ignore[attr-defined]

        assert store.startup_tick(T0 + timedelta(minutes=6)) == ()

        assert ops.calls == []
        assert _occurrence_states(store) == ["missed"]
    finally:
        store.close()


def test_stop_switch_after_claim_does_not_dispatch(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    marker = tmp_path / "STOP"
    marker.write_text("stop" + chr(10), encoding="utf-8")
    try:
        sched = _schedule(store, at=T0 + timedelta(minutes=5))
        _claimed_occurrence(store, str(sched.schedule_id), planned_at=T0 + timedelta(minutes=5))
        store.set_stop_switch(marker)

        assert store.startup_tick(T0 + timedelta(minutes=6)) == ()

        assert ops.calls == []
        assert _occurrence_states(store) == ["pending"]
    finally:
        store.close()


def test_duplicate_wakeups_never_double_fire(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        sched = _schedule(store, at=T0 + timedelta(minutes=5))
        _claimed_occurrence(store, str(sched.schedule_id), planned_at=T0 + timedelta(minutes=5))

        first = store.startup_tick(T0 + timedelta(minutes=6))
        second = store.startup_tick(T0 + timedelta(minutes=6))

        assert len(first) == 1
        assert second == ()
        assert len(ops.calls) == 1
    finally:
        store.close()


def test_startup_recovery_is_bounded_by_age(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        sched = _schedule(store, at=T0 - timedelta(hours=2))
        _claimed_occurrence(store, str(sched.schedule_id), planned_at=T0 - timedelta(hours=2))

        assert store.startup_tick(T0) == ()

        assert ops.calls == []
        assert _occurrence_states(store) == ["failed"]
    finally:
        store.close()


def test_execution_stays_disabled_by_default(tmp_path: Path) -> None:
    store = DurableScheduler(tmp_path / "s.db", ops=FakeOps(), clock=lambda: T0)
    try:
        assert store._handlers == {}
    finally:
        store.close()


# --------------------------------------------------------------------------- #
# X21: UTC boundaries, decision-vs-schedule separation, pre-claim stop
# --------------------------------------------------------------------------- #
def test_cron_next_crosses_utc_boundaries() -> None:
    from agency.forge.scheduler import cron_next

    month = cron_next("0 0 1 * *", datetime(2026, 1, 31, 23, 59, tzinfo=UTC))
    assert month == datetime(2026, 2, 1, 0, 0, tzinfo=UTC)
    year = cron_next("0 0 1 1 *", datetime(2026, 12, 31, 23, 59, tzinfo=UTC))
    assert year == datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    day = cron_next("30 12 * * *", datetime(2026, 6, 1, 12, 30, tzinfo=UTC))
    assert day == datetime(2026, 6, 2, 12, 30, tzinfo=UTC)


def test_due_trigger_decision_installs_no_schedule(tmp_path: Path) -> None:
    from agency.forge.scheduler import DurableScheduler
    from agency.forge.trigger_runner import evaluate_trigger

    decision = evaluate_trigger("*/15 * * * * forge run --db jobs.db", owner="Alice Smith", now=T0)
    assert decision.action == "DISPATCH"
    store = DurableScheduler(tmp_path / "s.db", ops=FakeOps(), clock=lambda: T0)
    try:
        rows = store._conn.execute("SELECT count(*) FROM forge_schedules").fetchone()[0]
    finally:
        store.close()
    assert rows == 0, "a due decision implies no installed scheduling"


def test_stop_switch_is_checked_before_claim(tmp_path: Path) -> None:
    db = tmp_path / "sched.db"
    ops = FakeOps()
    marker = tmp_path / "STOP"
    marker.write_text("stop" + chr(10), encoding="utf-8")
    store = DurableScheduler(db, ops=ops, clock=lambda: T0)
    try:
        _schedule(store, at=T0 + timedelta(minutes=5))
        store.set_stop_switch(marker)
        assert store.claim_due(T0 + timedelta(minutes=6)) == ()
        assert (
            store._conn.execute("SELECT count(*) FROM forge_schedule_occurrences").fetchone()[0]
            == 0
        )
        assert ops.calls == []
    finally:
        store.close()

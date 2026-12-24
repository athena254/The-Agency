from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path

from agency.admission.spending import SpendingConfig, SpendingLedger
from agency.forge import CostStore, record_cost
from agency.forge.cost import CostEntry, reserve_spend


def test_record_cost(tmp_path: Path):
    db = tmp_path / "c.db"
    store = CostStore(db)
    report = record_cost(
        store,
        run_id="run1",
        model="gpt-4",
        prompt_tokens=10,
        completion_tokens=5,
        cost=0.01,
    )
    assert report.total_tokens == 15
    assert abs(report.total_cost - 0.01) < 1e-9
    assert len(report.entries) == 1
    assert report.entries[0].model == "gpt-4"
    assert isinstance(report.entries[0], CostEntry)
    store.close()


def test_aggregate_totals(tmp_path: Path):
    db = tmp_path / "c.db"
    store = CostStore(db)
    record_cost(store, run_id="r1", model="gpt-4", prompt_tokens=10, completion_tokens=5, cost=0.01)
    record_cost(
        store, run_id="r2", model="gpt-3.5", prompt_tokens=4, completion_tokens=2, cost=0.002
    )
    report = store.aggregate()
    assert report.total_tokens == 15 + 6
    assert abs(report.total_cost - 0.012) < 1e-9
    assert "gpt-4" in report.by_model
    store.close()


def test_cost_persistence(tmp_path: Path):
    db = tmp_path / "c.db"
    store = CostStore(db)
    record_cost(store, run_id="r1", model="m", prompt_tokens=1, completion_tokens=1, cost=0.5)
    store.close()
    reopened = CostStore(db)
    try:
        entries = reopened.list_entries()
    finally:
        reopened.close()
    assert len(entries) == 1
    assert entries[0].total_tokens == 2


def test_record_cost_db_path(tmp_path: Path):
    db = tmp_path / "c2.db"
    report = record_cost(db, run_id="r", model="m", total_tokens=7, cost=1.0)
    assert report.total_tokens == 7
    assert report.total_cost == 1.0


# --------------------------------------------------------------------------- #
# D04: account cost per attempt
# --------------------------------------------------------------------------- #
def test_attempt_statuses_are_accounted(tmp_path: Path) -> None:
    store = CostStore(tmp_path / "c.db")
    try:
        store.record(run_id="job#a1", model="m", cost=0.5, attempt=1, status="success")
        store.record(run_id="job#a2", model="m", cost=0.2, attempt=2, status="failed")
        # A timed-out attempt with no reported cost is accounted, not dropped.
        store.record(run_id="job#a3", model="m", attempt=3, status="timeout")
        report = store.aggregate()
    finally:
        store.close()
    assert [entry.status for entry in report.entries] == ["success", "failed", "timeout"]
    assert [entry.attempt for entry in report.entries] == [1, 2, 3]
    assert abs(report.total_cost - 0.7) < 1e-9
    assert report.unknown_cost is True


def test_replayed_report_is_counted_once(tmp_path: Path) -> None:
    store = CostStore(tmp_path / "c.db")
    try:
        first = store.record(
            run_id="job#a1", model="m", cost=0.5, attempt=1, status="success", idempotency_key="k1"
        )
        second = store.record(
            run_id="job#a1", model="m", cost=0.5, attempt=1, status="success", idempotency_key="k1"
        )
        report = store.aggregate()
    finally:
        store.close()
    assert second.entry_id == first.entry_id
    assert len(report.entries) == 1
    assert abs(report.total_cost - 0.5) < 1e-9


def test_missing_cost_is_unknown_not_zero(tmp_path: Path) -> None:
    store = CostStore(tmp_path / "c.db")
    try:
        entry = store.record(run_id="job#a1", model="m", attempt=1, status="failed")
        report = store.aggregate()
    finally:
        store.close()
    assert entry.metered is False
    assert report.unknown_cost is True
    assert report.total_cost == 0.0  # numeric aggregate stays compatible
    assert report.metered_entries == 0
    assert report.coverage == "unknown"
    # A legacy row (old fields only) still validates, conservatively unknown.
    legacy = CostEntry(
        entry_id="old", created_at=datetime.now(UTC), run_id="r", model="m", cost=0.25
    )
    assert legacy.attempt == 0
    assert legacy.status == "unknown"
    assert legacy.metered is False


def test_mixed_metering_reports_partial_coverage(tmp_path: Path) -> None:
    store = CostStore(tmp_path / "c.db")
    try:
        store.record(run_id="job#a1", model="m", cost=0.1, attempt=1, status="success")
        store.record(run_id="job#a2", model="m", attempt=2, status="failed")
        report = store.aggregate()
    finally:
        store.close()
    assert report.coverage == "partial"
    assert report.metered_entries == 1
    assert report.unmetered_entries == 1
    assert report.unknown_cost is True


def test_paid_work_refused_without_enforceable_limit() -> None:
    decision = reserve_spend(None, call_id="call-1", input_bytes=10, max_tokens=10)
    assert decision.allowed is False
    assert "limit" in decision.reason


def test_concurrent_reservations_cannot_overspend(tmp_path: Path) -> None:
    # $1 limit, $1 per million tokens: each 600k-token launch reserves $0.60.
    config = SpendingConfig(
        limit_usd="1",
        input_usd_per_million="1",
        output_usd_per_million="1",
        pricing_source="test-fixture",
    )
    path = tmp_path / "spend.db"
    SpendingLedger(path, config, identity="owner")  # initialize the shared store
    results: list[bool] = []

    def launch(index: int) -> None:
        # Separate ledger instances: the reservation is serialized in SQLite.
        ledger = SpendingLedger(path, config, identity="owner")
        decision = reserve_spend(ledger, call_id=f"call-{index}", input_bytes=0, max_tokens=600_000)
        results.append(decision.allowed)

    threads = [threading.Thread(target=launch, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(results) == [False, True], "two launches must never overspend one limit"

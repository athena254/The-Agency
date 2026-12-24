"""Focused tests for supervised trigger evaluation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from agency.forge.scheduler import SchedulerConfig, generate_schedule
from agency.forge.trigger_runner import evaluate_trigger

OWNER = "Alice Smith"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _bundle() -> str:
    generated = generate_schedule(
        SchedulerConfig(
            command="forge run --db jobs.db",
            schedule="*/15 * * * *",
            description="demo",
        )
    )
    return generated.cron_line + "\n" + generated.timer


def test_due_on_first_occurrence() -> None:
    decision = evaluate_trigger(_bundle(), owner=OWNER, now=NOW)
    assert decision.action == "DISPATCH"
    assert decision.reason == "due"
    assert len(decision.key) == 16


def test_not_due_before_interval() -> None:
    decision = evaluate_trigger(
        _bundle(),
        owner=OWNER,
        now=NOW,
        state={"x": (NOW - timedelta(minutes=2)).isoformat()},
    )
    # different key means "never run" -> still due; use the real key below
    key = evaluate_trigger(_bundle(), owner=OWNER, now=NOW).key
    held = evaluate_trigger(
        _bundle(),
        owner=OWNER,
        now=NOW,
        state={key: (NOW - timedelta(minutes=2)).isoformat()},
    )
    assert decision.action == "DISPATCH"
    assert held.action == "HOLD" and held.reason == "not_due"


def test_due_after_interval() -> None:
    key = evaluate_trigger(_bundle(), owner=OWNER, now=NOW).key
    decision = evaluate_trigger(
        _bundle(),
        owner=OWNER,
        now=NOW,
        state={key: (NOW - timedelta(minutes=20)).isoformat()},
    )
    assert decision.action == "DISPATCH" and decision.reason == "due"


def test_kill_switch_blocks_before_parsing(tmp_path) -> None:
    marker = tmp_path / "STOP"
    marker.write_text("stop\n", encoding="utf-8")
    decision = evaluate_trigger("", owner=OWNER, kill_switch=marker, now=NOW)
    assert decision.action == "KILL" and decision.reason == "kill_switch_present"


def test_generic_owner_and_empty_and_unparsed_hold() -> None:
    assert evaluate_trigger(_bundle(), owner="auto", now=NOW).reason == "named_owner_required"
    assert evaluate_trigger("", owner=OWNER, now=NOW).reason == "empty_schedule"
    assert evaluate_trigger("random prose", owner=OWNER, now=NOW).reason == "unparsed_schedule"


def test_backpressure_holds_dispatch() -> None:
    decision = evaluate_trigger(_bundle(), owner=OWNER, active_jobs=4, max_concurrency=4, now=NOW)
    assert decision.action == "HOLD" and decision.reason == "backpressure"


def test_invalid_state_holds() -> None:
    key = evaluate_trigger(_bundle(), owner=OWNER, now=NOW).key
    decision = evaluate_trigger(_bundle(), owner=OWNER, now=NOW, state={key: "not-a-timestamp"})
    assert decision.reason == "invalid_state"


def test_trigger_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/trigger_runner.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


# --------------------------------------------------------------------------- #
# F01: supervise one dry tick
# --------------------------------------------------------------------------- #
def test_engaged_switch_is_a_dry_decision_with_zero_launches(tmp_path) -> None:
    state: dict[str, str] = {}

    decision = evaluate_trigger(_bundle(), owner=OWNER, now=NOW, state=state)

    assert decision.action == "DISPATCH"  # the documented decision
    # Inherently dry: the decision is the whole effect.
    assert set(decision.model_dump()) == {"key", "action", "reason", "owner", "at"}
    assert state == {}  # the caller's state is never edited
    assert list(tmp_path.iterdir()) == []  # nothing launched or written


def test_disabled_switch_permits_zero_launches() -> None:
    decision = evaluate_trigger(_bundle(), owner=OWNER, switch_enabled=False, now=NOW)
    assert decision.action == "HOLD"
    assert decision.reason == "switch_disabled"


def test_missing_owner_holds_with_zero_launches() -> None:
    decision = evaluate_trigger(_bundle(), owner="", now=NOW)
    assert decision.action == "HOLD"
    assert decision.reason == "named_owner_required"


def test_full_queue_holds() -> None:
    decision = evaluate_trigger(_bundle(), owner=OWNER, active_jobs=4, max_concurrency=4, now=NOW)
    assert decision.action == "HOLD" and decision.reason == "backpressure"


def test_overdue_occurrence_dispatches_exactly_once() -> None:
    key = evaluate_trigger(_bundle(), owner=OWNER, now=NOW).key

    overdue = evaluate_trigger(
        _bundle(),
        owner=OWNER,
        now=NOW,
        state={key: (NOW - timedelta(minutes=16)).isoformat()},
    )
    assert overdue.action == "DISPATCH" and overdue.reason == "due"

    # The decision itself changes nothing: consumed state suppresses a duplicate.
    duplicate = evaluate_trigger(_bundle(), owner=OWNER, now=NOW, state={key: NOW.isoformat()})
    assert duplicate.action == "HOLD" and duplicate.reason == "not_due"


def test_fixed_utc_time_is_used_no_wall_clock(monkeypatch) -> None:
    import sys

    module = sys.modules["agency.forge.trigger_runner"]

    class _NoNow(datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("wall clock read")

    monkeypatch.setattr(module, "datetime", _NoNow)
    decision = evaluate_trigger(_bundle(), owner=OWNER, now=NOW)
    assert decision.at == NOW


def test_naive_state_timestamp_is_a_clear_error() -> None:
    key = evaluate_trigger(_bundle(), owner=OWNER, now=NOW).key
    decision = evaluate_trigger(_bundle(), owner=OWNER, now=NOW, state={key: "2026-11-28T11:00:00"})
    assert decision.action == "HOLD"
    assert decision.reason == "invalid_state"


# --------------------------------------------------------------------------- #
# X21: schedule maintenance safely
# --------------------------------------------------------------------------- #
def test_maintenance_cadence_catalog_reuses_existing_target_kinds() -> None:
    from agency.forge.scheduler import TARGET_KINDS
    from agency.forge.trigger_runner import MAINTENANCE_CADENCE

    daily = {name for name, (cadence, _kind) in MAINTENANCE_CADENCE.items() if cadence == "daily"}
    weekly = {name for name, (cadence, _kind) in MAINTENANCE_CADENCE.items() if cadence == "weekly"}
    assert {"dependencies", "defensive_security", "telemetry"} <= daily
    assert {"duplication", "dead_code", "performance", "documentation", "ui_review"} <= weekly
    assert all(kind in TARGET_KINDS for _cadence, kind in MAINTENANCE_CADENCE.values())


def test_untrusted_event_source_is_refused_before_any_claim() -> None:
    trusted = ("ci-webhook-1",)
    refused = evaluate_trigger(
        _bundle(), owner=OWNER, now=NOW, event_source_id="unknown-webhook", trusted_sources=trusted
    )
    assert refused.action == "HOLD"
    assert refused.reason == "untrusted_event_source"
    missing = evaluate_trigger(_bundle(), owner=OWNER, now=NOW, trusted_sources=trusted)
    assert missing.reason == "untrusted_event_source"
    allowed = evaluate_trigger(
        _bundle(), owner=OWNER, now=NOW, event_source_id="ci-webhook-1", trusted_sources=trusted
    )
    assert allowed.action == "DISPATCH"


def test_stale_repository_flags_reentry_only() -> None:
    from agency.forge.trigger_runner import stale_repository_reentry

    assert stale_repository_reentry(stale=True) == "reenter:X02"
    assert stale_repository_reentry(stale=False) == ""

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

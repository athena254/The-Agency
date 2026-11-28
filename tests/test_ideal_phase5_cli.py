"""Wiring proof: decision-only trigger and SLO CLI surfaces."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge.scheduler import SchedulerConfig, generate_schedule

RUNNER = CliRunner()


def _bundle(tmp_path):
    generated = generate_schedule(
        SchedulerConfig(command="forge run --db jobs.db", schedule="*/15 * * * *")
    )
    path = tmp_path / "bundle.txt"
    path.write_text(generated.cron_line + "\n" + generated.timer, encoding="utf-8")
    return path


def test_trigger_cli_is_decision_only(tmp_path) -> None:
    result = RUNNER.invoke(
        app,
        [
            "forge",
            "trigger",
            "--bundle",
            str(_bundle(tmp_path)),
            "--owner",
            "Alice Smith",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "trigger: DISPATCH | due" in result.output
    assert "no job dispatched" in result.output


def test_trigger_cli_honours_kill_switch(tmp_path) -> None:
    marker = tmp_path / "STOP"
    marker.write_text("stop\n", encoding="utf-8")
    result = RUNNER.invoke(
        app,
        [
            "forge",
            "trigger",
            "--bundle",
            str(_bundle(tmp_path)),
            "--owner",
            "Alice Smith",
            "--kill-switch",
            str(marker),
        ],
    )
    assert result.exit_code == 0
    assert "trigger: KILL | kill_switch_present" in result.output


def test_slo_cli_fails_closed_on_unmetered_cost(tmp_path) -> None:
    metrics = tmp_path / "metrics.json"
    metrics.write_text(json.dumps({"first_pass_regressions": 0}), encoding="utf-8")
    result = RUNNER.invoke(
        app,
        ["forge", "slo", "--metrics", str(metrics), "--cost-cap", "5"],
    )
    assert result.exit_code == 0, result.output
    assert "halt=True" in result.output
    assert "cost_not_metered" in result.output


def test_slo_cli_clean_metrics_do_not_halt(tmp_path) -> None:
    metrics = tmp_path / "metrics.json"
    metrics.write_text(
        json.dumps({"first_pass_regressions": 0, "unresolved_blocked": 0}),
        encoding="utf-8",
    )
    result = RUNNER.invoke(app, ["forge", "slo", "--metrics", str(metrics)])
    assert result.exit_code == 0, result.output
    assert "halt=False" in result.output

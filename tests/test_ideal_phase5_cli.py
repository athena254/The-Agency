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


def _wire_forge_run(monkeypatch, by_state: dict[str, int]) -> dict[str, int]:
    from agency.forge.orchestration import BlacksmithStatus

    captured: dict[str, int] = {}

    class _Ops:
        def status(self) -> BlacksmithStatus:
            return BlacksmithStatus(total=sum(by_state.values()), by_state=by_state)

        def close(self) -> None:
            return None

    def fake_run_queue(factory, *, limit: int, max_jobs: int) -> list[object]:
        captured["limit"] = limit
        captured["max_jobs"] = max_jobs
        return []

    monkeypatch.setattr("agency.forge.orchestration.make_blacksmith_ops", lambda *a, **k: _Ops())
    monkeypatch.setattr("agency.forge.concurrency.run_queue", fake_run_queue)
    return captured


def test_forge_run_caps_concurrency_under_backpressure(monkeypatch, tmp_path) -> None:
    captured = _wire_forge_run(monkeypatch, {})

    result = RUNNER.invoke(
        app,
        ["forge", "run", "--db", str(tmp_path / "jobs.db"), "--limit", "4", "--max-jobs", "5"],
    )

    assert result.exit_code == 0, result.output
    assert captured == {"limit": 1, "max_jobs": 5}
    assert "concurrency capped 4 -> 1" in result.output
    assert "synthetic load" in result.output.lower()


def test_forge_run_keeps_concurrency_when_queue_is_deep(monkeypatch, tmp_path) -> None:
    captured = _wire_forge_run(monkeypatch, {"QUEUED": 9})

    result = RUNNER.invoke(
        app,
        ["forge", "run", "--db", str(tmp_path / "jobs.db"), "--limit", "4", "--max-jobs", "5"],
    )

    assert result.exit_code == 0, result.output
    assert captured == {"limit": 4, "max_jobs": 5}
    assert "capped" not in result.output


def test_forge_run_load_harness_caps_to_admitted_jobs_and_names_the_reason(
    monkeypatch, tmp_path
) -> None:
    captured = _wire_forge_run(monkeypatch, {"QUEUED": 2})

    result = RUNNER.invoke(
        app,
        ["forge", "run", "--db", str(tmp_path / "jobs.db"), "--limit", "4", "--max-jobs", "5"],
    )

    assert result.exit_code == 0, result.output
    # Two dispatchable jobs remain, so at most two workers may start.
    assert captured == {"limit": 2, "max_jobs": 5}
    assert "concurrency capped 4 -> 2" in result.output
    # The refusal carries its specific reason, not only the smaller number.
    assert "shed_load" in result.output
    assert "reject_rate=0.50" in result.output


def test_forge_run_load_harness_applies_a_throttle_recommendation(monkeypatch, tmp_path) -> None:
    from agency.forge import load_harness

    # The real probe's admitter has no latency, so THROTTLE can only be reached
    # at this seam by injecting the report; the cap itself stays cap_concurrency's.
    report = load_harness.LoadReport(
        submitted=4,
        accepted=4,
        rejected=0,
        p50_ms=900.0,
        p95_ms=1200.0,
        max_ms=1300.0,
        backpressure=load_harness.Backpressure.THROTTLE,
        recommendation=(
            "throttle: p95=1200ms >= 1000ms; reduce submission rate until tail latency recovers"
        ),
    )
    probed: dict[str, int] = {}

    def fake_probe(_admit: object, *, max_jobs: int) -> load_harness.LoadReport:
        probed["max_jobs"] = max_jobs
        return report

    monkeypatch.setattr(load_harness, "run_load_probe", fake_probe)
    captured = _wire_forge_run(monkeypatch, {"QUEUED": 9})

    result = RUNNER.invoke(
        app,
        ["forge", "run", "--db", str(tmp_path / "jobs.db"), "--limit", "4", "--max-jobs", "5"],
    )

    assert result.exit_code == 0, result.output
    # One synthetic job per worker slot, and THROTTLE halves the worker count.
    assert probed == {"max_jobs": 4}
    assert captured == {"limit": 2, "max_jobs": 5}
    assert "concurrency capped 4 -> 2" in result.output
    assert "throttle" in result.output
    assert "p95=1200ms" in result.output


def test_pipeline_cli_lists_missing_evidence_for_a_diagnostic_run(tmp_path) -> None:
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")

    result = RUNNER.invoke(
        app,
        [
            "forge",
            "pipeline",
            "--root",
            str(tmp_path),
            "--changed-path",
            "ok.py",
            "--no-run-tests",
            "--no-run-review",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Forge pipeline gate: PASS" in result.output
    # Missing evidence is named with its state, never implied by the gate alone.
    assert "missing evidence: tests (not_run), review (not_run)" in result.output
    assert "release_not_authorized" in result.output


def test_pipeline_cli_json_is_explicit(tmp_path) -> None:
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")

    result = RUNNER.invoke(
        app,
        ["forge", "pipeline", "--root", str(tmp_path), "--changed-path", "ok.py", "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["gate"] == "PASS"
    assert payload["checks"]["tests"] == "not_run"
    assert payload["checks"]["review"] == "not_run"
    assert payload["missing_evidence"] == ["tests", "review"]
    assert "release_not_authorized" in payload["caveats"]
    assert payload["note"].startswith("Composed Forge pipeline verdict")


def test_pipeline_cli_requires_changed_paths(tmp_path) -> None:
    result = RUNNER.invoke(app, ["forge", "pipeline", "--root", str(tmp_path)])

    assert result.exit_code != 0
    assert "no changed paths" in result.output

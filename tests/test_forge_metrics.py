"""Tests for forge metrics: read-only operational picture (forge plan P4)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge.external_agent import ExternalAgentReport, TokenUsage, parse_token_usage
from agency.forge.inspection import InspectionReport
from agency.forge.metrics import compute_metrics, format_metrics
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.security_scan import SecurityReport
from tests._fake_paths import FAKE_REPO


def _report(gate: str = "PASS", *, token_usage: TokenUsage | None = None) -> ExternalAgentReport:
    now = datetime.now(UTC)
    root = "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        exit_code=0 if gate == "PASS" else 1,
        changed_paths=("src/x.py",),
        token_usage=token_usage,
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=1,
            skipped_files=0,
        ),
        gate=gate,  # type: ignore[arg-type]
    )


def test_compute_metrics_missing_db_is_honest_zeros(tmp_path) -> None:
    metrics = compute_metrics(tmp_path / "nope.db")
    assert metrics.total_jobs == 0
    assert metrics.first_pass_rate == 0.0
    assert metrics.avg_attempts == 0.0


def test_compute_metrics_first_pass_rework_and_verdict_mix(tmp_path) -> None:
    db = str(tmp_path / "jobs.db")
    ops = BlacksmithOps(db)
    try:
        ops.submit("good", "task", FAKE_REPO)
        ops.submit("flaky", "task", FAKE_REPO)
        dead = ops.submit("dead", "task", FAKE_REPO)
    finally:
        ops.close()

    fail_calls = {2, 4, 5, 6}
    calls = {"n": 0}

    def runner(*a, **k):
        calls["n"] += 1
        return _report("FAIL") if calls["n"] in fail_calls else _report()

    ops = BlacksmithOps(db, runner=runner)
    try:
        ops.dispatch_next()  # good -> PASSED (first pass)
        ops.dispatch_next()  # flaky -> FAILED
        ops.dispatch_next()  # flaky retry -> PASSED (rework)
        for _ in range(3):
            ops.dispatch_next()  # dead: FAIL, FAIL, retries exhausted -> BLOCKED
        assert ops.get(dead.job_id).state is JobState.BLOCKED
    finally:
        ops.close()

    metrics = compute_metrics(db)
    assert metrics.total_jobs == 3
    assert metrics.passed == 2
    assert metrics.first_pass == 1
    assert metrics.rework == 1
    assert metrics.first_pass_rate == 0.5
    assert metrics.rework_rate == 0.5
    assert metrics.blocked == 1
    assert metrics.by_state.get("AWAITING_HUMAN") == 2
    assert metrics.verdict_mix.get("PASS") == 2
    assert metrics.verdict_mix.get("FAIL") == 1
    assert metrics.avg_attempts == 2.0


def test_format_metrics_renders_the_numbers(tmp_path) -> None:
    db = str(tmp_path / "jobs.db")
    ops = BlacksmithOps(db)
    try:
        ops.submit("solo", "task", FAKE_REPO)
    finally:
        ops.close()
    text = format_metrics(compute_metrics(db))
    assert "Forge jobs: 1" in text
    assert "QUEUED: 1" in text


def test_forge_metrics_cli(tmp_path) -> None:
    db = str(tmp_path / "jobs.db")
    result = CliRunner().invoke(app, ["forge", "metrics", "--db", db, "--json"])
    assert result.exit_code == 0
    assert (
        '"total_jobs": 0' in result.output.replace(" ", "").replace('":', '":')
        or "total_jobs" in result.output
    )


def test_compute_metrics_keeps_cost_unmetered_instead_of_zero(tmp_path) -> None:
    db = str(tmp_path / "jobs.db")
    ops = BlacksmithOps(db, runner=lambda *a, **k: _report())
    try:
        ops.submit("solo", "task", FAKE_REPO)
        ops.dispatch_next()
    finally:
        ops.close()

    metrics = compute_metrics(db)

    assert metrics.total_tokens is None  # unmetered, never a fake zero
    assert metrics.cost_usd is None
    assert metrics.cost_metered is False
    assert "cost_not_metered" in metrics.caveats
    text = format_metrics(metrics)
    assert "tokens: not metered" in text
    assert "cost: not metered" in text


def test_compute_metrics_aggregates_reported_usage_and_cost(tmp_path) -> None:
    db = str(tmp_path / "jobs.db")
    reports = iter(
        [
            _report(token_usage=TokenUsage(prompt_tokens=10, completion_tokens=5)),
            _report(token_usage=TokenUsage(prompt_tokens=100, completion_tokens=35, cost_usd=0.25)),
            _report(),  # this worker reported nothing
        ]
    )
    ops = BlacksmithOps(db, runner=lambda *a, **k: next(reports))
    try:
        for title in ("a", "b", "c"):
            ops.submit(title, "task", FAKE_REPO)
        for _ in range(3):
            ops.dispatch_next()
    finally:
        ops.close()

    metrics = compute_metrics(db)

    assert metrics.total_tokens == 150
    assert metrics.cost_usd == pytest.approx(0.25)
    assert metrics.cost_metered is True
    # Two of three jobs metered: the sum is a lower bound and says so.
    assert "token_usage_partial" in metrics.caveats
    assert "cost_not_metered" not in metrics.caveats
    text = format_metrics(metrics)
    assert "tokens: 150" in text
    assert "$0.2500" in text


def test_metrics_count_usage_produced_by_the_output_seam(tmp_path) -> None:
    """Usage parsed from worker output is what the metrics aggregate."""
    usage = parse_token_usage(
        '{"type":"step_finish","part":{"cost":0.4,'
        '"tokens":{"input":12,"output":3,"reasoning":0,"cache":{"read":0,"write":0}}}}'
    )
    assert usage is not None
    db = str(tmp_path / "jobs.db")
    ops = BlacksmithOps(db, runner=lambda *a, **k: _report(token_usage=usage))
    try:
        ops.submit("metered", "task", FAKE_REPO)
        ops.dispatch_next()
    finally:
        ops.close()

    metrics = compute_metrics(db)

    assert metrics.total_tokens == 15
    assert metrics.cost_usd == pytest.approx(0.4)
    assert metrics.cost_metered is True
    assert "token_usage_partial" not in metrics.caveats
    assert "tokens: 15" in format_metrics(metrics)


def test_metrics_json_is_accepted_by_the_slo_evaluator_unmetered(tmp_path) -> None:
    db = str(tmp_path / "jobs.db")
    metrics_file = tmp_path / "metrics.json"
    runner = CliRunner()
    emitted = runner.invoke(app, ["forge", "metrics", "--db", db, "--json"])
    assert emitted.exit_code == 0, emitted.output
    metrics_file.write_text(emitted.output, encoding="utf-8")

    slo = runner.invoke(app, ["forge", "slo", "--metrics", str(metrics_file), "--cost-cap", "5"])

    assert slo.exit_code == 0, slo.output
    assert "halt=True" in slo.output
    assert "cost_not_metered" in slo.output

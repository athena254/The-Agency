"""Tests for forge metrics: read-only operational picture (forge plan P4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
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


def _report(
    gate: str = "PASS", *, token_usage: TokenUsage | None = None, failure: str = ""
) -> ExternalAgentReport:
    now = datetime.now(UTC)
    root = "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        exit_code=0 if gate == "PASS" else 1,
        failure_detail=failure,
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

    flaky = {"failed": False}

    def runner(_repo, _command, task, **_kwargs):
        # Decide by the job in the rendered task, not a global call counter:
        # the apprentice fallback can consume calls and shift the numbering.
        # Repairable evidence: an evidence-less FAIL is classified UNCERTAIN
        # by D01 and would not be retried.
        if "dead" in task:
            return _report("FAIL", failure="AssertionError: dead")
        if "flaky" in task and not flaky["failed"]:
            flaky["failed"] = True
            return _report("FAIL", failure="AssertionError: flaky")
        return _report()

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


# --------------------------------------------------------------------------- #
# E01: separate real evidence from demos
# --------------------------------------------------------------------------- #
def test_empty_queue_is_no_evidence(tmp_path: Path) -> None:
    from agency.forge.orchestration import BlacksmithOps

    db = tmp_path / "empty.db"
    BlacksmithOps(str(db)).close()  # real schema, zero jobs

    metrics = compute_metrics(db)

    assert metrics.total_jobs == 0
    assert metrics.no_evidence is True
    assert "no_evidence" in metrics.caveats
    # numeric API stays compatible
    assert isinstance(metrics.first_pass_rate, float) and metrics.first_pass_rate == 0.0
    assert isinstance(metrics.rework_rate, float) and metrics.rework_rate == 0.0


def test_seed_only_history_is_no_evidence(tmp_path: Path) -> None:
    from agency.forge.orchestration import BlacksmithOps

    db = tmp_path / "seed.db"
    ops = BlacksmithOps(str(db))
    try:
        ops.submit("seed", "seed task", str(tmp_path), language="local-deterministic")
    finally:
        ops.close()

    metrics = compute_metrics(db)

    assert metrics.local_seed_jobs == 1
    assert metrics.no_evidence is True
    assert metrics.direct_jobs == 0 and metrics.queue_jobs == 0


def test_mixed_rows_split_cohorts_and_surface_counts(tmp_path: Path) -> None:
    from agency.forge.evidence import EvidenceStore
    from agency.forge.orchestration import BlacksmithOps

    db = tmp_path / "mix.db"
    ops = BlacksmithOps(
        str(db), runner=lambda *_a, **_k: _report(), evidence=EvidenceStore(":memory:")
    )
    try:
        direct = ops.submit("direct", "direct task", str(tmp_path), scope="docs")
        ops.dispatch_submitted(direct.job_id)
        ops.submit("queued", "queued task", str(tmp_path), scope="docs")
        ops.dispatch_next()
        # A missing dependency blocks with no report at all.
        ops.submit("dep", "task", str(tmp_path), scope="docs", depends_on=("no-such-job",))
        blocked = ops.dispatch_next()
        assert blocked is not None and blocked.state.value == "BLOCKED"
    finally:
        ops.close()

    metrics = compute_metrics(db)

    # Cohorts come from the event log only; a job carrying both dispatch
    # events is declared unprovable rather than guessed into one side.
    assert metrics.queue_jobs >= 1
    assert metrics.direct_jobs + metrics.queue_jobs + metrics.cohort_unprovable >= 2
    assert metrics.total_attempts >= 2
    assert metrics.failed_jobs == 0
    assert metrics.unknown_cost_jobs == metrics.total_jobs  # no trace in the fake report
    assert metrics.missing_reports >= 1
    assert metrics.no_evidence is False

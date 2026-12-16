"""Wiring proof: spec gate blocks dispatch and the CLI exposes spec/plan."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge.evidence import EvidenceStore
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.work_order import WorkOrder, render_work_order
from tests.test_forge_orchestration import _report

FEATURE = "feature-x"
REQUIRED = ("PRD.md", "challenge.md", "coverage.md", "architecture.md", "tasks.md")


def _write_complete_spec(repo: Path) -> None:
    spec_dir = repo / "specs" / FEATURE
    spec_dir.mkdir(parents=True)
    for name in REQUIRED:
        (spec_dir / name).write_text(f"# {name}\n", encoding="utf-8")
    (spec_dir / "tasks.md").write_text("## Wave 1: Build\n- do the work\n", encoding="utf-8")
    holdout = repo / ".factory" / "holdout"
    holdout.mkdir(parents=True)
    (holdout / f"test_{FEATURE}_hidden.py").write_text(
        "def test_hidden():\n    pass\n", encoding="utf-8"
    )


def _ops(tmp_path: Path, runner) -> BlacksmithOps:
    return BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
    )


def test_rendered_work_order_carries_spec_and_coverage(tmp_path) -> None:
    order = WorkOrder(
        title="Build x",
        task="do the work",
        repo=str(tmp_path),
        spec_ref=f"specs/{FEATURE}",
    )
    text = render_work_order(order)
    assert f"approved spec: specs/{FEATURE}" in text
    assert f"coverage recipe: specs/{FEATURE}/coverage.md" in text
    assert f"spec_ref: specs/{FEATURE}" in text


def test_cli_spec_check_is_fail_closed_then_passes(tmp_path) -> None:
    runner = CliRunner()
    missing = runner.invoke(app, ["forge", "spec", "--feature", FEATURE, "--repo", str(tmp_path)])
    assert missing.exit_code == 1
    assert "missing holdout test path" in missing.output
    _write_complete_spec(tmp_path)
    good = runner.invoke(app, ["forge", "spec", "--feature", FEATURE, "--repo", str(tmp_path)])
    assert good.exit_code == 0, good.output
    assert "complete: True" in good.output


def test_cli_plan_prints_ordered_waves(tmp_path) -> None:
    _write_complete_spec(tmp_path)
    result = CliRunner().invoke(
        app, ["forge", "plan", "--feature", FEATURE, "--repo", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert "Wave 1: Build" in result.output
    assert "do the work" in result.output


def test_risky_job_without_spec_is_blocked_before_dispatch(tmp_path) -> None:
    calls: list[str] = []
    ops = _ops(tmp_path, lambda *a, **k: calls.append("ran") or _report())
    job = ops.submit("Risky work", "do work", str(tmp_path), route="risky", feature=FEATURE)
    assert job.state is JobState.QUEUED
    dispatched = ops.dispatch_next()
    assert dispatched is not None
    assert dispatched.state is JobState.BLOCKED
    assert calls == []


def test_complete_spec_dispatch_passes_spec_path_to_worker(tmp_path) -> None:
    _write_complete_spec(tmp_path)
    work_orders: list[str] = []

    def runner(repo, command, order, **kwargs):
        work_orders.append(order)
        return _report()

    ops = _ops(tmp_path, runner)
    ops.submit(
        "Risky work",
        "do work",
        str(tmp_path),
        route="risky",
        role="striker",
        feature=FEATURE,
        contract_sha256="a" * 64,
    )
    finished = ops.dispatch_next()
    assert finished is not None
    assert finished.state in (JobState.PASSED, JobState.AWAITING_HUMAN)
    assert work_orders and f"approved spec: specs/{FEATURE}" in work_orders[0]


def test_job_without_feature_keeps_legacy_light_path(tmp_path) -> None:
    _write_complete_spec(tmp_path)
    work_orders: list[str] = []

    def runner(repo, command, order, **kwargs):
        work_orders.append(order)
        return _report()

    ops = _ops(tmp_path, runner)
    ops.submit("Simple work", "do work", str(tmp_path), route="trivial")
    finished = ops.dispatch_next()
    assert finished is not None
    assert finished.state in (JobState.PASSED, JobState.AWAITING_HUMAN)
    assert work_orders and "approved spec:" not in work_orders[0]

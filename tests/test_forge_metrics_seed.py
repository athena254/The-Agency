"""Forge local deterministic metrics seeding: real patches, real gates, honest caveat."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge.local_runner import (
    CAVEAT,
    SEED_TEST_PATH,
    run_local_patch_agent,
    seed_local_metrics,
)
from agency.forge.metrics import compute_metrics


@pytest.fixture(autouse=True)
def _hermetic_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the review gate offline: conftest pins the task LLM to echo."""
    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "echo")
    monkeypatch.setenv("AGENCY_FORGE_REVIEW_PROVIDER", "agency")
    monkeypatch.setenv("AGENCY_FORGE_REVIEW_API_KEYS", "")


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    return repo


def test_local_runner_applies_real_patch_and_gates_genuinely(tmp_path) -> None:
    repo = _git_repo(tmp_path)
    report = run_local_patch_agent(
        str(repo),
        ["ignored", "command"],
        "seed a tiny tested function",
        branch="forge-seed-real",
        run_tests_flag=True,
        test_paths=[SEED_TEST_PATH],
    )
    assert report.gate == "PASS"
    assert set(report.changed_paths) == {"forge_seed_demo/seed_math.py", SEED_TEST_PATH}
    assert report.inspection.gate == "PASS"
    assert report.security.gate == "PASS"
    assert report.tests is not None and report.tests.gate == "PASS"
    assert report.review is not None and report.review.gate == "PASS"
    assert "local_deterministic" in report.caveats


def test_local_runner_verdict_follows_real_gates(tmp_path, monkeypatch) -> None:
    """A broken patch fails the real test gate: the runner never hardcodes PASS."""
    from agency.forge import local_runner

    monkeypatch.setattr(
        local_runner, "_PATCH_SCRIPT", local_runner._PATCH_SCRIPT.replace("== 5", "== 99")
    )
    repo = _git_repo(tmp_path)
    report = run_local_patch_agent(
        str(repo),
        ["ignored"],
        "broken seed",
        branch="forge-seed-broken",
        run_tests_flag=True,
        test_paths=[SEED_TEST_PATH],
    )
    assert report.gate == "FAIL"
    assert report.tests is not None and report.tests.gate == "FAIL"


def test_seed_local_metrics_persists_nonzero_real_metrics(tmp_path) -> None:
    repo = _git_repo(tmp_path)
    db = tmp_path / "jobs.db"
    result = seed_local_metrics(db, repo, 3)
    assert result["caveat"] == CAVEAT
    assert result["jobs_submitted"] == 3
    metrics = result["metrics"]
    assert metrics["total_jobs"] == 3
    assert metrics["local_seed_jobs"] == 3
    # The plan gate fails closed for local jobs, so they escalate: never PASS.
    assert metrics["by_state"] == {"BLOCKED": 3}
    assert metrics["blocked"] == 3
    assert metrics["passed"] == 0
    assert metrics["verdict_mix"] == {"FAIL": 3}
    assert "local_deterministic_jobs" in metrics["caveats"]

    persisted = compute_metrics(db)
    assert persisted.total_jobs == 3
    assert persisted.blocked == 3
    assert persisted.passed == 0
    assert persisted.avg_attempts == 1.0
    assert "PASS" not in persisted.verdict_mix
    assert persisted.local_seed_jobs == 3
    assert "local_deterministic_jobs" in persisted.caveats


def test_seed_metrics_cli_prints_caveat_and_real_metrics(tmp_path) -> None:
    repo = _git_repo(tmp_path)
    db = tmp_path / "jobs.db"
    result = CliRunner().invoke(
        app,
        ["forge", "seed-metrics", "--repo", str(repo), "--db", str(db), "--jobs", "2"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["caveat"] == CAVEAT
    assert payload["jobs_submitted"] == 2
    metrics = payload["metrics"]
    assert metrics["total_jobs"] == 2
    assert metrics["blocked"] == 2
    assert metrics["passed"] == 0
    assert metrics["verdict_mix"] == {"FAIL": 2}
    assert "local_deterministic_jobs" in metrics["caveats"]
    assert "PASS" not in metrics["verdict_mix"]


def test_forge_cli_delegates_seed_metrics(monkeypatch) -> None:
    import importlib

    import agency.forge.cli as forge_cli

    calls: list[list[str]] = []

    class _FakeApp:
        def __call__(self, *, args: list[str]) -> None:
            calls.append(args)

    main_module = importlib.import_module("agency.cli.main")
    monkeypatch.setattr(main_module, "app", _FakeApp())
    monkeypatch.setattr(sys, "argv", ["forge", "seed-metrics", "--jobs", "1"])
    forge_cli.main()
    assert calls == [["forge", "seed-metrics", "--jobs", "1"]]

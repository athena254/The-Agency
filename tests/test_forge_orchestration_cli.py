"""CLI contract tests for Blacksmith submit/dispatch orchestration."""

from __future__ import annotations

import re
from pathlib import Path

from typer.testing import CliRunner

from agency.cli.main import app


def _plain(output: str) -> str:
    """Strip rich ANSI colour codes from CLI help output."""
    return re.sub(r"\x1b\[[0-9;]*m", "", output)


def test_submit_creates_queued_job_with_role(tmp_path: Path) -> None:
    db = tmp_path / "jobs.db"
    result = CliRunner().invoke(
        app,
        [
            "forge",
            "submit",
            "--title",
            "Build page",
            "--task",
            "Build a landing page",
            "--repo",
            str(tmp_path),
            "--db",
            str(db),
            "--role",
            "apprentice",
            "--acceptance",
            "health test,build test",
            "--test-paths",
            "tests/test_page.test.ts",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "QUEUED" in result.output
    assert "apprentice" in result.output

    from agency.forge.orchestration import BlacksmithOps

    ops = BlacksmithOps(str(db))
    try:
        jobs = ops.status().recent
        assert len(jobs) == 1
        assert jobs[0].role == "apprentice"
        assert jobs[0].acceptance == ("health test", "build test")
    finally:
        ops.close()


def _cli_job(tmp_path: Path, args: list[str]) -> object:
    from agency.forge.orchestration import BlacksmithOps

    db = tmp_path / "jobs.db"
    result = CliRunner().invoke(app, [*args, "--db", str(db)])
    assert result.exit_code == 0, result.output
    ops = BlacksmithOps(str(db))
    try:
        return ops.status().recent[0]
    finally:
        ops.close()


def test_submit_without_scope_derives_code_from_test_paths(tmp_path: Path) -> None:
    job = _cli_job(
        tmp_path,
        [
            "forge",
            "submit",
            "--title",
            "Build page",
            "--task",
            "Build a landing page",
            "--repo",
            str(tmp_path),
            "--test-paths",
            "tests/test_page.test.ts",
        ],
    )
    assert job.scope == "code"  # type: ignore[attr-defined]


def test_submit_without_scope_derives_docs_for_docs_work(tmp_path: Path) -> None:
    job = _cli_job(
        tmp_path,
        [
            "forge",
            "submit",
            "--title",
            "Update README",
            "--task",
            "Fix typo in the documentation",
            "--repo",
            str(tmp_path),
        ],
    )
    assert job.scope == "docs"  # type: ignore[attr-defined]


def test_submit_rejects_invalid_scope(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app,
        [
            "forge",
            "submit",
            "--title",
            "t",
            "--task",
            "task",
            "--repo",
            str(tmp_path),
            "--db",
            str(tmp_path / "jobs.db"),
            "--scope",
            "bogus",
        ],
    )
    assert result.exit_code != 0
    assert "--scope" in _plain(result.output)


def test_dispatch_command_is_registered() -> None:
    result = CliRunner().invoke(app, ["forge", "dispatch", "--help"])
    assert result.exit_code == 0
    assert "--command" in _plain(result.output)


def test_new_efficiency_commands_are_registered() -> None:
    runner = CliRunner()
    for name, flag in (
        ("run", "--limit"),
        ("jobs", "--watch"),
        ("verify", "--endpoint"),
        ("integrate", "--branch"),
    ):
        result = runner.invoke(app, ["forge", name, "--help"])
        assert result.exit_code == 0, (name, result.output)
        assert flag in _plain(result.output)

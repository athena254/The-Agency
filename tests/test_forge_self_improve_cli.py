"""CLI wiring tests for `agency forge self-improve` / `forge self-improve`."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge import self_improve
from agency.forge.orchestration import BlacksmithOps, JobState

REPO = "owner/repo"


def _write_reports(path: Path, reports: list[dict[str, Any]]) -> None:
    path.write_text(json.dumps(reports), encoding="utf-8")


def _invoke(tmp_path: Path, *extra: str, reports: list[dict[str, Any]] | None = None) -> Any:
    reports_file = tmp_path / "reports.json"
    _write_reports(
        reports_file,
        reports
        if reports is not None
        else [
            {"gate": "FAIL", "task_id": "t1", "note": "review gate failed", "source": "review"},
            {"gate": "PASS", "task_id": "t2"},
        ],
    )
    repo_path = tmp_path / "repo"
    repo_path.mkdir(exist_ok=True)
    return CliRunner().invoke(
        app,
        [
            "forge",
            "self-improve",
            "--reports",
            str(reports_file),
            "--repo",
            REPO,
            "--repo-path",
            str(repo_path),
            "--db",
            str(tmp_path / "jobs.db"),
            "--proof-log",
            str(tmp_path / "proof.jsonl"),
            "--json",
            *extra,
        ],
    )


def test_forge_help_lists_self_improve() -> None:
    result = CliRunner().invoke(app, ["forge", "--help"])
    assert result.exit_code == 0
    assert "self-improve" in result.output


def test_forge_launcher_delegates_self_improve(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import import_module

    from agency.forge import cli as forge_cli

    agency_cli_module = import_module("agency.cli.main")
    calls: list[list[str]] = []

    class _FakeApp:
        def __call__(self, args: list[str] | None = None) -> None:
            calls.append(list(args or []))

    monkeypatch.setattr(agency_cli_module, "app", _FakeApp())
    monkeypatch.setattr(sys, "argv", ["forge", "self-improve", "--reports", "x.json"])
    forge_cli.main()
    assert calls == [["forge", "self-improve", "--reports", "x.json"]]


def test_dry_run_is_default_and_queues_without_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", REPO)
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")

    result = _invoke(tmp_path, "--approved-by", "alice")
    assert result.exit_code == 0, result.output
    assert "blacksmith.job_submitted" not in result.stdout
    assert result.stderr is not None
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert payload["approved_by"] == "alice"
    assert len(payload["proof"]) == 1

    item = payload["proof"][0]
    assert item["gate"] == "PASS"
    assert item["published"] is False
    assert item["issue_url"] == ""
    assert item["job_id"] == ""
    assert item["blocked_reasons"] == []
    assert "no_auto_merge" in payload["caveats"]
    assert "no_release_authorization" in payload["caveats"]
    assert "no_job_queued_dry_run" in payload["caveats"]
    assert not (tmp_path / "proof.jsonl").exists()
    assert not (tmp_path / "jobs.db").exists()


def test_execute_requires_named_human_approver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", REPO)
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")
    monkeypatch.setenv("AGENCY_YOLO", "1")

    result = _invoke(tmp_path, "--execute")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is False
    item = payload["proof"][0]
    assert item["gate"] == "BLOCKED"
    assert item["published"] is False
    assert "human_approval_required" in item["blocked_reasons"]
    assert item["job_id"] == ""
    assert not (tmp_path / "proof.jsonl").exists()


def test_execute_rejects_agent_identity_as_approver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", REPO)
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")

    result = _invoke(tmp_path, "--execute", "--approved-by", "agent")
    assert result.exit_code == 0, result.output
    item = json.loads(result.stdout)["proof"][0]
    assert "human_approval_required" in item["blocked_reasons"]
    assert item["published"] is False
    assert item["job_id"] == ""


def test_execute_requires_allowlisted_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", raising=False)

    result = _invoke(tmp_path, "--execute", "--approved-by", "alice")
    assert result.exit_code == 0, result.output
    item = json.loads(result.stdout)["proof"][0]
    assert item["gate"] == "BLOCKED"
    assert "repo_not_allowlisted" in item["blocked_reasons"]
    assert item["published"] is False
    assert item["job_id"] == ""


def test_execute_publishes_and_queues_with_real_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", REPO)
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")
    calls: list[list[str]] = []

    def _fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        calls.append(list(args))
        return SimpleNamespace(stdout="https://github.com/owner/repo/issues/7\n", stderr="")

    monkeypatch.setattr(self_improve.subprocess, "run", _fake_run)

    result = _invoke(tmp_path, "--execute", "--approved-by", "alice")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    item = payload["proof"][0]
    assert item["gate"] == "PASS"
    assert item["published"] is True
    assert item["issue_url"] == "https://github.com/owner/repo/issues/7"
    assert item["job_id"]
    assert calls

    proof_lines = (tmp_path / "proof.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(proof_lines) == 1
    proof = json.loads(proof_lines[0])
    assert proof["approved_by"] == "alice"
    assert proof["issue_url"] == item["issue_url"]

    ops = BlacksmithOps(str(tmp_path / "jobs.db"))
    try:
        job = ops.get(item["job_id"])
        assert job.state is JobState.QUEUED
        assert "issues/7" in job.task
        assert ops.status().by_state == {"QUEUED": 1}
    finally:
        ops.close()


def test_no_failed_reports_queues_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", REPO)
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")

    result = _invoke(
        tmp_path,
        "--approved-by",
        "alice",
        reports=[{"gate": "PASS", "task_id": "t2"}],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["proof"] == []
    assert not (tmp_path / "jobs.db").exists()
    assert not (tmp_path / "proof.jsonl").exists()


def test_reports_file_must_be_a_json_list(tmp_path: Path) -> None:
    reports_file = tmp_path / "reports.json"
    reports_file.write_text('{"gate": "FAIL"}', encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "forge",
            "self-improve",
            "--reports",
            str(reports_file),
            "--repo",
            REPO,
            "--repo-path",
            str(tmp_path),
        ],
    )
    assert result.exit_code != 0
    assert "list" in result.output.lower()


def test_secret_in_report_detail_is_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", REPO)
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")
    reports = [
        {
            "gate": "FAIL",
            "task_id": "t-secret",
            "source": "review",
            "note": "failed with sk-abcdefghijklmnopqrstuvwxyz012345",
        }
    ]
    result = _invoke(tmp_path, "--approved-by", "alice", reports=reports)
    assert result.exit_code == 0, result.output
    body = json.dumps(json.loads(result.stdout))
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in body
    detected = self_improve.detect_problems(reports)
    assert "[redacted]" in detected[0].detail
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in detected[0].detail

"""Wiring proof: maintenance candidates and durable CI-failure replay."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge.ci_feedback import ingest_ci_failures, is_valid_approver
from agency.forge.improvement_bridge import bridge_failures
from agency.forge.maintenance import plan_maintenance
from agency.forge.maintenance_bridge import adapt_proposals

RUNNER = CliRunner()
FAILURE = [{"gate": "FAIL", "task_id": "t1", "detail": "bad gate", "source": "pytest"}]


def test_adapter_reuses_candidate_key_and_rejects_generic_approver() -> None:
    report = ingest_ci_failures(FAILURE)
    bridge = bridge_failures(report.candidates, approved_by="Alice")
    drafts = adapt_proposals(bridge, report.candidates, repo="owner/repo", approver="Alice")
    assert drafts and drafts[0].key == bridge.proposals[0].candidate_key
    assert drafts[0].dry_run is True
    with pytest.raises(ValueError, match="named_approver_required"):
        adapt_proposals(bridge, report.candidates, repo="owner/repo", approver="auto")


def test_learn_replay_with_store_produces_one_draft(tmp_path) -> None:
    source = tmp_path / "ci.json"
    source.write_text(json.dumps(FAILURE), encoding="utf-8")
    store = tmp_path / "keys.jsonl"
    args = [
        "forge",
        "learn",
        "--input",
        str(source),
        "--approver",
        "Alice",
        "--store",
        str(store),
        "--issue-repo",
        "owner/repo",
    ]
    first = RUNNER.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "proposals=1" in first.output
    assert "ISSUE_DRAFT" in first.output
    second = RUNNER.invoke(app, args)
    assert second.exit_code == 0, second.output
    assert "proposals=0" in second.output


@pytest.mark.parametrize(
    "name", ["Alice Smith", "owner", "agent", "forge", "bot", "none", "cli", "A", "auto", ""]
)
def test_approver_verdict_matches_ci_feedback(name: str) -> None:
    report = plan_maintenance(
        Path.cwd(),
        "doc_updater",
        approver=name,
        signals={"missing_readme_sections": ["Usage"]},
    )
    assert ("non_named_approver" in report.caveats) is (not is_valid_approver(name))


def test_maintenance_cli_reports_drift_without_editing(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    readme = repo / "README.md"
    original = "# demo\n"
    readme.write_text(original, encoding="utf-8")
    signals = tmp_path / "signals.json"
    signals.write_text(json.dumps({"missing_readme_sections": ["Usage"]}), encoding="utf-8")
    result = RUNNER.invoke(
        app,
        [
            "forge",
            "maintenance",
            "--kind",
            "doc_updater",
            "--repo",
            str(repo),
            "--signals",
            str(signals),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "CANDIDATE" in result.output
    assert "dry_run=True" in result.output
    assert readme.read_text(encoding="utf-8") == original


def test_maintenance_cli_rejects_unknown_kind(tmp_path) -> None:
    result = RUNNER.invoke(
        app, ["forge", "maintenance", "--kind", "unknown", "--repo", str(tmp_path)]
    )
    assert result.exit_code == 1

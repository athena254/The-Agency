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


# --------------------------------------------------------------------------- #
# F03: repeated failures become one grouped proposal
# --------------------------------------------------------------------------- #
def _grouped():
    from agency.forge.maintenance_bridge import group_proposals

    payload = [
        {
            "gate": "FAIL",
            "task_id": "t1",
            "detail": "raw log line one",
            "source": "pytest",
            "test_paths": ["tests/test_x.py"],
        },
        {
            "gate": "FAIL",
            "task_id": "t1",
            "detail": "raw log line two",
            "source": "pytest",
            "test_paths": ["tests/test_x.py"],
        },
        {
            "gate": "FAIL",
            "task_id": "t2",
            "detail": "other raw log",
            "source": "ruff",
            "test_paths": ["tests/test_y.py"],
        },
    ]
    report = ingest_ci_failures(payload)
    bridge = bridge_failures(report.candidates, approved_by="Alice")
    return group_proposals(bridge, report.candidates, repo="owner/repo", approver="Alice")


def test_grouped_proposals_count_evidence_test_and_owner() -> None:
    groups = _grouped()
    by_area = {group.area: group for group in groups}

    assert set(by_area) == {"tests/test_x.py", "tests/test_y.py"}
    repeated = by_area["tests/test_x.py"]
    assert repeated.count == 2
    assert len(repeated.evidence_ids) == 2
    assert repeated.proposed_test == "python -m pytest tests/test_x.py"
    assert repeated.owner == "owner"
    assert by_area["tests/test_y.py"].count == 1
    assert by_area["tests/test_y.py"].category == "ruff"
    # One group per (repository, category, area): stable, distinct keys.
    assert len({group.group_key for group in groups}) == len(groups)


def test_grouped_summary_excludes_raw_logs() -> None:
    for group in _grouped():
        assert "raw log" not in group.summary
        assert "raw log" not in group.proposed_test
        assert group.summary


def test_grouped_proposals_never_publish_or_dispatch(monkeypatch) -> None:
    from agency.forge import self_improve

    calls: list[str] = []
    monkeypatch.setattr(self_improve, "publish_issue", lambda *a, **k: calls.append("publish"))
    monkeypatch.setattr(
        self_improve, "bridge_issue_to_job", lambda *a, **k: calls.append("dispatch")
    )

    groups = _grouped()

    assert groups and all(group.dry_run is True for group in groups)
    assert calls == []


def test_grouped_proposals_require_named_approver() -> None:
    from agency.forge.maintenance_bridge import group_proposals

    report = ingest_ci_failures(FAILURE)
    bridge = bridge_failures(report.candidates, approved_by="Alice")
    with pytest.raises(ValueError, match="named_approver_required"):
        group_proposals(bridge, report.candidates, repo="owner/repo", approver="auto")


# --------------------------------------------------------------------------- #
# X22: one maintenance request end to end
# --------------------------------------------------------------------------- #
def test_one_failure_becomes_an_approved_dry_run_draft() -> None:
    from agency.forge.maintenance_bridge import adapt_proposals

    report = ingest_ci_failures(FAILURE)
    bridge = bridge_failures(report.candidates, approved_by="Alice")
    drafts = adapt_proposals(bridge, report.candidates, repo="owner/repo", approver="Alice")
    assert len(drafts) == 1
    assert drafts[0].dry_run is True  # never external by default
    assert drafts[0].commands and drafts[0].commands[0].startswith("gh issue create")


def test_recurrence_reopens_the_same_cause_with_new_evidence() -> None:
    from agency.forge.maintenance_bridge import next_observation, ticket_for

    ticket = ticket_for("docs_mismatch", cause_key="k-1", signal="README drift")
    first = next_observation(ticket, observation="README still wrong", resolved=False)
    second = next_observation(first, observation="second observation", resolved=False)

    assert first.cause_key == second.cause_key == "k-1"  # same cause, no duplicate
    assert second.state == "reopened"
    assert second.evidence == ("README still wrong", "second observation")
    assert second.attempts == 2


def test_resolution_drafts_a_reusable_lesson() -> None:
    from agency.forge.maintenance_bridge import next_observation, ticket_for

    ticket = next_observation(
        ticket_for("ui_defect", cause_key="k-2", signal="button overflow"),
        observation="fixed the layout",
        resolved=True,
        fix="constrain the button width",
    )

    assert ticket.state == "resolved"
    assert "ui_defect" in ticket.lesson
    assert "constrain the button width" in ticket.lesson
    assert len(ticket.lesson) <= 400


@pytest.mark.parametrize(
    ("kind", "needs_visual"),
    [("dependency_upgrade", False), ("docs_mismatch", False), ("ui_defect", True)],
)
def test_each_defect_kind_requires_its_checks(kind: str, needs_visual: bool) -> None:
    from agency.forge.maintenance_bridge import ticket_for

    ticket = ticket_for(kind, cause_key=f"k-{kind}")

    assert "tests" in ticket.required_checks
    assert "documentation" in ticket.required_checks
    assert ("visual_check" in ticket.required_checks) is needs_visual

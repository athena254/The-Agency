"""Wiring proof: Phase 6 decision identity and audit replay via the real CLI."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from agency.cli.main import app

RUNNER = CliRunner()


def _gold_file(tmp_path) -> str:
    path = tmp_path / "gold.json"
    path.write_text(
        json.dumps(
            {
                "set_id": "quarterly-gold",
                "owner": "Jane Doe",
                "version": 1,
                "tasks": [
                    {"task_id": "t1", "prompt": "p1", "expected": "e1"},
                    {"task_id": "t2", "prompt": "p2", "expected": "e2"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def test_decision_id_command_is_stable_and_caveated() -> None:
    args = ["forge", "decision-id", "--task", "t1", "--rubric", "r1", "--subject", "s1"]
    first = RUNNER.invoke(app, args)
    second = RUNNER.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert first.output == second.output
    assert "decision_id:" in first.output
    assert "no approval and no audit record" in first.output


def test_decision_id_command_rejects_blank_fields() -> None:
    result = RUNNER.invoke(
        app,
        ["forge", "decision-id", "--task", " ", "--rubric", "r1", "--subject", "s1"],
    )
    assert result.exit_code == 1
    assert "nonblank" in result.output


def test_audit_replay_fails_closed_without_a_runner(tmp_path) -> None:
    result = RUNNER.invoke(
        app,
        [
            "forge",
            "audit-replay",
            "--gold-file",
            _gold_file(tmp_path),
            "--owner",
            "Jane Doe",
        ],
    )
    assert result.exit_code == 1
    assert "gate: FAIL" in result.output
    assert "not_replayed" in result.output
    assert "not_a_human_quarterly_review" in result.output


def test_audit_replay_rejects_generic_owner(tmp_path) -> None:
    result = RUNNER.invoke(
        app,
        [
            "forge",
            "audit-replay",
            "--gold-file",
            _gold_file(tmp_path),
            "--owner",
            "admin",
        ],
    )
    assert result.exit_code == 1

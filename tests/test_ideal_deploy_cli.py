"""Wiring proof: forge deploy is dry-run by default and blocks unsafe steps."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from agency.cli.main import app

RUNNER = CliRunner()


def _invoke(*args: str):
    return RUNNER.invoke(
        app,
        [
            "forge",
            "deploy",
            "--release",
            "rel-1",
            "--target",
            "prod",
            *args,
        ],
    )


def test_dry_run_is_the_default_and_has_no_external_effect() -> None:
    result = _invoke()
    assert result.exit_code == 0, result.output
    assert "staging: SKIP" in result.output
    assert "dry_run_no_effect" in result.output


def test_canary_without_prior_evidence_is_blocked() -> None:
    result = _invoke("--step", "canary")
    assert result.exit_code == 1
    assert "FAIL" in result.output


def test_canary_with_prior_evidence_is_allowed() -> None:
    result = _invoke("--step", "canary", "--evidence", "staging=PASS", "--evidence", "smoke=PASS")
    assert result.exit_code == 0, result.output
    assert "canary: SKIP" in result.output


def test_prod_requires_a_named_approver_and_rollback_file(tmp_path) -> None:
    result = _invoke(
        "--step",
        "prod",
        "--evidence",
        "staging=PASS",
        "--evidence",
        "smoke=PASS",
        "--evidence",
        "canary=PASS",
    )
    assert result.exit_code == 1
    assert "FAIL" in result.output


def test_invalid_rollback_file_blocks_deploy(tmp_path) -> None:
    bad = tmp_path / "rollback.json"
    bad.write_text(json.dumps({"bad_key": "value"}), encoding="utf-8")
    result = _invoke("--rollback-file", str(bad))
    assert result.exit_code == 1

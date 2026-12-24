"""Strict-TDD tests for Phase 4 maintenance candidate engine (maintenance.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.maintenance import MAINTENANCE_KINDS, plan_maintenance


def test_maintenance_kinds_constant() -> None:
    assert MAINTENANCE_KINDS == (
        "dependency_scan",
        "security_reaudit",
        "consolidation_scan",
        "performance_check",
        "doc_updater",
        "revival_check",
    )


def test_plan_maintenance_returns_empty_report_for_no_signals(tmp_path) -> None:
    report = plan_maintenance(tmp_path, "dependency_scan")

    assert report.kind == "dependency_scan"
    assert report.repo == str(tmp_path)
    assert report.candidates == ()
    assert "dry_run_no_effect" in report.caveats
    assert report.dry_run is True
    assert report.approver == ""


def test_ci_failure_signal_replay_is_idempotent(tmp_path) -> None:
    signals = {"ci_failure": ["unit-test-fail", "unit-test-fail"]}

    first = plan_maintenance(tmp_path, "dependency_scan", signals=signals)
    second = plan_maintenance(tmp_path, "dependency_scan", signals=signals)

    assert len(first.candidates) == 1
    assert len(second.candidates) == 1
    assert first.candidates[0].key == second.candidates[0].key


def test_different_signals_produce_different_keys(tmp_path) -> None:
    report = plan_maintenance(
        tmp_path,
        "dependency_scan",
        signals={"ci_failure": ["failure-A", "failure-B"]},
    )

    assert len(report.candidates) == 2
    assert report.candidates[0].key != report.candidates[1].key


def test_doc_updater_reports_missing_section_without_editing_readme(tmp_path) -> None:
    readme = tmp_path / "README.md"
    original = "# Demo\n\n## Usage\n"
    readme.write_text(original, encoding="utf-8")

    report = plan_maintenance(
        tmp_path,
        "doc_updater",
        signals={"missing_readme_sections": ["Installation"]},
    )

    assert len(report.candidates) == 1
    assert report.candidates[0].kind == "doc_updater"
    assert "Installation" in report.candidates[0].evidence_ref
    assert readme.read_text(encoding="utf-8") == original


def test_stale_repo_signal_produces_revival_candidate(tmp_path) -> None:
    report = plan_maintenance(
        tmp_path,
        "revival_check",
        signals={"stale_days": 400},
    )

    assert len(report.candidates) == 1
    assert report.candidates[0].kind == "revival_check"
    assert "400" in report.candidates[0].evidence_ref


@pytest.mark.parametrize(
    ("kind", "signal_key"),
    [
        ("security_reaudit", "security_finding"),
        ("consolidation_scan", "duplication"),
        ("performance_check", "performance_regression"),
    ],
)
def test_other_kinds_build_candidates_from_their_signal_keys(
    tmp_path, kind: str, signal_key: str
) -> None:
    report = plan_maintenance(tmp_path, kind, signals={signal_key: "observed"})

    assert len(report.candidates) == 1
    assert report.candidates[0].source == signal_key


@pytest.mark.parametrize("generic", ["", "human", "owner", "admin", "auto", "system"])
def test_generic_approver_rejected_with_caveat(tmp_path, generic: str) -> None:
    report = plan_maintenance(tmp_path, "dependency_scan", approver=generic)

    assert report.approver == ""
    assert "non_named_approver" in report.caveats


def test_named_approver_is_recorded(tmp_path) -> None:
    report = plan_maintenance(tmp_path, "dependency_scan", approver="Alice Example")

    assert report.approver == "Alice Example"
    assert "non_named_approver" not in report.caveats


def test_unknown_kind_raises_value_error(tmp_path) -> None:
    with pytest.raises(ValueError, match="kind"):
        plan_maintenance(tmp_path, "teleport")


def test_missing_repo_raises_value_error(tmp_path) -> None:
    missing = tmp_path / "does-not-exist"

    with pytest.raises(ValueError, match="director"):
        plan_maintenance(missing, "dependency_scan")


def test_dry_run_caveat_only_when_dry_run(tmp_path) -> None:
    dry = plan_maintenance(tmp_path, "dependency_scan", dry_run=True)
    live = plan_maintenance(tmp_path, "dependency_scan", dry_run=False)

    assert "dry_run_no_effect" in dry.caveats
    assert "dry_run_no_effect" not in live.caveats
    assert live.dry_run is False


def test_maintenance_source_has_no_process_execution_or_queue_calls() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/maintenance.py").read_text(
        encoding="utf-8"
    )
    for forbidden in (
        "subprocess",
        "os.system",
        "eval(",
        "exec(",
        "importlib",
        ".submit(",
        ".insert(",
        ".put(",
    ):
        assert forbidden not in source


def test_metadata_fixtures_link_release_and_owner_without_changing_keys(tmp_path) -> None:
    signals = {
        "ci_failure": ["unit-test-fail"],
        "source_id": "ci-run-42",
        "deployment_revision": "rev-abc123",
        "timestamp": "2026-12-21T10:00:00+00:00",
        "severity": "high",
        "release": "v1.2.3",
        "owner": "Alice Example",
    }
    report = plan_maintenance(tmp_path, "dependency_scan", signals=signals)
    candidate = report.candidates[0]
    assert candidate.source_id == "ci-run-42"
    assert candidate.deployment_revision == "rev-abc123"
    assert candidate.timestamp == "2026-12-21T10:00:00+00:00"
    assert candidate.severity == "high"
    assert candidate.release == "v1.2.3"
    assert candidate.owner == "Alice Example"

    plain = plan_maintenance(
        tmp_path, "dependency_scan", signals={"ci_failure": ["unit-test-fail"]}
    )
    assert candidate.key == plain.candidates[0].key

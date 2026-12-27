"""Tests for Forge v2 pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agency.forge import run_pipeline
from agency.forge.inspection import InspectionReport
from agency.forge.pipeline import ForgePipelineReport, qualify_pipeline
from agency.forge.security_scan import SecurityReport
from agency.forge.test_runner import TestReport


def _test_report(gate: str, *, returncode: int | None = None) -> TestReport:
    return TestReport(
        report_id="t",
        created_at=datetime.now(UTC),
        root=".",
        workdir="w",
        command=("python", "-m", "pytest"),
        gate=gate,  # type: ignore[arg-type]
        returncode=returncode,
        duration_s=0.0,
    )


def _pipeline_report(tmp_path: Path, tests: TestReport | None) -> ForgePipelineReport:
    now = datetime.now(UTC)
    return ForgePipelineReport(
        report_id="r",
        created_at=now,
        root=str(tmp_path),
        gate="FAIL",
        inspection=InspectionReport(report_id="i", created_at=now, root=str(tmp_path), gate="PASS"),
        security=SecurityReport(
            report_id="s",
            created_at=now,
            root=str(tmp_path),
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
        tests=tests,
    )


@pytest.mark.parametrize(
    ("gate", "returncode", "state"),
    [
        ("PASS", 0, "passed"),
        ("FAIL", 1, "failed"),
        ("SKIP", None, "skipped"),
        ("TIMEOUT", None, "timeout"),
        ("ERROR", None, "error"),
        ("FAIL", 5, "no_tests_collected"),
    ],
)
def test_check_state_table(tmp_path: Path, gate: str, returncode: int | None, state: str) -> None:
    report = _pipeline_report(tmp_path, _test_report(gate, returncode=returncode))

    assert report.checks["tests"] == state
    assert ("tests" in report.missing_evidence) is (state != "passed")


def test_check_state_not_run_when_tests_absent(tmp_path: Path) -> None:
    report = _pipeline_report(tmp_path, None)
    assert report.checks["tests"] == "not_run"
    assert "tests" in report.missing_evidence


def test_qualification_requires_every_policy_check_to_run_and_pass(tmp_path: Path) -> None:
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_pipeline(tmp_path, ["ok.py"], run_tests_flag=False, run_review_flag=False)

    blocked = qualify_pipeline(report, required_checks=("inspection", "security_scan", "tests"))
    assert blocked.gate == "FAIL"
    assert "tests: not_run" in blocked.blockers

    passed = qualify_pipeline(report, required_checks=("inspection", "security_scan"))
    assert passed.gate == "PASS"
    assert passed.blockers == ()


@pytest.mark.parametrize(
    ("gate", "returncode", "blocker"),
    [
        ("SKIP", None, "tests: skipped"),
        ("TIMEOUT", None, "tests: timeout"),
        ("ERROR", None, "tests: error"),
        ("FAIL", 5, "tests: no_tests_collected"),
        ("FAIL", 1, "tests: failed"),
    ],
)
def test_qualification_blocks_each_nonpassing_state(
    tmp_path: Path, gate: str, returncode: int | None, blocker: str
) -> None:
    report = _pipeline_report(tmp_path, _test_report(gate, returncode=returncode))

    qualified = qualify_pipeline(report, required_checks=("tests",))

    assert qualified.gate == "FAIL"
    assert blocker in qualified.blockers


def test_qualification_blocks_a_missing_check(tmp_path: Path) -> None:
    report = _pipeline_report(tmp_path, _test_report("PASS", returncode=0))

    qualified = qualify_pipeline(report, required_checks=("inspection", "holdout"))

    assert qualified.gate == "FAIL"
    assert "holdout: missing" in qualified.blockers


def test_empty_change_cannot_qualify_a_requested_edit(tmp_path: Path) -> None:
    # The real pipeline already refuses an empty change set...
    real = run_pipeline(tmp_path, [], run_tests_flag=False, run_review_flag=False)
    assert real.gate == "FAIL"
    assert "empty_change_set" in " ".join(r.reason for r in real.inspection.rejected)

    # ...and the boundary blocks it independently, even for a trivially green report.
    now = datetime.now(UTC)
    green = ForgePipelineReport(
        report_id="r-green",
        created_at=now,
        root=str(tmp_path),
        gate="PASS",
        inspection=InspectionReport(report_id="i", created_at=now, root=str(tmp_path), gate="PASS"),
        security=SecurityReport(
            report_id="s",
            created_at=now,
            root=str(tmp_path),
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
    )
    assert green.inspection.files == ()
    qualified = qualify_pipeline(
        green, required_checks=("inspection", "security_scan"), requested_edit=True
    )
    assert qualified.gate == "FAIL"
    assert "empty change for a requested edit" in qualified.blockers

    diagnostic = qualify_pipeline(
        green, required_checks=("inspection", "security_scan"), requested_edit=False
    )
    assert diagnostic.gate == "PASS"


def _write(root: Path, name: str, data: str) -> str:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")
    return name


def test_pipeline_pass(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_pipeline(tmp_path, ["ok.py"])
    assert report.gate == "PASS"
    assert report.inspection.gate == "PASS"
    assert report.security.gate == "PASS"
    assert report.tests is None


def test_pipeline_fail_on_syntax(tmp_path: Path):
    _write(tmp_path, "bad.py", "def broken(:\n")
    report = run_pipeline(tmp_path, ["bad.py"])
    assert report.gate == "FAIL"


def test_pipeline_with_tests(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    # create a trivial test file
    (tmp_path / "test_ok.py").write_text(
        "def test_one():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    report = run_pipeline(tmp_path, ["ok.py"], run_tests_flag=True, test_paths=["test_ok.py"])
    assert report.gate == "PASS"
    assert report.tests is not None
    assert report.tests.gate == "PASS"
    assert "tests_not_run" not in report.caveats


def _skipped_test_report(root: Path):
    from datetime import UTC, datetime
    from uuid import uuid4

    from agency.forge.test_runner import TestReport

    return TestReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=str(root),
        workdir="<not-copied>",
        command=("go",),
        gate="SKIP",
        language="go",
        duration_s=0.0,
        note="go not available; tests skipped",
    )


def test_pipeline_fails_when_requested_tests_skipped(tmp_path: Path, monkeypatch):
    from agency.forge import pipeline

    _write(tmp_path, "ok.py", "x = 1\n")
    (tmp_path / "test_ok.py").write_text(
        "def test_one():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    monkeypatch.setattr(pipeline, "run_tests", lambda *_a, **_k: _skipped_test_report(tmp_path))
    report = run_pipeline(
        tmp_path,
        ["ok.py"],
        run_tests_flag=True,
        test_paths=["test_ok.py"],
        run_review_flag=False,
    )
    assert report.tests is not None
    assert report.tests.gate == "SKIP"
    assert report.gate == "FAIL"
    assert "tests_skipped" in report.caveats
    assert report.checks["tests"] == "skipped"
    assert "tests" in report.missing_evidence


def test_pipeline_checks_record_pass_fail_and_not_run(tmp_path: Path, monkeypatch):
    from agency.forge import pipeline

    _write(tmp_path, "ok.py", "x = 1\n")
    clean = run_pipeline(tmp_path, ["ok.py"], run_tests_flag=False, run_review_flag=False)
    assert clean.checks == {
        "inspection": "passed",
        "security_scan": "passed",
        "tests": "not_run",
        "review": "not_run",
    }
    assert set(clean.missing_evidence) == {"tests", "review"}

    monkeypatch.setattr(pipeline, "run_tests", lambda *_a, **_k: _skipped_test_report(tmp_path))
    skipped = run_pipeline(tmp_path, ["ok.py"], run_tests_flag=True, run_review_flag=False)
    assert skipped.checks["tests"] == "skipped"
    assert skipped.checks["inspection"] == "passed"


def test_pipeline_diagnostic_run_without_tests_passes(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_pipeline(tmp_path, ["ok.py"], run_tests_flag=False, run_review_flag=False)
    assert report.tests is None
    assert report.gate == "PASS"


def test_pipeline_security_baseline_allows_adjudicated_finding(tmp_path: Path):
    import json
    from datetime import UTC, datetime, timedelta

    from agency.forge.security_scan import finding_fingerprint, scan_changes

    root = tmp_path / "repo"
    root.mkdir()
    # SEC007 (subprocess) is baselinable; SEC001/SEC002/SEC005/SEC006 never are.
    _write(root, "bad.py", "import subprocess\nsubprocess.run(['ls'])\n")
    findings = scan_changes(root, ["bad.py"]).findings
    now = datetime.now(UTC)
    entries = [
        {
            "rule_id": f.rule_id,
            "path": f.path,
            "message": f.message,
            "content_sha": f.content_sha,
            "fingerprint": finding_fingerprint(f),
            "approver": "danny-owner",
            "reason": "adjudicated false positive, tracked upstream",
            "expires_at": (now + timedelta(days=30)).isoformat(),
        }
        for f in findings
    ]
    # Custody guard (FM-2 v3): the baseline must live OUTSIDE the scan root.
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "version": 3,
                "adjudicated_at": (now - timedelta(days=1)).isoformat(),
                "findings": entries,
            }
        ),
        encoding="utf-8",
    )
    report = run_pipeline(
        root,
        ["bad.py"],
        run_review_flag=False,
        security_baseline_path=baseline,
    )
    assert report.security.gate == "PASS"
    assert len(report.security.baselined_findings) == 1
    assert report.gate == "PASS"


def test_pipeline_persistence(tmp_path: Path):
    from agency.forge.pipeline import ForgePipelineStore

    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_pipeline(tmp_path, ["ok.py"])
    db = tmp_path / "p.db"
    store = ForgePipelineStore(db)
    store.save(report)
    store.close()
    reopened = ForgePipelineStore(db)
    try:
        loaded = reopened.load(report.report_id)
    finally:
        reopened.close()
    assert loaded is not None
    assert loaded.gate == report.gate


def test_pipeline_analyzes_unchanged_content_once_per_build(tmp_path, monkeypatch):
    from agency.forge import reviewer, security_scan

    monkeypatch.setattr(reviewer, "build_review_llm", lambda: None)
    original = security_scan._scan_python
    seen = []

    def count(path, text):
        seen.append(path)
        return original(path, text)

    monkeypatch.setattr(security_scan, "_scan_python", count)
    path = _write(tmp_path, "app.py", "x = 1\n")
    for build in (1, 2):
        report = run_pipeline(tmp_path, [path])
        assert report.gate == "PASS" and report.review is not None
        assert seen == [path] * build


def test_pipeline_rescans_same_size_edit_after_tests(tmp_path, monkeypatch):
    from agency.forge import pipeline, reviewer

    monkeypatch.setattr(reviewer, "build_review_llm", lambda: None)
    path = _write(tmp_path, "app.py", "x = 1\n")

    def mutate(*args, **kwargs):
        (tmp_path / path).write_text("x = )\n", encoding="utf-8")
        return _test_report("PASS", returncode=0)

    monkeypatch.setattr(pipeline, "run_tests", mutate)
    result = run_pipeline(tmp_path, [path], run_tests_flag=True)
    assert result.inspection.gate == "PASS"
    assert result.gate == "FAIL"
    assert any(f.rule_id == "SYNTAX" for f in result.review.findings)


def test_analysis_scope_refreshes_content_and_baseline(tmp_path):
    from agency.forge.analysis_scope import analysis_scope
    from agency.forge.security_scan import scan_changes

    path = _write(tmp_path, "app.py", "repr(1)\n")
    with analysis_scope():
        assert scan_changes(tmp_path, [path]).gate == "PASS"
        assert scan_changes(tmp_path, [path], baseline_path=tmp_path / "absent").gate == "FAIL"
        _write(tmp_path, path, "eval(1)\n")
        assert scan_changes(tmp_path, [path]).gate == "FAIL"

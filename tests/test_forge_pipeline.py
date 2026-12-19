"""Tests for Forge v2 pipeline."""

from __future__ import annotations

from pathlib import Path

from agency.forge import run_pipeline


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

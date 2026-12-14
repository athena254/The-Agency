"""Tests for Forge v2 static security scan."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agency.forge import scan_changes

_SUBPROCESS_RULE_IDS = {"SEC007", "SEC008", "SEC009", "SEC010"}


def _write(root: Path, name: str, data: str) -> str:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")
    return name


def test_clean_python_passes(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = scan_changes(tmp_path, ["ok.py"])
    assert report.gate == "PASS"
    assert report.findings == ()
    assert report.scanned_files == 1


def test_eval_flagged_critical(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    report = scan_changes(tmp_path, ["bad.py"])
    assert report.gate == "FAIL"
    assert any(f.rule_id == "SEC001" for f in report.findings)
    assert any(f.severity == "critical" for f in report.findings)


def test_hardcoded_secret_flagged(tmp_path: Path):
    _write(tmp_path, "cfg.py", 'API_KEY = "supersecretvalue1234"\n')
    report = scan_changes(tmp_path, ["cfg.py"])
    assert report.gate == "FAIL"
    assert any("SEC100" in f.rule_id for f in report.findings)


def test_subprocess_flagged(tmp_path: Path):
    _write(tmp_path, "run.py", "import subprocess\nsubprocess.run(['ls'])\n")
    report = scan_changes(tmp_path, ["run.py"])
    assert report.gate == "FAIL"
    assert any("SEC007" in f.rule_id for f in report.findings)


def test_subprocess_in_production_raises_high_and_blocks_pass(tmp_path: Path):
    _write(tmp_path, "run.py", "import subprocess\nsubprocess.run(['ls'])\n")
    report = scan_changes(tmp_path, ["run.py"])
    assert report.gate == "FAIL"
    assert any(f.rule_id == "SEC007" and f.severity == "high" for f in report.findings)


def test_all_subprocess_rules_still_flagged_in_production(tmp_path: Path):
    source = (
        "import subprocess\n"
        "subprocess.run(['ls'])\n"
        "subprocess.call(['ls'])\n"
        "subprocess.check_output(['ls'])\n"
        "subprocess.Popen(['ls'])\n"
    )
    _write(tmp_path, "run.py", source)
    report = scan_changes(tmp_path, ["run.py"])
    assert report.gate == "FAIL"
    assert {f.rule_id for f in report.findings} == _SUBPROCESS_RULE_IDS


@pytest.mark.parametrize(
    "name",
    [
        "test_cli.py",
        "cli_test.py",
        "conftest.py",
        "tests/helpers/cli.py",
        "testing/helpers/cli.py",
        "TESTS/helpers/cli.py",
    ],
)
def test_subprocess_in_test_files_raises_nothing(tmp_path: Path, name: str):
    _write(tmp_path, name, "import subprocess\nsubprocess.run(['ls'])\n")
    report = scan_changes(tmp_path, [name])
    assert report.gate == "PASS"
    assert report.findings == ()
    assert report.scanned_files == 1


def test_all_subprocess_rules_suppressed_in_test_file(tmp_path: Path):
    source = (
        "import subprocess\n"
        "subprocess.run(['ls'])\n"
        "subprocess.call(['ls'])\n"
        "subprocess.check_output(['ls'])\n"
        "subprocess.Popen(['ls'])\n"
    )
    _write(tmp_path, "test_cli.py", source)
    report = scan_changes(tmp_path, ["test_cli.py"])
    assert report.gate == "PASS"
    assert report.findings == ()


@pytest.mark.parametrize("name", ["test_cli.py", "cli_test.py", "tests/cli.py"])
def test_test_file_with_eval_still_flagged(tmp_path: Path, name: str):
    source = "import subprocess\nsubprocess.run(['ls'])\nresult = eval(user_input)\n"
    _write(tmp_path, name, source)
    report = scan_changes(tmp_path, [name])
    assert report.gate == "FAIL"
    assert any(f.rule_id == "SEC001" and f.severity == "critical" for f in report.findings)
    assert len(report.findings) == 1
    assert all(f.rule_id not in _SUBPROCESS_RULE_IDS for f in report.findings)


def test_path_traversal_rejected(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = scan_changes(tmp_path, ["../escape.py"])
    assert report.skipped_files >= 1


def test_empty_change_set_fails(tmp_path: Path):
    report = scan_changes(tmp_path, [])
    assert report.gate == "FAIL"


def test_secret_in_nonpython_flagged(tmp_path: Path):
    _write(tmp_path, "config.env", 'PASSWORD = "hunter2hunter2"\n')
    report = scan_changes(tmp_path, ["config.env"])
    assert report.gate == "FAIL"


def _baseline_for(tmp_path: Path, findings, name: str = "baseline.json") -> Path:
    from agency.forge.security_scan import finding_fingerprint

    entries = [
        {
            "rule_id": f.rule_id,
            "path": f.path,
            "message": f.message,
            "fingerprint": finding_fingerprint(f),
        }
        for f in findings
    ]
    target = tmp_path / name
    target.write_text(json.dumps({"version": 1, "findings": entries}), encoding="utf-8")
    return target


def test_baselined_finding_passes_and_is_listed(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    baseline = _baseline_for(tmp_path, scan_changes(tmp_path, ["bad.py"]).findings)
    report = scan_changes(tmp_path, ["bad.py"], baseline_path=baseline)
    assert report.gate == "PASS"
    assert report.findings == ()
    assert len(report.baselined_findings) == 1
    assert report.baselined_findings[0].rule_id == "SEC001"
    assert report.baselined_findings[0].path == "bad.py"


def test_baseline_ignores_line_movement(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    baseline = _baseline_for(tmp_path, scan_changes(tmp_path, ["bad.py"]).findings)
    _write(tmp_path, "bad.py", "# header\n# more\nresult = eval(user_input)\n")
    report = scan_changes(tmp_path, ["bad.py"], baseline_path=baseline)
    assert report.gate == "PASS"
    assert report.baselined_findings[0].line == 3


def test_new_finding_blocks_despite_baseline(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    baseline = _baseline_for(tmp_path, scan_changes(tmp_path, ["bad.py"]).findings)
    _write(tmp_path, "run.py", "import subprocess\nsubprocess.run(['ls'])\n")
    report = scan_changes(tmp_path, ["bad.py", "run.py"], baseline_path=baseline)
    assert report.gate == "FAIL"
    assert len(report.baselined_findings) == 1
    assert [f.rule_id for f in report.findings] == ["SEC007"]


def test_baseline_entry_for_other_path_does_not_match(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    _write(tmp_path, "other.py", "result = eval(user_input)\n")
    baseline = _baseline_for(tmp_path, scan_changes(tmp_path, ["other.py"]).findings)
    report = scan_changes(tmp_path, ["bad.py"], baseline_path=baseline)
    assert report.gate == "FAIL"
    assert report.baselined_findings == ()


def test_no_baseline_unchanged_blocking(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    report = scan_changes(tmp_path, ["bad.py"])
    assert report.gate == "FAIL"
    assert report.baselined_findings == ()
    assert [f.rule_id for f in report.findings] == ["SEC001"]


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"version": 2, "findings": []}),
        json.dumps(
            {
                "version": 1,
                "findings": [
                    {
                        "rule_id": "SEC001",
                        "path": "ok.py",
                        "message": "SEC001 eval() executes arbitrary code",
                        "fingerprint": "0" * 64,
                    }
                ],
            }
        ),
    ],
)
def test_malformed_baseline_fails_closed(tmp_path: Path, content: str):
    _write(tmp_path, "ok.py", "x = 1\n")
    baseline = tmp_path / "baseline.json"
    baseline.write_text(content, encoding="utf-8")
    report = scan_changes(tmp_path, ["ok.py"], baseline_path=baseline)
    assert report.gate == "FAIL"
    assert "baseline" in report.note.lower()
    assert report.baselined_findings == ()


def test_missing_baseline_fails_closed(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = scan_changes(tmp_path, ["ok.py"], baseline_path=tmp_path / "nope.json")
    assert report.gate == "FAIL"
    assert "baseline" in report.note.lower()


def test_baseline_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from agency.forge.security_scan import SECURITY_BASELINE_ENV

    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    baseline = _baseline_for(tmp_path, scan_changes(tmp_path, ["bad.py"]).findings)
    monkeypatch.setenv(SECURITY_BASELINE_ENV, str(baseline))
    report = scan_changes(tmp_path, ["bad.py"])
    assert report.gate == "PASS"
    assert len(report.baselined_findings) == 1


def test_persistence_not_required_here(tmp_path: Path):
    _write(tmp_path, "a.py", "print('hi')\n")
    r = scan_changes(tmp_path, ["a.py"])
    assert r.scanned_files == 1

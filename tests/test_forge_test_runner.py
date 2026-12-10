"""Tests for Forge's isolated test runner size accounting."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from agency.forge import test_runner


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'probe'\n", encoding="utf-8")
    (repo / "test_probe.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    return repo


def test_virtualenv_excluded_from_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    venv = repo / ".venv"
    venv.mkdir()
    (venv / "blob.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "PASS", report.note
    assert "size cap" not in report.note


def test_oversized_source_still_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    (repo / "large.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "ERROR"
    assert "size cap" in report.note


def test_git_source_copy_skips_ignored_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repo = _repo(tmp_path)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    venv = repo / ".venv"
    venv.mkdir()
    (venv / "blob.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "PASS", report.note
    assert "size cap" not in report.note


def test_git_source_cap_applies_to_source_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repo = _repo(tmp_path)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / "large.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "ERROR"
    assert "size cap" in report.note


def _go_component_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    component = repo / "components" / "x"
    component.mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[project]\nname = 'probe'\n", encoding="utf-8")
    (component / "go.mod").write_text("module example.com/x\n\ngo 1.21\n", encoding="utf-8")
    (component / "main_test.go").write_text(
        'package x\n\nimport "testing"\n\nfunc TestX(t *testing.T) {}\n',
        encoding="utf-8",
    )
    return repo


def test_detect_go_in_component_when_root_is_python(tmp_path: Path) -> None:
    repo = _go_component_repo(tmp_path)

    report = test_runner.run_tests(repo, ["components/x/main_test.go"])

    assert report.language == "go"
    if shutil.which("go") is None:
        assert report.gate == "SKIP"
    else:
        assert report.gate == "PASS", (report.stdout, report.stderr, report.note)


def test_language_override_wins(tmp_path: Path) -> None:
    repo = _go_component_repo(tmp_path)

    report = test_runner.run_tests(repo, ["components/x/main_test.go"], language="go")

    assert report.language == "go"
    if shutil.which("go") is None:
        assert report.gate == "SKIP"
    else:
        assert report.gate == "PASS", (report.stdout, report.stderr, report.note)


def test_root_python_unchanged(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.language == "python"
    assert report.gate == "PASS", (report.stdout, report.stderr, report.note)

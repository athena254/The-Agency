"""Strict-TDD tests for Phase 0a repository onboarding (adoption.py)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.adoption import AdapterDraft, detect_revival_mode, inspect_repository


def test_missing_path_raises_value_error(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    with pytest.raises(ValueError):
        inspect_repository(missing)


def _write(root: Path, rel: str, data: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")


def test_inspect_active_python_repo(tmp_path: Path) -> None:
    _write(tmp_path, "README.md", "# Demo\n")
    _write(tmp_path, "pyproject.toml", "[tool.pytest.ini_options]\ntestpaths = ['tests']\n")
    _write(tmp_path, "src/app.py", "x = 1\n")
    _write(tmp_path, "tests/test_app.py", "def test_x():\n    pass\n")
    now = int(time.time())
    _write(tmp_path, ".git/logs/HEAD", f"old new Author <a@b> {now} +0000\tcommit: init\n")

    draft = inspect_repository(tmp_path)

    assert "python" in draft.languages
    assert draft.test_command is not None
    assert draft.ci_detected is False
    assert draft.readme_present is True
    assert draft.revival_mode is False


def test_stale_repo_without_ci_enters_revival_mode(tmp_path: Path) -> None:
    _write(tmp_path, "README.md", "# Legacy\n")
    _write(tmp_path, "old.py", "x = 1\n")
    stale = int(time.time()) - 400 * 86400
    _write(tmp_path, ".git/logs/HEAD", f"old new Author <a@b> {stale} +0000\tcommit: old\n")

    draft = inspect_repository(tmp_path)

    assert draft.test_command is None
    assert draft.ci_detected is False
    assert draft.revival_mode is True
    assert draft.last_activity_days is not None
    assert draft.last_activity_days > 180


def test_file_cap_bounds_language_scan(tmp_path: Path) -> None:
    _write(tmp_path, "a.py", "x = 1\n")
    _write(tmp_path, "b.js", "let x = 1;\n")
    _write(tmp_path, "c.go", "package main\n")

    draft = inspect_repository(tmp_path, max_files=2)

    assert draft.languages == ["javascript", "python"]
    assert "go" not in draft.languages
    assert "cap_files_reached" in draft.evidence


def test_byte_cap_skips_config_contents(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", "[tool.pytest.ini_options]\ntestpaths = ['tests']\n")

    draft = inspect_repository(tmp_path, max_bytes=1)

    assert draft.test_command is None
    assert "cap_bytes_reached" in draft.evidence


def test_adoption_source_has_no_forbidden_calls() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "src" / "agency" / "forge" / "adoption.py"
    ).read_text(encoding="utf-8")
    for token in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert token not in source, f"forbidden token present: {token}"


def test_no_secret_values_leak_into_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "s3cr3t-never-leak-9f2a"
    monkeypatch.setenv("ADOPTION_PROBE_SECRET", secret)
    _write(tmp_path, ".env", f"API_KEY={secret}\n")
    _write(tmp_path, "README.md", "# Demo\n")

    draft = inspect_repository(tmp_path)
    blob = " ".join(draft.evidence) + " " + str(draft.model_dump())

    assert secret not in blob
    assert "API_KEY" not in blob
    assert "ADOPTION_PROBE_SECRET" not in blob


def test_adapter_draft_enforces_bounds() -> None:
    with pytest.raises(ValidationError):
        AdapterDraft(repo_path="x" * 201)
    with pytest.raises(ValidationError):
        AdapterDraft(repo_path="x", languages=["py"] * 21)
    with pytest.raises(ValidationError):
        AdapterDraft(repo_path="x", evidence=["e"] * 21)
    with pytest.raises(ValidationError):
        AdapterDraft(repo_path="x", languages=["x" * 201])


def test_detect_revival_mode_is_pure() -> None:
    stale = AdapterDraft(repo_path="x", last_activity_days=400)
    assert detect_revival_mode(stale) is True
    assert detect_revival_mode(stale.model_copy(update={"last_activity_days": 5})) is False
    assert detect_revival_mode(stale.model_copy(update={"test_command": "pytest"})) is False
    assert detect_revival_mode(stale.model_copy(update={"ci_detected": True})) is False
    assert detect_revival_mode(AdapterDraft(repo_path="x")) is True

"""Strict-TDD tests for Phase 1a spec gate (spec_gate.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.spec_gate import SpecBundle, check_spec_gate

REQUIRED = ("PRD.md", "challenge.md", "coverage.md", "architecture.md", "tasks.md")


def _write_spec(
    repo: Path,
    feature: str,
    *,
    files: tuple[str, ...] = REQUIRED,
    holdout: bool = True,
) -> None:
    spec_dir = repo / "specs" / feature
    spec_dir.mkdir(parents=True, exist_ok=True)
    for name in files:
        (spec_dir / name).write_text(f"# {name}\n", encoding="utf-8")
    if holdout:
        hd = repo / ".factory" / "holdout"
        hd.mkdir(parents=True, exist_ok=True)
        (hd / f"test_{feature}_hidden.py").write_text("# held out\n", encoding="utf-8")


def test_complete_spec_passes(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feature_one")

    bundle = check_spec_gate(tmp_path, "feature_one")

    assert bundle.complete is True
    assert bundle.feature == "feature_one"
    assert all(bundle.required_files.values())
    assert len(bundle.heldout_paths) >= 1
    assert bundle.reasons == []


@pytest.mark.parametrize("empty_name", REQUIRED)
def test_empty_file_makes_incomplete(tmp_path: Path, empty_name: str) -> None:
    _write_spec(tmp_path, "feat")
    (tmp_path / "specs" / "feat" / empty_name).write_text("   \n", encoding="utf-8")

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert empty_name in " ".join(bundle.reasons)


def test_oversized_file_makes_incomplete(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat")
    (tmp_path / "specs" / "feat" / "PRD.md").write_text("x" * 1_000_001, encoding="utf-8")

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert "PRD.md" in " ".join(bundle.reasons)


@pytest.mark.parametrize("bad", ["../x", "a/b", ".", "..", "a\\b", "", "x" * 65])
def test_invalid_feature_name_rejected(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError):
        check_spec_gate(tmp_path, bad)


def test_missing_repo_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        check_spec_gate(tmp_path / "does_not_exist", "feat")


def test_non_directory_repo_raises(tmp_path: Path) -> None:
    a_file = tmp_path / "not_a_dir.txt"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        check_spec_gate(a_file, "feat")


def test_holdout_list_is_bounded(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat", holdout=False)
    hd = tmp_path / ".factory" / "holdout"
    hd.mkdir(parents=True, exist_ok=True)
    for i in range(25):
        (hd / f"test_feat_{i}.py").write_text("# h", encoding="utf-8")

    bundle = check_spec_gate(tmp_path, "feat")

    assert len(bundle.heldout_paths) <= 20
    assert bundle.complete is True


@pytest.mark.parametrize("missing", REQUIRED)
def test_missing_file_makes_incomplete(tmp_path: Path, missing: str) -> None:
    files = tuple(n for n in REQUIRED if n != missing)
    _write_spec(tmp_path, "feat", files=files)

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert bundle.required_files[missing] is False
    assert missing in " ".join(bundle.reasons)


def test_no_holdout_makes_incomplete(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat", holdout=False)

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert any("holdout" in reason for reason in bundle.reasons)


def test_spec_gate_source_has_no_forbidden_calls() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "src" / "agency" / "forge" / "spec_gate.py"
    ).read_text(encoding="utf-8")
    for token in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert token not in source, f"forbidden token present: {token}"


def test_bundle_enforces_bounds_and_is_frozen() -> None:
    base = {"feature": "feat", "required_files": {}, "complete": False, "reasons": []}
    with pytest.raises(ValidationError):
        SpecBundle(**base, heldout_paths=["p"] * 21)
    with pytest.raises(ValidationError):
        SpecBundle(**{**base, "feature": "x" * 201})
    with pytest.raises(ValidationError):
        SpecBundle(**{**base, "reasons": ["r" * 201]})
    with pytest.raises(ValidationError):
        SpecBundle(**{**base, "unexpected": 1})
    frozen = SpecBundle(**base)
    with pytest.raises((ValidationError, TypeError)):
        frozen.complete = True

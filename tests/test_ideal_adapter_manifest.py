"""Tests for the bounded, fail-closed .factory/adapter.yaml manifest."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agency.forge.adapter_manifest import (
    AdapterManifest,
    load_adapter,
    validate_adapter,
    write_adapter,
)


def test_round_trip_preserves_all_fields(tmp_path: Path):
    manifest = AdapterManifest(
        version=1,
        build_command="python -m build",
        test_command="python -m pytest -q",
        lint_command="ruff check .",
        protected_paths=[".factory", "src/agency/forge/governance.py"],
        skill_profile=["python", "security-review"],
    )
    returned = write_adapter(tmp_path, manifest)
    assert returned.parent.name == ".factory"
    assert returned.name == "adapter.yaml"
    assert returned.is_file()
    loaded = load_adapter(tmp_path)
    assert loaded == manifest


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"bogus": "x"}, "bogus"),
        ({"version": 2}, "version"),
        ({"version": "1"}, "version"),
        ({"protected_paths": ["p"] * 21}, "protected_paths"),
        ({"skill_profile": ["s"] * 21}, "skill_profile"),
        ({"build_command": ""}, "build_command"),
        ({"test_command": "x" * 201}, "test_command"),
        ({"api_key": "abc"}, "api_key"),
        ({"password": "abc"}, "password"),
        ({"token": "abc"}, "token"),
        ({"secret": "abc"}, "secret"),
        ({"build_command": "sk-abcdef"}, "build_command"),
        ({"lint_command": "AKIAIOSFODNN7"}, "lint_command"),
        ({"skill_profile": ["good", "sk-leak"]}, "skill_profile"),
        ({"version": True}, "version"),
        ({"protected_paths": "not-a-list"}, "protected_paths"),
        ({"build_command": 123}, "build_command"),
    ],
)
def test_validate_rejects_invalid_data_naming_field(data: object, field: str):
    with pytest.raises(ValueError, match=re.escape(field)):
        validate_adapter(data)  # type: ignore[arg-type]


def test_validate_accepts_full_dict():
    parsed = validate_adapter(
        {
            "version": 1,
            "build_command": "python -m build",
            "test_command": "python -m pytest -q",
            "lint_command": "ruff check .",
            "protected_paths": [".factory"],
            "skill_profile": ["python"],
        }
    )
    assert parsed == AdapterManifest(
        version=1,
        build_command="python -m build",
        test_command="python -m pytest -q",
        lint_command="ruff check .",
        protected_paths=[".factory"],
        skill_profile=["python"],
    )


def test_load_missing_file_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_adapter(tmp_path)


def test_load_malformed_yaml_raises_value_error(tmp_path: Path):
    factory = tmp_path / ".factory"
    factory.mkdir()
    (factory / "adapter.yaml").write_text("build_command: [unterminated\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_adapter(tmp_path)


def test_write_refuses_overwrite_by_default(tmp_path: Path):
    write_adapter(tmp_path, AdapterManifest())
    with pytest.raises(FileExistsError):
        write_adapter(tmp_path, AdapterManifest(test_command="changed"))


def test_write_honours_overwrite(tmp_path: Path):
    write_adapter(tmp_path, AdapterManifest(test_command="first"))
    write_adapter(tmp_path, AdapterManifest(test_command="second"), overwrite=True)
    assert load_adapter(tmp_path).test_command == "second"


def test_write_validates_before_writing(tmp_path: Path):
    bad = AdapterManifest.model_construct(build_command="sk-leak")
    with pytest.raises(ValueError, match="build_command"):
        write_adapter(tmp_path, bad)
    assert not (tmp_path / ".factory" / "adapter.yaml").exists()


def test_source_has_no_process_execution():
    source = (
        Path(__file__).resolve().parents[1] / "src/agency/forge/adapter_manifest.py"
    ).read_text(encoding="utf-8")
    for forbidden in ("subprocess", "os.system", "eval(", "exec("):
        assert forbidden not in source

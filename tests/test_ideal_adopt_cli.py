"""Wiring proof: `forge adopt` drives the real Phase 0 modules end to end."""

from __future__ import annotations

import re

from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge.adapter_manifest import load_adapter

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _clean(text: str) -> str:
    return _ANSI.sub("", text)


def test_adopt_dry_run_writes_nothing(tmp_path) -> None:
    result = CliRunner().invoke(app, ["forge", "adopt", "--repo", str(tmp_path)])
    assert result.exit_code == 0, result.output
    output = _clean(result.output)
    assert "dry-run: nothing written" in output
    assert "languages:" in output
    assert not (tmp_path / ".factory").exists()


def test_adopt_write_creates_loadable_manifest(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.pytest]\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["forge", "adopt", "--repo", str(tmp_path), "--write"])
    assert result.exit_code == 0, result.output
    assert "wrote:" in _clean(result.output)
    stored = load_adapter(tmp_path)
    assert stored.version == 1
    assert stored.test_command == "python -m pytest"


def test_adopt_refuses_to_overwrite_an_adapter(tmp_path) -> None:
    factory_dir = tmp_path / ".factory"
    factory_dir.mkdir()
    adapter = factory_dir / "adapter.yaml"
    adapter.write_text("version: 1\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["forge", "adopt", "--repo", str(tmp_path), "--write"])
    assert result.exit_code == 1
    assert "already exists" in _clean(result.output)
    assert adapter.read_text(encoding="utf-8") == "version: 1\n"


def test_adopt_missing_repo_fails_closed(tmp_path) -> None:
    result = CliRunner().invoke(app, ["forge", "adopt", "--repo", str(tmp_path / "missing")])
    assert result.exit_code == 1
    assert "not a directory" in _clean(result.output)

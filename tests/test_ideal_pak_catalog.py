"""PAK catalog adapter tests: read-only mapping into the existing install plan."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from agency.agents.install import check
from agency.cli.main import app
from agency.factory.pak_catalog import (
    PAK_CATALOG_ENV,
    build_pak_sync_plan,
    configured_catalog_root,
    load_pak_catalog,
)


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "pak"
    root.mkdir()
    (root / "divisions.json").write_text(
        json.dumps({"divisions": {"research": {}, "security": {}}}),
        encoding="utf-8",
    )
    for domain, stem, name in (
        ("research", "researcher", "Researcher"),
        ("security", "auditor", "Auditor"),
    ):
        folder = root / domain
        folder.mkdir()
        (folder / f"{stem}.md").write_text(
            f"---\nname: {name}\ndescription: {name} specialist\n"
            'color: "#fff"\nemoji: "*"\n---\n\n# {name}\nBody.\n',
            encoding="utf-8",
        )
    return root


def test_catalog_maps_frontmatter_to_installed_agents(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "research" / "bad.md").write_text("no frontmatter", encoding="utf-8")
    report = load_pak_catalog(root)
    assert [a.id for a in report.agents] == ["researcher", "auditor"]
    assert report.agents[0].domain == "research"
    assert report.agents[0].prompt_id == "pak:research/researcher"
    assert report.skipped == ("research/bad.md",)


def test_unknown_division_is_skipped(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    folder = root / "unknown"
    folder.mkdir()
    (folder / "x.md").write_text(
        "---\nname: X\ndescription: Unknown division\n---\nBody\n", encoding="utf-8"
    )
    report = load_pak_catalog(root)
    assert all(agent.domain != "unknown" for agent in report.agents)
    assert "unknown/x.md" in report.skipped


def test_sync_plan_reuses_existing_install_model(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    plan = build_pak_sync_plan(root)
    assert len(plan.installs) == 2
    assert plan.repo_root == plan.all_repo_root == str(root.resolve())
    assert plan.install_from_main is False
    assert check(plan.get()) == ["researcher", "auditor"]
    assert plan.invert().installs == ()


def test_catalog_is_bring_your_own_and_off_by_default(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv(PAK_CATALOG_ENV, raising=False)
    assert configured_catalog_root() is None
    result = CliRunner().invoke(app, ["forge", "pak-sync"])
    assert result.exit_code == 0, result.output
    assert "not configured" in result.output

    root = _repo(tmp_path)
    monkeypatch.setenv(PAK_CATALOG_ENV, str(root))
    assert configured_catalog_root() == root
    configured = CliRunner().invoke(app, ["forge", "pak-sync"])
    assert configured.exit_code == 0, configured.output
    assert "agents: 2" in configured.output


def test_cli_preview_is_dry_run(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    result = CliRunner().invoke(app, ["forge", "pak-sync", "--repo", str(root)])
    assert result.exit_code == 0, result.output
    assert "agents: 2" in result.output
    assert "dry-run: no agents installed" in result.output
    assert not (root / "installed.json").exists()

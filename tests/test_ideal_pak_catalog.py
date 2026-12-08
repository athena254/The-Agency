"""PAK catalog adapter tests: read-only mapping into the existing install plan."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agency.agents.bootstrap import bootstrap_agents
from agency.agents.install import check
from agency.cli.main import app
from agency.factory.manager import AgentManager, InstalledAgent
from agency.factory.pak_catalog import (
    PAK_CATALOG_ENV,
    build_pak_sync_plan,
    configured_catalog_root,
    load_pak_catalog,
)
from agency.kernel.identity import IdentitySource, Role
from agency.kernel.policies import ActionClass
from agency.kernel.registry import AgentRegistry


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


# The exact legacy rows from data/agents/agents.yaml (read-only copy for
# seeding tmp manifests; tests never touch the real file).
_LEGACY_AGENTS: tuple[dict[str, str], ...] = (
    {
        "id": "coding-agent",
        "name": "Coding Agent",
        "version": "1.0.0",
        "domain": "coding",
        "prompt_id": "coding-agent",
        "description": "Bounded coding identity (code-edit, verify, inspect; L0-only).",
        "path": ".agent-prompts/agents/coding-agent.md",
        "modified_date": "2026-11-21T00:00:00+00:00",
    },
    {
        "id": "auto-71b41d6dd48dc58e",
        "name": "blacksmith",
        "version": "1.0.0",
        "domain": "forge",
        "prompt_id": "blacksmith",
        "description": "Forge manager and orchestrator; builds, dispatches and gates slices.",
        "path": "docs/agents/blacksmith.md",
        "modified_date": "2026-11-21T00:00:00+00:00",
    },
)


def _write_agent(root: Path, domain: str, stem: str, name: str, *, version: str = "") -> None:
    folder = root / domain
    folder.mkdir(parents=True, exist_ok=True)
    version_line = f"version: {version}\n" if version else ""
    text = (
        f"---\nname: {name}\ndescription: {name} specialist\n{version_line}---\n\n# {name}\nBody.\n"
    )
    (folder / f"{stem}.md").write_text(text, encoding="utf-8")


def _apply_repo(tmp_path: Path) -> tuple[Path, AgentManager]:
    """Tmp catalog with admissible research+design divisions + seeded manager."""
    root = tmp_path / "pak-apply"
    root.mkdir()
    (root / "divisions.json").write_text(
        json.dumps({"divisions": {"research": {}, "design": {}}}),
        encoding="utf-8",
    )
    _write_agent(root, "research", "researcher", "Researcher")
    _write_agent(root, "design", "designer", "Designer")
    manager = AgentManager(path=tmp_path / "agents.yaml")
    manager.save([InstalledAgent.from_dict(dict(entry)) for entry in _LEGACY_AGENTS])
    return root, manager


def _patch_cli_manifests(
    monkeypatch: pytest.MonkeyPatch, manager: AgentManager, tmp_path: Path
) -> Path:
    toml_path = tmp_path / "agents.toml"
    monkeypatch.setattr("agency.factory.manager.AGENTS_FILE", manager.path)
    monkeypatch.setattr("agency.factory.manager.AGENTS_TOML_FILE", toml_path)
    return toml_path


def _apply(root: Path, approver: str, manager: AgentManager) -> Any:
    # Local import: apply_pak_catalog does not exist until the GREEN step, and
    # a top-level import would break collection of the preview tests above.
    from agency.factory.pak_catalog import apply_pak_catalog

    return apply_pak_catalog(root, approver=approver, manager=manager)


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


# --- governed pak-sync apply (RED until --apply / apply_pak_catalog land) ----


def test_apply_happy_path_registers_in_tmp_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, manager = _apply_repo(tmp_path)
    toml_path = _patch_cli_manifests(monkeypatch, manager, tmp_path)
    result = CliRunner().invoke(
        app,
        ["forge", "pak-sync", "--repo", str(root), "--apply", "--approver", "Alice Approver"],
    )
    assert result.exit_code == 0, result.output
    assert "restart" in result.output.lower()
    assert str(manager.path) in result.output or str(manager.path.resolve()) in result.output

    rows = {agent.id: agent for agent in manager.load()}
    for dept_id, domain in (("research-department", "research"), ("design-department", "design")):
        dept = rows[dept_id]
        assert dept.role is Role.DOMAIN
        assert dept.parent_id is None
        assert dept.domain == domain
        assert dept.owner_id == "Alice Approver"
    for agent_id, dept_id, domain in (
        ("researcher", "research-department", "research"),
        ("designer", "design-department", "design"),
    ):
        agent = rows[agent_id]
        assert agent.role is Role.SPECIALIZED
        assert agent.role.value == "specialized"
        assert agent.parent_id == dept_id
        assert agent.domain == domain
        assert agent.identity_source is IdentitySource.APPROVED_MANIFEST
        assert agent.identity_source.value == "approved_manifest"
        assert agent.owner_id == "Alice Approver"
        assert agent.source_digest == ""
    assert "researcher" in toml_path.read_text(encoding="utf-8")
    assert "designer" in toml_path.read_text(encoding="utf-8")

    # Parents must be registered before their children (install plan order).
    order = [agent.id for agent in manager.load()]
    assert order.index("design-department") < order.index("designer")
    assert order.index("research-department") < order.index("researcher")

    # Bootstrap proof is scoped to the newly applied rows: the seeded legacy
    # entries are UNCLASSIFIED/UNKNOWN and admission refuses them (existing
    # behavior, unrelated to pak-sync apply), so bootstrapping the whole
    # seeded manifest would fail on the legacy rows before reaching new ones.
    legacy_ids = {entry["id"] for entry in _LEGACY_AGENTS}
    new_rows = [rows[agent_id] for agent_id in order if agent_id not in legacy_ids]
    bootstrap_manager = AgentManager(path=tmp_path / "bootstrap-agents.yaml")
    bootstrap_manager.save(new_rows)
    registry = AgentRegistry()
    bootstrapped = bootstrap_agents(
        registry,
        manager=bootstrap_manager,
        manifest_path=str(tmp_path / "missing-attachments.json"),
    )
    expected = {"research-department", "design-department", "researcher", "designer"}
    assert set(bootstrapped.installed_agents) == expected
    for agent_id in expected:
        registered = registry.get_required(agent_id)
        assert any(
            capability.name == agent_id and capability.max_level is ActionClass.L0_OBSERVATION
            for capability in registered.capabilities
        )


@pytest.mark.parametrize(
    "approver_args",
    [[], ["--approver", ""], ["--approver", "   "]],
    ids=["omitted", "empty", "blank"],
)
def test_apply_blank_approver_rejected_nothing_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, approver_args: list[str]
) -> None:
    root, manager = _apply_repo(tmp_path)
    _patch_cli_manifests(monkeypatch, manager, tmp_path)
    before = manager.path.read_bytes()
    result = CliRunner().invoke(
        app, ["forge", "pak-sync", "--repo", str(root), "--apply", *approver_args]
    )
    # "No such option" guard: rejection must come from approver validation,
    # not vacuously from the not-yet-implemented --apply option (exit 2).
    assert result.exit_code != 0, result.output
    assert "No such option" not in result.output
    assert manager.path.read_bytes() == before


# Exactly approvals.py _NON_HUMAN (lowercased match), including case variants.
@pytest.mark.parametrize(
    "approver",
    ["agent", "forge", "auto", "system", "cli", "bot", "none", "Agent", "BOT"],
)
def test_apply_generic_approver_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, approver: str
) -> None:
    root, manager = _apply_repo(tmp_path)
    _patch_cli_manifests(monkeypatch, manager, tmp_path)
    before = manager.path.read_bytes()
    result = CliRunner().invoke(
        app,
        ["forge", "pak-sync", "--repo", str(root), "--apply", "--approver", approver],
    )
    assert result.exit_code != 0, result.output
    assert "No such option" not in result.output
    assert manager.path.read_bytes() == before


def test_apply_is_idempotent_no_dupes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root, manager = _apply_repo(tmp_path)
    first = _apply(root, "Alice Approver", manager)
    assert set(first.applied) == {"researcher", "designer"}
    before = manager.path.read_bytes()
    count_before = len(manager.load())

    save_calls: list[int] = []
    real_save = AgentManager.save

    def counting_save(self: AgentManager, agents: Iterable[InstalledAgent]) -> None:
        save_calls.append(1)
        real_save(self, agents)

    monkeypatch.setattr(AgentManager, "save", counting_save)
    second = _apply(root, "Bob Approver", manager)
    assert second.applied == ()
    assert second.updated == ()
    assert second.departments == ()
    assert set(second.already_present) == {
        "researcher",
        "designer",
        "research-department",
        "design-department",
    }
    assert save_calls == []
    assert len(manager.load()) == count_before
    assert manager.path.read_bytes() == before


def test_apply_preserves_legacy_entries(tmp_path: Path) -> None:
    root, manager = _apply_repo(tmp_path)
    legacy_before = [agent.to_dict() for agent in manager.load()]
    assert legacy_before == [dict(entry) for entry in _LEGACY_AGENTS]
    report = _apply(root, "Alice Approver", manager)
    assert set(report.applied) == {"researcher", "designer"}
    after = manager.load()
    legacy_ids = {entry["id"] for entry in _LEGACY_AGENTS}
    assert [agent.to_dict() for agent in after if agent.id in legacy_ids] == legacy_before
    ids = [agent.id for agent in after]
    assert len(ids) == len(set(ids))


def test_apply_remaps_security_division(tmp_path: Path) -> None:
    root, manager = _apply_repo(tmp_path)
    divisions = json.loads((root / "divisions.json").read_text(encoding="utf-8"))
    divisions["divisions"]["security"] = {}
    (root / "divisions.json").write_text(json.dumps(divisions), encoding="utf-8")
    _write_agent(root, "security", "auditor", "Auditor")

    preview = CliRunner().invoke(app, ["forge", "pak-sync", "--repo", str(root)])
    assert preview.exit_code == 0, preview.output
    assert "agents: 3" in preview.output

    report = _apply(root, "Alice Approver", manager)
    assert report.skipped == ()
    rows = {agent.id: agent for agent in manager.load()}
    # "security" is retired from live routing (kernel policy), so the routing
    # domain is remapped; the catalog folder stays in prompt_id/path.
    assert "auditor" in rows
    assert rows["auditor"].domain == "security-operations"
    assert rows["auditor"].prompt_id == "pak:security/auditor"
    assert rows["auditor"].parent_id == "security-operations-department"
    assert rows["security-operations-department"].domain == "security-operations"
    assert ("auditor", "security->security-operations") in report.remapped
    assert ("security-operations-department", "security->security-operations") in report.remapped


def test_catalog_walks_nested_department_folders(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    nested = root / "research" / "sub"
    nested.mkdir()
    (nested / "deep.md").write_text(
        "---\nname: Deep\ndescription: Deep specialist\n---\nBody\n", encoding="utf-8"
    )
    report = load_pak_catalog(root)
    deep = next(agent for agent in report.agents if agent.id == "deep")
    assert deep.domain == "research"
    assert deep.prompt_id == "pak:research/sub/deep"
    assert deep.path == "research/sub/deep.md"
    preview = CliRunner().invoke(app, ["forge", "pak-sync", "--repo", str(root)])
    assert "agents: 3" in preview.output


def test_apply_migrates_flat_pak_rows(tmp_path: Path) -> None:
    root, manager = _apply_repo(tmp_path)
    legacy = [InstalledAgent.from_dict(dict(entry)) for entry in _LEGACY_AGENTS]
    flat = InstalledAgent(
        name="Researcher",
        id="researcher",
        version="1.0.0",
        domain="research",
        prompt_id="pak:research/researcher",
        description="Researcher specialist",
        path="research/researcher.md",
        modified_date="2026-01-01T00:00:00+00:00",
        role=Role.DOMAIN,
        owner_id="original-owner",
        identity_source=IdentitySource.APPROVED_MANIFEST,
    )
    manager.save(legacy + [flat])

    report = _apply(root, "Bob Approver", manager)

    assert "researcher" in report.updated
    assert "research-department" in report.departments
    rows = {agent.id: agent for agent in manager.load()}
    assert rows["researcher"].role is Role.SPECIALIZED
    assert rows["researcher"].parent_id == "research-department"
    # Existing ownership is preserved on migration; the new department
    # inherits it so the parent/child owner contract holds.
    assert rows["researcher"].owner_id == "original-owner"
    assert rows["research-department"].owner_id == "original-owner"
    legacy_ids = {entry["id"] for entry in _LEGACY_AGENTS}
    assert [agent.to_dict() for agent in manager.load() if agent.id in legacy_ids] == [
        dict(entry) for entry in _LEGACY_AGENTS
    ]


def test_apply_department_id_collision_fallback(tmp_path: Path) -> None:
    root, manager = _apply_repo(tmp_path)
    _write_agent(root, "research", "research-department", "Dept Agent")

    report = _apply(root, "Alice Approver", manager)

    rows = {agent.id: agent for agent in manager.load()}
    # The catalog agent keeps its stem id; the department takes a suffix and
    # every child of that division points at the resolved department id.
    assert rows["research-department"].prompt_id == "pak:research/research-department"
    assert rows["research-department"].parent_id == "research-department-2"
    assert rows["research-department-2"].role is Role.DOMAIN
    assert rows["researcher"].parent_id == "research-department-2"
    assert "research-department-2" in report.departments


def test_apply_skips_bad_version_and_preserves_catalog_skips(tmp_path: Path) -> None:
    root, manager = _apply_repo(tmp_path)
    # >32 chars: load_pak_catalog truncates version to 32, still not semver.
    _write_agent(
        root,
        "research",
        "badver",
        "Badver",
        version="not-semver-long-not-semver-long-1234567890",
    )
    _write_agent(root, "unknown", "x", "X")

    report = _apply(root, "Alice Approver", manager)
    assert ("badver", "invalid_version") in report.skipped
    assert "unknown/x.md" in report.catalog_skipped
    ids = {agent.id for agent in manager.load()}
    assert "badver" not in ids
    assert {"researcher", "designer"} <= ids
    assert set(report.applied) == {"researcher", "designer"}


def test_apply_without_catalog_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _catalog_root, manager = _apply_repo(tmp_path)
    _patch_cli_manifests(monkeypatch, manager, tmp_path)
    monkeypatch.delenv(PAK_CATALOG_ENV, raising=False)
    before = manager.path.read_bytes()
    result = CliRunner().invoke(
        app, ["forge", "pak-sync", "--apply", "--approver", "Alice Approver"]
    )
    assert result.exit_code != 0, result.output
    assert "No such option" not in result.output
    assert manager.path.read_bytes() == before


def test_save_leaves_no_tmp_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "agents.yaml"
    manager = AgentManager(path=path)
    agent = InstalledAgent.from_dict(dict(_LEGACY_AGENTS[0]))

    replace_calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def recording_replace(src: str | Path, dst: str | Path, **kwargs: Any) -> None:
        replace_calls.append((str(src), str(dst)))
        real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", recording_replace)
    manager.save([agent])

    assert replace_calls, "AgentManager.save must atomically os.replace a temp sibling"
    assert any(
        dst == str(path) and src != dst and Path(src).parent == path.parent
        for src, dst in replace_calls
    )
    for src, _dst in replace_calls:
        assert not Path(src).exists()
    assert manager.load() == [agent]

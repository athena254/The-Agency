"""Read-only adapter for an external PAK agent catalog.

The catalog is a plain repository of Markdown agent records with YAML
frontmatter, grouped into division directories. This module maps that format to
the Agency's existing InstalledAgent / PAKSyncInstallPlan model. It performs no
network calls, starts no processes and never applies a plan by itself.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from agency.agents.install import InstallPlanEntry, PAKSyncInstallPlan
from agency.factory.manager import AgentManager, InstalledAgent, parse_version
from agency.kernel.identity import Agent, Capability, IdentitySource, Role
from agency.kernel.identity_admission import assert_admissible
from agency.kernel.policies import ActionClass

MAX_AGENTS = 500
MAX_FILE_BYTES = 200_000
MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 1000
DEFAULT_VERSION = "1.0.0"
PAK_CATALOG_ENV = "AGENCY_PAK_CATALOG"

# Copied from agency.forge.approvals._NON_HUMAN (approvals.py:20); keep in sync there.
_NON_HUMAN = frozenset({"agent", "forge", "auto", "system", "cli", "bot", "none"})


def configured_catalog_root() -> Path | None:
    """Return the optional owner-supplied catalog path, or None if unset.

    Agency starts normally with no PAK catalog: this is a bring-your-own
    capability, never a startup requirement.
    """
    import os

    raw = os.environ.get(PAK_CATALOG_ENV, "").strip()
    return Path(raw).expanduser() if raw else None


@dataclass(frozen=True)
class CatalogReport:
    root: str
    agents: tuple[InstalledAgent, ...]
    skipped: tuple[str, ...]


@dataclass(frozen=True)
class PakApplyReport:
    root: str
    applied: tuple[str, ...]
    already_present: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]
    catalog_skipped: tuple[str, ...]


def _frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        raise ValueError("agent file must start with frontmatter")
    remainder = text[4:]
    end = remainder.find("\n---\n")
    if end < 0:
        raise ValueError("frontmatter is not closed")
    meta = yaml.safe_load(remainder[:end]) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be a mapping")  # noqa: TRY004
    return meta


def _load_divisions(root: Path) -> frozenset[str] | None:
    path = root / "divisions.json"
    if not path.is_file():
        return None
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("divisions"), dict):
        raise ValueError("divisions.json must contain a divisions mapping")  # noqa: TRY004
    return frozenset(str(key) for key in data["divisions"])


def load_pak_catalog(root: str | Path) -> CatalogReport:
    """Read a PAK repository and return bounded InstalledAgent records."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError(f"PAK repository is not a directory: {base}")
    divisions = _load_divisions(base)
    agents: list[InstalledAgent] = []
    skipped: list[str] = []
    seen: set[str] = set()

    for path in sorted(base.glob("*/*.md"))[:MAX_AGENTS]:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise ValueError("agent file too large")
            meta = _frontmatter(path.read_text(encoding="utf-8"))
            name = str(meta.get("name", "")).strip()
            description = str(meta.get("description", "")).strip()
            if not name or len(name) > MAX_NAME_CHARS:
                raise ValueError("invalid agent name")
            if not description or len(description) > MAX_DESCRIPTION_CHARS:
                raise ValueError("invalid agent description")
            domain = path.parent.name
            if divisions is not None and domain not in divisions:
                raise ValueError(f"unknown division: {domain}")
            stem = path.stem
            identifier = stem if stem not in seen else f"{domain}-{stem}"
            if identifier in seen:
                raise ValueError(f"duplicate agent id: {identifier}")
            seen.add(identifier)
            modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
            agents.append(
                InstalledAgent(
                    name=name,
                    id=identifier,
                    version=str(meta.get("version", DEFAULT_VERSION))[:32] or DEFAULT_VERSION,
                    domain=domain,
                    prompt_id=f"pak:{domain}/{stem}",
                    description=description,
                    path=path.relative_to(base).as_posix(),
                    modified_date=modified,
                )
            )
        except (ValueError, OSError, UnicodeError):
            skipped.append(path.relative_to(base).as_posix())
    return CatalogReport(str(base), tuple(agents), tuple(skipped))


def apply_pak_catalog(
    root: str | Path,
    *,
    approver: str,
    manager: AgentManager,
    toml_path: Path | None = None,
) -> PakApplyReport:
    """Apply a PAK catalog to the manifest under a named human approver."""
    approver = str(approver).strip()
    if not approver or approver.lower() in _NON_HUMAN:
        raise ValueError("a named human approver is required")
    report = load_pak_catalog(root)
    existing = manager.load()
    existing_ids = [agent.id for agent in existing]
    if len(existing_ids) != len(set(existing_ids)):
        raise ValueError("duplicate agent id in the installed-agent manifest")
    existing_id_set = set(existing_ids)

    applied: list[str] = []
    already_present: list[str] = []
    skipped: list[tuple[str, str]] = []
    accepted: list[InstalledAgent] = []
    for candidate in report.agents:
        if candidate.id in existing_id_set:
            already_present.append(candidate.id)
            continue
        agent = replace(
            candidate,
            role=Role.DOMAIN,
            identity_source=IdentitySource.APPROVED_MANIFEST,
            owner_id=approver,
        )
        try:
            parse_version(agent.version)
        except ValueError:
            skipped.append((agent.id, "invalid_version"))
            continue
        metadata: dict[str, Any] = {
            "name": agent.name,
            "version": agent.version,
            "domain": agent.domain,
            "prompt_id": agent.prompt_id,
            "description": agent.description,
            "path": agent.path,
            "modified_date": agent.modified_date,
        }
        if agent.source_digest:
            metadata["source_digest"] = agent.source_digest
        preflight = Agent(
            id=agent.id,
            name=agent.name,
            domain=agent.domain,
            capabilities=[Capability(name=agent.id, max_level=ActionClass.L0_OBSERVATION)],
            metadata=metadata,
            role=agent.role,
            owner_id=agent.owner_id,
            parent_id=None,
            identity_source=agent.identity_source,
        )
        decision = assert_admissible(preflight, existing=[])
        if not decision.admitted:
            skipped.append((agent.id, decision.code))
            continue
        accepted.append(agent)
        applied.append(agent.id)

    if accepted:
        manager.save(existing + accepted)
        if toml_path is not None:
            manager.write_toml(toml_path)
    return PakApplyReport(
        root=report.root,
        applied=tuple(applied),
        already_present=tuple(already_present),
        skipped=tuple(skipped),
        catalog_skipped=report.skipped,
    )


def build_pak_sync_plan(root: str | Path) -> PAKSyncInstallPlan:
    """Build a PAK sync plan. Dry-run only: never installs anything."""
    report = load_pak_catalog(root)
    return PAKSyncInstallPlan(
        installs=tuple(InstallPlanEntry(agent) for agent in report.agents),
        repo_root=report.root,
        install_from_main=False,
        all_repo_root=report.root,
    )


__all__ = [
    "MAX_AGENTS",
    "PAK_CATALOG_ENV",
    "CatalogReport",
    "PakApplyReport",
    "apply_pak_catalog",
    "build_pak_sync_plan",
    "configured_catalog_root",
    "load_pak_catalog",
]

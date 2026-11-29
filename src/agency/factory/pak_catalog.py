"""Read-only adapter for an external PAK agent catalog.

The catalog is a plain repository of Markdown agent records with YAML
frontmatter, grouped into division directories. This module maps that format to
the Agency's existing InstalledAgent / PAKSyncInstallPlan model. It performs no
network calls, starts no processes and never applies a plan by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from agency.agents.install import InstallPlanEntry, PAKSyncInstallPlan
from agency.factory.manager import InstalledAgent

MAX_AGENTS = 500
MAX_FILE_BYTES = 200_000
MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 1000
DEFAULT_VERSION = "1.0.0"
PAK_CATALOG_ENV = "AGENCY_PAK_CATALOG"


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
    "build_pak_sync_plan",
    "configured_catalog_root",
    "load_pak_catalog",
]

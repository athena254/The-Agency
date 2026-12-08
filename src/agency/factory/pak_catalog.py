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

_PAK_PROMPT_PREFIX = "pak:"
_DEPARTMENT_PROMPT_PREFIX = "pak-dept:"

#: Kernel policy retires these domains from live routing
#: (kernel/identity_admission.py:54). The catalog's folder name is kept in
#: prompt_id/path; only the routing domain is remapped at apply time.
_SECURITY_DOMAIN_REMAP: dict[str, str] = {"security": "security-operations"}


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
    departments: tuple[str, ...]
    updated: tuple[str, ...]
    already_present: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]
    catalog_skipped: tuple[str, ...]
    remapped: tuple[tuple[str, str], ...]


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


def _walk_agent_files(base: Path) -> list[Path]:
    """Every Markdown file under a division directory, at any depth.

    The first path component is the division; subfolders (e.g.
    ``game-development/unity/``) are walked recursively. ``.git`` is skipped
    (VCS internals, not catalog content); all other top-level directories are
    walked so unknown-division files are still reported as skipped.
    """
    files: list[Path] = []
    for top in sorted(base.iterdir()):
        if not top.is_dir() or top.name == ".git":
            continue
        files.extend(sorted(top.rglob("*.md")))
    return files


def load_pak_catalog(root: str | Path) -> CatalogReport:
    """Read a PAK repository and return bounded InstalledAgent records."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError(f"PAK repository is not a directory: {base}")
    divisions = _load_divisions(base)
    agents: list[InstalledAgent] = []
    skipped: list[str] = []
    seen: set[str] = set()

    for path in _walk_agent_files(base)[:MAX_AGENTS]:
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
            relative = path.relative_to(base)
            domain = relative.parts[0]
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
                    prompt_id=f"pak:{domain}/{relative.with_suffix('').relative_to(domain).as_posix()}",
                    description=description,
                    path=relative.as_posix(),
                    modified_date=modified,
                )
            )
        except (ValueError, OSError, UnicodeError):
            skipped.append(path.relative_to(base).as_posix())
    return CatalogReport(str(base), tuple(agents), tuple(skipped))


def _managed(row: InstalledAgent) -> bool:
    """True for rows this adapter owns (agent or department)."""
    return row.prompt_id.startswith((_PAK_PROMPT_PREFIX, _DEPARTMENT_PROMPT_PREFIX))


def _remapped_domain(domain: str) -> str:
    return _SECURITY_DOMAIN_REMAP.get(domain, domain)


def _unique_id(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    suffix = 2
    while f"{base}-{suffix}" in taken:
        suffix += 1
    return f"{base}-{suffix}"


def _preflight(row: InstalledAgent) -> Agent:
    """Runtime identity shape for admission checks (mirrors agents/install.py:42-57)."""
    metadata: dict[str, Any] = {
        "name": row.name,
        "version": row.version,
        "domain": row.domain,
        "prompt_id": row.prompt_id,
        "description": row.description,
        "path": row.path,
        "modified_date": row.modified_date,
    }
    if row.source_digest:
        metadata["source_digest"] = row.source_digest
    return Agent(
        id=row.id,
        name=row.name,
        domain=row.domain,
        capabilities=[Capability(name=row.id, max_level=ActionClass.L0_OBSERVATION)],
        metadata=metadata,
        role=row.role,
        owner_id=row.owner_id,
        parent_id=row.parent_id,
        identity_source=row.identity_source,
    )


def _domain_owner(domain: str, existing: list[InstalledAgent]) -> str:
    """Owner already recorded on this domain's imported agents, if any.

    A department created for agents that already exist must carry their owner
    (the admission contract requires parent and child owners to match).
    """
    for row in existing:
        if (
            row.prompt_id.startswith(_PAK_PROMPT_PREFIX)
            and row.owner_id
            and _remapped_domain(row.domain) == domain
        ):
            return row.owner_id
    return ""


def apply_pak_catalog(
    root: str | Path,
    *,
    approver: str,
    manager: AgentManager,
    toml_path: Path | None = None,
) -> PakApplyReport:
    """Apply a PAK catalog to the manifest under a named human approver.

    Each division becomes a parent ``DOMAIN`` department agent and every
    catalog agent becomes a ``SPECIALIZED`` child of it. Rows this adapter
    already owns are migrated in place (role/parent/domain refreshed, owner
    preserved); rows from other sources are never modified.
    """
    approver = str(approver).strip()
    if not approver or approver.lower() in _NON_HUMAN:
        raise ValueError("a named human approver is required")
    report = load_pak_catalog(root)
    existing = manager.load()
    existing_ids = [agent.id for agent in existing]
    if len(existing_ids) != len(set(existing_ids)):
        raise ValueError("duplicate agent id in the installed-agent manifest")
    existing_by_id = {agent.id: agent for agent in existing}
    # Department ids already in the manifest are reused on re-runs, so they do
    # not count as collisions when resolving this run's department ids.
    taken = {
        row.id for row in existing if not row.prompt_id.startswith(_DEPARTMENT_PROMPT_PREFIX)
    } | {candidate.id for candidate in report.agents}

    grouped: dict[str, list[InstalledAgent]] = {}
    division_by_domain: dict[str, str] = {}
    for candidate in report.agents:
        domain = _remapped_domain(candidate.domain)
        grouped.setdefault(domain, []).append(candidate)
        division_by_domain.setdefault(domain, candidate.domain)

    # Department parents first: children attach to them in the same pass.
    departments: dict[str, InstalledAgent] = {}
    remapped: list[tuple[str, str]] = []
    for domain in sorted(grouped):
        division = division_by_domain[domain]
        dept_id = _unique_id(f"{domain}-department", taken)
        taken.add(dept_id)
        departments[domain] = InstalledAgent(
            name=f"{domain} department",
            id=dept_id,
            version=DEFAULT_VERSION,
            domain=domain,
            prompt_id=f"{_DEPARTMENT_PROMPT_PREFIX}{domain}",
            description=f"Department parent for {len(grouped[domain])} {domain} PAK agents.",
            path=division,
            modified_date="",
            role=Role.DOMAIN,
            owner_id=_domain_owner(domain, existing) or approver,
            parent_id=None,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        )
        if division != domain:
            remapped.append((dept_id, f"{division}->{domain}"))

    # Deterministic desired order: departments, then agents by (domain, id).
    desired: list[tuple[str, InstalledAgent]] = [
        ("department", departments[domain]) for domain in sorted(departments)
    ]
    for candidate in sorted(report.agents, key=lambda a: (_remapped_domain(a.domain), a.id)):
        domain = _remapped_domain(candidate.domain)
        if candidate.domain != domain:
            remapped.append((candidate.id, f"{candidate.domain}->{domain}"))
        desired.append(
            (
                "agent",
                replace(
                    candidate,
                    domain=domain,
                    role=Role.SPECIALIZED,
                    parent_id=departments[domain].id,
                    identity_source=IdentitySource.APPROVED_MANIFEST,
                    owner_id=approver,
                ),
            )
        )

    applied: list[str] = []
    new_departments: list[str] = []
    updated: list[str] = []
    already_present: list[str] = []
    skipped: list[tuple[str, str]] = []
    managed_final: list[InstalledAgent] = []
    admitted_parents: dict[str, Agent] = {}

    for kind, row in desired:
        previous = existing_by_id.get(row.id)
        if previous is not None:
            if not _managed(previous):
                skipped.append((row.id, "id_collision"))
                continue
            row = replace(row, owner_id=previous.owner_id)
        try:
            parse_version(row.version)
        except ValueError:
            skipped.append((row.id, "invalid_version"))
            continue
        if kind == "department":
            decision = assert_admissible(_preflight(row), existing=[])
        else:
            parent = admitted_parents.get(row.domain)
            decision = assert_admissible(
                _preflight(row), existing=[parent] if parent is not None else []
            )
        if not decision.admitted:
            skipped.append((row.id, decision.code))
            continue
        if kind == "department":
            admitted_parents[row.domain] = _preflight(row)
        managed_final.append(row)
        if previous is None:
            (new_departments if kind == "department" else applied).append(row.id)
        elif row == previous:
            already_present.append(row.id)
        else:
            updated.append(row.id)

    # Keep unmanaged (legacy) rows in their original order; keep rows this
    # adapter no longer has a catalog entry for rather than deleting them.
    final_ids = {row.id for row in managed_final}
    departments_final = [
        row for row in managed_final if row.prompt_id.startswith(_DEPARTMENT_PROMPT_PREFIX)
    ]
    agents_final = [row for row in managed_final if row.prompt_id.startswith(_PAK_PROMPT_PREFIX)]
    for row in existing:
        if not _managed(row) or row.id in final_ids:
            continue
        if row.prompt_id.startswith(_DEPARTMENT_PROMPT_PREFIX):
            departments_final.append(row)
        else:
            agents_final.append(row)
    legacy = [row for row in existing if not _managed(row)]
    final_manifest = (
        legacy
        + sorted(departments_final, key=lambda r: (r.domain, r.id))
        + sorted(agents_final, key=lambda r: (r.domain, r.id))
    )

    if final_manifest != existing:
        manager.save(final_manifest)
        if toml_path is not None:
            manager.write_toml(toml_path)
    settled = set(applied) | set(new_departments) | set(updated) | set(already_present)
    return PakApplyReport(
        root=report.root,
        applied=tuple(applied),
        departments=tuple(new_departments),
        updated=tuple(updated),
        already_present=tuple(already_present),
        skipped=tuple(skipped),
        catalog_skipped=report.skipped,
        remapped=tuple((row_id, note) for row_id, note in remapped if row_id in settled),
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

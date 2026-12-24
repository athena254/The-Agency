"""Bounded, read-only maintenance candidate engine for Phase 4.

Candidates are built only from supplied signals; nothing is discovered by
shelling out, dynamically executing code, writing to a queue or editing a repo.
This module is pure Python and side-effect free beyond the report it returns.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agency.forge.ci_feedback import is_valid_approver, redact_secrets

BoundedStr = Annotated[str, StringConstraints(max_length=200)]

MAX_CANDIDATES = 20
_CAVEAT_DRY_RUN = "dry_run_no_effect"
_CAVEAT_APPROVER = "non_named_approver"

# Optional fixture metadata carried on signals; never a candidate key input.
_METADATA_KEYS: tuple[str, ...] = (
    "source_id",
    "deployment_revision",
    "timestamp",
    "severity",
    "release",
    "owner",
)

_KIND_SIGNAL_KEYS: dict[str, str] = {
    "dependency_scan": "ci_failure",
    "doc_updater": "missing_readme_sections",
    "revival_check": "stale_days",
    "security_reaudit": "security_finding",
    "consolidation_scan": "duplication",
    "performance_check": "performance_regression",
}


def _make_key(kind: str, repo: str, source: str, evidence_ref: str) -> str:
    raw = f"{kind}|{repo}|{source}|{evidence_ref}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _as_items(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (set, frozenset)):
        raw_items = sorted(str(item) for item in value)
    elif isinstance(value, (list, tuple)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = [str(value)]
    return [item.strip()[:200] for item in raw_items if item.strip()]


def _metadata(signals: Mapping[str, object] | None) -> dict[str, str]:
    """Redacted, bounded fixture metadata from signals; empty when absent."""
    if not signals:
        return {}
    values: dict[str, str] = {}
    for name in _METADATA_KEYS:
        raw = signals.get(name)
        if raw in (None, "", [], ()):
            continue
        text = redact_secrets(raw).strip()[:200]
        if text:
            values[name] = text
    return values


MAINTENANCE_KINDS: tuple[str, ...] = (
    "dependency_scan",
    "security_reaudit",
    "consolidation_scan",
    "performance_check",
    "doc_updater",
    "revival_check",
)


class MaintenanceCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: BoundedStr
    kind: BoundedStr
    title: BoundedStr
    rationale: BoundedStr
    source: BoundedStr
    repo: BoundedStr
    evidence_ref: BoundedStr
    source_id: BoundedStr = ""
    deployment_revision: BoundedStr = ""
    timestamp: BoundedStr = ""
    severity: BoundedStr = ""
    release: BoundedStr = ""
    owner: BoundedStr = ""


class MaintenanceReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: BoundedStr
    repo: BoundedStr
    candidates: tuple[MaintenanceCandidate, ...] = Field(
        default_factory=tuple, max_length=MAX_CANDIDATES
    )
    caveats: tuple[str, ...] = Field(default_factory=tuple)
    dry_run: bool = True
    approver: BoundedStr = ""


def plan_maintenance(
    repo: Path,
    kind: str,
    *,
    dry_run: bool = True,
    approver: str = "",
    signals: Mapping[str, object] | None = None,
) -> MaintenanceReport:
    """Return a bounded, side-effect-free maintenance report."""
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")
    if kind not in MAINTENANCE_KINDS:
        raise ValueError(f"unknown maintenance kind: {kind}")
    repo_name = str(repo)[:200]
    caveats: list[str] = []
    if dry_run:
        caveats.append(_CAVEAT_DRY_RUN)
    named = str(approver).strip()[:200]
    if not is_valid_approver(named):
        caveats.append(_CAVEAT_APPROVER)
        named = ""
    source = _KIND_SIGNAL_KEYS.get(kind, "")
    items = _as_items(signals.get(source)) if source and signals else []
    metadata = _metadata(signals)
    candidates: list[MaintenanceCandidate] = []
    seen: set[str] = set()
    for item in items:
        evidence_ref = f"{source}:{item}"[:200]
        key = _make_key(kind, repo_name, source, evidence_ref)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            MaintenanceCandidate(
                key=key,
                kind=kind,
                title=f"{kind}: {source}"[:200],
                rationale=f"{source} signal: {item}"[:200],
                source=source,
                repo=repo_name,
                evidence_ref=evidence_ref,
                **metadata,
            )
        )
        if len(candidates) >= MAX_CANDIDATES:
            break

    return MaintenanceReport(
        kind=kind,
        repo=repo_name,
        candidates=tuple(candidates),
        caveats=tuple(caveats),
        dry_run=dry_run,
        approver=named,
    )


__all__ = ["MAINTENANCE_KINDS", "MaintenanceCandidate", "MaintenanceReport", "plan_maintenance"]

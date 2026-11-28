"""Bounded, read-only spec gate for Phase 1a.

Pure Python: no shelling out, no dynamic code execution, no dynamic imports.
Never edits the target repository; it only reads spec and holdout paths.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

BoundedStr = Annotated[str, StringConstraints(max_length=200)]

REQUIRED_FILES = ("PRD.md", "challenge.md", "coverage.md", "architecture.md", "tasks.md")
MAX_HELD_OUT = 20
MAX_FILE_BYTES = 1_000_000
_HOLDOUT_RELATIVE = Path(".factory") / "holdout"
_FEATURE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


class SpecBundle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: BoundedStr
    required_files: dict[str, bool]
    heldout_paths: list[BoundedStr] = Field(default_factory=list, max_length=MAX_HELD_OUT)
    complete: bool
    reasons: list[BoundedStr] = Field(default_factory=list, max_length=MAX_HELD_OUT)


def _file_issue(path: Path, name: str) -> str | None:
    """Return a reason string when ``path`` is not a valid spec file, else None."""
    if not path.is_file():
        return f"missing required file: {name}"
    try:
        size = path.stat().st_size
    except OSError:
        return f"unreadable required file: {name}"
    if size > MAX_FILE_BYTES:
        return f"oversized required file: {name}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return f"unreadable required file: {name}"
    if not text.strip():
        return f"empty required file: {name}"
    return None


def check_spec_gate(repo: Path, feature: str, *, spec_root: str = "specs") -> SpecBundle:
    """Return a bounded report on whether ``feature`` has a complete spec."""
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")
    if not isinstance(feature, str) or not _FEATURE_RE.fullmatch(feature):
        raise ValueError(f"invalid feature name: {feature!r}")
    spec_dir = repo / spec_root / feature
    issues = {name: _file_issue(spec_dir / name, name) for name in REQUIRED_FILES}
    required_files = {name: issue is None for name, issue in issues.items()}

    heldout_paths: list[str] = []
    holdout_root = repo / _HOLDOUT_RELATIVE
    if holdout_root.is_dir():
        for path in holdout_root.iterdir():
            if len(heldout_paths) >= MAX_HELD_OUT:
                break
            if path.is_file() and feature in path.name:
                heldout_paths.append(str(path))
        heldout_paths.sort()

    reasons = [issue for issue in issues.values() if issue is not None]
    if not heldout_paths:
        reasons.append("missing holdout test path")
    complete = all(required_files.values()) and bool(heldout_paths)

    return SpecBundle(
        feature=feature,
        required_files=required_files,
        heldout_paths=heldout_paths,
        complete=complete,
        reasons=reasons,
    )


def holdout_scenarios(
    bundle: SpecBundle,
    *,
    repo: Path,
    interpreter: str = "",
) -> tuple[dict[str, object], ...]:
    """Map a bundle's heldout paths to bounded, runnable scenario dicts.

    Pure: no execution and no I/O beyond path arithmetic. Commands are
    relative to ``repo`` so a holdout runner can execute them inside its
    isolated copy rather than in the worker's live tree.
    """
    root = Path(repo).resolve()
    exe = interpreter or sys.executable
    scenarios: list[dict[str, object]] = []
    for raw in bundle.heldout_paths[:MAX_HELD_OUT]:
        path = Path(raw)
        try:
            relative = str(path.resolve().relative_to(root))
        except ValueError:
            continue
        scenarios.append({"name": path.stem[:64], "command": (exe, relative)})
    return tuple(scenarios)

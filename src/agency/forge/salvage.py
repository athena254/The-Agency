"""Forge salvage: copy verified work out of a failed job's worktree.

A job may FAIL at the gate while its worktree contains good, test-passing
work. Salvage makes recovering that work explicit and safe: only worktrees
inside a ``*-worktrees`` area are considered, changed paths are taken from
git, protected/unsafe paths are refused, an optional verification command
must pass in the worktree, and only the listed files are copied back into
the repo. Nothing is ever deleted and failures are reported, never raised.

Callers may pass ``declared_paths`` to scope the copy to the job's intended
files (a worktree branched from an older base can carry unrelated drift).
Only changed paths matching a declared entry — an exact file path or a
directory prefix — are copied; the rest are still reported in
``changed_paths`` and counted as skipped in the detail. An empty or
degenerate declared scope is refused rather than silently copying nothing
or everything.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from agency.forge.protected_paths import is_protected

_MAX_OUTPUT_CHARS = 2000
_GIT_TIMEOUT_CAP_S = 60


class SalvageReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["SALVAGED", "REFUSED", "VERIFY_FAILED"]
    changed_paths: tuple[str, ...] = ()
    copied_paths: tuple[str, ...] = ()
    detail: str = ""
    worktree_path: str = ""


def _report(
    status: Literal["SALVAGED", "REFUSED", "VERIFY_FAILED"],
    worktree_path: Path,
    *,
    detail: str,
    changed_paths: tuple[str, ...] = (),
    copied_paths: tuple[str, ...] = (),
) -> SalvageReport:
    return SalvageReport(
        status=status,
        changed_paths=changed_paths,
        copied_paths=copied_paths,
        detail=detail,
        worktree_path=str(worktree_path),
    )


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _bounded(output: str) -> str:
    return output[:_MAX_OUTPUT_CHARS]


def _parse_porcelain(output: str) -> tuple[str, ...]:
    paths: list[str] = []
    for line in output.splitlines():
        if len(line) < 4:
            continue
        codes = line[:2]
        rest = line[3:].strip()
        if not rest:
            continue
        if "D" in codes:
            continue
        if " -> " in rest:
            rest = rest.rsplit(" -> ", 1)[-1].strip()
        if len(rest) >= 2 and rest.startswith('"') and rest.endswith('"'):
            rest = rest[1:-1]
        if rest:
            paths.append(rest)
    return tuple(paths)


def _unsafe_or_protected(path_text: str) -> str | None:
    if Path(path_text).is_absolute() or path_text.startswith(("/", "\\")):
        return "absolute path"
    if len(path_text) >= 2 and path_text[1] == ":":
        return "absolute path"
    segments = path_text.replace("\\", "/").split("/")
    if ".." in segments:
        return "path contains '..'"
    if is_protected(path_text):
        return "protected path"
    return None


def _normalize_scope_path(path_text: str) -> str:
    normalized = path_text.replace("\\", "/").rstrip("/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _in_declared_scope(path_text: str, declared_scope: tuple[str, ...]) -> bool:
    normalized = _normalize_scope_path(path_text)
    return any(
        normalized == entry or normalized.startswith(f"{entry}/") for entry in declared_scope
    )


def salvage_worktree(
    repo_root: Path,
    worktree_path: Path,
    *,
    verify_command: tuple[str, ...] | None = None,
    timeout_s: int = 300,
    declared_paths: tuple[str, ...] | None = None,
) -> SalvageReport:
    """Copy verified changed files from ``worktree_path`` into ``repo_root``.

    Refuses worktrees outside a ``*-worktrees`` area, unsafe or protected
    changed paths, and worktrees with no changes. When ``verify_command``
    is given it must exit 0 in the worktree before anything is copied.

    ``declared_paths=None`` (default) copies every changed path, as before.
    When given, only changed paths matching a declared entry — an exact
    file path or a directory prefix, with ``\\`` normalised to ``/`` and a
    trailing ``/`` tolerated — are copied; non-matching paths still appear
    in ``changed_paths`` and the detail reports how many were skipped as
    outside the declared scope. An empty or degenerate ``declared_paths``
    (e.g. ``"."``, a ``..`` segment, or an absolute path) is a caller error
    and is refused (nothing copied). Safety checks still apply to
    the whole changed set, declared or not.
    All failures are returned as a report; this never raises.
    """
    try:
        return _salvage_worktree(
            repo_root, worktree_path, verify_command, timeout_s, declared_paths
        )
    except Exception as exc:  # noqa: BLE001 - never raise: surface as a refusal report
        return _report("REFUSED", worktree_path, detail=f"salvage failed unexpectedly: {exc}")


def _salvage_worktree(
    repo_root: Path,
    worktree_path: Path,
    verify_command: tuple[str, ...] | None,
    timeout_s: int,
    declared_paths: tuple[str, ...] | None,
) -> SalvageReport:
    if not worktree_path.is_dir():
        return _report(
            "REFUSED",
            worktree_path,
            detail=f"worktree not found or not a directory: {worktree_path}",
        )
    if not repo_root.is_dir():
        return _report(
            "REFUSED", worktree_path, detail=f"repo root not found or not a directory: {repo_root}"
        )

    repo_resolved = repo_root.resolve()
    worktree_resolved = worktree_path.resolve()
    expected_parent = repo_resolved.parent / f"{repo_resolved.name}-worktrees"
    parent = worktree_resolved.parent
    if parent != expected_parent and not parent.name.endswith("-worktrees"):
        return _report(
            "REFUSED",
            worktree_path,
            detail=(
                "worktree is not inside a '-worktrees' area "
                f"(expected under {expected_parent}): {worktree_path}"
            ),
        )

    git_timeout = max(1, min(timeout_s, _GIT_TIMEOUT_CAP_S))
    try:
        git_result = subprocess.run(
            [
                "git",
                "-C",
                str(worktree_resolved),
                "status",
                "--porcelain",
                "--untracked-files=all",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=git_timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return _report("REFUSED", worktree_path, detail=f"git status failed in worktree: {exc}")
    if git_result.returncode != 0:
        detail = _bounded(
            f"git status failed with exit code {git_result.returncode}: "
            f"{_as_text(git_result.stderr) or _as_text(git_result.stdout)}"
        )
        return _report("REFUSED", worktree_path, detail=detail)

    changed_paths = _parse_porcelain(git_result.stdout)
    if not changed_paths:
        return _report("REFUSED", worktree_path, detail="no changes in worktree")

    for path_text in changed_paths:
        problem = _unsafe_or_protected(path_text)
        if problem is not None:
            return _report(
                "REFUSED",
                worktree_path,
                detail=f"refusing unsafe or protected changed path ({problem}): {path_text}",
                changed_paths=changed_paths,
            )
        if not (worktree_resolved / path_text).exists():
            return _report(
                "REFUSED",
                worktree_path,
                detail=f"changed path missing in worktree: {path_text}",
                changed_paths=changed_paths,
            )

    declared_scope: tuple[str, ...] | None = None
    if declared_paths is not None:
        declared_scope = tuple(_normalize_scope_path(entry) for entry in declared_paths)
        if not declared_scope:
            return _report(
                "REFUSED",
                worktree_path,
                detail=(
                    "refusing salvage with empty declared_paths scope: "
                    "nothing declared, nothing copied"
                ),
                changed_paths=changed_paths,
            )
        invalid_entry = next(
            (
                entry
                for entry in declared_scope
                if not entry
                or entry == "."
                or entry.startswith(("/", "\\"))
                or (len(entry) >= 2 and entry[1] == ":")
                or ".." in entry.split("/")
            ),
            None,
        )
        if invalid_entry is not None:
            return _report(
                "REFUSED",
                worktree_path,
                detail=(
                    "refusing salvage with invalid declared_paths scope: "
                    f"{invalid_entry!r} is not a usable declared path"
                ),
                changed_paths=changed_paths,
            )

    if verify_command:
        verify_detail = _run_verification(worktree_resolved, verify_command, timeout_s)
        if verify_detail is not None:
            return _report(
                "VERIFY_FAILED",
                worktree_path,
                detail=verify_detail[:_MAX_OUTPUT_CHARS],
                changed_paths=changed_paths,
            )

    copied: list[str] = []
    skipped_changed = 0
    try:
        for path_text in changed_paths:
            source = worktree_resolved / path_text
            copied_before = len(copied)
            if source.is_dir() and not source.is_symlink():
                for file in sorted(p for p in source.rglob("*") if p.is_file()):
                    relative = file.relative_to(worktree_resolved).as_posix()
                    if declared_scope is not None and not _in_declared_scope(
                        relative, declared_scope
                    ):
                        continue
                    destination = repo_resolved / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file, destination)
                    copied.append(relative)
            elif declared_scope is None or _in_declared_scope(path_text, declared_scope):
                destination = repo_resolved / path_text
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                copied.append(path_text)
            if declared_scope is not None and len(copied) == copied_before:
                skipped_changed += 1
    except OSError as exc:
        return _report(
            "REFUSED",
            worktree_path,
            detail=f"copy failed after {len(copied)} file(s): {exc}",
            changed_paths=changed_paths,
            copied_paths=tuple(copied),
        )

    prefix = "verification passed; " if verify_command else ""
    scope_note = ""
    if declared_scope is not None:
        scope_note = (
            f"; declared scope: skipped {skipped_changed} changed path(s) outside declared scope"
        )
    return _report(
        "SALVAGED",
        worktree_path,
        detail=f"{prefix}salvaged {len(copied)} file(s) from worktree into repo{scope_note}",
        changed_paths=changed_paths,
        copied_paths=tuple(copied),
    )


def _run_verification(
    worktree_resolved: Path, verify_command: tuple[str, ...], timeout_s: int
) -> str | None:
    """Return a failure detail string, or None when verification passes."""
    try:
        result = subprocess.run(
            list(verify_command),
            cwd=str(worktree_resolved),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        output = _bounded(_as_text(exc.stdout) + _as_text(exc.stderr))
        return f"verification timed out after {timeout_s}s: {output}"
    except (OSError, ValueError) as exc:
        return f"verification could not run ({verify_command[0] if verify_command else ''}): {exc}"
    if result.returncode != 0:
        output = _bounded(_as_text(result.stdout) + _as_text(result.stderr))
        return f"verification failed with exit code {result.returncode}: {output}"
    return None


def find_job_worktrees(worktree_root: Path, job_id_prefix: str) -> list[Path]:
    """List ``blacksmith-<prefix>-*`` dirs under ``worktree_root``, newest first."""
    if not worktree_root.is_dir():
        return []
    candidates = [
        path for path in worktree_root.glob(f"blacksmith-{job_id_prefix}-*") if path.is_dir()
    ]

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    return sorted(candidates, key=_mtime, reverse=True)


__all__ = ["SalvageReport", "find_job_worktrees", "salvage_worktree"]

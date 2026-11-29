"""Read-only staging of approved tracked files for the repository map.

Path guards, symlink/escape checks, regular-file checks and the per-file byte
cap come from the Forge inspection gate. This module only selects manifest
entries, applies caller-supplied aggregate caps and hashes the result.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Iterable
from pathlib import Path

from agency.forge.inspection import (
    FileRecord,
    _inspect_one,
    _rejects_for_name,
    _resolve_root,
    _symlink_or_escape,
)

POLICY_EXCLUDED_ROOTS = frozenset({".git", "src-worktrees", "data"})
DEFAULT_MAX_FILES = 2000
DEFAULT_MAX_BYTES = 32 * 1024 * 1024


class RepositoryMapStagingError(ValueError):
    """The requested staging cannot be produced safely."""


def _parts(raw: str) -> list[str]:
    return [part for part in raw.replace("\\", "/").split("/") if part not in ("", ".")]


def stage_snapshot(
    repo_root: Path,
    dest: Path,
    tracked: Iterable[str],
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> str:
    """Copy approved tracked regular files into ``dest``; return a manifest digest.

    Malformed (absolute or traversing) entries are rejected. Symlinks, policy
    roots, unsupported entries and files on disk that are not in ``tracked`` are
    skipped. The digest covers the canonical manifest and each file's content.
    """
    if max_files < 1 or max_bytes < 1:
        raise RepositoryMapStagingError("staging limits must be positive")
    real_root = _resolve_root(repo_root)
    destination = Path(dest)
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise RepositoryMapStagingError("staging destination must be empty")

    accepted: list[tuple[str, FileRecord]] = []
    total_bytes = 0
    seen: set[str] = set()
    for raw in tracked:
        if not isinstance(raw, str):
            continue
        reason = _rejects_for_name(raw)
        if reason is not None:
            raise RepositoryMapStagingError(f"staging path rejected: {reason}")
        parts = _parts(raw)
        if not parts or parts[0] in POLICY_EXCLUDED_ROOTS:
            continue
        candidate = real_root.joinpath(*parts)
        if _symlink_or_escape(real_root, candidate) is not None:
            continue
        record, denial = _inspect_one(real_root, raw)
        if record is None or denial is not None:
            continue
        key = os.path.normcase(record.path)
        if key in seen:
            continue
        if len(accepted) + 1 > max_files:
            raise RepositoryMapStagingError("staging exceeds file cap")
        if total_bytes + record.size_bytes > max_bytes:
            raise RepositoryMapStagingError("staging exceeds byte cap")
        seen.add(key)
        accepted.append((record.path, record))
        total_bytes += record.size_bytes

    ordered = sorted(accepted, key=lambda item: item[0])
    manifest = [
        {"path": path, "sha256": record.sha256, "size_bytes": record.size_bytes}
        for path, record in ordered
    ]
    digest = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    for path, record in ordered:
        source = real_root.joinpath(*_parts(path))
        target = destination.joinpath(*_parts(path))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied = target.read_bytes()
        if len(copied) != record.size_bytes or hashlib.sha256(copied).hexdigest() != record.sha256:
            raise RepositoryMapStagingError("staged content changed during copy")
        digest.update(bytes.fromhex(record.sha256))
    return digest.hexdigest()


__all__ = ["RepositoryMapStagingError", "stage_snapshot"]

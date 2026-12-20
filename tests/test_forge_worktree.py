"""Worktree branch-name validation for the IDE session branch shape.

The IDE service names its branch ``ide/<session id>`` and session IDs contain
an underscore (``ide_<hex>``). Git allows underscores in branch names, so the
validator must too; path traversal stays refused.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agency.forge.worktree import WorktreeError, create_worktree


def _repo(path: Path) -> Path:
    path.mkdir()
    (path / "file.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-q",
            "-m",
            "base",
        ],
        check=True,
    )
    return path


def test_underscore_branch_is_accepted(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    info = create_worktree(
        repo, "ide/ide_abc123", base_ref="HEAD", worktree_root=tmp_path / "wts"
    )
    assert Path(info.worktree_path).is_dir()


def test_traversal_branch_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    with pytest.raises(WorktreeError):
        create_worktree(repo, "../escape", base_ref="HEAD", worktree_root=tmp_path / "wts")

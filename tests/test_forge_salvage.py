"""Hermetic tests for the Forge salvage operation (git worktrees only)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from agency.forge.salvage import find_job_worktrees, salvage_worktree


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["git", "init", "-b", "main", str(repo)],
        ["git", "-C", str(repo), "config", "user.email", "t@t.com"],
        ["git", "-C", str(repo), "config", "user.name", "t"],
    ):
        subprocess.run(args, check=True, capture_output=True)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    return repo


def _make_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """Create repo with a sibling ``repo-worktrees`` area and a linked worktree."""
    repo = _git_repo(tmp_path)
    worktrees_root = tmp_path / "repo-worktrees"
    worktrees_root.mkdir()
    worktree = worktrees_root / "blacksmith-job1-a1-abc123"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", str(worktree), "-b", "salvage-test"],
        check=True,
        capture_output=True,
    )
    return repo, worktree


def _dirty_worktree(worktree: Path) -> None:
    (worktree / "README.md").write_text("modified\n", encoding="utf-8")
    new_file = worktree / "src" / "new.txt"
    new_file.parent.mkdir(parents=True, exist_ok=True)
    new_file.write_text("new content\n", encoding="utf-8")


def test_salvage_copies_verified_changes(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(
        repo,
        worktree,
        verify_command=(sys.executable, "-c", "import sys; sys.exit(0)"),
    )

    assert report.status == "SALVAGED", report.detail
    assert set(report.changed_paths) == {"README.md", "src/new.txt"}
    assert set(report.copied_paths) == {"README.md", "src/new.txt"}
    assert report.worktree_path == str(worktree)
    assert (repo / "README.md").read_text(encoding="utf-8") == "modified\n"
    assert (repo / "src" / "new.txt").read_text(encoding="utf-8") == "new content\n"


def test_salvage_refuses_unverified(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(
        repo,
        worktree,
        verify_command=(sys.executable, "-c", "import sys; sys.exit(1)"),
    )

    assert report.status == "VERIFY_FAILED"
    assert report.copied_paths == ()
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "src" / "new.txt").exists()


def test_salvage_refuses_outside_worktrees(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    outside = tmp_path / "outside" / "blacksmith-job1-a1-xyz"
    outside.mkdir(parents=True)
    (outside / "README.md").write_text("modified\n", encoding="utf-8")
    (outside / "evil.txt").write_text("evil\n", encoding="utf-8")

    report = salvage_worktree(repo, outside)

    assert report.status == "REFUSED"
    assert report.copied_paths == ()
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "evil.txt").exists()


def test_salvage_no_changes_refused(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)

    report = salvage_worktree(repo, worktree)

    assert report.status == "REFUSED"
    assert "no changes" in report.detail.lower()
    assert report.changed_paths == ()
    assert report.copied_paths == ()


def test_salvage_declared_paths_scopes_to_intended_only(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)
    (worktree / "drift.log").write_text("junk\n", encoding="utf-8")

    report = salvage_worktree(repo, worktree, declared_paths=("src\\new.txt",))

    assert report.status == "SALVAGED", report.detail
    assert set(report.changed_paths) == {"README.md", "src/new.txt", "drift.log"}
    assert report.copied_paths == ("src/new.txt",)
    assert (repo / "src" / "new.txt").read_text(encoding="utf-8") == "new content\n"
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "drift.log").exists()
    assert "declared" in report.detail.lower()
    assert "skipped 2" in report.detail.lower()


def test_salvage_declared_directory_prefix(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(repo, worktree, declared_paths=("src/",))

    assert report.status == "SALVAGED", report.detail
    assert set(report.changed_paths) == {"README.md", "src/new.txt"}
    assert report.copied_paths == ("src/new.txt",)
    assert (repo / "src" / "new.txt").read_text(encoding="utf-8") == "new content\n"
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert "skipped 1" in report.detail.lower()


def test_salvage_empty_declared_paths_refused(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(repo, worktree, declared_paths=())

    assert report.status == "REFUSED"
    assert "declared" in report.detail.lower()
    assert report.copied_paths == ()
    assert set(report.changed_paths) == {"README.md", "src/new.txt"}
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "src" / "new.txt").exists()


def test_salvage_declared_dot_refused(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(repo, worktree, declared_paths=(".",))

    assert report.status == "REFUSED"
    assert "declared" in report.detail.lower()
    assert report.copied_paths == ()
    assert set(report.changed_paths) == {"README.md", "src/new.txt"}
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "src" / "new.txt").exists()


def test_salvage_declared_dotdot_refused(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(repo, worktree, declared_paths=("../",))

    assert report.status == "REFUSED"
    assert "declared" in report.detail.lower()
    assert report.copied_paths == ()
    assert set(report.changed_paths) == {"README.md", "src/new.txt"}
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "src" / "new.txt").exists()


def test_salvage_declared_src_dotdot_refused(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)

    report = salvage_worktree(repo, worktree, declared_paths=("src/..",))

    assert report.status == "REFUSED"
    assert "declared" in report.detail.lower()
    assert report.copied_paths == ()
    assert set(report.changed_paths) == {"README.md", "src/new.txt"}
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "src" / "new.txt").exists()


def test_salvage_declared_prefix_boundary(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)
    drift = worktree / "src2" / "file.txt"
    drift.parent.mkdir(parents=True, exist_ok=True)
    drift.write_text("drift\n", encoding="utf-8")

    report = salvage_worktree(repo, worktree, declared_paths=("src",))

    assert report.status == "SALVAGED", report.detail
    assert set(report.changed_paths) == {"README.md", "src/new.txt", "src2/file.txt"}
    assert report.copied_paths == ("src/new.txt",)
    assert (repo / "src" / "new.txt").read_text(encoding="utf-8") == "new content\n"
    assert not (repo / "src2" / "file.txt").exists()
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"


def test_salvage_protected_path_refused_even_outside_scope(tmp_path: Path) -> None:
    repo, worktree = _make_worktree(tmp_path)
    _dirty_worktree(worktree)
    (worktree / ".env").write_text("SECRET=1\n", encoding="utf-8")

    report = salvage_worktree(repo, worktree, declared_paths=("src/new.txt",))

    assert report.status == "REFUSED"
    assert report.copied_paths == ()
    assert (repo / "README.md").read_text(encoding="utf-8") == "demo\n"
    assert not (repo / "src" / "new.txt").exists()
    assert not (repo / ".env").exists()


def test_find_job_worktrees_sorted_by_mtime_desc(tmp_path: Path) -> None:
    root = tmp_path / "repo-worktrees"
    root.mkdir()
    older = root / "blacksmith-job1-a1-old"
    newer = root / "blacksmith-job1-a2-new"
    other = root / "blacksmith-job2-a1-zzz"
    for path in (older, newer, other):
        path.mkdir()
    (root / "blacksmith-job1-notadir").write_text("x\n", encoding="utf-8")
    now = time.time()
    os.utime(older, (now - 100, now - 100))
    os.utime(newer, (now, now))

    found = find_job_worktrees(root, "job1")

    assert found == [newer, older]
    assert find_job_worktrees(tmp_path / "missing", "job1") == []

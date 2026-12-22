"""A10: a durable, base-bound candidate artifact of eligible changes."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from agency.forge.candidate import (
    CandidateRefused,
    UnsupportedFormatError,
    export_candidate,
    validate_paths,
    verify_candidate,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def _base_repo(tmp_path: Path) -> tuple[Path, str]:
    """A committed base plus one tracked edit, deletion, spaced edit and new file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "edit.txt").write_bytes(b"one\n")
    (repo / "delete.txt").write_bytes(b"gone\n")
    (repo / "names with spaces.txt").write_bytes(b"spaced\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    base = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "edit.txt").write_bytes(b"two\n")
    (repo / "delete.txt").unlink()
    (repo / "names with spaces.txt").write_bytes(b"spaced changed\n")
    (repo / "new_file.py").write_bytes(b"print('new')\n")
    return repo, base


def _fresh_checkout(repo: Path, base: str, tmp_path: Path) -> Path:
    fresh = tmp_path / "fresh"
    _git(repo, "worktree", "add", "--detach", "-q", str(fresh), base)
    return fresh


def test_export_is_base_bound_and_replayable(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    out = tmp_path / "artifacts" / "candidate.patch"
    artifact = export_candidate(repo, base, out)

    assert artifact.base_commit == base
    assert artifact.format == "git-patch"
    assert artifact.changed_paths == (
        "delete.txt",
        "edit.txt",
        "names with spaces.txt",
        "new_file.py",
    )
    payload = out.read_bytes()
    assert artifact.sha256 == hashlib.sha256(payload).hexdigest()
    assert artifact.size_bytes == len(payload)
    assert artifact.payload_path == str(out)
    assert b"deleted file mode" in payload
    assert b"new file mode" in payload
    assert b"names with spaces.txt" in payload
    verify_candidate(artifact)

    fresh = _fresh_checkout(repo, base, tmp_path)
    subprocess.run(
        ["git", "-C", str(fresh), "apply", "--check", str(out)],
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "-C", str(fresh), "apply", str(out)], check=True, capture_output=True)
    assert (fresh / "edit.txt").read_bytes() == b"two\n"
    assert not (fresh / "delete.txt").exists()
    assert (fresh / "names with spaces.txt").read_bytes() == b"spaced changed\n"
    assert (fresh / "new_file.py").read_bytes() == b"print('new')\n"


def test_generated_output_is_excluded(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    generated = repo / "build" / "generated.js"
    generated.parent.mkdir()
    generated.write_bytes(b"generated\n")

    artifact = export_candidate(repo, base, tmp_path / "c.patch", excluded_paths=("build/",))

    assert "build/generated.js" in artifact.excluded_paths
    assert "build/generated.js" not in artifact.changed_paths
    assert b"generated.js" not in (tmp_path / "c.patch").read_bytes()


def test_absolute_and_traversal_paths_refused(tmp_path: Path) -> None:
    repo, _ = _base_repo(tmp_path)
    for bad in ("../x", "C:/x", "/abs/x"):
        with pytest.raises(CandidateRefused):
            validate_paths(repo, [bad])


def test_protected_path_refused(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    (repo / ".env").write_bytes(b"KEY=1\n")
    with pytest.raises(CandidateRefused, match="protected"):
        export_candidate(repo, base, tmp_path / "c.patch")


def test_secret_like_content_refused(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    (repo / "config.py").write_bytes(b'api_key = "abcdefgh1234"\n')
    with pytest.raises(CandidateRefused, match="secret"):
        export_candidate(repo, base, tmp_path / "c.patch")


def test_path_outside_allowed_scope_refused(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "ok.py").write_bytes(b"x = 1\n")
    with pytest.raises(CandidateRefused, match="scope"):
        export_candidate(repo, base, tmp_path / "c.patch", allowed_paths=("src",))


def _escaping_link(root: Path, target: Path) -> Path | None:
    """Create a symlink, or a junction when the host refuses symlinks."""
    link = root / "escape-link"
    try:
        os.symlink(target, link, target_is_directory=True)
        return link
    except OSError:
        pass
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return link
    return None


def test_escaping_link_refused(tmp_path: Path) -> None:
    repo, _ = _base_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "target.txt").write_bytes(b"x\n")
    if _escaping_link(repo, outside) is None:
        pytest.skip("host cannot create symlinks or junctions")
    with pytest.raises(CandidateRefused, match="escape|symlink"):
        validate_paths(repo, ["escape-link/target.txt"])


def test_unsupported_format_raises(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    with pytest.raises(UnsupportedFormatError):
        export_candidate(repo, base, tmp_path / "c.patch", artifact_format="git-bundle")


def test_tampered_payload_is_detected(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    artifact = export_candidate(repo, base, tmp_path / "c.patch")
    verify_candidate(artifact)
    with open(tmp_path / "c.patch", "ab") as fh:
        fh.write(b"\n+evil\n")
    with pytest.raises(CandidateRefused, match="digest"):
        verify_candidate(artifact)


def test_export_leaves_index_and_worktree_unchanged(tmp_path: Path) -> None:
    repo, base = _base_repo(tmp_path)
    before_status = _git(repo, "status", "--porcelain=v1")
    before_index = (repo / ".git" / "index").read_bytes()

    export_candidate(repo, base, tmp_path / "c.patch")

    assert _git(repo, "status", "--porcelain=v1") == before_status
    assert (repo / ".git" / "index").read_bytes() == before_index

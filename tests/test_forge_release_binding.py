"""Hermetic binding tests for gated remote merge and GitHub release effects.

Each test asserts that a wrong expected SHA or destination blocks *before* any
write, that dry-run and named-approval gates still hold, and that bindings are
re-checked inside the execute path.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agency.forge import github_release as gr
from agency.forge import remote_merge as rm
from agency.forge.github_release import plan_github_release
from agency.forge.remote_merge import plan_remote_merge

_REAL_RUN = subprocess.run


def _git(repo: Path, *args: str) -> str:
    proc = _REAL_RUN(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _all_pass() -> dict[str, str]:
    return {"pipeline": "PASS", "security": "PASS", "tests": "PASS", "review": "PASS"}


@pytest.fixture()
def work_and_remote(tmp_path: Path) -> tuple[Path, Path]:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test")
    (work / "a.txt").write_text("one\n", encoding="utf-8")
    _git(work, "add", "a.txt")
    _git(work, "commit", "-m", "init")
    bare = tmp_path / "remote.git"
    _REAL_RUN(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "-u", "origin", "main")
    _git(work, "checkout", "-b", "feature")
    (work / "b.txt").write_text("two\n", encoding="utf-8")
    _git(work, "add", "b.txt")
    _git(work, "commit", "-m", "feature")
    return work, bare


# --- remote merge --------------------------------------------------------- #
def test_remote_merge_wrong_sha_blocks_before_push(work_and_remote: tuple[Path, Path]) -> None:
    work, bare = work_and_remote
    before = _git(bare, "rev-parse", "refs/heads/main")
    report = plan_remote_merge(
        work,
        "origin",
        "main",
        gates=_all_pass(),
        approved_by="alice",
        allow_remotes=["origin"],
        expected_sha="0" * 40,
        execute=True,
        dry_run=False,
    )
    assert report.gate == "BLOCKED"
    assert "expected_sha_mismatch" in report.blocked_reasons
    assert report.pushed is False
    assert _git(bare, "rev-parse", "refs/heads/main") == before


def test_remote_merge_wrong_destination_blocks_before_push(
    work_and_remote: tuple[Path, Path],
) -> None:
    work, bare = work_and_remote
    before = _git(bare, "rev-parse", "refs/heads/main")
    report = plan_remote_merge(
        work,
        "origin",
        "main",
        gates=_all_pass(),
        approved_by="alice",
        allow_remotes=["origin", "upstream"],  # both allowed; only one is expected
        expected_destination="upstream",
        execute=True,
        dry_run=False,
    )
    assert report.gate == "BLOCKED"
    assert "expected_destination_mismatch" in report.blocked_reasons
    assert report.pushed is False
    assert _git(bare, "rev-parse", "refs/heads/main") == before


def test_remote_merge_correct_bindings_keep_dry_run_and_approver_gate(
    work_and_remote: tuple[Path, Path],
) -> None:
    work, bare = work_and_remote
    before = _git(bare, "rev-parse", "refs/heads/main")
    head = _git(work, "rev-parse", "HEAD")
    report = plan_remote_merge(
        work,
        "origin",
        "main",
        gates=_all_pass(),
        approved_by="alice",
        allow_remotes=["origin"],
        expected_sha=head,
        expected_destination="origin",
    )
    assert report.gate == "PASS"
    assert report.pushed is False
    assert report.dry_run is True
    assert report.expected_sha == head
    assert report.expected_destination == "origin"
    assert "dry_run" in report.caveats
    assert _git(bare, "rev-parse", "refs/heads/main") == before

    missing_approval = plan_remote_merge(
        work,
        "origin",
        "main",
        gates=_all_pass(),
        allow_remotes=["origin"],
        expected_sha=head,
        expected_destination="origin",
    )
    assert missing_approval.gate == "BLOCKED"
    assert "human_approval_required" in missing_approval.blocked_reasons


def test_remote_merge_rechecks_binding_inside_execute(
    work_and_remote: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    work, bare = work_and_remote
    head = _git(work, "rev-parse", "HEAD")
    before = _git(bare, "rev-parse", "refs/heads/main")
    real_git = rm._git
    state = {"head_reads": 0, "pushes": 0}

    def traced_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            state["head_reads"] += 1
            if state["head_reads"] >= 2:
                return subprocess.CompletedProcess(args, 0, "0" * 40, "")
        if args and args[0] == "push":
            state["pushes"] += 1
        return real_git(repo, args)

    monkeypatch.setattr(rm, "_git", traced_git)
    report = plan_remote_merge(
        work,
        "origin",
        "main",
        gates=_all_pass(),
        approved_by="alice",
        allow_remotes=["origin"],
        expected_sha=head,
        execute=True,
        dry_run=False,
    )
    assert state["head_reads"] >= 2
    assert "expected_sha_mismatch_on_execute" in report.blocked_reasons
    assert state["pushes"] == 0
    assert report.pushed is False
    assert _git(bare, "rev-parse", "refs/heads/main") == before


# --- github release ------------------------------------------------------- #
@pytest.fixture()
def gh_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    _REAL_RUN(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "forge@test.local")
    _git(repo, "config", "user.name", "Forge Test")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    monkeypatch.delenv("AGENCY_FORGE_ALLOWED_RELEASE_REPOS", raising=False)
    return repo


@pytest.fixture()
def fake_remote(monkeypatch: pytest.MonkeyPatch) -> tuple[list[list[str]], dict[str, int]]:
    calls: list[list[str]] = []
    state = {"gh_auth_rc": 0, "push_rc": 0, "release_rc": 0}

    def fake_run(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        argv = [str(arg) for arg in args]
        calls.append(argv)
        if "ls-remote" in argv:
            return subprocess.CompletedProcess(args, 2, "", "")
        if "push" in argv:
            return subprocess.CompletedProcess(args, state["push_rc"], "", "")
        if argv and argv[0] == "gh":
            rc = state["gh_auth_rc"] if "auth" in argv else state["release_rc"]
            return subprocess.CompletedProcess(args, rc, "", "")
        return _REAL_RUN(args, **kwargs)

    monkeypatch.setattr(gr, "subprocess", SimpleNamespace(run=fake_run))
    monkeypatch.setattr(gr, "shutil", SimpleNamespace(which=lambda name: f"/fake/bin/{name}"))
    return calls, state


def _plan(repo: Path, **overrides: Any) -> Any:
    options: dict[str, Any] = {
        "gates": True,
        "approved_by": "alice",
        "repo": "acme/widgets",
        "allow_repos": ["acme/widgets"],
        "dry_run": True,
    }
    options.update(overrides)
    return plan_github_release(repo, "v1.2.3", **options)


def _no_effects(calls: list[list[str]], repo: Path) -> None:
    assert not any("push" in call or "gh" in call for call in calls)
    check = _REAL_RUN(
        ["git", "-C", str(repo), "rev-parse", "--verify", "refs/tags/v1.2.3"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert check.returncode != 0


def test_release_wrong_sha_blocks_before_effect(
    gh_repo: Path, fake_remote: tuple[list[list[str]], dict[str, int]]
) -> None:
    calls, _state = fake_remote
    report = _plan(gh_repo, dry_run=False, expected_sha="0" * 40)
    assert report.gate == "BLOCKED"
    assert "expected_sha_mismatch" in report.blocked_reasons
    assert report.created is False
    assert report.commands == ()
    assert report.expected_sha == "0" * 40
    _no_effects(calls, gh_repo)


def test_release_wrong_destination_blocks_before_effect(
    gh_repo: Path, fake_remote: tuple[list[list[str]], dict[str, int]]
) -> None:
    calls, _state = fake_remote
    report = _plan(gh_repo, dry_run=False, expected_destination="evil/attacker")
    assert report.gate == "BLOCKED"
    assert "expected_destination_mismatch" in report.blocked_reasons
    assert report.created is False
    assert report.commands == ()
    _no_effects(calls, gh_repo)


def test_release_correct_bindings_keep_dry_run_and_approver_gate(
    gh_repo: Path, fake_remote: tuple[list[list[str]], dict[str, int]]
) -> None:
    calls, _state = fake_remote
    head = _git(gh_repo, "rev-parse", "HEAD")
    report = _plan(
        gh_repo,
        expected_sha=head,
        expected_destination="https://github.com/acme/widgets.git",
    )
    assert report.gate == "PASS"
    assert report.created is False
    assert report.dry_run is True
    assert len(report.commands) == 3
    assert "release_not_authorized" in report.caveats
    assert not any("push" in call or "gh" in call for call in calls)

    missing = _plan(gh_repo, approved_by="", expected_sha=head)
    assert missing.gate == "BLOCKED"
    assert "approval_missing" in missing.blocked_reasons


def test_release_rechecks_binding_inside_execute(
    gh_repo: Path,
    fake_remote: tuple[list[list[str]], dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls, _state = fake_remote
    head = _git(gh_repo, "rev-parse", "HEAD")
    real_git = gr._git
    state = {"head_reads": 0}

    def traced_git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            state["head_reads"] += 1
            if state["head_reads"] >= 2:
                return subprocess.CompletedProcess(args, 0, "0" * 40, "")
        return real_git(root, args)

    monkeypatch.setattr(gr, "_git", traced_git)
    report = _plan(gh_repo, dry_run=False, expected_sha=head)
    assert state["head_reads"] >= 2
    assert "expected_sha_mismatch_on_execute" in report.blocked_reasons
    assert report.created is False
    assert report.commands == ()
    _no_effects(calls, gh_repo)

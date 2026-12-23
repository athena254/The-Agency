"""Tests for Forge Phase 5 merge queue."""

from __future__ import annotations

from pathlib import Path

from agency.forge import MergeQueueStore, evaluate_merge


def test_merge_allowed_all_pass(tmp_path: Path):
    report = evaluate_merge(
        "PASS",
        "PASS",
        "PASS",
        "PASS",
        changed_paths=["src/ok.py"],
        protected_paths=["infra/", "secrets"],
    )
    assert report.merge_allowed is True
    assert report.plan.sealed is True
    assert "never_auto_merge" in report.plan.actions


def test_merge_blocked_protected(tmp_path: Path):
    report = evaluate_merge(
        inspection="PASS",
        security="PASS",
        tests="PASS",
        review="PASS",
        changed_paths=["infra/deploy.yml"],
        protected_paths=["infra/"],
    )
    assert report.merge_allowed is False
    assert any("protected_path_touched" in r for r in report.blocked_reasons)


def test_merge_blocked_gate_fail():
    report = evaluate_merge(
        "FAIL",
        "PASS",
        "PASS",
        "PASS",
        changed_paths=["src/ok.py"],
        protected_paths=[],
    )
    assert report.merge_allowed is False


def test_merge_protected_with_approval():
    report = evaluate_merge(
        "PASS",
        "PASS",
        "PASS",
        "PASS",
        changed_paths=["infra/x.yml"],
        protected_paths=["infra/"],
        approved=True,
    )
    assert report.merge_allowed is True


def test_merge_persistence(tmp_path: Path):
    report = evaluate_merge(
        "PASS",
        "PASS",
        "PASS",
        "PASS",
        changed_paths=["src/ok.py"],
        protected_paths=[],
    )
    db = tmp_path / "m.db"
    store = MergeQueueStore(db)
    store.save(report)
    store.close()
    reopened = MergeQueueStore(db)
    try:
        loaded = reopened.load(report.report_id)
    finally:
        reopened.close()
    assert loaded is not None
    assert loaded.merge_allowed == report.merge_allowed


# --------------------------------------------------------------------------- #
# X16: integrate without damaging main
# --------------------------------------------------------------------------- #
def _integration_repo(tmp_path):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
        ).stdout

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t.t")
    git("config", "user.name", "t")
    (repo / "base.txt").write_text("base" + chr(10), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "init")
    for branch, name in (("feature-a", "a.txt"), ("feature-b", "b.txt")):
        git("checkout", "-q", "main")
        git("checkout", "-qb", branch)
        (repo / name).write_text(branch + chr(10), encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", branch)
    git("checkout", "-q", "main")
    git("checkout", "-qb", "feature-conflict")
    (repo / "a.txt").write_text("conflict" + chr(10), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "conflict")
    git("checkout", "-q", "main")
    git("checkout", "-qb", "feature-env")
    (repo / ".env").write_text("KEY=1" + chr(10), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "env")
    git("checkout", "-q", "main")
    return repo


def test_integration_disjoint_and_conflicting_candidates(tmp_path) -> None:
    from agency.forge.integration import propose_integration

    repo = _integration_repo(tmp_path)
    disjoint = propose_integration(
        repo, ["feature-a", "feature-b"], worktree=tmp_path / "work", output_branch="main"
    )
    assert disjoint.gate == "PASS", disjoint.note
    assert disjoint.combined == ("a.txt", "b.txt")

    conflicting = propose_integration(
        repo,
        ["feature-a", "feature-conflict"],
        worktree=tmp_path / "work2",
        output_branch="main",
    )
    assert conflicting.gate == "FAIL"
    assert conflicting.overlapping == ("a.txt",)
    assert "overlapping" in conflicting.note


def test_integration_missing_overlap_evidence_blocks(tmp_path) -> None:
    from agency.forge.integration import propose_integration

    repo = _integration_repo(tmp_path)
    report = propose_integration(
        repo, ["no-such-branch"], worktree=tmp_path / "work", output_branch="main"
    )
    assert report.gate == "FAIL"
    assert "overlap evidence unavailable" in report.note


def test_integration_open_pull_request_blocks(tmp_path) -> None:
    from agency.forge.integration import propose_integration

    repo = _integration_repo(tmp_path)
    report = propose_integration(
        repo,
        ["feature-a", "feature-b"],
        worktree=tmp_path / "work",
        output_branch="main",
        open_prs={"feature-b": "PR-7"},
    )
    assert report.gate == "FAIL"
    assert "open pull request" in report.note


def test_integration_protected_path_blocks(tmp_path) -> None:
    from agency.forge.integration import propose_integration

    repo = _integration_repo(tmp_path)
    report = propose_integration(
        repo, ["feature-a", "feature-env"], worktree=tmp_path / "work", output_branch="main"
    )
    assert report.gate == "FAIL"
    assert "protected paths need explicit human approval" in report.note

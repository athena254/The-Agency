"""Tests for Forge v3 holdout runner."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from agency.forge import HoldoutStore, run_holdout
from agency.forge.holdout import (
    CAVEATS,
    HOLDOUT_ROOT_ENV,
    HoldoutScenario,
    check_holdout_confidentiality,
    worker_summary,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def _git_repo_with_holdout(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Main repo plus a linked worktree; the holdout is untracked at first."""
    main = tmp_path / "repo"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "config", "user.email", "h@h.h")
    _git(main, "config", "user.name", "h")
    (main / "README.md").write_text("main\n", encoding="utf-8")
    _git(main, "add", ".")
    _git(main, "commit", "-qm", "init")
    worktree = tmp_path / "linked-wt"
    _git(main, "worktree", "add", "-q", "-b", "wt-branch", str(worktree))
    holdout = main / ".factory" / "holdout"
    holdout.mkdir(parents=True)
    (holdout / "test_hidden.py").write_text("SECRET_ANSWER = 42\n", encoding="utf-8")
    return main, worktree, holdout


def test_linked_worktree_leak_vectors_are_recorded(tmp_path: Path) -> None:
    main, worktree, holdout = _git_repo_with_holdout(tmp_path)

    # (a) checkout listing: the untracked holdout is not in the worker checkout.
    assert not (worktree / ".factory" / "holdout" / "test_hidden.py").exists()
    # (b) shared Git objects: once committed in the parent, it IS reachable.
    parent_branch = _git(main, "rev-parse", "--abbrev-ref", "HEAD").strip()
    _git(main, "add", ".factory/holdout/test_hidden.py")
    _git(main, "commit", "-qm", "add holdout")
    shown = subprocess.run(
        ["git", "-C", str(worktree), "show", f"{parent_branch}:.factory/holdout/test_hidden.py"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert shown.returncode == 0 and "SECRET_ANSWER" in shown.stdout  # real leak, recorded
    # (c) parent filesystem path: readable by the worker process.
    assert (main / ".factory" / "holdout" / "test_hidden.py").read_text(encoding="utf-8")

    report = check_holdout_confidentiality(worktree, holdout_root=holdout)

    assert report.gate == "FAIL"
    vectors = {vector.name: vector for vector in report.vectors}
    assert vectors["checkout_listing"].closed is True
    assert vectors["shared_git_objects"].closed is False
    assert vectors["parent_filesystem"].closed is False
    assert any("shared_git_objects" in finding for finding in report.findings)
    assert any("parent_filesystem" in finding for finding in report.findings)
    assert report.process_contained is False


def test_trusted_holdout_root_outside_the_checkout_passes_path_checks(
    tmp_path: Path, monkeypatch
) -> None:
    _main, worktree, _holdout = _git_repo_with_holdout(tmp_path)
    trusted = tmp_path / "trusted-holdout"
    trusted.mkdir()
    monkeypatch.setenv(HOLDOUT_ROOT_ENV, str(trusted))

    report = check_holdout_confidentiality(worktree)

    assert report.gate == "PASS", report.findings
    assert all(vector.closed for vector in report.vectors)
    assert report.holdout_root == str(trusted.resolve())
    # Honest residual: path checks do not contain the worker process.
    assert report.process_contained is False
    assert "not sandboxed" in report.note


def test_wrong_implementation_passing_public_test_fails_holdout(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "sorter.py").write_text(
        "def sort_lines(lines):\n    return list(lines)  # bug: no sorting\n", encoding="utf-8"
    )
    (worktree / "test_public.py").write_text(
        "from sorter import sort_lines\n\n\ndef test_returns_list():\n"
        "    assert isinstance(sort_lines(['b', 'a']), list)\n",
        encoding="utf-8",
    )
    public = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "test_public.py"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
    )
    assert public.returncode == 0, public.stdout + public.stderr

    hidden = (
        "import sys; sys.path.insert(0, '.')\n"
        "from sorter import sort_lines\n"
        "assert sort_lines(['b', 'a']) == ['a', 'b'], 'sorting is wrong'\n"
        "print('hidden ok')\n"
    )
    report = run_holdout(worktree, [{"name": "hidden", "command": [sys.executable, "-c", hidden]}])

    assert report.gate == "FAIL"
    assert report.scenarios[0].gate == "FAIL"
    assert "sorting is wrong" in report.scenarios[0].stderr


def _write(root: Path, name: str, data: str) -> str:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")
    return name


def test_holdout_all_pass(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    scenarios = [
        {"name": "t1", "command": [sys.executable, "-c", "print('ok')"]},
        HoldoutScenario(name="t2", command=(sys.executable, "-c", "import sys; sys.exit(0)")),
    ]
    report = run_holdout(tmp_path, scenarios)
    assert report.gate == "PASS"
    assert all(s.gate == "PASS" for s in report.scenarios)
    assert set(CAVEATS) <= set(report.caveats)


def test_holdout_fail_on_nonzero(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_holdout(
        tmp_path, [{"name": "bad", "command": [sys.executable, "-c", "raise SystemExit(1)"]}]
    )
    assert report.gate == "FAIL"
    assert report.scenarios[0].gate == "FAIL"


def test_holdout_timeout(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_holdout(
        tmp_path,
        [{"name": "slow", "command": [sys.executable, "-c", "import time; time.sleep(10)"]}],
        timeout_s=1,
    )
    assert report.gate == "FAIL"
    assert report.scenarios[0].gate == "TIMEOUT"


def test_holdout_persistence(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_holdout(
        tmp_path, [{"name": "t", "command": [sys.executable, "-c", "print('ok')"]}]
    )
    db = tmp_path / "h.db"
    store = HoldoutStore(db)
    store.save(report)
    store.close()
    reopened = HoldoutStore(db)
    try:
        loaded = reopened.load(report.report_id)
    finally:
        reopened.close()
    assert loaded is not None
    assert loaded.gate == report.gate


def test_holdout_tuple_scenario(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_holdout(tmp_path, [("named", sys.executable, "-c", "print('ok')")])
    assert report.gate == "PASS"
    assert report.scenarios[0].name == "named"


# --------------------------------------------------------------------------- #
# C03: catch a convincing wrong solution; category-only worker surface
# --------------------------------------------------------------------------- #
def test_hard_coded_candidate_fails_empty_and_duplicate_evaluator(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "sorter.py").write_text(
        "def sort_lines(lines):\n"
        "    if lines == ['b', 'a']:\n"
        "        return ['a', 'b']\n"
        "    return ['a', 'b']  # hard-coded public example\n",
        encoding="utf-8",
    )
    (worktree / "test_public.py").write_text(
        "from sorter import sort_lines\n\n\ndef test_public_example():\n"
        "    assert sort_lines(['b', 'a']) == ['a', 'b']\n",
        encoding="utf-8",
    )
    public = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "test_public.py"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
    )
    assert public.returncode == 0, public.stdout + public.stderr

    def evaluator(assertion: str, message: str) -> list[str]:
        return [
            sys.executable,
            "-c",
            (
                "import sys; sys.path.insert(0, '.'); "
                f"from sorter import sort_lines; assert {assertion}, {message!r}"
            ),
        ]

    report = run_holdout(
        worktree,
        [
            {"name": "empty", "command": evaluator("sort_lines([]) == []", "empty input wrong")},
            {
                "name": "duplicate",
                "command": evaluator("sort_lines(['a', 'a']) == ['a', 'a']", "duplicates wrong"),
            },
        ],
    )

    assert report.gate == "FAIL"
    assert {s.name for s in report.scenarios if s.gate == "FAIL"} == {"empty", "duplicate"}
    assert all(s.category == "assertion_failed" for s in report.scenarios)


def test_no_evaluator_prevents_qualification(tmp_path: Path) -> None:
    _write(tmp_path, "ok.py", "x = 1\n")

    report = run_holdout(tmp_path, [])

    assert report.gate == "FAIL"  # an empty evaluator set is never a pass
    assert "missing evaluator" in report.reason.lower()
    summary = worker_summary(report)
    assert summary.gate == "FAIL"
    assert summary.categories == ("missing_evaluator",)


def test_timeout_and_error_categories_are_bounded(tmp_path: Path) -> None:
    _write(tmp_path, "ok.py", "x = 1\n")
    slow = run_holdout(
        tmp_path,
        [{"name": "slow", "command": [sys.executable, "-c", "import time; time.sleep(10)"]}],
        timeout_s=1,
    )
    assert slow.scenarios[0].category == "timeout"
    assert worker_summary(slow).categories == ("timeout",)

    broken = run_holdout(
        tmp_path, [{"name": "broken", "command": [str(tmp_path / "no-such-tool")]}]
    )
    assert broken.scenarios[0].gate == "ERROR"
    assert broken.scenarios[0].category == "error"
    assert worker_summary(broken).categories == ("error",)


def test_worker_summary_carries_the_category_only(tmp_path: Path) -> None:
    private_body = "the hidden answer is 42"
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_holdout(
        tmp_path,
        [
            {
                "name": "hidden",
                "command": [
                    sys.executable,
                    "-c",
                    f"raise AssertionError({private_body!r})",
                ],
            }
        ],
    )

    assert report.gate == "FAIL"
    # The evaluator-side report keeps raw output for the trusted side...
    assert private_body in report.scenarios[0].stderr
    # ...but the worker-facing projection carries the category only.
    summary = worker_summary(report)
    dumped = summary.model_dump_json()
    assert summary.categories == ("assertion_failed",)
    assert private_body not in dumped
    assert "hidden" not in dumped
    assert "raise AssertionError" not in dumped
    # The private fixture is never written into the worktree.
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert private_body not in path.read_text(encoding="utf-8", errors="ignore")

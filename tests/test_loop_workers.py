"""Tests for loop workers: prompts, external CLI runs, editing, presets."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agency.autonomy.loop_state import LoopItem
from agency.autonomy.loop_workers import (
    ClaudeCodeWorker,
    CodexWorker,
    CursorWorker,
    EditingWorker,
    ExternalWorker,
    NoopWorker,
    OpencodeWorker,
    PiWorker,
    build_task_prompt,
)

PYTHON = sys.executable


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "seed.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def _item(item_id: str = "a", **over: Any) -> LoopItem:
    return LoopItem(id=item_id, title=f"task {item_id}", **over)


# ---------------------------------------------------------------------------
# build_task_prompt
# ---------------------------------------------------------------------------


def test_build_task_prompt_includes_acceptance_and_omits_empty_feedback():
    item = _item("a", description="do the thing", acceptance=("tests/test_x.py", "holdout: demo"))
    prompt = build_task_prompt(item, "")
    assert "task a" in prompt
    assert "do the thing" in prompt
    assert "tests/test_x.py" in prompt
    assert "holdout: demo" in prompt
    assert "Previous attempt feedback" not in prompt


def test_build_task_prompt_appends_feedback_when_present():
    item = _item("a", acceptance=("tests/test_x.py",))
    prompt = build_task_prompt(item, "tests failed: test_x")
    assert "Previous attempt feedback" in prompt
    assert "tests failed: test_x" in prompt


# ---------------------------------------------------------------------------
# ExternalWorker
# ---------------------------------------------------------------------------


def test_external_worker_creates_file(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker([PYTHON, "-c", "open('out.txt','w').write('x')"])
    result = worker.run(_item(), repo, "")
    assert result.gate == "PASS"
    assert result.changed_paths == ("out.txt",)
    assert (repo / "out.txt").read_text(encoding="utf-8") == "x"
    assert result.duration_s >= 0.0
    assert result.cost_usd == 0.0


def test_external_worker_no_change_fails(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker([PYTHON, "-c", "pass"])
    result = worker.run(_item(), repo, "")
    assert result.gate == "FAIL"
    assert result.changed_paths == ()


def test_external_worker_nonzero_exit_fails(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker([PYTHON, "-c", "import sys; sys.exit(3)"])
    result = worker.run(_item(), repo, "")
    assert result.gate == "FAIL"
    assert "3" in result.detail


def test_external_worker_timeout_fails_fast(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker([PYTHON, "-c", "import time; time.sleep(30)"], timeout_s=2)
    start = time.monotonic()
    result = worker.run(_item(), repo, "")
    elapsed = time.monotonic() - start
    assert result.gate == "FAIL"
    assert "timeout" in result.detail
    assert elapsed < 10.0


# ---------------------------------------------------------------------------
# EditingWorker
# ---------------------------------------------------------------------------


def test_editing_worker_applies_create_write_patch(tmp_path):
    repo = _git_repo(tmp_path)

    def provider(item, worktree, feedback):
        return [
            {"op": "create_file", "path": "new.txt", "content": "hello\n"},
            {"op": "write_file", "path": "nested/dir/file.txt", "content": "world\n"},
            {"op": "patch", "path": "seed.py", "old": "VALUE = 1", "new": "VALUE = 2"},
        ]

    worker = EditingWorker(provider)
    result = worker.run(_item(), repo, "")
    assert result.gate == "PASS"
    assert result.changed_paths == ("nested/dir/file.txt", "new.txt", "seed.py")
    assert (repo / "new.txt").read_text(encoding="utf-8") == "hello\n"
    assert (repo / "nested" / "dir" / "file.txt").read_text(encoding="utf-8") == "world\n"
    assert (repo / "seed.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def test_editing_worker_patch_requires_single_occurrence(tmp_path):
    repo = _git_repo(tmp_path)
    (repo / "dup.txt").write_text("x\nx\n", encoding="utf-8")

    def provider(item, worktree, feedback):
        return [{"op": "patch", "path": "dup.txt", "old": "x", "new": "y"}]

    worker = EditingWorker(provider)
    with pytest.raises(ValueError):
        worker.run(_item(), repo, "")


def test_editing_worker_create_file_existing_raises(tmp_path):
    repo = _git_repo(tmp_path)

    def provider(item, worktree, feedback):
        return [{"op": "create_file", "path": "seed.py", "content": "nope"}]

    worker = EditingWorker(provider)
    with pytest.raises(ValueError):
        worker.run(_item(), repo, "")


def test_noop_worker_passes_without_changes(tmp_path):
    repo = _git_repo(tmp_path)
    result = NoopWorker().run(_item(), repo, "")
    assert result.gate == "PASS"
    assert result.changed_paths == ()


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


def test_preset_commands_and_names():
    assert list(OpencodeWorker().command) == ["opencode", "run", "--auto", "--dir", "{workdir}"]
    assert list(OpencodeWorker(model="gpt-5").command) == [
        "opencode",
        "run",
        "--auto",
        "--dir",
        "{workdir}",
        "--model",
        "gpt-5",
    ]
    assert list(ClaudeCodeWorker().command) == ["claude", "-p", "--output-format", "text"]
    codex_command = ["codex", "-a", "never", "exec", "--sandbox", "workspace-write", "--ephemeral"]
    assert list(CodexWorker().command) == [*codex_command, "-"]
    assert list(CodexWorker(model="example-model").command) == [
        *codex_command,
        "--model",
        "example-model",
        "-",
    ]
    assert list(PiWorker().command) == ["pi", "--prompt"]
    assert list(CursorWorker().command) == ["cursor-agent", "-p"]
    assert OpencodeWorker().name == "opencode"
    assert ClaudeCodeWorker().name == "claude"


def test_external_worker_substitutes_absolute_workdir_placeholder(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker(
        [PYTHON, "-c", "import sys; open(sys.argv[1], 'w').write('x')", "{workdir}/out.txt"]
    )
    result = worker.run(_item(), repo, "")
    assert result.gate == "PASS"
    assert result.changed_paths == ("out.txt",)
    assert (repo / "out.txt").read_text(encoding="utf-8") == "x"


def test_external_worker_confines_cwd_and_stdin_to_worktree(tmp_path):
    """Behavioral isolation without a model: cwd and stdin are independent.

    The probe asserts its own cwd is the linked worktree (not the parent
    checkout), reads the prompt from stdin, and writes a marker with a
    relative path. The marker must land in the worktree only and leave the
    parent checkout clean.
    """
    main = _git_repo(tmp_path)
    worktree = tmp_path / "linked-wt"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(worktree), "-b", "probe-wt"],
        check=True,
        capture_output=True,
    )
    probe = (
        "import sys\n"
        "from pathlib import Path\n"
        "expected = Path(sys.argv[1]).resolve()\n"
        "assert Path.cwd().resolve() == expected, (Path.cwd(), expected)\n"
        "prompt = sys.stdin.read()\n"
        "assert 'Goal: task a' in prompt, prompt\n"
        "Path('probe-marker.txt').write_text(prompt.splitlines()[0], encoding='utf-8')\n"
    )
    worker = ExternalWorker([PYTHON, "-c", probe, str(worktree)])
    result = worker.run(_item(), worktree, "")

    assert result.gate == "PASS"
    assert result.changed_paths == ("probe-marker.txt",)
    assert (worktree / "probe-marker.txt").read_text(encoding="utf-8") == "Goal: task a"
    assert not (main / "probe-marker.txt").exists()
    status = subprocess.run(
        ["git", "-C", str(main), "status", "--porcelain"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert status.stdout.strip() == ""


def test_external_worker_failure_detail_has_bounded_stderr_tail(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker(
        [
            PYTHON,
            "-c",
            "import sys; sys.stderr.write('E' * 5000 + 'Free usage limit reached\\n'); sys.exit(1)",
        ]
    )
    result = worker.run(_item(), repo, "")
    assert result.gate == "FAIL"
    assert "Free usage limit reached" in result.detail
    assert result.detail.count("E") <= 400
    assert len(result.detail) < 1200


def test_external_worker_failure_falls_back_to_stdout(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker(
        [PYTHON, "-c", "import sys; sys.stdout.write('ECONNREFUSED\\n'); sys.exit(2)"]
    )
    result = worker.run(_item(), repo, "")
    assert result.gate == "FAIL"
    assert "ECONNREFUSED" in result.detail


def test_external_worker_failure_tail_redacts_secrets(tmp_path):
    repo = _git_repo(tmp_path)
    worker = ExternalWorker(
        [
            PYTHON,
            "-c",
            "import sys; sys.stderr.write('auth failed for sk-abcdefghijklmnop123456\\n'); sys.exit(1)",
        ]
    )
    result = worker.run(_item(), repo, "")
    assert result.gate == "FAIL"
    assert "sk-abcdefghijklmnop123456" not in result.detail
    assert "[redacted]" in result.detail

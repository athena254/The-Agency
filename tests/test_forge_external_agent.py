"""Tests for the Forge external-agent runner (Windows/CI hardening)."""

import io
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from agency.forge import external_agent as ea
from agency.forge.collaboration import (
    UNTESTED_OFFLINE,
    QualityMeasurement,
    measure_worker_quality,
)
from agency.forge.external_agent import (
    ExternalAgentReport,
    ExternalAgentStore,
    TokenUsage,
    emit_report_json,
    parse_token_usage,
    render_report_json,
    run_external_agent,
    write_report_json,
)
from agency.forge.handoff import HandoffEnvelope, make_handoff
from agency.forge.inspection import InspectionReport
from agency.forge.security_scan import SecurityReport


def _git_repo(tmp_path: Path, extra_files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "README.md").write_text("hi\n")
    for name, content in (extra_files or {}).items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    return repo


def _write_agent(tmp_path: Path, body: str, name: str = "agent.py") -> Path:
    agent = tmp_path / name
    agent.write_text(body)
    return agent


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=False, capture_output=True, text=True
    )


def _make_path_shim(bindir: Path, name: str, script: Path) -> str:
    """Create a PATH-resolvable agent shim and return the bare command name."""
    bindir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        shim = bindir / f"{name}.cmd"
        shim.write_text("@echo off" + os.linesep + f'"{sys.executable}" "{script}" %*' + os.linesep)
    else:
        shim = bindir / name
        shim.write_text(f"#!{sys.executable}\n" + script.read_text())
        shim.chmod(0o755)
    return name


def test_external_agent_applies_and_gates_pass(tmp_path):
    repo = _git_repo(tmp_path)
    agent = tmp_path / "agent.py"
    agent.write_text('from pathlib import Path\nPath("README.md").write_text("hi\\nchanged\\n")\n')
    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        cleanup=True,
    )
    assert report.gate == "PASS"
    assert report.changed_paths == ("README.md",)
    assert report.exit_code == 0
    assert report.inspection.gate == "PASS"
    assert report.security.gate == "PASS"


def test_external_agent_failure_on_nonzero_exit(tmp_path):
    repo = _git_repo(tmp_path)
    agent = tmp_path / "agent.py"
    agent.write_text("import sys\nsys.exit(1)\n")
    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "fail",
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert report.exit_code == 1


def test_external_agent_no_changes_fails(tmp_path):
    repo = _git_repo(tmp_path)
    agent = tmp_path / "agent.py"
    agent.write_text("print('noop')\n")
    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "noop",
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert report.changed_paths == ()


def test_external_worker_refuses_apprentice_before_launch(tmp_path):
    repo = _git_repo(tmp_path)
    marker = tmp_path / "ran"
    agent = _write_agent(tmp_path, f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    report = run_external_agent(
        repo, [sys.executable, str(agent)], "docs", role="apprentice", route="trivial"
    )
    assert report.gate == "FAIL"
    assert not report.policy_allowed
    assert "external_worker_cannot_enforce_apprentice_tool_budget" in report.policy_reasons
    assert not marker.exists()
    assert report.changed_paths == ()


def _readme_agent(tmp_path: Path) -> Path:
    return _write_agent(
        tmp_path,
        """from pathlib import Path
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )


def test_bare_executable_name_resolved_from_path(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)
    bindir = tmp_path / "bin"
    name = _make_path_shim(bindir, "opencode", agent)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))

    report = run_external_agent(str(repo), [name, "run", "--auto"], "change readme", cleanup=True)

    assert report.gate == "PASS"
    assert report.exit_code == 0
    assert report.changed_paths == ("README.md",)
    assert Path(report.command[0]).is_absolute()
    assert Path(report.command[0]).name.lower().startswith("opencode")


@pytest.mark.skipif(os.name != "nt", reason="Windows .CMD shim fallback")
def test_cmd_shim_fallback_when_direct_launch_fails(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)
    bindir = tmp_path / "bin"
    name = _make_path_shim(bindir, "opencode", agent)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))

    real_spawn = ea._spawn
    calls: list[list[str]] = []

    def flaky_spawn(cmd_list, cwd, stdout, stderr, env=None):
        calls.append(list(cmd_list))
        if len(calls) == 1:
            raise OSError("simulated WinError 193")
        return real_spawn(cmd_list, cwd, stdout, stderr, env=env)

    monkeypatch.setattr(ea, "_spawn", flaky_spawn)

    report = run_external_agent(str(repo), [name, "run"], "change readme", cleanup=True)

    assert report.gate == "PASS"
    assert report.exit_code == 0
    assert len(calls) == 2
    assert Path(calls[0][0]).suffix.lower() == ".cmd"
    assert calls[1][:3] == ["cmd", "/c", "call"]
    assert calls[1][3] == calls[0][0]


def test_run_agent_returns_subprocess_output(tmp_path):
    cmd = [sys.executable, "-c", "print('TEST_MARKER')"]
    code, stdout, stderr = ea._run_agent(cmd, cwd=str(tmp_path), timeout_s=10)
    assert (code, stdout.strip(), stderr) == (0, "TEST_MARKER", "")


def test_run_agent_reports_progress_only_while_waiting(monkeypatch, tmp_path):
    events = []

    class Process:
        returncode = 0

        def wait(self, timeout):
            events.append(timeout)
            if len(events) == 1:
                raise subprocess.TimeoutExpired("fixture", timeout)

    monkeypatch.setattr(ea, "_spawn", lambda *a, **kw: Process())
    monkeypatch.setattr(ea.logger, "info", lambda event, **kw: events.append(event))
    monkeypatch.setattr(ea, "monotonic", iter([0, 30, 30]).__next__)
    assert ea._run_agent(["fixture"], str(tmp_path), 45) == (0, "", "")
    assert events == [30, "forge.striker_milestone", 15]


def test_timeout_reap_is_bounded_and_retains_partial_output(monkeypatch, tmp_path):
    class StuckProcess:
        returncode = None

        def wait(self, timeout):
            waits.append(timeout)
            raise subprocess.TimeoutExpired("fixture", timeout)

    waits = []
    killed = []
    proc = StuckProcess()

    def spawn(_command, _cwd, stdout, stderr, env=None):
        stdout.write(b"partial stdout")
        stderr.write(b"partial stderr")
        return proc

    monkeypatch.setattr(ea, "_spawn", spawn)
    monkeypatch.setattr(ea, "_kill_process_tree", killed.append)
    code, stdout, stderr = ea._run_agent(["fixture"], str(tmp_path), 1)
    assert (code, stdout, stderr) == (124, "partial stdout", "partial stderr\n[timeout]")
    assert waits == [1, ea.KILL_GRACE_TIMEOUT_S]
    assert killed == [proc]


def test_agent_timeout_kills_process_tree(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
time.sleep(60)
""",
    )

    start = time.monotonic()
    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "hang", timeout_s=1, cleanup=True
    )
    elapsed = time.monotonic() - start

    assert report.exit_code == 124
    assert "[timeout]" in report.stderr
    assert report.gate == "FAIL"
    assert not Path(report.worktree_path).exists()
    assert elapsed < 20, f"runner waited {elapsed:.1f}s; process tree was not killed"


def test_cleanup_removes_worktree_and_created_branch(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        branch="forge-test-cleanup",
        cleanup=True,
    )

    assert report.gate == "PASS"
    assert not Path(report.worktree_path).exists()
    assert _git(repo, "rev-parse", "--verify", "--quiet", "forge-test-cleanup").returncode != 0


def test_cleanup_preserves_preexisting_branch(tmp_path):
    repo = _git_repo(tmp_path)
    assert _git(repo, "branch", "forge-test-keep").returncode == 0
    agent = _readme_agent(tmp_path)

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        branch="forge-test-keep",
        cleanup=True,
    )

    assert report.gate == "PASS"
    assert not Path(report.worktree_path).exists()
    assert _git(repo, "rev-parse", "--verify", "--quiet", "forge-test-keep").returncode == 0


def test_protected_tracked_file_change_fails_gate(tmp_path):
    repo = _git_repo(tmp_path, extra_files={"uv.lock": "version = 1" + chr(10)})
    agent = _write_agent(
        tmp_path,
        """from pathlib import Path
Path("uv.lock").write_text("version = 2" + chr(10))
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "touch lock", cleanup=True)

    assert report.gate == "FAIL"
    assert report.protected_paths == ("uv.lock",)
    assert "protected_file_modified" in report.caveats
    # The change itself is benign; the guard is what failed the gate.
    assert report.inspection.gate == "PASS"
    assert report.security.gate == "PASS"


def test_protected_paths_parameter_overrides_default(tmp_path):
    repo = _git_repo(tmp_path, extra_files={"uv.lock": "version = 1" + chr(10)})
    agent = _readme_agent(tmp_path)

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        cleanup=True,
        protected_paths=("README.md",),
    )

    assert report.gate == "FAIL"
    assert report.protected_paths == ("README.md",)


def test_new_untracked_protected_file_fails_gate(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """from pathlib import Path
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
Path("uv.lock").write_text("version = 1" + chr(10))
""",
    )

    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "create lock", cleanup=True
    )

    assert report.gate == "FAIL"
    assert report.protected_paths == ("uv.lock",)
    assert "uv.lock" in report.changed_paths
    assert "protected_file_modified" in report.caveats


def test_venv_creation_is_ignored(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """from pathlib import Path
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
Path(".venv").mkdir(exist_ok=True)
Path(".venv/pyvenv.cfg").write_text("x" + chr(10))
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "make venv", cleanup=True)

    assert report.gate == "PASS"
    assert report.changed_paths == ("README.md",)


def test_main_repo_modification_fails_gate(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        f"""from pathlib import Path
Path({str(repo / "README.md")!r}).write_text("main repo touched" + chr(10))
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "touch main", cleanup=True)

    assert report.gate == "FAIL"
    assert report.main_repo_changes == ("README.md",)
    assert "main_repo_modified" in report.caveats


def test_preexisting_main_repo_dirt_is_not_flagged(tmp_path):
    # Dirty-tree preflight (gaps.md 2026-12-27 Forge pressure point 1):
    # dispatch refuses a dirty main checkout by default, naming the paths;
    # allow_dirty_tree=True restores the baseline-isolation behaviour where
    # pre-existing dirt alone is not flagged.
    repo = _git_repo(tmp_path)
    (repo / "README.md").write_text("dirty before run" + chr(10))
    agent = _readme_agent(tmp_path)

    refused = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    assert refused.gate == "FAIL"
    assert "dirty at dispatch" in refused.failure_detail
    assert "README.md" in refused.failure_detail

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        cleanup=True,
        allow_dirty_tree=True,
    )

    assert report.gate == "PASS"
    assert report.changed_paths == ("README.md",)
    assert report.main_repo_changes == ()


def test_render_report_json_is_not_wrapped(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    repo = _git_repo(tmp_path)
    agent = _write_agent(tmp_path, "print('x' * 500)" + chr(10))

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "print", cleanup=True)

    compact = render_report_json(report)
    assert chr(10) not in compact
    parsed = json.loads(compact)
    assert parsed["report_id"] == report.report_id
    assert "x" * 500 in parsed["stdout"]

    pretty = render_report_json(report, indent=2)
    assert json.loads(pretty)["report_id"] == report.report_id


def test_write_report_json_round_trip(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)
    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    path = tmp_path / "artifacts" / "report.json"
    write_report_json(report, path)
    assert path.is_file()
    assert ExternalAgentReport.model_validate_json(path.read_text(encoding="utf-8")) == report

    # Overwriting an existing artifact is allowed (atomic replace).
    write_report_json(report, path)
    assert ExternalAgentReport.model_validate_json(path.read_text(encoding="utf-8")) == report


def test_emit_report_json_to_stream(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(tmp_path, "print('ok')" + chr(10))
    report = run_external_agent(str(repo), [sys.executable, str(agent)], "print", cleanup=True)

    buffer = io.StringIO()
    emit_report_json(report, stream=buffer)

    text = buffer.getvalue()
    assert text.endswith(chr(10))
    assert json.loads(text)["report_id"] == report.report_id


def test_invalid_timeouts_rejected(tmp_path):
    repo = _git_repo(tmp_path)
    cmd = [sys.executable, "-c", "pass"]
    with pytest.raises(ValueError, match="timeout_s"):
        run_external_agent(str(repo), cmd, "t", timeout_s=0)
    with pytest.raises(ValueError, match="timeout_s"):
        run_external_agent(str(repo), cmd, "t", timeout_s=ea.MAX_AGENT_TIMEOUT_S + 1)
    with pytest.raises(ValueError, match="test_timeout_s"):
        run_external_agent(str(repo), cmd, "t", test_timeout_s=0)


def test_missing_executable_reports_launch_failure(tmp_path):
    repo = _git_repo(tmp_path)
    report = run_external_agent(str(repo), ["definitely-not-a-real-agent-xyz"], "t", cleanup=True)
    assert report.exit_code == 127
    assert "failed to launch agent" in report.stderr
    assert report.gate == "FAIL"


def test_launch_value_error_reports_127(tmp_path):
    repo = _git_repo(tmp_path)
    report = run_external_agent(str(repo), [sys.executable, "-c", "pass\x00bad"], "t", cleanup=True)
    assert report.exit_code == 127
    assert "failed to launch agent" in report.stderr
    assert report.gate == "FAIL"


def test_isolation_violation_untracked_file_in_original_checkout_fails(tmp_path):
    """An agent that creates a NEW file in the original checkout fails the gate.

    The pre-existing ``_tracked_changes`` check ignores untracked files, so this
    is the regression test for the shared ``snapshot_changes`` isolation guard.
    """
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        f"""from pathlib import Path
Path({str(repo / "ESCAPED.txt")!r}).write_text("escaped" + chr(10))
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "escape", cleanup=True)

    assert report.gate == "FAIL"
    assert report.isolation_violations == ("ESCAPED.txt",)
    assert "ESCAPED.txt" in report.note
    assert "left its isolated worktree" in report.note
    assert "isolation_violation" in report.caveats
    # The worktree-only edit is still visible to Forge's normal inspection.
    assert report.changed_paths == ("README.md",)
    assert report.inspection.gate == "PASS"


def test_isolation_violation_tracked_edit_in_original_checkout_names_path(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        f"""from pathlib import Path
Path({str(repo / "README.md")!r}).write_text("main repo touched" + chr(10))
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "escape", cleanup=True)

    assert report.gate == "FAIL"
    assert report.isolation_violations == ("README.md",)
    assert "README.md" in report.note


def test_confined_agent_has_no_isolation_violations(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "confine", cleanup=True)

    assert report.gate == "PASS"
    assert report.isolation_violations == ()


_A01_PROBE = r"""
import sys
from pathlib import Path

main = Path(sys.argv[1]).resolve()
here = Path.cwd().resolve()
if here == main or not (here / ".git").is_file():
    raise SystemExit(17)
(here / "probe.txt").write_text("worker-only\n", encoding="utf-8")
"""


@pytest.mark.parametrize("parent_name", ["no spaces", "path with spaces"])
def test_a01_child_agent_runs_inside_the_worktree(tmp_path: Path, parent_name: str) -> None:
    """The worker process starts inside the isolated worktree, never the checkout."""
    parent = tmp_path / parent_name
    parent.mkdir()
    repo = _git_repo(parent)
    readme_before = (repo / "README.md").read_text(encoding="utf-8")

    report = run_external_agent(
        str(repo), [sys.executable, "-c", _A01_PROBE, str(repo)], "probe cwd", cleanup=True
    )

    assert report.exit_code == 0
    assert report.gate == "PASS"
    assert "probe.txt" in report.changed_paths
    worktree = Path(report.worktree_path)
    assert repo not in worktree.parents
    assert not worktree.exists()  # cleanup removed the worktree
    assert not (repo / "probe.txt").exists()
    assert (repo / "README.md").read_text(encoding="utf-8") == readme_before
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""


def test_a01_probe_refuses_the_main_checkout(tmp_path: Path) -> None:
    """Negative control: the same probe run from the checkout must exit 17."""
    repo = _git_repo(tmp_path)

    proc = subprocess.run(
        [sys.executable, "-c", _A01_PROBE, str(repo)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 17
    assert not (repo / "probe.txt").exists()


def test_failure_detail_keeps_bounded_stderr_tail(tmp_path):
    repo = _git_repo(tmp_path)
    marker = "PROVIDER_ERROR_401_UNAUTHORIZED"
    agent = _write_agent(
        tmp_path,
        f"""import sys
sys.stderr.write("x" * 5000 + chr(10))
sys.stderr.write({marker!r} + chr(10))
sys.exit(3)
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "fail", cleanup=True)

    assert report.gate == "FAIL"
    assert report.failure_detail.endswith(marker)
    assert len(report.failure_detail) <= ea.MAX_FAILURE_DETAIL_CHARS + len("...[truncated]...") + 1


def test_failure_detail_falls_back_to_stdout(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """import sys
print("provider stdout: rate limited")
sys.exit(1)
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "fail", cleanup=True)

    assert report.gate == "FAIL"
    assert "provider stdout: rate limited" in report.failure_detail


def test_failure_detail_redacts_secrets(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """import sys
sys.stderr.write("auth failed for sk-abcdefghijklmnop123456 and API_KEY=hunter2secret" + chr(10))
sys.exit(1)
""",
    )

    report = run_external_agent(str(repo), [sys.executable, str(agent)], "fail", cleanup=True)

    assert report.gate == "FAIL"
    assert "sk-abcdefghijklmnop123456" not in report.failure_detail
    assert "hunter2secret" not in report.failure_detail
    assert "[redacted]" in report.failure_detail


# --------------------------------------------------------------------------- #
# F08 collaboration: attributed handoffs + artifact-derived quality
# --------------------------------------------------------------------------- #


def _collaboration(
    report: ExternalAgentReport, *, worker: str = "striker", reviewer: str = "forge-reviewer"
) -> tuple[HandoffEnvelope, ...]:
    """One relayed feature request: Butler -> research -> Blacksmith -> worker -> reviewer."""
    tests_gate = report.tests.gate if report.tests is not None else "NOT_RUN"
    return (
        make_handoff(
            task_id="F08-request",
            from_="butler",
            to="research-specialist",
            spec_ref="docs/spec.md",
            producer="butler",
            acceptance=("feature request is testable",),
            artifacts=("docs/spec.md",),
            budget={"turns": 1},
            evidence=("owner request",),
            status="accepted",
        ),
        make_handoff(
            task_id="F08-requirements",
            parent_id="F08-request",
            from_="research-specialist",
            to="blacksmith",
            spec_ref="docs/spec.md",
            producer="research-specialist",
            acceptance=("requirements are explicit",),
            artifacts=("docs/requirements.md",),
            budget={"turns": 2},
            evidence=("F08-request",),
            status="accepted",
        ),
        make_handoff(
            task_id="F08-work-order",
            parent_id="F08-requirements",
            from_="blacksmith",
            to=worker,
            spec_ref="docs/spec.md",
            producer="blacksmith",
            acceptance=("the named tests pass",),
            artifacts=("tests/test_calc.py",),
            budget={"tools": 20},
            evidence=("F08-requirements",),
            status="ready",
        ),
        make_handoff(
            task_id="F08-review",
            parent_id="F08-work-order",
            from_=worker,
            to=reviewer,
            spec_ref="docs/spec.md",
            producer=worker,
            acceptance=("the diff is reviewed against the work order",),
            artifacts=report.changed_paths,
            budget={"rounds": 1},
            evidence=(f"external_agent_report:{report.report_id}", f"tests_gate:{tests_gate}"),
            status="accepted" if report.gate == "PASS" else "rejected",
        ),
    )


def _buggy_calc_repo(tmp_path: Path) -> Path:
    return _git_repo(
        tmp_path,
        extra_files={
            "calc.py": "def add(a, b):\n    return a - b\n",
            "tests/test_calc.py": (
                "from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n"
            ),
        },
    )


def test_collaboration_measures_quality_from_artifacts_not_a_self_report(tmp_path):
    repo = _buggy_calc_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """from pathlib import Path
Path("calc.py").write_text("def add(a, b):" + chr(10) + "    return a + b" + chr(10))
print("QUALITY SCORE: 5/5 - self-reported, not evidence")
""",
    )

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "fix add",
        worktree_root=tmp_path / "wt-measure",
        run_tests_flag=True,
        test_paths=["tests/test_calc.py"],
        run_review_flag=False,
        cleanup=True,
    )
    assert report.gate == "PASS"
    assert report.tests is not None and report.tests.gate == "PASS"

    chain = _collaboration(report)
    measurement = measure_worker_quality(
        report,
        task_id="F08-measure",
        worker="striker",
        reviewer="forge-reviewer",
        messages=chain,
    )

    assert measurement.changed_paths == ("calc.py",)
    assert measurement.tests_gate == "PASS"
    assert measurement.tests_returncode == 0
    assert measurement.first_pass_ok is True
    assert measurement.source == "artifacts"
    assert measurement.handoff_task_ids == tuple(message.task_id for message in chain)
    assert f"external_agent_report:{report.report_id}" in measurement.evidence
    assert "cost" in measurement.untested
    # The worker's own score is never part of a measurement.
    assert "score" not in QualityMeasurement.model_fields
    assert "5/5" not in measurement.model_dump_json()


def test_collaboration_records_failed_worker_and_refuses_self_review(tmp_path):
    repo = _buggy_calc_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """from pathlib import Path
Path("calc.py").write_text("def add(a, b):" + chr(10) + "    return a * b" + chr(10))
""",
    )

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "fix add",
        worktree_root=tmp_path / "wt-reject",
        run_tests_flag=True,
        test_paths=["tests/test_calc.py"],
        run_review_flag=False,
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert report.tests is not None and report.tests.gate == "FAIL"

    chain = _collaboration(report)
    assert chain[-1].status == "rejected"

    measurement = measure_worker_quality(
        report,
        task_id="F08-measure",
        worker="striker",
        reviewer="forge-reviewer",
        messages=chain,
    )
    assert measurement.worker_gate == "FAIL"
    assert measurement.tests_gate == "FAIL"
    assert measurement.first_pass_ok is False

    with pytest.raises(ValueError, match="own release"):
        measure_worker_quality(report, task_id="F08", worker="striker", reviewer="Striker")
    with pytest.raises(ValueError, match="last handoff"):
        measure_worker_quality(
            report,
            task_id="F08",
            worker="blacksmith",
            reviewer="striker",
            messages=chain,
        )


def test_qualification_doc_names_every_untested_field() -> None:
    doc = Path(__file__).resolve().parents[1] / "docs" / "forge-qualification.md"
    assert doc.is_file(), doc
    text = doc.read_text(encoding="utf-8")
    assert "measure_worker_quality" in text
    missing = [name for name in UNTESTED_OFFLINE if name not in text]
    assert not missing, f"docs/forge-qualification.md does not name untested fields: {missing}"


# --------------------------------------------------------------------------- #
# Worker-seam metering: reported usage only, absent means unmetered
# --------------------------------------------------------------------------- #


def _stored_report(*, token_usage: TokenUsage | None = None) -> ExternalAgentReport:
    now = datetime.now(UTC)
    root = "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
        token_usage=token_usage,
        gate="PASS",
    )


def test_token_usage_totals_only_reported_parts() -> None:
    usage = TokenUsage(prompt_tokens=3, completion_tokens=4)
    assert usage.total_tokens == 7
    assert usage.cost_usd is None  # no price unless the worker reported one

    with pytest.raises(ValueError):
        TokenUsage(prompt_tokens=-1)
    with pytest.raises(ValueError):
        TokenUsage(completion_tokens=-1)
    with pytest.raises(ValueError):
        TokenUsage(cost_usd=-0.01)


def test_external_agent_store_keeps_absent_usage_null_not_zero(tmp_path: Path) -> None:
    db = tmp_path / "reports.db"
    unmetered = _stored_report()
    metered = _stored_report(token_usage=TokenUsage(prompt_tokens=10, completion_tokens=5))
    with ExternalAgentStore(db) as store:
        store.save(unmetered)
        store.save(metered)
        assert store.load(unmetered.report_id) == unmetered
        assert store.load(metered.report_id) == metered

    conn = sqlite3.connect(db)
    try:
        rows = dict(
            conn.execute(
                "SELECT report_id, total_tokens FROM forge_external_agent_reports"
            ).fetchall()
        )
    finally:
        conn.close()
    assert rows[unmetered.report_id] is None  # unmetered, not zero
    assert rows[metered.report_id] == 15


def test_external_agent_store_migrates_legacy_schema_additively(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    legacy = _stored_report()
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            "CREATE TABLE forge_external_agent_reports ("
            " report_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,"
            " gate TEXT NOT NULL, document TEXT NOT NULL);"
        )
        conn.execute(
            "INSERT INTO forge_external_agent_reports"
            " (report_id, created_at, gate, document) VALUES (?, ?, ?, ?)",
            (
                legacy.report_id,
                legacy.created_at.isoformat(),
                legacy.gate,
                legacy.model_dump_json(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    metered = _stored_report(token_usage=TokenUsage(prompt_tokens=1, completion_tokens=2))
    with ExternalAgentStore(db) as store:  # migrates the old table in place
        assert store.load(legacy.report_id) == legacy
        store.save(metered)

    conn = sqlite3.connect(db)
    try:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(forge_external_agent_reports)")
        }
        rows = dict(
            conn.execute(
                "SELECT report_id, total_tokens FROM forge_external_agent_reports"
            ).fetchall()
        )
    finally:
        conn.close()
    assert "total_tokens" in columns
    assert rows[legacy.report_id] is None
    assert rows[metered.report_id] == 3


# --------------------------------------------------------------------------- #
# Output-seam metering: usage the CLI actually reported, parsed tolerantly
# --------------------------------------------------------------------------- #


def _opencode_step(
    prompt: int,
    completion: int,
    *,
    cost: float,
    reasoning: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
) -> str:
    """One opencode ``--format json`` step event, in its real part shape."""
    return json.dumps(
        {
            "type": "step_finish",
            "timestamp": 1730000000000,
            "sessionID": "ses_fixture",
            "part": {
                "type": "step-finish",
                "reason": "stop",
                "cost": cost,
                "tokens": {
                    "input": prompt,
                    "output": completion,
                    "reasoning": reasoning,
                    "cache": {"read": cache_read, "write": cache_write},
                },
            },
        }
    )


def test_parse_token_usage_sums_opencode_step_finish_events() -> None:
    stdout = "\n".join(
        [
            '{"type":"text","part":{"type":"text","text":"working"}}',
            _opencode_step(120, 30, cost=0.0012, reasoning=10),
            _opencode_step(10, 5, cost=0.0008),
        ]
    )
    usage = parse_token_usage(stdout)
    assert usage is not None
    assert usage.prompt_tokens == 130
    assert usage.completion_tokens == 45
    assert usage.cost_usd == pytest.approx(0.002)


def test_parse_token_usage_counts_opencode_cache_and_reasoning_parts() -> None:
    # Prompt-side = input + cache read + cache write; completion-side =
    # output + reasoning. Every reported part is counted once.
    usage = parse_token_usage(
        _opencode_step(10, 4, cost=0.5, reasoning=1, cache_read=2, cache_write=3)
    )
    assert usage is not None
    assert usage.prompt_tokens == 15
    assert usage.completion_tokens == 5
    assert usage.cost_usd == 0.5


def test_parse_token_usage_from_claude_result_json() -> None:
    line = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "total_cost_usd": 0.045,
            "usage": {
                "input_tokens": 11,
                "cache_creation_input_tokens": 22,
                "cache_read_input_tokens": 33,
                "output_tokens": 44,
            },
        }
    )
    usage = parse_token_usage(line)
    assert usage is not None
    assert usage.prompt_tokens == 66
    assert usage.completion_tokens == 44
    assert usage.cost_usd == pytest.approx(0.045)


def test_parse_token_usage_from_openai_compatible_usage() -> None:
    line = json.dumps(
        {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        }
    )
    assert parse_token_usage(line) == TokenUsage(prompt_tokens=7, completion_tokens=3)


def test_parse_token_usage_from_codex_turn_completed() -> None:
    line = json.dumps(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 50, "cached_input_tokens": 20, "output_tokens": 8},
        }
    )
    usage = parse_token_usage(line)
    assert usage is not None
    assert usage.prompt_tokens == 50  # cached input is a subset, never added twice
    assert usage.completion_tokens == 8


@pytest.mark.parametrize(
    "text",
    [
        "",
        "plain text, no JSON",
        "[1, 2, 3]",
        '{"usage": "many"}',
        '{"usage": {"prompt_tokens": "12", "completion_tokens": true}}',
        '{"usage": {"prompt_tokens": -5, "completion_tokens": -1}}',
        '{"usage": {"prompt_tokens": 10.5}}',
        '{"part": {"tokens": {"input": "x", "cache": "y"}}}',
        '{"usage": {"prompt_tokens": 10}} trailing garbage',
        '{"usage": {"prompt_tokens": 99999999999999999999}}',
        '{"usage": null, "part": null, "tokens": []}',
        "{" * 200,
    ],
)
def test_parse_token_usage_never_crashes_on_odd_output(text: str) -> None:
    assert parse_token_usage(text) is None


def test_parse_token_usage_absent_is_none_not_zero() -> None:
    assert parse_token_usage('{"type": "text", "part": {"text": "hi"}}') is None
    assert parse_token_usage('{"usage": {}}') is None


def test_parse_token_usage_keeps_a_reported_zero() -> None:
    usage = parse_token_usage('{"usage": {"prompt_tokens": 0, "completion_tokens": 0}}')
    assert usage is not None
    assert usage.total_tokens == 0


def test_parse_token_usage_rejects_non_finite_cost_but_keeps_tokens() -> None:
    usage = parse_token_usage('{"usage": {"prompt_tokens": 5}, "cost_usd": Infinity}')
    assert usage == TokenUsage(prompt_tokens=5)
    assert usage.cost_usd is None


def test_parse_token_usage_salvages_a_valid_line_between_junk() -> None:
    stdout = "garbage {\n" + '{"usage": {"prompt_tokens": 4, "completion_tokens": 2}}' + "\n{broken"
    assert parse_token_usage(stdout) == TokenUsage(prompt_tokens=4, completion_tokens=2)


def test_external_agent_records_reported_usage(tmp_path):
    repo = _git_repo(tmp_path)
    usage_line = _opencode_step(10, 4, cost=0.25, reasoning=1)
    agent = _write_agent(
        tmp_path,
        f"""from pathlib import Path
print({usage_line!r})
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )

    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    assert report.gate == "PASS"
    assert report.token_usage is not None
    assert report.token_usage.prompt_tokens == 10
    assert report.token_usage.completion_tokens == 5
    assert report.token_usage.cost_usd == 0.25


def test_external_agent_without_reported_usage_stays_none(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)

    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    assert report.gate == "PASS"
    assert report.token_usage is None


def test_external_agent_odd_usage_output_never_fails_the_run(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        """from pathlib import Path
print('{"usage": {"prompt_tokens": "many", "completion_tokens": true}}')
print('{"tokens": {"input": -3}')
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )

    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    assert report.gate == "PASS"
    assert report.token_usage is None


def test_external_agent_reads_usage_from_stderr_when_stdout_has_none(tmp_path):
    repo = _git_repo(tmp_path)
    usage_line = _opencode_step(3, 1, cost=0.0)
    agent = _write_agent(
        tmp_path,
        f"""import sys
from pathlib import Path
sys.stderr.write({usage_line!r} + chr(10))
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )

    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    assert report.gate == "PASS"
    assert report.token_usage is not None
    assert report.token_usage.prompt_tokens == 3


def test_external_agent_parses_usage_before_bounding_output(tmp_path):
    repo = _git_repo(tmp_path)
    usage_line = _opencode_step(5, 2, cost=0.0)
    agent = _write_agent(
        tmp_path,
        f"""from pathlib import Path
print("x" * 3000)
print({usage_line!r})
print("y" * 3000)
Path("README.md").write_text("hi" + chr(10) + "changed" + chr(10))
""",
    )

    report = run_external_agent(
        str(repo), [sys.executable, str(agent)], "change readme", cleanup=True
    )

    assert report.gate == "PASS"
    # The stored stdout is bounded and no longer contains the usage line...
    assert len(report.stdout) < 6000
    assert "prompt_tokens" not in report.stdout
    # ...but the full stream was metered before truncation.
    assert report.token_usage is not None
    assert report.token_usage.prompt_tokens == 5


# --------------------------------------------------------------------------- #
# C04: the complete route uses independent checks
# --------------------------------------------------------------------------- #
FAILING_HOLDOUT = {"name": "hidden", "command": [sys.executable, "-c", "raise SystemExit(1)"]}
PASSING_HOLDOUT = {"name": "hidden", "command": [sys.executable, "-c", "print('ok')"]}


def _feature_agent(tmp_path: Path) -> Path:
    return _write_agent(
        tmp_path,
        "from pathlib import Path"
        + chr(10)
        + "Path('feature.py').write_text('x = 1' + chr(10))"
        + chr(10),
    )


def test_direct_route_with_failing_required_holdout_is_not_qualified(tmp_path, monkeypatch):
    import agency.tui.forge_app  # noqa: F401 - ensure the module is in sys.modules
    from agency.tui.forge_app import build_from_spec

    forge_app = sys.modules["agency.tui.forge_app"]
    repo = _git_repo(tmp_path)
    agent = _feature_agent(tmp_path)
    monkeypatch.setattr(forge_app, "build_worker_command", lambda **_: (sys.executable, str(agent)))
    captured: list[ExternalAgentReport] = []

    def direct_runner(repo_root, command, task, **kwargs):
        report = run_external_agent(
            repo_root,
            command,
            task,
            route="risky",
            holdout_scenarios=(FAILING_HOLDOUT,),
            **kwargs,
        )
        captured.append(report)
        return report

    result = build_from_spec(
        repo,
        "build a sorter"
        + chr(10)
        + "scope: stdin"
        + chr(10)
        + "acceptance: sorted output"
        + chr(10),
        agent_runner=direct_runner,
        run_tests_flag=False,
        candidate_dir=tmp_path / "candidates",
    )

    assert captured[0].holdout_gate == "FAIL"
    assert captured[0].gate == "FAIL"
    # No qualified artifact is advertised.
    assert result.gate == "FAIL"
    assert result.candidate_id == ""
    assert not list((tmp_path / "candidates").glob("*.patch"))


def test_direct_route_positive_control(tmp_path, monkeypatch):
    import agency.tui.forge_app  # noqa: F401 - ensure the module is in sys.modules
    from agency.tui.forge_app import build_from_spec

    forge_app = sys.modules["agency.tui.forge_app"]
    repo = _git_repo(tmp_path)
    agent = _feature_agent(tmp_path)
    monkeypatch.setattr(forge_app, "build_worker_command", lambda **_: (sys.executable, str(agent)))
    captured: list[ExternalAgentReport] = []

    def direct_runner(repo_root, command, task, **kwargs):
        report = run_external_agent(
            repo_root,
            command,
            task,
            route="risky",
            holdout_scenarios=(PASSING_HOLDOUT,),
            **kwargs,
        )
        captured.append(report)
        return report

    result = build_from_spec(
        repo,
        "build a sorter"
        + chr(10)
        + "scope: stdin"
        + chr(10)
        + "acceptance: sorted output"
        + chr(10),
        agent_runner=direct_runner,
        run_tests_flag=False,
        candidate_dir=tmp_path / "candidates",
    )

    assert captured[0].holdout_gate == "PASS"
    assert result.gate == "PASS", result
    assert result.candidate_id


def test_queued_route_with_failing_required_holdout_is_not_a_qualified_pass(
    tmp_path, striker_on_path
):
    from agency.forge.evidence import EvidenceStore
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _git_repo(tmp_path)
    agent = _feature_agent(tmp_path)
    captured: list[ExternalAgentReport] = []

    def queued_runner(repo_root, command, task, **kwargs):
        kwargs.pop("route", None)
        report = run_external_agent(
            repo_root,
            command,
            task,
            route="risky",
            holdout_scenarios=(FAILING_HOLDOUT,),
            **kwargs,
        )
        captured.append(report)
        return report

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=queued_runner,
        command=(sys.executable, str(agent)),
        evidence=EvidenceStore(":memory:"),
    )
    try:
        job = ops.submit("t", "task", str(repo), role="striker", scope="docs")
        done = ops.dispatch_next()
    finally:
        ops.close()

    assert captured and captured[0].holdout_gate == "FAIL"
    assert done is not None and done.job_id == job.job_id
    assert done.gate != "PASS"
    assert done.state is not JobState.AWAITING_HUMAN


def test_protected_test_change_rejected_even_when_visible_tests_pass(tmp_path):
    repo = _git_repo(
        tmp_path,
        extra_files={
            "tests/test_guard.py": "def test_ok():" + chr(10) + "    assert True" + chr(10)
        },
    )
    agent = _write_agent(
        tmp_path,
        "from pathlib import Path"
        + chr(10)
        + "Path('tests/test_guard.py').write_text("
        + "'def test_ok():' + chr(10) + '    assert True' + chr(10) + chr(10) "
        + "+ 'def test_added():' + chr(10) + '    assert True' + chr(10))"
        + chr(10),
    )

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change a protected test",
        cleanup=True,
        protected_paths=("tests/test_guard.py",),
        run_tests_flag=True,
        test_paths=["tests/test_guard.py"],
    )

    # The visible tests really pass...
    assert report.tests is not None and report.tests.gate == "PASS"
    assert report.inspection.gate == "PASS"
    # ...but a protected test file was edited, so the gate rejects it.
    assert report.gate == "FAIL"
    assert report.protected_paths == ("tests/test_guard.py",)


def test_required_holdout_that_is_absent_fails_closed(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        route="risky",
        holdout_required=True,
        cleanup=True,
    )

    assert report.holdout_gate == "FAIL"
    assert report.gate == "FAIL"


def test_required_holdout_that_runs_and_passes_is_allowed(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _readme_agent(tmp_path)

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        route="risky",
        holdout_required=True,
        holdout_scenarios=(PASSING_HOLDOUT,),
        cleanup=True,
    )

    assert report.holdout_gate == "PASS"
    assert report.gate == "PASS"


def test_worker_receives_original_task_without_manifest(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(tmp_path, "import sys\nprint(sys.argv[1])")
    report = run_external_agent(
        repo, [sys.executable, str(agent)], "build site", run_review_flag=False, cleanup=True
    )
    assert report.stdout.splitlines() == ["build site"]


@pytest.mark.parametrize("args", [[], ["{task}"]])
def test_worker_receives_exact_manifest_before_build(tmp_path, args):
    repo = _git_repo(tmp_path)
    agent = _write_agent(tmp_path, "import sys\nprint(sys.argv[1])")
    report = run_external_agent(
        repo,
        [sys.executable, str(agent), *args],
        "build site",
        expected_files=iter([r"site\index.html", "README.md", "site/index.html"]),
        run_review_flag=False,
        cleanup=True,
    )
    assert report.task == "build site"
    assert report.stdout.splitlines() == [
        "build site",
        "",
        "Create or update every file listed below and change no other files.",
        'Repository-relative paths: ["README.md", "site/index.html"]',
    ]
    assert "expected_files_missing" in report.caveats


def test_manifest_rejects_deleted_deliverable(tmp_path):
    repo = _git_repo(tmp_path)
    agent = _write_agent(tmp_path, 'from pathlib import Path\nPath("README.md").unlink()')
    report = run_external_agent(
        repo,
        [sys.executable, str(agent)],
        "change readme",
        expected_files=["README.md"],
        run_review_flag=False,
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert "expected_files_missing" in report.caveats


def test_manifest_rejects_extra_file_inside_expected_directory(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        "from pathlib import Path\n"
        'Path("site").mkdir(exist_ok=True)\n'
        'Path("site/index.html").write_text("<h1>ok</h1>\\n")\n'
        'Path("site/extra.html").write_text("<h1>unrequested</h1>\\n")\n',
    )
    review_calls = []
    monkeypatch.setattr(
        "agency.forge.external_agent.run_review", lambda *a, **kw: review_calls.append(1)
    )
    report = run_external_agent(
        repo,
        [sys.executable, str(agent)],
        "build site",
        expected_files=["site/index.html"],
        run_review_flag=True,
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert "files_outside_expected_scope" in report.caveats
    assert not review_calls


def test_opencode_step_timing_and_safe_output():
    def event(kind, at, msg="a"):
        return json.dumps({"type": kind, "timestamp": at, "part": {"messageID": msg}})

    stream = "\n".join(
        [
            "not json",
            "[]",
            '{"type":"step_start","part":null}',
            event("step_finish", 0),
            event("step_start", 10),
            event("step_start", 20, "b"),
            event("step_finish", 45),
            event("step_finish", 65, "b"),
            event("step_start", 80),
            event("step_finish", 70),
            event("step_start", 90),
            event("step_finish", 100),
            event("step_start", 110),
            '{"type":"tool_use","part":{"text":"PRIVATE TOOL RESULT"}}',
            '{"type":"text","part":{"text":"done"}}',
        ]
    )
    assert ea._opencode_output(stream) == ("done", (35, 45, 10))


def test_opencode_report_keeps_step_times_without_tool_payloads(tmp_path, monkeypatch):
    from agency.forge.worker_command import build_worker_command

    def fake_run(cmd, cwd, timeout_s, *, env=None):
        Path(cwd, "README.md").write_text("updated\n")
        lines = [
            '{"type":"step_start","timestamp":20,"part":{"messageID":"x"}}',
            '{"type":"step_finish","timestamp":10,"part":{"messageID":"x"}}',
            '{"type":"tool_use","part":{"text":"PRIVATE_RESULT"}}',
            '{"type":"text","part":{"text":"finished"}}',
            '{"type":"step_finish","timestamp":75,"part":{"messageID":"x"}}',
        ]
        return 0, "\n".join(lines), ""

    monkeypatch.setattr(ea, "_run_agent", fake_run)
    report = run_external_agent(
        _git_repo(tmp_path),
        list(build_worker_command()),
        "edit readme",
        run_review_flag=False,
        cleanup=True,
    )
    assert report.gate == "PASS"
    assert report.step_durations_ms == (55,)
    assert report.stdout == "finished"
    assert "PRIVATE_RESULT" not in report.model_dump_json()

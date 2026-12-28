from __future__ import annotations

import os
import subprocess
import sys

from agency.forge import external_agent
from agency.forge.host_hygiene import (
    HostHygieneReport,
    StaleProcess,
    check_host_hygiene,
    find_stale_processes,
)


def _completed(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def test_windows_tasklist_detects_stale_worker_and_excludes_self():
    self_pid = os.getpid()
    csv_out = (
        f'"agency.exe","{self_pid}","Console","1","12,000 K"\n'
        '"opencode.exe","4123","Console","1","45,000 K"\n'
        '"python.exe","9999","Console","1","10,000 K"\n'
    )

    report = check_host_hygiene(
        platform="win32",
        command_runner=lambda _cmd, _timeout: _completed(csv_out),
    )

    assert report.checked is True
    assert report.process_count == 1
    assert report.processes == (StaleProcess(pid=4123, name="opencode.exe"),)
    assert "opencode.exe(pid=4123)" in report.warning
    assert "taskkill /PID <pid> /F" in report.warning


def test_posix_ps_detects_multiple_watched_processes():
    ps_out = (
        f"  {os.getpid()} agency\n"
        "  2001 agency\n"
        "  2002 codex\n"
        "  3000 bash\n"
    )

    report = check_host_hygiene(
        platform="linux",
        command_runner=lambda _cmd, _timeout: _completed(ps_out),
    )

    assert report.checked is True
    assert report.processes == (
        StaleProcess(pid=2001, name="agency"),
        StaleProcess(pid=2002, name="codex"),
    )
    assert "2 lingering process(es)" in report.warning
    assert "kill <pid>" in report.warning


def test_single_non_worker_process_below_threshold_does_not_warn():
    csv_out = '"agency.exe","5555","Console","1","12,000 K"\n'

    report = check_host_hygiene(
        platform="win32",
        warn_threshold=2,
        command_runner=lambda _cmd, _timeout: _completed(csv_out),
    )

    assert report.checked is True
    assert report.process_count == 1
    assert report.warning == ""


def test_find_stale_processes_fails_open_on_error_or_nonzero_exit():
    def _raising_runner(_cmd, _timeout):
        raise subprocess.TimeoutExpired(cmd="tasklist", timeout=5.0)

    checked, procs = find_stale_processes(platform="win32", command_runner=_raising_runner)
    assert checked is False
    assert procs == ()

    report = check_host_hygiene(
        platform="linux",
        command_runner=lambda _cmd, _timeout: _completed("", returncode=1),
    )
    assert report.checked is False
    assert report.processes == ()
    assert report.warning == ""


def test_run_external_agent_logs_host_hygiene_warning_without_blocking(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "README.md").write_text("hello\n")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    agent = tmp_path / "agent.py"
    agent.write_text(
        "from pathlib import Path\n"
        "p = Path('README.md')\n"
        "p.write_text(p.read_text() + 'updated\\n')\n"
    )

    warnings: list[tuple[str, dict]] = []
    orig_warning = external_agent.logger.warning

    def _capture_warning(event: str, **kwargs):
        warnings.append((event, kwargs))
        return orig_warning(event, **kwargs)

    monkeypatch.setattr(external_agent.logger, "warning", _capture_warning)
    monkeypatch.setattr(
        external_agent,
        "check_host_hygiene",
        lambda: HostHygieneReport(
            checked=True,
            processes=(StaleProcess(pid=4242, name="opencode.exe"),),
            warning="host hygiene: 1 lingering process(es) detected [opencode.exe(pid=4242)]",
        ),
    )

    report = external_agent.run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "noop",
        cleanup=True,
    )

    assert report.exit_code == 0
    assert report.changed_paths == ("README.md",)
    hygiene_events = [kw for ev, kw in warnings if ev == "forge.host_hygiene_warning"]
    assert len(hygiene_events) == 1
    assert hygiene_events[0]["process_count"] == 1
    assert hygiene_events[0]["processes"] == [{"pid": 4242, "name": "opencode.exe"}]

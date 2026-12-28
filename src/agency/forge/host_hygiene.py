"""Host hygiene preflight: detect lingering worker/server processes before Forge dispatch.

Non-blocking and fail-open: if process inspection is unavailable or fails,
returns an empty report so governed builds are never blocked by tooling quirks.
"""

from __future__ import annotations

import csv
import io
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

DEFAULT_WATCHED_PROCESSES: tuple[str, ...] = ("opencode", "codex", "agency")
DEFAULT_WORKER_PROCESSES: frozenset[str] = frozenset({"opencode", "codex"})
DEFAULT_WARN_THRESHOLD = 2
PROCESS_LIST_TIMEOUT_S = 5.0
MAX_REPORTED_PROCESSES = 10


class StaleProcess(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int
    name: str


class HostHygieneReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    checked: bool
    processes: tuple[StaleProcess, ...] = ()
    warning: str = ""

    @property
    def process_count(self) -> int:
        return len(self.processes)


CommandRunner = Callable[[list[str], float], subprocess.CompletedProcess[str]]


def _default_command_runner(cmd: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )


def _normalize_stem(name: str) -> str:
    stem = Path(name.strip().strip('"')).stem.lower()
    return stem


def _parse_tasklist_csv(output: str, targets: frozenset[str], excluded_pids: frozenset[int]) -> list[StaleProcess]:
    found: list[StaleProcess] = []
    reader = csv.reader(io.StringIO(output))
    for row in reader:
        if len(row) < 2:
            continue
        raw_name, raw_pid = row[0].strip(), row[1].strip()
        try:
            pid = int(raw_pid)
        except ValueError:
            continue
        if pid in excluded_pids:
            continue
        if _normalize_stem(raw_name) in targets:
            found.append(StaleProcess(pid=pid, name=raw_name))
    return found


def _parse_ps_output(output: str, targets: frozenset[str], excluded_pids: frozenset[int]) -> list[StaleProcess]:
    found: list[StaleProcess] = []
    for line in output.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        raw_pid, raw_name = parts
        try:
            pid = int(raw_pid)
        except ValueError:
            continue
        if pid in excluded_pids:
            continue
        if _normalize_stem(raw_name) in targets:
            found.append(StaleProcess(pid=pid, name=raw_name.strip()))
    return found


def find_stale_processes(
    targets: Sequence[str] = DEFAULT_WATCHED_PROCESSES,
    *,
    excluded_pids: Sequence[int] | None = None,
    platform: str | None = None,
    command_runner: CommandRunner | None = None,
) -> tuple[bool, tuple[StaleProcess, ...]]:
    """Return ``(checked, processes)`` for lingering watched processes."""
    normalized_targets = frozenset(_normalize_stem(t) for t in targets if t.strip())
    if not normalized_targets:
        return True, ()

    default_excluded = {os.getpid()}
    if hasattr(os, "getppid"):
        default_excluded.add(os.getppid())
    if excluded_pids is not None:
        default_excluded.update(excluded_pids)
    excluded = frozenset(default_excluded)

    plat = platform or sys.platform
    runner = command_runner or _default_command_runner
    cmd = ["tasklist", "/FO", "CSV", "/NH"] if plat == "win32" else ["ps", "-eo", "pid=,comm="]

    try:
        proc = runner(cmd, PROCESS_LIST_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return False, ()

    if proc.returncode != 0:
        return False, ()

    parsed = (
        _parse_tasklist_csv(proc.stdout or "", normalized_targets, excluded)
        if plat == "win32"
        else _parse_ps_output(proc.stdout or "", normalized_targets, excluded)
    )
    parsed.sort(key=lambda item: item.pid)
    return True, tuple(parsed)


def format_hygiene_warning(
    processes: Sequence[StaleProcess],
    *,
    platform: str | None = None,
) -> str:
    """Format a concise operator warning with PIDs and a safe reap hint."""
    if not processes:
        return ""
    shown = processes[:MAX_REPORTED_PROCESSES]
    summary = ", ".join(f"{p.name}(pid={p.pid})" for p in shown)
    extra = f" (+{len(processes) - len(shown)} more)" if len(processes) > len(shown) else ""
    plat = platform or sys.platform
    reap_hint = (
        "taskkill /PID <pid> /F"
        if plat == "win32"
        else "kill <pid>"
    )
    return (
        f"host hygiene: {len(processes)} lingering process(es) detected "
        f"[{summary}{extra}]; may compete for CPU during Forge build "
        f"(inspect or reap with `{reap_hint}`)."
    )


def check_host_hygiene(
    *,
    targets: Sequence[str] = DEFAULT_WATCHED_PROCESSES,
    warn_threshold: int = DEFAULT_WARN_THRESHOLD,
    excluded_pids: Sequence[int] | None = None,
    platform: str | None = None,
    command_runner: CommandRunner | None = None,
) -> HostHygieneReport:
    """Inspect host for lingering worker/server processes and build a warning if needed."""
    checked, processes = find_stale_processes(
        targets,
        excluded_pids=excluded_pids,
        platform=platform,
        command_runner=command_runner,
    )
    if not checked or not processes:
        return HostHygieneReport(checked=checked, processes=processes, warning="")

    has_worker = any(_normalize_stem(p.name) in DEFAULT_WORKER_PROCESSES for p in processes)
    if not has_worker and len(processes) < warn_threshold:
        return HostHygieneReport(checked=True, processes=processes, warning="")

    warning = format_hygiene_warning(processes, platform=platform)
    return HostHygieneReport(checked=True, processes=processes, warning=warning)

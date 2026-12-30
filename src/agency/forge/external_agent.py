"""Forge external coding-agent runner.

Orchestrates an external coding agent (opencode, claude code, codex, chimera,
...) inside an isolated git worktree, then runs the Forge inspection +
security (+ optional test) gates on whatever it changed.

The Forge itself still does not author code: the external agent does. Forge
owns isolation, change detection, and verification. Never auto-merges or
authorizes release.

Reliability hardening (Windows + CI):
- Bare executable names are resolved through ``PATH`` so ``.CMD``/``.BAT``
  shims (npm installs) launch instead of failing with ``WinError 2``.
- The agent runs with an explicit timeout and is killed as a process tree, so
  a hung agent cannot hold the worktree open or block the runner.
- Worktrees, and branches this runner created, are removed in a ``finally``
  block when ``cleanup=True``; a failed worktree create prunes stale metadata.
- Tracked lockfiles (``uv.lock``) and the original checkout are guarded: an
  agent that changes them fails the gate instead of passing silently.
- Isolation is re-verified after the run: the original checkout's git status is
  snapshotted before the agent starts and compared afterwards, so an agent that
  escapes its worktree (edits outside it) fails the gate naming the paths.
- Agent failures keep a bounded, secret-redacted tail of stderr (stdout
  fallback) in ``failure_detail`` so provider errors are diagnosable.
- JSON serialization never goes through Rich, whose 80-column default wrap
  would corrupt machine-readable output when stdout is piped.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import IO, Any, Literal, Self, TextIO
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.core.windows_job import WindowsJob
from agency.forge.analysis_scope import analysis_scope
from agency.forge.apprentice_policy import APPRENTICE_ROLE, enforce_apprentice_policy
from agency.forge.critic_providers import CriticUnavailableError, build_live_critics
from agency.forge.diff_budget import DiffBudgetReport, FileChange, check_diff_budget
from agency.forge.env_config import (
    discover_env_file,
    load_env_file,
    parse_env_file,
    scrubbed_child_env,
)
from agency.forge.gold_set import GoldSet
from agency.forge.holdout import run_holdout
from agency.forge.host_hygiene import check_host_hygiene
from agency.forge.human_gates import required_human_gates
from agency.forge.inspection import InspectionReport, inspect_changes
from agency.forge.observability import PhaseTiming
from agency.forge.parallel_gates import ParallelGateReport, run_parallel_gates
from agency.forge.pipeline import CAVEATS as _PIPELINE_CAVEATS
from agency.forge.planning import check_plan, path_allowed
from agency.forge.quorum import CriticLike
from agency.forge.regression_first import RegressionVerdict, check_regression_first
from agency.forge.reviewer import (
    ReviewReport,
    build_review_llm,
    review_provider_mode,
    run_review,
)
from agency.forge.risky_review import RiskyReviewReport, apply_risky_review
from agency.forge.routing import apply_route_model, pinned_model, resolve_route
from agency.forge.runtime_specs import spec_for
from agency.forge.runtime_verify import RuntimeReport, verify_runtime
from agency.forge.security_scan import SecurityReport, scan_changes
from agency.forge.test_runner import MAX_TEST_TIMEOUT_S, TestReport, run_tests
from agency.forge.worker_command import worker_failure
from agency.forge.worktree import (
    WorktreeError,
    WorktreeInfo,
    create_worktree,
    isolation_violations,
    remove_worktree,
    snapshot_changes,
)

logger = structlog.get_logger(__name__)

MAX_STDIO_CHARS = 4000
MAX_FAILURE_DETAIL_CHARS = 500
MAX_CHANGED_PATHS = 256
MAX_REPORTED_TOKENS = 2**31 - 1
"""Upper bound for a believable reported count; larger numbers are ignored, not clamped."""

_MAX_USAGE_LINE_CHARS = 1_048_576

DEFAULT_BRANCH = "forge-external-agent"
DEFAULT_TIMEOUT_S = 600
MAX_AGENT_TIMEOUT_S = 7_200
DEFAULT_TEST_TIMEOUT_S = 120
GIT_TIMEOUT_S = 30
KILL_GRACE_TIMEOUT_S = 15

PROTECTED_TRACKED_PATHS: tuple[str, ...] = ("uv.lock",)
"""Tracked files an external agent must not modify; the gate fails if it does."""

_WINDOWS_BATCH_SUFFIXES = frozenset({".bat", ".cmd"})
_IGNORED_CHANGED_PREFIXES: tuple[str, ...] = (
    ".venv/",
    "node_modules/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
)

ExternalAgentGate = Literal["PASS", "FAIL"]

_BASE_CAVEATS = ("agent_output_unverified", *_PIPELINE_CAVEATS, "review_not_run")


class TokenUsage(BaseModel):
    """Token usage a worker actually reported.

    Absent usage is ``None`` on the report - unmetered, never a zero. The
    total is arithmetic over the reported parts, and ``cost_usd`` is carried
    only when the worker reported a price: Forge never derives one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class ExternalAgentReport(BaseModel):
    """Immutable outcome of one external-agent run + Forge gates."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    worktree_path: str = Field(min_length=1)
    branch: str = Field(min_length=1)
    base_commit: str = ""
    command: tuple[str, ...] = ()
    task: str = ""
    exit_code: int | None = None
    worker_failure: str = ""
    changed_paths: tuple[str, ...] = ()
    protected_paths: tuple[str, ...] = ()
    main_repo_changes: tuple[str, ...] = ()
    isolation_violations: tuple[str, ...] = ()
    stdout: str = ""
    stderr: str = ""
    failure_detail: str = ""
    duration_s: float = Field(default=0.0, ge=0)
    worker_log_path: str = ""
    token_usage: TokenUsage | None = None
    step_durations_ms: tuple[int, ...] = ()
    inspection: InspectionReport
    security: SecurityReport
    tests: TestReport | None = None
    review: ReviewReport | None = None
    plan_gate: str = "NOT_REQUIRED"
    plan_findings: tuple[str, ...] = ()
    route: str = "standard"
    role: str = "striker"
    policy_allowed: bool = True
    effective_tool_budget: int = 0
    policy_reasons: tuple[str, ...] = ()
    model: str = ""
    model_applied: str = ""
    model_mechanism: str = ""
    worker_provider: str = ""
    review_config_source: str = ""
    review_provider_mode: str = ""
    review_provider: str = ""
    runtime: RuntimeReport | None = None
    diff_budget: DiffBudgetReport | None = None
    regression: RegressionVerdict | None = None
    parallel: ParallelGateReport | None = None
    risky_review: RiskyReviewReport | None = None
    holdout_gate: str = ""
    phases: tuple[PhaseTiming, ...] = ()
    gate: ExternalAgentGate
    caveats: tuple[str, ...] = _BASE_CAVEATS
    note: str = "External coding agent run; Forge does not auto-merge or authorize release."


def render_report_json(report: ExternalAgentReport, *, indent: int | None = None) -> str:
    """Serialize *report* to JSON without Rich/terminal-width wrapping.

    Rich's ``Console`` hard-wraps at the terminal width (80 columns when stdout
    is piped), which corrupts JSON routed through it. This emits plain JSON so
    CI consumers parse it regardless of ``COLUMNS`` or tty state.
    """
    return report.model_dump_json(indent=indent)


def write_report_json(
    report: ExternalAgentReport, path: str | Path, *, indent: int | None = None
) -> Path:
    """Atomically write *report* as JSON to *path*; no Rich involvement."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(render_report_json(report, indent=indent))
            handle.write("\n")
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def emit_report_json(
    report: ExternalAgentReport,
    *,
    stream: TextIO | None = None,
    indent: int | None = None,
) -> None:
    """Write *report* JSON to *stream* (default stdout) without Rich wrapping."""
    out = sys.stdout if stream is None else stream
    out.write(render_report_json(report, indent=indent))
    out.write("\n")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_external_agent_reports (
    report_id  TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    gate       TEXT NOT NULL,
    document   TEXT NOT NULL,
    total_tokens INTEGER
);
"""


class ExternalAgentStore:
    """Synchronous SQLite persistence for :class:`ExternalAgentReport`."""

    def __init__(self, db_path: str | Path = "forge_external_agent.db") -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)
        self._migrate_total_tokens()

    def _migrate_total_tokens(self) -> None:
        """Add the metering column to pre-metering databases (idempotent).

        The column is nullable on purpose: absent usage stays NULL, never 0.
        """
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(forge_external_agent_reports)")
        }
        if "total_tokens" not in columns:
            self._conn.execute(
                "ALTER TABLE forge_external_agent_reports ADD COLUMN total_tokens INTEGER"
            )
            self._conn.commit()

    def save(self, report: ExternalAgentReport) -> str:
        self._conn.execute(
            "INSERT INTO forge_external_agent_reports"
            " (report_id, created_at, gate, document, total_tokens) VALUES (?, ?, ?, ?, ?)",
            (
                report.report_id,
                report.created_at.isoformat(),
                report.gate,
                report.model_dump_json(),
                report.token_usage.total_tokens if report.token_usage is not None else None,
            ),
        )
        self._conn.commit()
        logger.info("forge.external_agent_saved", report_id=report.report_id, gate=report.gate)
        return report.report_id

    def load(self, report_id: str) -> ExternalAgentReport | None:
        cursor = self._conn.execute(
            "SELECT document FROM forge_external_agent_reports WHERE report_id = ?",
            (report_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return ExternalAgentReport.model_validate_json(row[0])

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _truncate(text: str, limit: int = MAX_STDIO_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + "\n...[truncated]...\n" + text[-limit // 2 :]


_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
    re.compile(r"(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD)\s*[=:]\s*\S+", re.IGNORECASE),
)


def _redact_secrets(text: str) -> str:
    """Best-effort redaction of common credential shapes before reporting."""
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[redacted]", redacted)
    return redacted


def _failure_detail(stdout: str, stderr: str, limit: int = MAX_FAILURE_DETAIL_CHARS) -> str:
    """Bounded, redacted tail of agent stderr (stdout fallback) for diagnostics."""
    source = stderr.strip() or stdout.strip()
    if not source:
        return ""
    source = _redact_secrets(source)
    if len(source) <= limit:
        return source
    return "...[truncated]...\n" + source[-limit:]


def _write_worker_log(report_id: str, stdout: str, stderr: str) -> str:
    """Persist one bounded, redacted worker log and return its path."""

    root = Path.home() / ".agency" / "forge-logs"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / f"{report_id}.log"
    payload = _redact_secrets(
        "=== stdout ===\n"
        + stdout[: 256 * 1024]
        + "\n=== stderr ===\n"
        + stderr[: 256 * 1024]
        + "\n"
    )
    path.write_text(payload, encoding="utf-8")
    return str(path)


def _decode_stream(value: bytes | bytearray | str | None) -> str:
    """Decode subprocess output defensively across platforms."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


_PROMPT_KEYS = (
    "prompt_tokens",
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
_COMPLETION_KEYS = ("completion_tokens", "output_tokens")
_COST_KEYS = ("cost_usd", "total_cost_usd", "cost")


def _reported_tokens(value: object) -> int | None:
    """A token count as the CLI reported it; bools, negatives and absurd values do not count."""
    if type(value) is int and 0 <= value <= MAX_REPORTED_TOKENS:
        return value
    return None


def _reported_cost(value: object) -> float | None:
    """A price as the CLI reported it; only finite non-negative numbers count."""
    if type(value) is int or type(value) is float:
        cost = float(value)
        if math.isfinite(cost) and cost >= 0:
            return cost
    return None


def _count_parts(holder: dict[str, Any], keys: tuple[str, ...]) -> tuple[int, bool]:
    """Sum the reported counts among *keys*, and whether any was reported at all."""
    values = [_reported_tokens(holder.get(key)) for key in keys]
    return sum(value for value in values if value is not None), any(
        value is not None for value in values
    )


def _cost_from(*holders: dict[str, Any]) -> float | None:
    """The first reported price across *holders*; absent stays None."""
    for holder in holders:
        for key in _COST_KEYS:
            cost = _reported_cost(holder.get(key))
            if cost is not None:
                return cost
    return None


def _usage_parts(usage: dict[str, Any]) -> tuple[int, int] | None:
    """Prompt/completion counts from a flat usage object, or None when nothing was reported."""
    prompt, prompt_reported = _count_parts(usage, _PROMPT_KEYS)
    completion, completion_reported = _count_parts(usage, _COMPLETION_KEYS)
    if not (prompt_reported or completion_reported):
        return None
    return prompt, completion


def _opencode_parts(tokens: dict[str, Any], cost: object) -> tuple[int, int, float | None] | None:
    """opencode's tokens shape: input/cache are prompt-side, output/reasoning completion-side."""
    prompt, prompt_reported = _count_parts(tokens, ("input",))
    cache = tokens.get("cache")
    cache_read, cache_read_reported = (
        _count_parts(cache, ("read",)) if isinstance(cache, dict) else (0, False)
    )
    cache_write, cache_write_reported = (
        _count_parts(cache, ("write",)) if isinstance(cache, dict) else (0, False)
    )
    completion, completion_reported = _count_parts(tokens, ("output", "reasoning"))
    if not (prompt_reported or cache_read_reported or cache_write_reported or completion_reported):
        return None
    return prompt + cache_read + cache_write, completion, _reported_cost(cost)


def _usage_record(obj: dict[str, Any]) -> tuple[int, int, float | None] | None:
    """One usage record from a JSON object; the first recognized shape wins.

    Recognized shapes (one record per line, so nothing is counted twice):
    opencode step events (``part.tokens`` + ``part.cost``), flat ``usage``
    objects (OpenAI-compatible, Claude result, Codex turn), and an explicit
    ``token_usage`` object.
    """
    candidates = [obj]
    part = obj.get("part")
    if isinstance(part, dict):
        candidates.insert(0, part)
    for candidate in candidates:
        tokens = candidate.get("tokens")
        if isinstance(tokens, dict):
            record = _opencode_parts(tokens, candidate.get("cost"))
            if record is not None:
                return record
    for candidate in candidates:
        usage = candidate.get("usage")
        if isinstance(usage, dict):
            parts = _usage_parts(usage)
            if parts is not None:
                return parts[0], parts[1], _cost_from(candidate, usage)
    direct = obj.get("token_usage")
    if isinstance(direct, dict):
        parts = _usage_parts(direct)
        if parts is not None:
            return parts[0], parts[1], _cost_from(obj, direct)
    return None


def _opencode_output(text: str) -> tuple[str, tuple[int, ...]]:
    """Keep assistant replies and completed step timings, excluding tool payloads."""
    starts: dict[str, int] = {}
    durations: list[int] = []
    replies: list[str] = []
    for line in text.splitlines():
        if len(line) > _MAX_USAGE_LINE_CHARS:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or not isinstance(event.get("part"), dict):
            continue
        part = event["part"]
        kind = event.get("type")
        if kind == "text" and isinstance(part.get("text"), str):
            replies.append(part["text"])
        key = part.get("messageID")
        at = event.get("timestamp")
        if not isinstance(key, str) or not key or type(at) is not int or at < 0:
            continue
        if kind == "step_start":
            starts[key] = at
        elif kind == "step_finish":
            start = starts.get(key)
            if start is not None and at >= start:
                durations.append(at - start)
                del starts[key]
    return "\n".join(replies), tuple(durations)


def parse_token_usage(text: str) -> TokenUsage | None:
    """Sum the token usage a CLI actually reported in its JSON output.

    Tolerant by design: only a line that is one JSON object with a recognized
    usage shape counts; malformed, hostile or unrelated lines are skipped and
    never raise. Absent usage stays ``None`` - never a zero. Call this on the
    full captured stream, before the report's bounded copy truncates it.
    """
    prompt = completion = 0
    cost = 0.0
    cost_reported = False
    reported = False
    for line in (text or "").splitlines():
        if len(line) > _MAX_USAGE_LINE_CHARS:
            continue
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except (ValueError, RecursionError):
            continue
        if not isinstance(obj, dict):
            continue
        record = _usage_record(obj)
        if record is None:
            continue
        prompt += record[0]
        completion += record[1]
        if record[2] is not None:
            cost += record[2]
            cost_reported = True
        reported = True
    if not reported:
        return None
    return TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        cost_usd=cost if cost_reported and math.isfinite(cost) else None,
    )


def _is_windows() -> bool:
    return sys.platform == "win32"


def _resolve_executable(exe: str) -> str:
    """Resolve a bare executable name through ``PATH``.

    On Windows a bare name such as ``opencode`` is not found by
    ``CreateProcess`` even when an ``opencode.cmd`` shim is on ``PATH``;
    ``shutil.which`` applies ``PATHEXT`` and finds the shim.
    """
    if not exe or Path(exe).is_absolute():
        return exe
    resolved = shutil.which(exe) or exe
    # The npm CMD shim reparses multiline specifications through cmd.exe.
    # Use the bundled native executable when this installation provides it.
    if exe.casefold() == "opencode" and _is_batch_shim(resolved):
        native = (
            Path(resolved).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        )
        if native.is_file():
            return str(native)
    return resolved


def _is_batch_shim(exe: str) -> bool:
    """True for Windows ``.CMD``/``.BAT`` shims that may need ``cmd.exe``."""
    return _is_windows() and Path(exe).suffix.lower() in _WINDOWS_BATCH_SUFFIXES


def _spawn(
    cmd_list: list[str],
    cwd: str,
    stdout: IO[bytes],
    stderr: IO[bytes],
    *,
    env: dict[str, str] | None = None,
) -> subprocess.Popen[str]:
    """Start the agent in its own session/process group for tree kills.

    When *env* is given it is passed explicitly to the child; the parent
    ``os.environ`` is never handed to a worker unsanitized by the caller.
    """
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdout": stdout,
        "stderr": stderr,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if env is not None:
        kwargs["env"] = env
    if _is_windows():
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd_list, **kwargs)


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Best-effort terminate of the agent and any children it spawned."""
    if _is_windows():
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=KILL_GRACE_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    import signal

    # POSIX-only APIs are looked up dynamically so this module also type-checks
    # and imports on Windows.
    killpg = getattr(os, "killpg", None)
    getpgid = getattr(os, "getpgid", None)
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    if killpg is not None and getpgid is not None:
        try:
            killpg(getpgid(proc.pid), sigkill)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_agent(
    cmd_list: list[str],
    cwd: str,
    timeout_s: int,
    *,
    env: dict[str, str] | None = None,
) -> tuple[int | None, str, str]:
    """Run the agent with an explicit timeout and process-tree cleanup."""
    # Files avoid pipe readers waiting forever for inherited handles in descendants.
    with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
        try:
            proc = _spawn(cmd_list, cwd, stdout_file, stderr_file, env=env)
        except (OSError, ValueError) as exc:
            if not _is_batch_shim(cmd_list[0]):
                return 127, "", f"failed to launch agent: {exc}"
            fallback = ["cmd", "/c", "call", cmd_list[0], *cmd_list[1:]]
            try:
                proc = _spawn(fallback, cwd, stdout_file, stderr_file, env=env)
            except (OSError, ValueError) as fallback_exc:
                return 127, "", f"failed to launch agent: {fallback_exc}"

        timed_out = False
        job = WindowsJob()
        try:
            assigned = job.assign(proc)
            try:
                # Keep progress tied to the live child and one absolute deadline.
                started = monotonic()
                remaining = float(timeout_s)
                while True:
                    try:
                        proc.wait(timeout=min(30.0, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        elapsed = monotonic() - started
                        if remaining <= 30.0 or elapsed >= timeout_s:
                            raise
                        logger.info(
                            "forge.striker_milestone",
                            elapsed_s=round(elapsed, 1),
                            worktree=cwd,
                        )
                        remaining = timeout_s - (monotonic() - started)
                        if remaining <= 0:
                            raise
            except subprocess.TimeoutExpired:
                timed_out = True
                if assigned:
                    job.close()
                else:
                    _kill_process_tree(proc)
                try:
                    proc.wait(timeout=KILL_GRACE_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            job.close()
        stdout_file.flush()
        stderr_file.flush()
        stdout_size = os.fstat(stdout_file.fileno()).st_size
        stderr_size = os.fstat(stderr_file.fileno()).st_size
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = _decode_stream(stdout_file.read(stdout_size))
        stderr = _decode_stream(stderr_file.read(stderr_size))
    if timed_out:
        stderr = (stderr + "\n[timeout]").strip()
    return (124 if timed_out else proc.returncode), stdout, stderr


def _changed_paths(worktree: Path, base_commit: str = "") -> list[str]:
    """Return files changed relative to the dispatch base, committed or not."""
    paths: set[str] = set()
    base = base_commit or "HEAD"
    for git_args in (
        ["diff", "--name-only", "-z", f"{base}..HEAD"],
        ["diff", "--name-only", "-z", "HEAD"],
        ["ls-files", "--others", "--exclude-standard", "-z"],
    ):
        try:
            out = subprocess.run(
                ["git", "-C", str(worktree), *git_args],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=GIT_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        for raw in out.stdout.split("\0"):
            path = raw.strip().replace("\\", "/")
            if not path or path.startswith(_IGNORED_CHANGED_PREFIXES):
                continue
            paths.add(path)
    return sorted(paths)[:MAX_CHANGED_PATHS]


def _tracked_changes(repo: Path) -> tuple[str, ...]:
    """Return tracked-file changes in ``repo``; untracked files are excluded."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "-z", "--untracked-files=no"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    paths: set[str] = set()
    for chunk in out.stdout.split("\0"):
        if len(chunk) <= 3:
            continue
        path = chunk[3:].strip().replace("\\", "/")
        if path:
            paths.add(path)
    return tuple(sorted(paths))


def _branch_exists(repo: Path, branch: str) -> bool:
    """True if *branch* exists; defaults to True when git cannot answer."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", branch],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return out.returncode == 0


def _prune_worktrees(repo: Path) -> None:
    """Best-effort removal of stale worktree metadata after a failed create."""
    try:
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "prune"],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _remove_worktree_quiet(repo: Path, worktree_path: Path) -> bool:
    """Remove *worktree_path*, logging (not raising) on failure."""
    try:
        remove_worktree(repo, worktree_path)
    except WorktreeError as exc:
        logger.warning("forge.external_agent_cleanup_failed", error=str(exc))
        return False
    return True


def _delete_branch_quiet(repo: Path, branch: str) -> None:
    """Delete a branch this runner created; never raises."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "branch", "-D", branch],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("forge.external_agent_branch_delete_failed", branch=branch, error=str(exc))
        return
    if proc.returncode != 0:
        logger.warning(
            "forge.external_agent_branch_delete_failed",
            branch=branch,
            error=proc.stderr.strip(),
        )


def _numstat_changes(root: Path, base_commit: str) -> list[FileChange]:
    """Read per-file added/deleted counts from git; empty base means working tree."""
    args = ["git", "-C", str(root), "diff", "--numstat"]
    if base_commit:
        args.append(f"{base_commit}..HEAD")
    proc = subprocess.run(args, capture_output=True, text=True, check=False, timeout=GIT_TIMEOUT_S)
    changes: list[FileChange] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        try:
            changes.append(
                FileChange(path=parts[2], added=int(parts[0] or 0), deleted=int(parts[1] or 0))
            )
        except ValueError:
            continue
    return changes


@analysis_scope()
def run_external_agent(
    repo_root: str | Path,
    command: str | list[str],
    task: str,
    *,
    branch: str | None = None,
    worktree_root: str | Path | None = None,
    base_ref: str = "HEAD",
    timeout_s: int = DEFAULT_TIMEOUT_S,
    run_tests_flag: bool = False,
    test_paths: list[str] | None = None,
    test_timeout_s: int = DEFAULT_TEST_TIMEOUT_S,
    run_review_flag: bool = True,
    llm: Any = None,
    shadow_llm: Any = None,
    language: str = "",
    plan_required: bool = False,
    plan_path: str = "PLAN.md",
    route: str = "standard",
    role: str = "striker",
    tool_budget: int = 0,
    model: str = "",
    cleanup: bool = False,
    protected_paths: Iterable[str] | None = None,
    verify_command: str | list[str] | None = None,
    verify_endpoints: list[str] | None = None,
    verify_timeout_s: int = 30,
    regression_required: bool = False,
    diff_budget_required: bool = False,
    parallel_gates_flag: bool = False,
    risky_critics: tuple[str, ...] = (),
    critic_families: tuple[str, ...] = (),
    holdout_scenarios: tuple[dict[str, object], ...] = (),
    holdout_required: bool = False,
    risky_gold_file: str = "",
    risky_results_file: str = "",
    expected_files: Iterable[str] | None = None,
    allow_dirty_tree: bool = False,
    review_timeout_s: float = 120.0,
) -> ExternalAgentReport:
    """Run an external coding agent in an isolated worktree, then Forge gates.

    ``language`` is the job's language tag (informational here — the work
    order text carries the actual contract); accepted so fleet callers can
    forward it uniformly.

    ``verify_command``/``verify_endpoints`` opt a risky route into the real
    runtime gate (see :func:`verify_runtime`); both default to ``None`` so no
    process is started and no network call is made unless a caller supplies
    them. The review configuration is discovered from the repo-local ``.env``
    at worker start; explicit environment variables always win.
    """
    job_language = language
    del language
    real_repo = Path(repo_root)
    if not real_repo.is_absolute():
        raise ValueError(f"repo_root must be an absolute path, got {repo_root!r}")
    if not real_repo.is_dir():
        raise ValueError(f"repo_root must be an existing directory, got {repo_root!r}")
    if timeout_s < 1 or timeout_s > MAX_AGENT_TIMEOUT_S:
        raise ValueError(f"timeout_s must be in [1, {MAX_AGENT_TIMEOUT_S}], got {timeout_s}")
    if test_timeout_s < 1 or test_timeout_s > MAX_TEST_TIMEOUT_S:
        raise ValueError(
            f"test_timeout_s must be in [1, {MAX_TEST_TIMEOUT_S}], got {test_timeout_s}"
        )
    if verify_timeout_s < 1:
        raise ValueError(f"verify_timeout_s must be >= 1, got {verify_timeout_s}")
    if review_timeout_s <= 0:
        raise ValueError(f"review_timeout_s must be > 0, got {review_timeout_s}")

    if branch is None or not str(branch).strip():
        branch = DEFAULT_BRANCH

    if isinstance(command, str):
        base_cmd = shlex.split(command)
    else:
        base_cmd = [str(x) for x in command]
    if not base_cmd:
        raise ValueError("command must not be empty")

    effective_route = resolve_route(route, task)
    policy = enforce_apprentice_policy(
        role, effective_route.job_class, tool_budget or effective_route.tool_budget
    )
    if not policy.allowed or role.strip().casefold() == APPRENTICE_ROLE:
        reasons = policy.reasons or ("external_worker_cannot_enforce_apprentice_tool_budget",)
        return ExternalAgentReport(
            report_id=str(uuid4()),
            created_at=datetime.now(UTC),
            worktree_path=str(real_repo),
            branch=str(branch),
            task=task,
            inspection=inspect_changes(real_repo, []),
            security=scan_changes(real_repo, []),
            route=effective_route.job_class,
            role=role,
            policy_allowed=False,
            effective_tool_budget=policy.effective_tool_budget,
            policy_reasons=reasons,
            failure_detail="; ".join(reasons),
            gate="FAIL",
        )

    # Use the same exact file list for worker instructions and post-build checks.
    paths = (str(p).replace("\\", "/").strip("/") for p in (expected_files or ()))
    expected_normalized = tuple(sorted({path for path in paths if path}))
    from agency.forge.agency_maintenance import worker_brief

    worker_task = worker_brief(real_repo, task)
    if expected_normalized:
        worker_task += (
            "\n\nCreate or update every file listed below and change no other files.\n"
            f"Repository-relative paths: {json.dumps(expected_normalized)}"
        )

    # Discover review configuration at worker start: only the repo-local .env
    # is read, and explicit environment variables win (overwrite=False). Keys
    # are used for their side effect only — neither keys nor values are logged
    # or echoed into evidence.
    #
    # FGA-5A: the child agent gets a scrubbed copy (repo .env parsed without
    # touching the parent, denylisted release creds removed, provider-auth
    # allowlist kept). Loading into the parent is transient for the review
    # gates only: the snapshot is restored on every exit path below, so the
    # parent ``os.environ`` is unchanged after this call.
    env_path = discover_env_file(real_repo)
    parent_env_snapshot = dict(os.environ)
    parsed_repo_env = parse_env_file(env_path) if env_path is not None else {}
    child_env = scrubbed_child_env(os.environ, parsed_repo_env)

    def _restore_parent_env() -> None:
        os.environ.clear()
        os.environ.update(parent_env_snapshot)

    env_keys_loaded = load_env_file(env_path) if env_path is not None else ()
    review_config_source = (
        env_path.name if env_path is not None and env_keys_loaded else "environment"
    )
    review_mode = review_provider_mode()

    # Resolve a bare executable name to a full path on Windows (e.g. opencode.cmd).
    base_cmd[0] = _resolve_executable(base_cmd[0])
    has_task_placeholder = any("{task}" in str(x) for x in base_cmd)
    cmd_list = [str(x).replace("{task}", worker_task) for x in base_cmd]
    effective_model = model or effective_route.model
    cmd_list, model_mechanism = apply_route_model(cmd_list, effective_model)
    model_applied = effective_model if model_mechanism == "placeholder" else ""
    if model_mechanism in ("flag", "already-set"):
        model_applied = pinned_model(cmd_list if model_mechanism == "flag" else base_cmd)
    if not has_task_placeholder:
        cmd_list = cmd_list + [worker_task]

    protected = (
        tuple(str(p).replace("\\", "/") for p in protected_paths)
        if protected_paths is not None
        else PROTECTED_TRACKED_PATHS
    )

    report_id = str(uuid4())
    created_at = datetime.now(UTC)
    branch_preexisted = _branch_exists(real_repo, str(branch))

    # Dirty-tree preflight: the striker works from HEAD in a fresh worktree,
    # so uncommitted main-checkout changes are invisible to it and any
    # concurrent writer makes the run's isolation verdict meaningless.
    # Refuse before spending striker/reviewer time; name the drifted paths.
    if not allow_dirty_tree:
        dirty_paths = _tracked_changes(real_repo)
        if dirty_paths:
            detail = (
                "main checkout is dirty at dispatch; refusing to start "
                f"(another writer may be active): {', '.join(dirty_paths[:20])}"
                + (" ..." if len(dirty_paths) > 20 else "")
                + ". Commit/stash those paths or pass allow_dirty_tree=True."
            )
            logger.warning("forge.external_agent_dirty_tree_refused", paths=list(dirty_paths))
            _restore_parent_env()
            return ExternalAgentReport(
                report_id=report_id,
                created_at=created_at,
                worktree_path=str(real_repo),
                branch=str(branch),
                task=task,
                inspection=inspect_changes(real_repo, []),
                security=scan_changes(real_repo, []),
                route=effective_route.job_class,
                role=role,
                policy_allowed=policy.allowed,
                effective_tool_budget=policy.effective_tool_budget,
                policy_reasons=policy.reasons,
                failure_detail=detail,
                gate="FAIL",
            )

    hygiene = check_host_hygiene()
    if hygiene.warning:
        logger.warning(
            "forge.host_hygiene_warning",
            process_count=hygiene.process_count,
            processes=[{"pid": p.pid, "name": p.name} for p in hygiene.processes[:10]],
            detail=hygiene.warning,
        )

    try:
        info: WorktreeInfo = create_worktree(
            real_repo, str(branch), base_ref=base_ref, worktree_root=worktree_root
        )
        base_proc = subprocess.run(
            ["git", "-C", str(real_repo), "rev-parse", base_ref],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
        )
        base_commit = base_proc.stdout.strip() if base_proc.returncode == 0 else ""
    except WorktreeError as exc:
        _prune_worktrees(real_repo)
        _restore_parent_env()
        raise ValueError(f"failed to create worktree: {exc}") from exc

    worktree_path = Path(info.worktree_path)
    cmd_list = [str(x).replace("{workdir}", str(worktree_path)) for x in cmd_list]

    try:
        # Baseline after worktree creation so its own git activity is not
        # flagged. snapshot_changes includes untracked files, so an agent that
        # creates new files in the original checkout is caught too.
        try:
            before_snapshot = snapshot_changes(real_repo)
        except WorktreeError as exc:
            raise ValueError(f"cannot snapshot repository state: {exc}") from exc
        pre_repo_state = _tracked_changes(real_repo)

        striker_start = monotonic()
        logger.info(
            "forge.striker_started",
            task=task,
            timeout_s=timeout_s,
            worktree=str(worktree_path),
            model=model_applied,
        )

        exit_code, stdout, stderr = _run_agent(
            cmd_list, str(worktree_path), timeout_s, env=child_env
        )
        striker_elapsed = monotonic() - striker_start
        worker_log_path = _write_worker_log(report_id, stdout, stderr)

        # Meter the full captured stream; the report keeps only a bounded copy.
        token_usage = parse_token_usage(stdout) or parse_token_usage(stderr)
        step_durations_ms: tuple[int, ...] = ()
        failure_kind = "timeout" if exit_code == 124 else ""
        if Path(base_cmd[0]).stem.lower() == "opencode" and base_cmd[1:5] == [
            "run",
            "--auto",
            "--format",
            "json",
        ]:
            failure_kind = worker_failure(exit_code, stdout) or worker_failure(exit_code, stderr)
            stdout, step_durations_ms = _opencode_output(stdout)
        violations = isolation_violations(real_repo, before_snapshot)
        changed = _changed_paths(worktree_path, base_commit)

        logger.info(
            "forge.striker_completed",
            task=task,
            elapsed_s=round(striker_elapsed, 1),
            exit_code=exit_code,
            changed_paths=len(changed),
            step_count=len(step_durations_ms),
            step_durations_ms=step_durations_ms,
            worktree=str(worktree_path),
            model=model_applied,
        )
        plan_report = (
            check_plan(worktree_path, plan_path, job_class=effective_route.job_class)
            if plan_required
            else None
        )
        diff_report = (
            check_diff_budget(_numstat_changes(worktree_path, base_commit))
            if diff_budget_required
            else None
        )
        regression_verdict: RegressionVerdict | None = None
        if regression_required:
            proof_path = worktree_path / "REGRESSION.json"
            try:
                payload = json.loads(proof_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {}
            regression_verdict = check_regression_first(payload)
        outside_plan = (
            tuple(p for p in changed if not path_allowed(p, plan_report.allowed_files))
            if plan_report is not None and plan_report.allowed_files
            else ()
        )
        changed_set = set(changed)
        missing_expected = tuple(
            p
            for p in expected_normalized
            if p not in changed_set or not (worktree_path / p).is_file()
        )
        if expected_normalized:
            expected_set = set(expected_normalized)
            outside_expected = tuple(p for p in changed if p not in expected_set)
        else:
            outside_expected = ()

        parallel_report: ParallelGateReport | None = None
        state: dict[str, Any] = {
            "tests": None,
            "review": None,
            "review_error": False,
            "review_provider": "not-run",
        }

        def _inspect_gate() -> object:
            try:
                return inspect_changes(worktree_path, changed)
            except Exception:  # noqa: BLE001
                return inspect_changes(worktree_path, [])

        def _security_gate() -> object:
            try:
                return scan_changes(worktree_path, changed)
            except Exception:  # noqa: BLE001
                return scan_changes(worktree_path, [])

        def _tests_gate() -> object:
            if not run_tests_flag:
                return None
            try:
                return run_tests(worktree_path, test_paths or [], timeout_s=test_timeout_s)
            except Exception:  # noqa: BLE001
                return None

        def _review_gate() -> object:
            review_llm = llm if llm is not None else build_review_llm(timeout_s=review_timeout_s)
            state["review_provider"] = (
                "echo"
                if review_llm is None
                else str(getattr(review_llm, "provider", "") or "custom")
            )
            try:
                return run_review(
                    worktree_path,
                    changed,
                    use_llm=True,
                    llm=review_llm,
                    tests_report=state["tests"],
                    task=task,
                    shadow_llm=shadow_llm,
                )
            except Exception:  # noqa: BLE001
                state["review_error"] = True
                return None

        expected_failed = bool(missing_expected or outside_expected)
        if parallel_gates_flag:
            cheap: dict[str, Any] = {"inspection": _inspect_gate, "security": _security_gate}
            if run_tests_flag:
                cheap["tests"] = _tests_gate
            parallel_report = run_parallel_gates(
                cheap, review=_review_gate if (run_review_flag and not expected_failed) else None
            )
            inspection = parallel_report.outcomes.get("inspection") or inspect_changes(
                worktree_path, []
            )
            security = parallel_report.outcomes.get("security") or scan_changes(worktree_path, [])
            tests = parallel_report.outcomes.get("tests")
            review = parallel_report.outcomes.get("review")
            review_error = bool(state["review_error"]) or (
                parallel_report.review is not None and parallel_report.review.gate != "PASS"
            )
            review_provider = str(state["review_provider"])
        else:
            try:
                inspection = inspect_changes(worktree_path, changed)
            except Exception as exc:  # noqa: BLE001
                logger.error("forge.external_agent_inspect_error", error=str(exc))
                inspection = inspect_changes(worktree_path, [])

            try:
                security = scan_changes(worktree_path, changed)
            except Exception as exc:  # noqa: BLE001
                logger.error("forge.external_agent_scan_error", error=str(exc))
                security = scan_changes(worktree_path, [])

            tests = None
            if run_tests_flag:
                tp = test_paths or []
                try:
                    tests = run_tests(worktree_path, tp, timeout_s=test_timeout_s)
                except Exception as exc:  # noqa: BLE001
                    logger.error("forge.external_agent_tests_error", error=str(exc))
                    tests = None

            review = None
            review_error = False
            review_provider = "not-run"
            if run_review_flag and not expected_failed:
                try:
                    review_llm = (
                        llm if llm is not None else build_review_llm(timeout_s=review_timeout_s)
                    )
                    if review_llm is None:
                        review_provider = "echo"
                    else:
                        review_provider = str(getattr(review_llm, "provider", "") or "custom")
                    review = run_review(
                        worktree_path,
                        changed,
                        use_llm=True,
                        llm=review_llm,
                        tests_report=tests,
                        task=task,
                        shadow_llm=shadow_llm,
                    )
                except Exception:  # noqa: BLE001
                    review_error = True
                    logger.error("forge.external_agent_review_error")

        caveats: list[str] = list(_BASE_CAVEATS)
        if effective_route.job_class == "risky" and not verify_command:
            default_spec = spec_for(job_language)
            verify_command = list(default_spec.verify_command)
            verify_endpoints = (
                list(default_spec.endpoints) if not verify_endpoints else verify_endpoints
            )
            if verify_command and verify_endpoints:
                caveats.append("default_runtime_spec_applied")

        # Risky routes opt into the real runtime gate only when a caller
        # supplies both a start command and endpoints. Safe defaults keep every
        # other run free of new processes and network calls.
        runtime: RuntimeReport | None = None
        runtime_error = False
        if effective_route.job_class == "risky" and verify_command and verify_endpoints:
            if isinstance(verify_command, str):
                verify_cmd = shlex.split(verify_command)
            else:
                verify_cmd = [str(x) for x in verify_command]
            try:
                runtime = verify_runtime(
                    worktree_path,
                    verify_cmd,
                    list(verify_endpoints),
                    timeout_s=verify_timeout_s,
                )
            except Exception as exc:  # noqa: BLE001 - fail closed on verifier error
                runtime_error = True
                runtime = RuntimeReport(
                    gate="FAIL",
                    command=tuple(verify_cmd),
                    endpoints=tuple(verify_endpoints),
                    statuses=(),
                    duration_s=0.0,
                    note=f"runtime verification error: {type(exc).__name__}",
                )

        risky_report: RiskyReviewReport | None = None
        critic_error = ""
        holdout_gate = ""
        holdout_ran = False
        if effective_route.job_class == "risky" and (risky_critics or critic_families):
            gold_set: GoldSet | None = None
            if risky_gold_file:
                try:
                    payload = json.loads(Path(risky_gold_file).read_text(encoding="utf-8"))
                    gold_set = GoldSet(
                        set_id=str(payload.get("set_id", "gold")),
                        owner=str(payload.get("owner", "")),
                        tasks=payload.get("tasks", []),
                        version=int(payload.get("version", 1)),
                    )
                except (OSError, ValueError):
                    gold_set = None
            observed = {}
            if risky_results_file:
                try:
                    observed = json.loads(Path(risky_results_file).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    observed = {}
            if critic_families:
                try:
                    live_critics = build_live_critics(critic_families)
                except CriticUnavailableError as exc:
                    critic_error = exc.reason
                    caveats.append(exc.reason)
                    live_critics = ()
                else:
                    caveats.append("two_family_live_critics")
                critics: list[CriticLike] = list(live_critics)
            else:
                critics = [
                    {
                        "critic_id": f"critic-{i}",
                        "model_family": f"family-{i}",
                        "verdict": verdict,
                    }
                    for i, verdict in enumerate(risky_critics[:4], start=1)
                ]
            if critics:
                diff_text = "\n".join(changed)
                risky_report = apply_risky_review(
                    branch,
                    diff_text,
                    critics=critics,
                    gold_set=gold_set,
                    run=observed,
                    # The builder's own model family may never approve its work.
                    author_family=str(model or ""),
                )
                caveats.extend(risky_report.caveats)

        if effective_route.job_class == "risky" and holdout_scenarios:
            holdout_report = run_holdout(
                worktree_path, [dict(item) for item in holdout_scenarios], timeout_s=120
            )
            holdout_gate = str(holdout_report.gate)
            holdout_ran = True
            caveats.append("holdout_unseen")
        if holdout_required and not holdout_ran:
            # A required independent check that did not run is a failure, never a pass.
            holdout_gate = "FAIL"
            caveats.append("holdout_required_not_run")

        post_repo_state = _tracked_changes(real_repo)
        baseline = set(pre_repo_state)
        main_repo_changes = tuple(p for p in post_repo_state if p not in baseline)
        protected_hits = tuple(p for p in changed if p in protected)

        overall: ExternalAgentGate = "PASS"
        if plan_report is not None and plan_report.gate != "PASS":
            overall = "FAIL"
        if outside_plan:
            overall = "FAIL"
        if missing_expected or outside_expected:
            overall = "FAIL"
            logger.warning(
                "forge.external_agent_expected_files_failed",
                missing=list(missing_expected),
                outside=list(outside_expected),
            )
        if not policy.allowed:
            overall = "FAIL"
        if diff_report is not None and diff_report.gate != "PASS":
            overall = "FAIL"
        if regression_verdict is not None and not regression_verdict.ok:
            overall = "FAIL"
        if parallel_report is not None and parallel_report.gate != "PASS":
            overall = "FAIL"
        if critic_error:
            overall = "FAIL"
        if holdout_gate and holdout_gate != "PASS":
            overall = "FAIL"
        if risky_report is not None and not risky_report.allowed:
            overall = "FAIL"
        if exit_code not in (0, None):
            overall = "FAIL"
        if not changed:
            overall = "FAIL"
        if inspection.gate != "PASS":
            overall = "FAIL"
        if security.gate != "PASS":
            overall = "FAIL"
        if tests is not None and tests.gate != "PASS":
            overall = "FAIL"
        if review is not None and review.gate != "PASS":
            overall = "FAIL"
        if review_error:
            overall = "FAIL"
        if runtime is not None and runtime.gate != "PASS":
            overall = "FAIL"
        if runtime_error:
            overall = "FAIL"
        if protected_hits:
            overall = "FAIL"
            logger.warning(
                "forge.external_agent_protected_paths_changed",
                paths=list(protected_hits),
            )
        if main_repo_changes:
            overall = "FAIL"
            logger.warning(
                "forge.external_agent_main_repo_changed",
                paths=list(main_repo_changes),
            )
        if violations:
            overall = "FAIL"
            logger.warning(
                "forge.external_agent_isolation_violation",
                paths=list(violations),
            )

        if protected_hits:
            caveats.append("protected_file_modified")
        if main_repo_changes:
            caveats.append("main_repo_modified")
        if violations:
            caveats.append("isolation_violation")
        if tests is not None:
            caveats = [c for c in caveats if c != "tests_not_run"]
        caveats = [c for c in caveats if c != "security_review_not_run"]
        if review is not None:
            caveats = [c for c in caveats if c != "review_not_run"]
        if review_error:
            caveats.append("review_error")
        if plan_report is not None and plan_report.gate != "PASS":
            caveats.append("plan_gate_failed")
        if outside_plan:
            caveats.append("files_outside_plan")
        if missing_expected:
            caveats.append("expected_files_missing")
        if outside_expected:
            caveats.append("files_outside_expected_scope")
        caveats.extend(policy.caveats)
        caveats.extend(policy.reasons)
        if diff_report is not None:
            caveats.extend(diff_report.caveats)
        if parallel_report is not None:
            # FM-1: surface settled parallel verdicts (incl. UNCERTAIN
            # timeouts) on the report itself, never a silent PASS fallback.
            caveats.extend(parallel_report.caveats)
        for gate in required_human_gates(changed):
            caveats.append(f"human_gate_required:{gate}")
        if regression_verdict is not None:
            caveats.extend(regression_verdict.findings)
        if runtime is not None:
            if runtime.gate != "PASS":
                caveats.append("runtime_gate_failed")
        elif effective_route.job_class == "risky":
            caveats.append("runtime_verification_skipped")

        note = "External coding agent run; Forge does not auto-merge or authorize release."
        if violations:
            note += (
                " ISOLATION VIOLATION: the agent left its isolated worktree and modified"
                f" paths outside it: {', '.join(violations)}."
            )
        if runtime is not None and runtime.gate != "PASS":
            note += " Runtime verification FAILED; the overall gate is blocked."
        failure_detail = _failure_detail(stdout, stderr) if overall == "FAIL" else ""
        if overall == "FAIL" and runtime is not None and runtime.gate != "PASS":
            failure_detail = (failure_detail + " | " + runtime.note).strip(" |")
        if missing_expected:
            failure_detail = (
                failure_detail + f" | expected files missing: {', '.join(missing_expected)}"
            ).strip(" |")
        if outside_expected:
            failure_detail = (
                failure_detail + f" | changes outside expected scope: {', '.join(outside_expected)}"
            ).strip(" |")

        report = ExternalAgentReport(
            report_id=report_id,
            created_at=created_at,
            worktree_path=str(worktree_path),
            branch=str(info.branch),
            base_commit=base_commit,
            command=tuple(cmd_list),
            task=task,
            exit_code=exit_code,
            worker_failure=failure_kind,
            changed_paths=tuple(changed),
            protected_paths=protected_hits,
            main_repo_changes=main_repo_changes,
            isolation_violations=violations,
            stdout=_truncate(stdout),
            stderr=_truncate(stderr),
            failure_detail=failure_detail,
            duration_s=round(striker_elapsed, 3),
            worker_log_path=worker_log_path,
            token_usage=token_usage,
            step_durations_ms=step_durations_ms,
            inspection=inspection,
            security=security,
            tests=tests,
            review=review,
            plan_gate=plan_report.gate if plan_report is not None else "NOT_REQUIRED",
            plan_findings=plan_report.findings if plan_report is not None else (),
            route=route,
            role=role,
            policy_allowed=policy.allowed,
            effective_tool_budget=policy.effective_tool_budget,
            policy_reasons=policy.reasons,
            model=model,
            model_applied=model_applied,
            model_mechanism=model_mechanism,
            review_config_source=review_config_source,
            review_provider_mode=review_mode,
            review_provider=review_provider,
            runtime=runtime,
            diff_budget=diff_report,
            regression=regression_verdict,
            parallel=parallel_report,
            risky_review=risky_report,
            holdout_gate=holdout_gate,
            phases=tuple(
                PhaseTiming(name=name, duration_s=round(max(0.0, float(value)), 3))
                for name, value in {
                    "inspection": getattr(inspection, "duration_s", 0.0) or 0.0,
                    "security": getattr(security, "duration_s", 0.0) or 0.0,
                    "tests": getattr(tests, "duration_s", 0.0) or 0.0 if tests is not None else 0.0,
                    "review": getattr(review, "duration_s", 0.0) or 0.0
                    if review is not None
                    else 0.0,
                }.items()
            ),
            gate=overall,
            caveats=tuple(caveats),
            note=note,
        )

        logger.info(
            "forge.external_agent_done",
            root=str(worktree_path),
            changed=len(changed),
            gate=overall,
            exit_code=exit_code,
            model_applied=model_applied,
            runtime_gate=runtime.gate if runtime is not None else "not-run",
        )
        return report
    finally:
        _restore_parent_env()
        if cleanup and _remove_worktree_quiet(real_repo, worktree_path) and not branch_preexisted:
            _delete_branch_quiet(real_repo, str(info.branch))


# Convenience aliases.
run_agent = run_external_agent
external = run_external_agent

__all__ = [
    "ExternalAgentGate",
    "ExternalAgentReport",
    "ExternalAgentStore",
    "TokenUsage",
    "emit_report_json",
    "external",
    "parse_token_usage",
    "render_report_json",
    "run_agent",
    "run_external_agent",
    "write_report_json",
]

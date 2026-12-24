"""Forge v3 holdout runner: named scenarios in isolated temp copies.

Runs a list of named scenarios (each: name + command) in an isolated
temporary copy of the repository, with timeout and output caps. Records
per-scenario pass/fail + output. Overall gate PASS only if all scenarios pass.

This is NOT a security review and does NOT authorize merge or deploy.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.forge.inspection import (
    _is_within,
    _resolve_root,
)
from agency.forge.test_runner import overlay_fixtures

logger = structlog.get_logger(__name__)

MAX_OUTPUT_BYTES = 64 * 1024
MAX_HOLDOUT_TIMEOUT_S = 300
MAX_REPO_BYTES = 50 * 1024 * 1024
MAX_SCENARIOS = 64

HoldoutGate = Literal["PASS", "FAIL"]
ScenarioGate = Literal["PASS", "FAIL", "TIMEOUT", "ERROR"]
#: Bounded failure categories; the worker sees these and nothing else.
FailureCategory = Literal["assertion_failed", "timeout", "error", "no_tests", "missing_evaluator"]

CAVEATS: tuple[str, ...] = (
    "holdout_not_a_security_review",
    "not_a_security_review",
    "holdout_capture_only",
    "scenario_proof_not_certification",
    "release_not_authorized",
)


class HoldoutScenarioResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    command: tuple[str, ...] = ()
    gate: ScenarioGate
    #: Bounded category for the worker-facing surface; raw output stays here
    #: for the trusted evaluator.
    category: FailureCategory | Literal[""] = ""
    returncode: int | None = None
    duration_s: float = Field(default=0.0, ge=0)
    stdout: str = ""
    stderr: str = ""


class HoldoutScenario(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    command: tuple[str, ...] = ()


class HoldoutReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    root: str
    gate: HoldoutGate
    scenarios: tuple[HoldoutScenarioResult, ...] = ()
    #: Why the gate is FAIL when it is not a scenario failure (e.g. no evaluator).
    reason: str = ""
    caveats: tuple[str, ...] = CAVEATS
    note: str = (
        "Bounded holdout scenario run; not a security review; does not authorize merge or deploy."
    )


class HoldoutWorkerSummary(BaseModel):
    """The only holdout surface a worker sees: gate, bounded categories, reason.

    Deliberately carries no scenario names, commands, stdout/stderr or private
    fixture content.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: HoldoutGate
    categories: tuple[FailureCategory, ...] = ()
    reason: str = ""


def worker_summary(report: HoldoutReport) -> HoldoutWorkerSummary:
    """Project a holdout report down to what a worker may learn."""
    if not report.scenarios:
        return HoldoutWorkerSummary(
            gate=report.gate, categories=("missing_evaluator",), reason=report.reason
        )
    categories = tuple(sorted({result.category for result in report.scenarios if result.category}))
    return HoldoutWorkerSummary(gate=report.gate, categories=categories, reason=report.reason)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_holdout_reports (
    report_id  TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    gate       TEXT NOT NULL,
    document   TEXT NOT NULL
);
"""


class HoldoutStore:
    def __init__(self, db_path: str | Path = "forge_holdout.db") -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)

    def save(self, report: HoldoutReport) -> str:
        self._conn.execute(
            "INSERT INTO forge_holdout_reports (report_id, created_at, gate, document) "
            "VALUES (?, ?, ?, ?)",
            (
                report.report_id,
                report.created_at.isoformat(),
                report.gate,
                report.model_dump_json(),
            ),
        )
        self._conn.commit()
        logger.info("forge.holdout_saved", report_id=report.report_id, gate=report.gate)
        return report.report_id

    def load(self, report_id: str) -> HoldoutReport | None:
        cursor = self._conn.execute(
            "SELECT document FROM forge_holdout_reports WHERE report_id = ?", (report_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return HoldoutReport.model_validate_json(row[0])

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


#: Trusted-environment override for the private holdout root. The worker never
#: sets it; the evaluator/driver does.
HOLDOUT_ROOT_ENV = "AGENCY_HOLDOUT_ROOT"


class HoldoutVector(BaseModel):
    """One reachability vector between the builder checkout and the holdout."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    closed: bool
    detail: str


class HoldoutConfidentiality(BaseModel):
    """Path-reachability report for a holdout root against a worker worktree.

    ``gate`` covers only the path vectors (checkout, shared Git objects, parent
    checkout). It is never a claim of process containment.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    holdout_root: str
    worktree: str
    gate: HoldoutGate
    vectors: tuple[HoldoutVector, ...] = ()
    findings: tuple[str, ...] = ()
    process_contained: bool = False
    note: str = (
        "PASS covers path reachability only. The worker process is not sandboxed: without "
        "OS-level containment it can read any path it knows."
    )


def _git_text(worktree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(worktree), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _vector(name: str, closed: bool, detail: str) -> HoldoutVector:
    return HoldoutVector(name=name, closed=closed, detail=detail[:300])


def check_holdout_confidentiality(
    worktree: str | Path,
    *,
    holdout_root: str | Path | None = None,
) -> HoldoutConfidentiality:
    """Check whether a holdout root is reachable from a builder worktree.

    The holdout root comes from the trusted environment (``holdout_root`` or
    :data:`HOLDOUT_ROOT_ENV`), never from the worker. Three vectors are checked:
    the checkout listing, the shared Git object database, and the parent
    checkout path. A reachable vector fails the gate with a clear reason.
    Process containment is reported separately and never claimed.
    """
    root = _resolve_root(worktree)
    common = _git_text(root, "rev-parse", "--git-common-dir")
    parent_root: Path | None = None
    if common.returncode == 0 and common.stdout.strip():
        common_path = Path(common.stdout.strip())
        if not common_path.is_absolute():
            common_path = (root / common_path).resolve()
        parent_root = common_path.resolve().parent
    if holdout_root is not None:
        holdout = Path(holdout_root)
    else:
        env_root = os.environ.get(HOLDOUT_ROOT_ENV, "").strip()
        holdout = Path(env_root) if env_root else (parent_root or root) / ".factory" / "holdout"
    holdout = holdout.resolve()

    vectors: list[HoldoutVector] = []
    in_checkout = _is_within(holdout, root)
    vectors.append(
        _vector(
            "checkout_listing",
            not in_checkout,
            f"holdout is inside the builder checkout: {holdout}"
            if in_checkout
            else "holdout is outside the builder checkout",
        )
    )

    in_parent = parent_root is not None and _is_within(holdout, parent_root)
    git_reachable = False
    if in_parent and parent_root is not None:
        relative = holdout.relative_to(parent_root).as_posix()
        tree = _git_text(root, "ls-tree", "-r", "--name-only", "HEAD", "--", relative)
        history = _git_text(root, "log", "--all", "--format=%H", "-1", "--", relative)
        git_reachable = bool(tree.stdout.strip()) or bool(history.stdout.strip())
        detail = (
            f"{relative} is reachable through the shared Git object database"
            if git_reachable
            else f"{relative} is not present in the shared Git object database"
        )
    else:
        detail = "holdout is outside the parent repository"
    vectors.append(_vector("shared_git_objects", not git_reachable, detail))

    vectors.append(
        _vector(
            "parent_filesystem",
            not in_parent,
            f"holdout is readable from the parent checkout path: {parent_root}"
            if in_parent
            else "holdout is outside the parent checkout path",
        )
    )

    findings = tuple(f"{vector.name}: {vector.detail}" for vector in vectors if not vector.closed)
    return HoldoutConfidentiality(
        holdout_root=str(holdout),
        worktree=str(root),
        gate="PASS" if not findings else "FAIL",
        vectors=tuple(vectors),
        findings=findings,
        process_contained=False,
    )


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def _normalize_command(command: Any) -> list[str]:
    if isinstance(command, str):
        return shlex.split(command)
    if isinstance(command, (list, tuple)):
        return [str(x) for x in command]
    return [str(command)]


def _normalize_scenario(item: Any) -> tuple[str, list[str]]:
    if isinstance(item, HoldoutScenario):
        return item.name, list(item.command)
    if isinstance(item, dict):
        name = item.get("name") or item.get("scenario") or "scenario"
        cmd = item.get("command") or item.get("cmd") or item.get("commands") or []
        return str(name), _normalize_command(cmd)
    if isinstance(item, (list, tuple)):
        if len(item) == 0:
            raise ValueError("scenario must have a name")
        if len(item) == 1:
            return str(item[0]), []
        if len(item) == 2 and isinstance(item[1], (list, tuple, str)):
            return str(item[0]), _normalize_command(item[1])
        return str(item[0]), [str(x) for x in item[1:]]
    if hasattr(item, "name") and hasattr(item, "command"):
        return str(item.name), _normalize_command(item.command)
    raise ValueError(f"unsupported scenario: {item!r}")


def _run_one(
    root: Path,
    name: str,
    cmd: list[str],
    timeout_s: int,
    overlay_root: str | Path | None = None,
) -> HoldoutScenarioResult:
    if _dir_size(root) > MAX_REPO_BYTES:
        return HoldoutScenarioResult(
            name=name, command=tuple(cmd), gate="ERROR", stderr="repository exceeds size cap"
        )
    tmpdir = Path(tempfile.mkdtemp(prefix="forge-holdout-"))
    workdir = tmpdir / "repo"
    try:
        shutil.copytree(
            root,
            workdir,
            symlinks=False,
            ignore=shutil.ignore_patterns("__pycache__", ".git", ".pytest_cache", "*.pyc"),
        )
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmpdir, ignore_errors=True)
        return HoldoutScenarioResult(
            name=name, command=tuple(cmd), gate="ERROR", stderr=f"copy failed: {type(exc).__name__}"
        )
    overlay_error = overlay_fixtures(overlay_root, workdir)
    if overlay_error is not None:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return HoldoutScenarioResult(
            name=name, command=tuple(cmd), gate="ERROR", stderr=overlay_error
        )

    stdout = ""
    stderr = ""
    returncode: int | None = None
    duration = 0.0
    gate: ScenarioGate = "PASS"
    start = time.monotonic()
    try:
        env = dict(os.environ)
        src_dir = workdir / "src"
        if src_dir.is_dir():
            env["PYTHONPATH"] = str(src_dir) + (
                os.pathsep + env.get("PYTHONPATH", "") if env.get("PYTHONPATH") else ""
            )
        start = time.monotonic()
        proc = subprocess.run(
            cmd,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            env=env,
        )
        duration = time.monotonic() - start
        stdout = (proc.stdout or "")[:MAX_OUTPUT_BYTES]
        stderr = (proc.stderr or "")[:MAX_OUTPUT_BYTES]
        returncode = proc.returncode
        gate = "PASS" if proc.returncode == 0 else "FAIL"
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - start
        raw_out: bytes | bytearray | str | None = exc.stdout
        raw_err: bytes | bytearray | str | None = exc.stderr
        if isinstance(raw_out, (bytes, bytearray)):
            raw_out = raw_out.decode("utf-8", errors="replace")
        if isinstance(raw_err, (bytes, bytearray)):
            raw_err = raw_err.decode("utf-8", errors="replace")
        stdout = (raw_out or "")[:MAX_OUTPUT_BYTES] if isinstance(raw_out, str) else ""
        stderr = (raw_err or "")[:MAX_OUTPUT_BYTES] if isinstance(raw_err, str) else ""
        gate = "TIMEOUT"
        returncode = None
    except Exception as exc:  # noqa: BLE001
        duration = time.monotonic() - start
        stderr = str(exc)[:MAX_OUTPUT_BYTES]
        gate = "ERROR"
        returncode = None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return HoldoutScenarioResult(
        name=name,
        command=tuple(cmd),
        gate=gate,
        category=_category(gate, returncode),
        returncode=returncode,
        duration_s=round(duration, 3),
        stdout=stdout,
        stderr=stderr,
    )


def _category(gate: ScenarioGate, returncode: int | None) -> FailureCategory | Literal[""]:
    """Bounded category for one scenario result; never derived from output text."""
    if gate == "PASS":
        return ""
    if gate == "TIMEOUT":
        return "timeout"
    if gate == "ERROR":
        return "error"
    return "no_tests" if returncode == 5 else "assertion_failed"


def run_holdout(
    root: str | Path,
    scenarios: Any,
    *,
    timeout_s: int = 120,
    overlay_root: str | Path | None = None,
) -> HoldoutReport:
    real_root = _resolve_root(root)
    if not isinstance(scenarios, (list, tuple)):
        raise ValueError("scenarios must be a list")  # noqa: TRY004
    if len(scenarios) > MAX_SCENARIOS:
        raise ValueError(f"too many scenarios (max {MAX_SCENARIOS})")
    if timeout_s <= 0 or timeout_s > MAX_HOLDOUT_TIMEOUT_S:
        raise ValueError(f"timeout_s must be in (0, {MAX_HOLDOUT_TIMEOUT_S}]")

    report_id = str(uuid4())
    created_at = datetime.now(UTC)
    results: list[HoldoutScenarioResult] = []
    for item in scenarios:
        name, cmd = _normalize_scenario(item)
        results.append(_run_one(real_root, name, cmd, timeout_s, overlay_root))

    reason = ""
    if results:
        overall: HoldoutGate = "PASS" if all(r.gate == "PASS" for r in results) else "FAIL"
    else:
        # No evaluator is not a vacuous pass: nothing independent was checked.
        overall = "FAIL"
        reason = "missing evaluator: no holdout scenarios were supplied"
    logger.info("forge.holdout", root=str(real_root), gate=overall, n=len(results))
    return HoldoutReport(
        report_id=report_id,
        created_at=created_at,
        root=str(real_root),
        gate=overall,
        scenarios=tuple(results),
        reason=reason,
        caveats=CAVEATS,
    )

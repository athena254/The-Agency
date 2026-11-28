"""BlacksmithOps — the Blacksmith's Forge job lifecycle (manager, not coder).

Deterministic state machine over the EXISTING Forge entry points: striker
workers (external CLI agents) build via :func:`run_external_agent`, tool builds go through
:func:`agency.autonomy.forge_auto.build_tool`. Every transition is persisted
(append-only events) and reported to an optional audit sink. A PASS lands in
the merge queue awaiting human approval; nothing here authorizes merge or
release. Crashed DISPATCHED jobs become UNCERTAIN at reopen and are never
auto-resumed.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.forge.backlog import BacklogStore, slice_prd
from agency.forge.cost import CostStore, record_cost
from agency.forge.evidence import EvidenceReport, EvidenceStore
from agency.forge.external_agent import ExternalAgentReport, run_external_agent
from agency.forge.merge_queue import MergeQueueReport, MergeQueueStore, evaluate_merge
from agency.forge.observability import JobTrace, make_trace
from agency.forge.reviewer import ReviewReport
from agency.forge.work_order import WorkOrder, render_work_order

if TYPE_CHECKING:
    # Imported lazily at runtime: agency.autonomy.__init__ imports engine,
    # which imports this module; a module-level autonomy import here is a
    # circular import when forge.orchestration is imported first.
    from agency.autonomy.forge_auto import ToolBuildResult

logger = structlog.get_logger(__name__)

MAX_TITLE_CHARS = 200
MAX_TASK_CHARS = 8000
MAX_DETAIL_CHARS = 1000
MAX_ACCEPTANCE = 16
MAX_TEST_PATHS = 16
DEFAULT_MAX_RETRIES = 2
DEFAULT_COMMAND = ("opencode", "run", "--auto", "--dir", "{workdir}")
# Bounded lease/heartbeat controls: a dispatched job refreshes its lease while
# a worker is alive, so a watcher never mistakes a live job for a crashed one.
MAX_LEASE_OWNER_CHARS = 64
DEFAULT_HEARTBEAT_INTERVAL_S = 1.0
MAX_HEARTBEAT_INTERVAL_S = 30.0
DEFAULT_LEASE_TTL_S = 90.0
MAX_HEARTBEAT_JOIN_S = 2.0


class JobState(str, Enum):
    QUEUED = "QUEUED"
    DISPATCHED = "DISPATCHED"
    PASSED = "PASSED"
    AWAITING_HUMAN = "AWAITING_HUMAN"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    UNCERTAIN = "UNCERTAIN"


class ForgeJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    task: str = Field(default="", max_length=MAX_TASK_CHARS)
    repo: str = ""
    acceptance: tuple[str, ...] = ()
    test_paths: tuple[str, ...] = ()
    state: JobState = JobState.QUEUED
    language: str = Field(default="", max_length=32)
    role: str = Field(default="striker", max_length=32)
    route: str = Field(default="standard", max_length=32)
    feature: str = Field(default="", max_length=64)
    spec_required: bool = False
    model: str = Field(default="", max_length=120)
    tool_budget: int = Field(default=40, ge=1, le=200)
    verify_command: str = Field(default="", max_length=512)
    verify_endpoints: tuple[str, ...] = ()
    risky_critics: tuple[str, ...] = ()
    critic_families: tuple[str, ...] = ()
    holdout_scenarios: tuple[dict[str, object], ...] = ()
    risky_gold_file: str = ""
    risky_results_file: str = ""
    attempts: int = Field(default=0, ge=0)
    report_id: str = ""
    gate: str = ""
    changed_paths: tuple[str, ...] = ()
    artifact_sha256: str = ""
    merge_report_id: str = ""
    failure_detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)
    cost_usd: float = Field(default=0.0, ge=0)
    heartbeat_at: str = ""
    lease_owner: str = Field(default="", max_length=MAX_LEASE_OWNER_CHARS)
    trace: JobTrace | None = None
    created_at: str = ""
    updated_at: str = ""


class BlacksmithStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    total: int = Field(ge=0)
    by_state: dict[str, int] = Field(default_factory=dict)
    blocked: tuple[str, ...] = ()
    recent: tuple[ForgeJob, ...] = ()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_jobs (
    job_id     TEXT PRIMARY KEY,
    state      TEXT NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    document   TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forge_job_events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT NOT NULL,
    event       TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state   TEXT NOT NULL,
    at         TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS forge_request_keys (
    request_key TEXT PRIMARY KEY,
    job_id      TEXT NOT NULL,
    fingerprint TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_ts(value: str) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def heartbeat_age_s(heartbeat_at: str, *, now: datetime | None = None) -> float | None:
    """Age of a heartbeat in seconds; None if missing, invalid or in the future."""
    parsed = _parse_ts(heartbeat_at)
    if parsed is None:
        return None
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    age = (current - parsed).total_seconds()
    return age if age >= 0 else None


def lease_state(
    job: ForgeJob,
    *,
    now: datetime | None = None,
    ttl_s: float = DEFAULT_LEASE_TTL_S,
) -> str:
    """Liveness label: LIVE, STALE, NO_LEASE, or IDLE (not dispatched)."""
    if job.state is not JobState.DISPATCHED:
        return "IDLE"
    age = heartbeat_age_s(job.heartbeat_at, now=now)
    if age is None:
        return "NO_LEASE"
    return "LIVE" if age <= ttl_s else "STALE"


def trace_from_report(report: Any, *, job_id: str) -> JobTrace:
    """Build a trace from what the worker actually reported, nothing invented.

    Agent duration comes from an explicitly reported field or an ``agent``
    phase the worker supplied. Estimated cost is only read from a reported
    cost field; Forge never computes tokens or prices from thin air.
    """
    timings = {p.name: p.duration_s for p in (getattr(report, "phases", ()) or ())}
    agent_duration = getattr(report, "agent_duration_s", None)
    if agent_duration is None:
        agent_duration = timings.get("agent")
    estimated_cost = getattr(report, "estimated_cost_usd", None)
    if estimated_cost is None:
        estimated_cost = getattr(report, "cost_usd", None)
    return make_trace(
        job_id,
        timings,
        caveats=("agent_output_unverified",),
        agent_duration_s=agent_duration,
        estimated_cost_usd=estimated_cost,
    )


class _LeaseHeartbeat:
    """Bounded background refresher for one dispatched job's lease."""

    def __init__(
        self, ops: Any, job_id: str, interval_s: float, owner: str, *, attempt: int | None = None
    ) -> None:
        self._ops = ops
        self._job_id = job_id
        self._interval = interval_s
        self._owner = owner
        self._attempt = attempt
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> Self:
        if self._interval <= 0:
            return self
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name=f"forge-hb-{self._job_id[:8]}",
            daemon=True,
        )
        self._thread.start()
        return self

    def _run(self) -> None:
        assert self._stop is not None
        while not self._stop.wait(self._interval):
            try:
                self._ops.heartbeat(self._job_id, owner=self._owner, attempt=self._attempt)
            except Exception as exc:  # noqa: BLE001 - a missed beat must not kill the worker
                logger.debug(
                    "blacksmith.heartbeat_failed", job_id=self._job_id, error=str(exc)[:200]
                )

    def __exit__(self, *_exc: object) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=MAX_HEARTBEAT_JOIN_S)
            if self._thread.is_alive():
                logger.warning("blacksmith.heartbeat_thread_still_alive", job_id=self._job_id)


class BlacksmithOps:
    """Manage Forge build jobs: submit, dispatch, gate, retry, escalate."""

    def __init__(
        self,
        db_path: str | Path = "forge_jobs.db",
        *,
        runner: Callable[..., ExternalAgentReport] | None = None,
        command: tuple[str, ...] | list[str] | None = None,
        model: str = "opencode/beam-free",
        evidence: EvidenceStore | None = None,
        merge_queue: MergeQueueStore | None = None,
        costs: CostStore | None = None,
        backlog: BacklogStore | None = None,
        audit_sink: Callable[[str, dict[str, Any]], None] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        worktree_root: str | Path | None = None,
        shadow_llm: Any = None,
        heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
        lease_ttl_s: float = DEFAULT_LEASE_TTL_S,
    ) -> None:
        if max_retries < 0 or max_retries > 5:
            raise ValueError("max_retries must be in [0, 5].")
        if not 0 <= heartbeat_interval_s <= MAX_HEARTBEAT_INTERVAL_S:
            raise ValueError(f"heartbeat_interval_s must be in [0, {MAX_HEARTBEAT_INTERVAL_S}].")
        if not 1 <= lease_ttl_s <= 3600:
            raise ValueError("lease_ttl_s must be in [1, 3600].")
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)
        self._runner = runner if runner is not None else run_external_agent
        self._model = model
        self._command = (
            tuple(command) if command is not None else (*DEFAULT_COMMAND, "--model", model)
        )
        self._max_attempts = max_retries + 1
        self._worktree_root = worktree_root
        self._shadow_llm = shadow_llm
        self._heartbeat_interval_s = float(heartbeat_interval_s)
        self._lease_ttl_s = float(lease_ttl_s)
        self._worker_id = f"w{os.getpid()}-{uuid4().hex[:6]}"[:MAX_LEASE_OWNER_CHARS]
        self._audit_sink = audit_sink
        self._owned: list[Any] = []
        self.evidence = evidence if evidence is not None else self._own(EvidenceStore(":memory:"))
        self.merge_queue = (
            merge_queue if merge_queue is not None else self._own(MergeQueueStore(":memory:"))
        )
        self._costs = costs if costs is not None else self._own(CostStore(":memory:"))
        self.backlog = backlog if backlog is not None else self._own(BacklogStore(":memory:"))
        self._recover_uncertain()

    def _own(self, store: Any) -> Any:
        self._owned.append(store)
        return store

    def _recover_uncertain(self) -> None:
        """Reap only DISPATCHED jobs whose lease is missing or stale.

        A job with a fresh heartbeat still has a live worker: it stays
        DISPATCHED instead of being mislabelled UNCERTAIN at reopen.
        """
        rows = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ?",
            (JobState.DISPATCHED.value,),
        ).fetchall()
        now = datetime.now(UTC)
        for (document,) in rows:
            job = ForgeJob.model_validate_json(document)
            age = heartbeat_age_s(job.heartbeat_at, now=now)
            if age is not None and age <= self._lease_ttl_s:
                continue
            self._transition(
                job,
                JobState.UNCERTAIN,
                "job_uncertain",
                "stale or missing lease; not resumed",
            )

    def heartbeat(
        self, job_id: str, *, owner: str = "", attempt: int | None = None
    ) -> ForgeJob | None:
        """Refresh one DISPATCHED job's lease; a bounded, in-place update.

        Validates the id, truncates the owner label, touches one row, and
        emits no events. Non-dispatched or unknown jobs are a no-op. A beat
        from a different owner or a superseded attempt is fenced out.
        """
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a nonblank string.")
        row = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        job = ForgeJob.model_validate_json(row[0])
        if job.state is not JobState.DISPATCHED:
            return None
        owner_text = str(owner or self._worker_id).strip()[:MAX_LEASE_OWNER_CHARS]
        if attempt is not None and job.attempts != attempt:
            return None
        if job.lease_owner and job.lease_owner != owner_text:
            return None
        updated = job.model_copy(update={"heartbeat_at": _now(), "lease_owner": owner_text})
        with self._conn:
            self._conn.execute(
                "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
                (updated.model_dump_json(), job_id),
            )
        return updated

    # ------------------------------------------------------------------ jobs

    def submit(
        self,
        title: str,
        task: str,
        repo: str,
        *,
        acceptance: tuple[str, ...] | list[str] = (),
        test_paths: tuple[str, ...] | list[str] = (),
        language: str = "",
        role: str = "striker",
        route: str = "standard",
        feature: str = "",
        spec_required: bool | None = None,
        model: str = "",
        tool_budget: int = 40,
        verify_command: str = "",
        verify_endpoints: tuple[str, ...] = (),
        risky_critics: tuple[str, ...] = (),
        critic_families: tuple[str, ...] = (),
        holdout_scenarios: tuple[dict[str, object], ...] = (),
        risky_gold_file: str = "",
        risky_results_file: str = "",
    ) -> ForgeJob:
        if not isinstance(repo, str) or not Path(repo).is_absolute():
            raise ValueError(f"repo must be an absolute path, got {repo!r}.")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("title must be a nonblank string.")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be a nonblank string.")
        acc = tuple(str(a) for a in acceptance)[:MAX_ACCEPTANCE]
        tests = tuple(str(t) for t in test_paths)[:MAX_TEST_PATHS]
        now = _now()
        job = ForgeJob(
            job_id=str(uuid4()),
            title=title.strip()[:MAX_TITLE_CHARS],
            task=task.strip()[:MAX_TASK_CHARS],
            repo=repo,
            acceptance=acc,
            test_paths=tests,
            language=str(language or "").strip()[:32],
            role=str(role or "striker").strip()[:32],
            route=str(route or "standard").strip()[:32],
            feature=str(feature or "").strip()[:64],
            spec_required=bool(spec_required) if spec_required is not None else bool(feature),
            model=str(model or "").strip()[:120],
            tool_budget=max(1, min(200, int(tool_budget))),
            verify_command=str(verify_command or "").strip()[:512],
            verify_endpoints=tuple(
                str(x).strip()[:512] for x in verify_endpoints if str(x).strip()
            )[:8],
            risky_critics=tuple(str(x)[:32] for x in risky_critics)[:4],
            critic_families=tuple(str(x).strip()[:32] for x in critic_families)[:4],
            holdout_scenarios=tuple(dict(x) for x in holdout_scenarios)[:8],
            risky_gold_file=str(risky_gold_file or "")[:512],
            risky_results_file=str(risky_results_file or "")[:512],
            state=JobState.QUEUED,
            created_at=now,
            updated_at=now,
        )
        self._insert(job)
        self._event(job, "job_submitted", "", JobState.QUEUED.value, "")
        self._notify(job, "job_submitted", "", JobState.QUEUED.value, "")
        logger.info("blacksmith.job_submitted", job_id=job.job_id, title=job.title)
        return job

    def submit_once(
        self,
        *,
        request_key: str,
        fingerprint: str,
        title: str,
        task: str,
        repo: str,
        acceptance: tuple[str, ...] | list[str] = (),
        test_paths: tuple[str, ...] | list[str] = (),
        language: str = "",
    ) -> tuple[ForgeJob, bool]:
        """Insert a job and its request key in one transaction.

        An interruption between job insertion and receipt insertion used to
        leave a job a retry could not find by request ID. Both rows now live
        in the same SQLite transaction; a repeated key replays the same job,
        and a changed fingerprint is a conflict rather than a second job.
        """
        allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:-")
        if (
            not isinstance(request_key, str)
            or not 1 <= len(request_key) <= 128
            or not set(request_key) <= allowed
            or not isinstance(fingerprint, str)
            or not 1 <= len(fingerprint) <= 128
            or not set(fingerprint) <= allowed
        ):
            raise ValueError("invalid request key or fingerprint")
        with self._conn:
            row = self._conn.execute(
                "SELECT job_id, fingerprint FROM forge_request_keys WHERE request_key = ?",
                (request_key,),
            ).fetchone()
            if row is not None:
                if row[1] != fingerprint:
                    raise ValueError("request key fingerprint conflict")
                return self.get(row[0]), True
            if not isinstance(repo, str) or not Path(repo).is_absolute():
                raise ValueError(f"repo must be an absolute path, got {repo!r}.")
            if not isinstance(title, str) or not title.strip():
                raise ValueError("title must be a nonblank string.")
            if not isinstance(task, str) or not task.strip():
                raise ValueError("task must be a nonblank string.")
            now = _now()
            job = ForgeJob(
                job_id=str(uuid4()),
                title=title.strip()[:MAX_TITLE_CHARS],
                task=task.strip()[:MAX_TASK_CHARS],
                repo=repo,
                acceptance=tuple(str(a) for a in acceptance)[:MAX_ACCEPTANCE],
                test_paths=tuple(str(t) for t in test_paths)[:MAX_TEST_PATHS],
                language=str(language or "").strip()[:32],
                state=JobState.QUEUED,
                created_at=now,
                updated_at=now,
            )
            self._conn.execute(
                "INSERT INTO forge_jobs (job_id, state, attempts, document, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (job.job_id, job.state.value, job.attempts, job.model_dump_json(),
                 job.created_at, job.updated_at),
            )
            self._conn.execute(
                "INSERT INTO forge_request_keys (request_key, job_id, fingerprint)"
                " VALUES (?, ?, ?)",
                (request_key, job.job_id, fingerprint),
            )
        self._event(job, "job_submitted", "", JobState.QUEUED.value, "")
        self._notify(job, "job_submitted", "", JobState.QUEUED.value, "")
        logger.info("blacksmith.job_submitted", job_id=job.job_id, title=job.title)
        return job, False

    def ingest_backlog(
        self,
        prd_text: str,
        repo: str,
        *,
        test_paths: tuple[str, ...] | list[str] = (),
    ) -> tuple[ForgeJob, ...]:
        """Slice a PRD into bounded backlog items and queue one job per item."""
        report = slice_prd(prd_text)
        self.backlog.save(report)
        jobs: list[ForgeJob] = []
        for item in report.items:
            task = item.body or item.title
            jobs.append(self.submit(item.title, task, repo, test_paths=test_paths))
        logger.info("blacksmith.backlog_ingested", report_id=report.report_id, jobs=len(jobs))
        return tuple(jobs)

    def get(self, job_id: str) -> ForgeJob:
        row = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown job {job_id!r}.")
        return ForgeJob.model_validate_json(row[0])

    def _claim_job(self, job: ForgeJob) -> ForgeJob | None:
        """Claim one queued/retryable job for this worker in one CAS write.

        The state+attempt predicate is the fence: a second worker holding a
        stale snapshot cannot claim the same attempt across processes.
        """
        claimable = job.state is JobState.QUEUED or (
            job.state is JobState.FAILED and job.attempts < self._max_attempts
        )
        if not claimable:
            return None
        now = _now()
        claimed = job.model_copy(
            update={
                "state": JobState.DISPATCHED,
                "attempts": job.attempts + 1,
                "lease_owner": self._worker_id,
                "heartbeat_at": now,
                "updated_at": now,
            }
        )
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE forge_jobs SET state = ?, attempts = ?, document = ?, updated_at = ?"
                " WHERE job_id = ? AND state = ? AND attempts = ?",
                (
                    claimed.state.value, claimed.attempts, claimed.model_dump_json(),
                    claimed.updated_at, job.job_id, job.state.value, job.attempts,
                ),
            )
        if cursor.rowcount != 1:
            return None
        detail = f"attempt {claimed.attempts}"
        self._event(claimed, "job_dispatched", job.state.value, claimed.state.value, detail)
        self._notify(claimed, "job_dispatched", job.state.value, claimed.state.value, detail)
        return claimed

    def dispatch_next(self) -> ForgeJob | None:
        rows = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ?"
            " OR (state = ? AND attempts < ?)"
            " ORDER BY created_at, rowid LIMIT ?",
            (JobState.QUEUED.value, JobState.FAILED.value, self._max_attempts, 16),
        ).fetchall()
        job: ForgeJob | None = None
        for (document,) in rows:
            job = self._claim_job(ForgeJob.model_validate_json(document))
            if job is not None:
                break
        if job is None:
            return None
        if job.spec_required:
            try:
                from agency.forge.spec_gate import check_spec_gate

                bundle = check_spec_gate(Path(job.repo), job.feature)
            except ValueError as exc:
                job = self._transition(
                    job, JobState.BLOCKED, "spec_gate_blocked", str(exc)[:MAX_DETAIL_CHARS]
                )
                return job
            if not bundle.complete:
                detail = f"spec gate failed: {', '.join(bundle.reasons)}"[:MAX_DETAIL_CHARS]
                job = self._transition(job, JobState.BLOCKED, "spec_gate_blocked", detail)
                return job
        # The CAS claim above already set DISPATCHED and the next attempt.
        # Take the lease immediately: watchers see LIVE, not UNCERTAIN.
        initial = self.heartbeat(job.job_id, owner=self._worker_id, attempt=job.attempts)
        if initial is not None:
            job = initial
        # The striker receives a rendered work order, not a bare task string:
        # boundaries, work rules, acceptance criteria, the test command, and —
        # on retries — the previous attempt's bounded failure tail.
        order = WorkOrder(
            title=job.title,
            task=job.task,
            repo=job.repo,
            acceptance=job.acceptance,
            test_paths=job.test_paths,
            attempt=job.attempts,
            max_attempts=self._max_attempts,
            failure_tail=job.failure_detail if job.attempts > 1 else "",
            role=job.role or "striker",
            plan_required=True,
            plan_path="PLAN.md",
            spec_ref=f"specs/{job.feature}" if job.spec_required and job.feature else "",
        )
        # Optional kwargs are only forwarded when set so custom runners with
        # fixed signatures keep working.
        runner_kwargs: dict[str, Any] = {}
        if self._shadow_llm is not None:
            runner_kwargs["shadow_llm"] = self._shadow_llm
        if job.language:
            runner_kwargs["language"] = job.language
        runner_kwargs["plan_required"] = True
        runner_kwargs["plan_path"] = "PLAN.md"
        runner_kwargs["route"] = job.route
        runner_kwargs["role"] = job.role
        runner_kwargs["tool_budget"] = job.tool_budget
        runner_kwargs["parallel_gates_flag"] = job.route in ("standard", "risky")
        runner_kwargs["diff_budget_required"] = True
        runner_kwargs["regression_required"] = "fix" in f"{job.title} {job.task}".lower()
        if job.verify_command:
            runner_kwargs["verify_command"] = job.verify_command
        if job.verify_endpoints:
            runner_kwargs["verify_endpoints"] = list(job.verify_endpoints)
        if job.risky_critics:
            runner_kwargs["risky_critics"] = job.risky_critics
        if job.critic_families:
            runner_kwargs["critic_families"] = job.critic_families
        if job.holdout_scenarios:
            runner_kwargs["holdout_scenarios"] = job.holdout_scenarios
        if job.risky_gold_file:
            runner_kwargs["risky_gold_file"] = job.risky_gold_file
        if job.risky_results_file:
            runner_kwargs["risky_results_file"] = job.risky_results_file
        if job.model:
            runner_kwargs["model"] = job.model
        try:
            # forge run workers refresh the lease while the runner is alive;
            # the refresher stops before any verdict/cost write on this conn.
            with _LeaseHeartbeat(
                self, job.job_id, self._heartbeat_interval_s, self._worker_id,
                attempt=job.attempts,
            ):
                report = self._runner(
                    job.repo,
                    list(self._command),
                    render_work_order(order),
                    branch=f"blacksmith-{job.job_id[:8]}-a{job.attempts}",
                    worktree_root=self._worktree_root,
                    run_tests_flag=bool(job.test_paths),
                    test_paths=list(job.test_paths) or None,
                    **runner_kwargs,
                )
        except Exception as exc:  # noqa: BLE001 - a worker crash must fail the job honestly
            detail = f"{type(exc).__name__}: {exc}"[:MAX_DETAIL_CHARS]
            job = self._transition(
                job.model_copy(update={"failure_detail": detail}),
                JobState.FAILED,
                "job_failed",
                detail,
            )
            return self._maybe_block(job)
        # Dispatch ledger: one entry per attempt. External CLI agents expose no
        # token metering, so cost stays 0.0 — an honest "not metered", never a
        # fabricated bill. The label names the runner that actually produced
        # the report (fleet dispatches may land on any member).
        runner_label = " ".join(report.command[:2]).strip() or self._model
        record_cost(
            self._costs,
            run_id=f"{job.job_id[:40]}#a{job.attempts}"[:128],
            model=runner_label[:128],
        )
        return self.record_verdict(
            job.job_id, report, attempt=job.attempts, owner=self._worker_id
        )

    def _transition_fenced(
        self,
        job: ForgeJob,
        to_state: JobState,
        event: str,
        detail: str,
        *,
        attempt: int,
        owner: str,
    ) -> ForgeJob | None:
        """Write a verdict only while this worker still owns this attempt."""
        if job.attempts != attempt or (owner and job.lease_owner != owner):
            return None
        updated = job.model_copy(update={"state": to_state, "updated_at": _now()})
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE forge_jobs SET state = ?, attempts = ?, document = ?, updated_at = ?"
                " WHERE job_id = ? AND state = ? AND attempts = ?",
                (
                    to_state.value, updated.attempts, updated.model_dump_json(),
                    updated.updated_at, updated.job_id, job.state.value, attempt,
                ),
            )
        if cursor.rowcount != 1:
            return None
        self._event(updated, event, job.state.value, to_state.value, detail)
        self._notify(updated, event, job.state.value, to_state.value, detail)
        return updated

    def record_verdict(
        self,
        job_id: str,
        report: ExternalAgentReport,
        *,
        attempt: int | None = None,
        owner: str = "",
    ) -> ForgeJob:
        job = self.get(job_id)
        if attempt is not None and (
            job.state is not JobState.DISPATCHED
            or job.attempts != attempt
            or (owner and job.lease_owner != owner)
        ):
            # A settled or superseded attempt never gets a verdict write.
            logger.warning("blacksmith.verdict_fenced", job_id=job_id, attempt=attempt)
            return job

        def move(current: ForgeJob, state: JobState, event: str, detail: str) -> ForgeJob | None:
            if attempt is None:
                return self._transition(current, state, event, detail)
            return self._transition_fenced(
                current, state, event, detail, attempt=attempt, owner=owner
            )

        digest = hashlib.sha256(report.model_dump_json().encode("utf-8")).hexdigest()
        base = {
            "report_id": report.report_id,
            "gate": str(report.gate),
            "changed_paths": tuple(report.changed_paths),
            "artifact_sha256": digest,
            "trace": trace_from_report(report, job_id=job_id),
        }
        if report.isolation_violations:
            detail = "isolation violations: " + ", ".join(report.isolation_violations)
            failed = move(
                job.model_copy(update={**base, "failure_detail": detail[:MAX_DETAIL_CHARS]}),
                JobState.FAILED,
                "job_failed",
                detail[:MAX_DETAIL_CHARS],
            )
            return job if failed is None else self._maybe_block(failed)
        if str(report.gate) != "PASS":
            detail = (report.failure_detail or f"gate {report.gate}")[:MAX_DETAIL_CHARS]
            citations = _review_citations(report.review)
            if citations:
                detail = f"{detail} | review findings: {citations}"
            detail = detail[:MAX_DETAIL_CHARS]
            failed = move(
                job.model_copy(update={**base, "failure_detail": detail}),
                JobState.FAILED,
                "job_failed",
                detail,
            )
            return job if failed is None else self._maybe_block(failed)
        passed = move(
            job.model_copy(update={**base, "failure_detail": ""}),
            JobState.PASSED,
            "job_passed",
            f"report {report.report_id}",
        )
        if passed is None:
            return job
        self.evidence.save(
            EvidenceReport(
                report_id=report.report_id,
                created_at=report.created_at,
                root=report.worktree_path,
                command=tuple(report.command),
                returncode=report.exit_code,
                stdout=report.stdout[:8000],
                stderr=report.stderr[:8000],
                workdir=report.worktree_path,
                gate="PASS",
            )
        )
        mq_report: MergeQueueReport = evaluate_merge(
            inspection=report.inspection.gate,
            security=report.security.gate,
            tests=report.tests.gate if report.tests is not None else None,
            review=report.review.gate if report.review is not None else None,
            changed_paths=list(report.changed_paths),
            protected_paths=list(report.protected_paths),
            root=report.worktree_path,
        )
        mq_id = self.merge_queue.save(mq_report)
        awaiting = move(
            passed.model_copy(update={"merge_report_id": mq_id}),
            JobState.AWAITING_HUMAN,
            "job_awaiting_human",
            f"merge queue {mq_id}; human approval required",
        )
        return passed if awaiting is None else awaiting

    def _maybe_block(self, job: ForgeJob) -> ForgeJob:
        if job.state is JobState.FAILED and job.attempts >= self._max_attempts:
            return self._transition(
                job, JobState.BLOCKED, "job_blocked", "retries exhausted; escalate to human"
            )
        return job

    def resurrect_blocked(self) -> tuple[ForgeJob, ...]:
        """Re-queue every BLOCKED/UNCERTAIN job with a fresh budget (audited).

        Self-reliance: a run may spend two full attempt budgets per job before
        giving up — provider windows come and go, and a blocked job from this
        same run is worth one more pass without human prodding. UNCERTAIN jobs
        (crash-recovery leftovers, including a killed orchestrator) get the
        same honest second chance.
        """
        rows = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ? OR state = ?",
            (JobState.BLOCKED.value, JobState.UNCERTAIN.value),
        ).fetchall()
        revived: list[ForgeJob] = []
        for document in rows:
            job = ForgeJob.model_validate_json(document[0])
            job = self._transition(
                job.model_copy(update={"attempts": 0}),
                JobState.QUEUED,
                "job_resurrected",
                "blocked job re-queued with a fresh attempt budget",
            )
            revived.append(job)
        if revived:
            logger.info("blacksmith.blocked_resurrected", count=len(revived))
        return tuple(revived)

    def build_tool_job(
        self,
        name: str,
        code: str,
        tests: str,
        registry: Any = None,
    ) -> ToolBuildResult:
        from agency.autonomy.forge_auto import build_tool

        result = build_tool(name, code, tests, registry)
        now = _now()
        job = ForgeJob(
            job_id=str(uuid4()),
            title=f"tool:{name}"[:MAX_TITLE_CHARS],
            task=f"build tool {name}",
            state=JobState.PASSED if result.gate == "PASS" else JobState.FAILED,
            attempts=1,
            report_id=result.report_id,
            gate=result.gate,
            artifact_sha256=result.sha256,
            failure_detail="" if result.gate == "PASS" else result.detail[:MAX_DETAIL_CHARS],
            created_at=now,
            updated_at=now,
        )
        self._insert(job)
        self._event(
            job, "tool_build_recorded", "", job.state.value, result.detail[:MAX_DETAIL_CHARS]
        )
        self._notify(
            job, "tool_build_recorded", "", job.state.value, result.detail[:MAX_DETAIL_CHARS]
        )
        logger.info(
            "blacksmith.tool_build_recorded",
            job_id=job.job_id,
            tool=name,
            gate=result.gate,
            report_id=result.report_id,
        )
        return result

    def awaiting_human(self) -> tuple[ForgeJob, ...]:
        """All jobs waiting for a human decision, newest first."""
        rows = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ? ORDER BY updated_at DESC",
            (JobState.AWAITING_HUMAN.value,),
        ).fetchall()
        return tuple(ForgeJob.model_validate_json(row[0]) for row in rows)

    def status(self) -> BlacksmithStatus:
        rows = self._conn.execute(
            "SELECT state, document FROM forge_jobs ORDER BY updated_at DESC"
        ).fetchall()
        by_state: dict[str, int] = {}
        blocked: list[str] = []
        recent: list[ForgeJob] = []
        for state, document in rows:
            by_state[state] = by_state.get(state, 0) + 1
            job = ForgeJob.model_validate_json(document)
            if state == JobState.BLOCKED.value:
                blocked.append(job.job_id)
            if len(recent) < 10:
                recent.append(job)
        return BlacksmithStatus(
            total=len(rows), by_state=by_state, blocked=tuple(blocked), recent=tuple(recent)
        )

    # ------------------------------------------------------------ persistence

    def _insert(self, job: ForgeJob) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO forge_jobs (job_id, state, attempts, document, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    job.job_id,
                    job.state.value,
                    job.attempts,
                    job.model_dump_json(),
                    job.created_at,
                    job.updated_at,
                ),
            )

    def _transition(
        self, job: ForgeJob, to_state: JobState, event: str, detail: str = ""
    ) -> ForgeJob:
        from_state = job.state.value
        updated = job.model_copy(update={"state": to_state, "updated_at": _now()})
        with self._conn:
            self._conn.execute(
                "UPDATE forge_jobs SET state = ?, attempts = ?, document = ?, updated_at = ?"
                " WHERE job_id = ?",
                (
                    to_state.value,
                    updated.attempts,
                    updated.model_dump_json(),
                    updated.updated_at,
                    updated.job_id,
                ),
            )
        self._event(updated, event, from_state, to_state.value, detail)
        self._notify(updated, event, from_state, to_state.value, detail)
        return updated

    def _notify(
        self, job: ForgeJob, event: str, from_state: str, to_state: str, detail: str
    ) -> None:
        if self._audit_sink is not None:
            self._audit_sink(
                event,
                {
                    "job_id": job.job_id,
                    "from_state": from_state,
                    "to_state": to_state,
                    "detail": detail[:MAX_DETAIL_CHARS],
                },
            )

    def _event(
        self, job: ForgeJob, event: str, from_state: str, to_state: str, detail: str
    ) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO forge_job_events (job_id, event, from_state, to_state, at, detail)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (job.job_id, event, from_state, to_state, _now(), detail[:MAX_DETAIL_CHARS]),
            )

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()
        for store in self._owned:
            store.close()


def _review_citations(review: ReviewReport | None, limit: int = 5) -> str:
    """Bounded structured citations of a review's blocking findings.

    Path:line:rule:severity only — no LLM prose is ever copied into the job
    record. Unresolved high/critical findings first; falls back to any
    unresolved finding so retries always know what to address.
    """
    if review is None:
        return ""
    unresolved = [f for f in review.findings if not f.resolved]
    blocking = [f for f in unresolved if f.severity in ("high", "critical")]
    flagged = blocking or unresolved
    parts = [f"{f.path or '-'}:{f.line} {f.rule_id} ({f.severity})" for f in flagged[:limit]]
    return "; ".join(parts)


__all__ = [
    "BlacksmithOps",
    "BlacksmithStatus",
    "ForgeJob",
    "JobState",
    "heartbeat_age_s",
    "lease_state",
    "trace_from_report",
]

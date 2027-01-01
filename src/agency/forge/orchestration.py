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
import re
import shutil
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agency.core.sqlite_store import open_store
from agency.forge.adapter_manifest import adapter_snapshot, approved_adapter
from agency.forge.apprentice_policy import PromotionEvidence
from agency.forge.assignment_policy import (
    RUNNER_EXTERNAL,
    RUNNER_INTERNAL,
    AssignmentRefused,
    normalize_forge_role,
    validate_forge_assignment,
)
from agency.forge.backlog import BacklogStore, slice_prd
from agency.forge.checkpoints import Checkpoint, CheckpointStore
from agency.forge.cost import CostStore, record_cost
from agency.forge.evidence import EvidenceReport, EvidenceStore
from agency.forge.external_agent import ExternalAgentReport, _failure_detail
from agency.forge.merge_queue import MergeQueueReport, MergeQueueStore, evaluate_merge
from agency.forge.observability import JobTrace, PhaseTiming, make_trace
from agency.forge.promotion_ledger import PromotionLedger, normalize_rung
from agency.forge.repository_map_config import load_config
from agency.forge.repository_map_jobs import (
    FORGE_WORKSPACE_ID,
    RepositoryMapJobs,
    RepositoryMapResult,
    map_evidence_report_id,
    repo_id_for,
    scratch_root_for,
    store_paths,
    tracked_paths_for,
)
from agency.forge.repository_map_store import RepositoryMapStore
from agency.forge.reviewer import ReviewReport
from agency.forge.routing import _is_code_path, _is_doc_path, route_job
from agency.forge.work_order import WorkOrder, render_work_order
from agency.forge.worker_command import build_worker_command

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
MAX_ACCEPTANCE_IDS = 16
MAX_ACCEPTANCE_ID_CHARS = 64
MAX_CONTRACT_CHARS = 128
DEFAULT_MAX_RETRIES = 2
# SG-3/SG-5 bounded striker fallback: at most two striker calls per job; the
# second is spent only on an empty-change (0-edit) FAIL, with this prompt.
MAX_STRIKES = 2
_EDIT_NOW_PROMPT = "PLAN.md already exists; changed_paths required — edit now, do not re-plan"
# Bounded lease/heartbeat controls: a dispatched job refreshes its lease while
# a worker is alive, so a watcher never mistakes a live job for a crashed one.
MAX_LEASE_OWNER_CHARS = 64
DEFAULT_HEARTBEAT_INTERVAL_S = 1.0
MAX_HEARTBEAT_INTERVAL_S = 30.0
DEFAULT_LEASE_TTL_S = 90.0
MAX_HEARTBEAT_JOIN_S = 2.0
#: FA-6 linear splitter: a parent job may spawn at most this many children.
MAX_LINEAR_STEPS = 4
#: Bounded candidate scan for dependency-aware dispatch (no unbounded peek).
DISPATCH_SCAN_LIMIT = 100

_CODE_INTENT_RE = re.compile(
    r"\b(?:web\s?app|website|web\sapplication)\b"
    # Verb + article + code noun ("write the authentication flow",
    # "add a function"): the article keeps bare internal phrasing such as
    # "Add function x" on the lightweight docs route.
    r"|\b(?:build|create|develop|make|implement|add|write|fix)\s+"
    r"(?:a|an|the|me|my|our)\b[^.;]{0,80}?"
    r"\b(?:app|application|tool|website|webpage|page|service|cli|script|program|feature|"
    r"component|module|library|game|bot|endpoint|auth\w*|login|function|export|importer|"
    r"import|flow)\b"
    # Verb + strong code noun without an article ("add CSV export to the
    # importer").
    r"|\b(?:build|create|develop|make|implement|add|write|fix)\b[^.;]{0,80}?"
    r"\b(?:endpoint|auth\w*|login|export|importer|service)\b"
    # Strong code nouns alone are code signals even under doc wording
    # ("document the login endpoint") -- the safe direction.
    r"|\b(?:endpoints?|logins?|auth\w*)\b",
    re.IGNORECASE,
)
_CODE_FILE_RE = re.compile(
    r"[A-Za-z0-9_./\\-]+\.(?:py|ts|tsx|js|jsx|go|rs|java|kt|cs|rb|php|c|h|cpp|swift)\b",
    re.IGNORECASE,
)
_DOC_TEXT_RE = re.compile(r"\b(?:docs?|documentation|readme|typo|changelog)\b", re.IGNORECASE)


def _strict_contract_sha256(contract_sha256: str) -> str:
    """Normalize a contract digest, refusing malformed/oversize values.

    Contract-critical: a wrong digest must fail loudly at submit, never be
    silently truncated into a different (still wrong) digest.
    """
    normalized = str(contract_sha256 or "").strip()
    if normalized and re.fullmatch(r"[0-9a-f]{64}", normalized) is None:
        raise ValueError("contract_sha256 must be a 64-character lowercase hex digest.")
    return normalized


def _strict_contract_fields(
    test_paths: tuple[str, ...] | list[str],
    acceptance_ids: tuple[str, ...] | list[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Validate contract-critical collections; overflow raises, never truncates."""
    tests = tuple(str(t) for t in test_paths)
    if len(tests) > MAX_TEST_PATHS:
        raise ValueError(f"test_paths exceeds the limit of {MAX_TEST_PATHS}.")
    ids = tuple(str(x).strip() for x in acceptance_ids if str(x).strip())
    if len(ids) > MAX_ACCEPTANCE_IDS:
        raise ValueError(f"acceptance_ids exceeds the limit of {MAX_ACCEPTANCE_IDS}.")
    if any(len(item) > MAX_ACCEPTANCE_ID_CHARS for item in ids):
        raise ValueError(f"acceptance_id exceeds {MAX_ACCEPTANCE_ID_CHARS} characters.")
    return tests, ids


def derive_intake_scope(
    title: str,
    task: str,
    *,
    test_paths: tuple[str, ...] | list[str] = (),
    acceptance_ids: tuple[str, ...] | list[str] = (),
    contract_sha256: str = "",
    route: str = "",
    job_class: str = "",
) -> Literal["docs", "code"]:
    """Derive the execution scope server-side from intake signals.

    Positive code signals are evaluated FIRST (an approved contract, code
    test paths, a risky route, a code filename, or code-building intent) so
    doc-looking paths/text can never mask them; doc signals only classify
    work when no code signal fired. Genuine docs work and signal-free
    free-text work keep the lightweight ``"docs"`` route. The signal-free
    default stays ``"docs"`` for trusted in-process submitters, who can also
    pass an explicit scope; the wire layer resolves effective scope before
    calling submit, so wire callers cannot downgrade a derived code scope.
    """
    if str(contract_sha256 or "").strip() or any(str(a).strip() for a in acceptance_ids):
        return "code"
    paths = tuple(str(p).replace("\\", "/").lower() for p in test_paths if str(p).strip())
    if any(_is_code_path(p) for p in paths):
        return "code"
    if (
        str(route or "").strip().lower() == "risky"
        or str(job_class or "").strip().lower() == "risky"
    ):
        return "code"
    if route_job(title, task, changed_paths=paths).job_class == "risky":
        return "code"
    text = f"{title} {task}"
    if _CODE_FILE_RE.search(text):
        return "code"
    if _CODE_INTENT_RE.search(text):
        return "code"
    if paths and all(_is_doc_path(p) for p in paths):
        return "docs"
    if _DOC_TEXT_RE.search(text):
        return "docs"
    return "docs"


def required_promotion_rung(*, job_class: str, scope: str) -> str:
    """Rung an apprentice assignment needs (PLAN_APPRENTICE_CAPABILITY §2).

    A1 is bounded read/analysis; A2 adds worktree edits + isolated tests.
    Mapping (kept deliberately simple): docs/trivial work is A1 read work,
    standard code-scope work is the A2 edit lane, everything else is A1.
    """
    if (
        str(job_class or "").strip().lower() == "standard"
        and str(scope or "").strip().lower() == "code"
    ):
        return "A2"
    return "A1"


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
    role: str = Field(default="apprentice", max_length=32)
    # Bounded assignment facts: the approved capability class and any recorded
    # promotion evidence. Defaults keep legacy job documents loadable.
    job_class: str = Field(default="", max_length=32)
    promotion_evidence: PromotionEvidence | None = None
    # Per-job apprentice identity stamped by the wire layer at submit when
    # the ops identity is configured; "" keeps legacy job documents loadable.
    # The dispatch gate prefers this over the ops-level identity.
    apprentice_identity: str = Field(default="", max_length=128)
    apprentice_scaffold: bool = False
    #: Optional git ref the build worktree is based on ("" means default HEAD).
    base_ref: str = Field(default="", max_length=160)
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
    #: Attempt this row was retried from (0 for a first attempt). The candidate
    #: ID of a verdict is the existing ``artifact_sha256`` digest.
    parent_attempt: int = Field(default=0, ge=0)
    # Structured striker-fallback ledger (SG-3/SG-5): strikes spent on this
    # job. Compat default keeps legacy documents loadable; the legacy
    # "apprentice_fallback" failure_detail substring still counts as one.
    strike_count: int = Field(default=0, ge=0)
    # Fencing token: bumped on every atomic claim; late results carrying an
    # older generation are refused. Defaults keep legacy documents loadable.
    lease_gen: int = Field(default=0, ge=0)
    # FA-6 linear-splitter links: a container parent spawns single-role
    # children; each child depends on the previous step's job. Defaults keep
    # legacy documents loadable. Containers are never claimed by dispatch.
    parent_job_id: str = ""
    depends_on: tuple[str, ...] = ()
    step_index: int = Field(default=-1, ge=-1)
    container: bool = False
    # Authorized acceptance: "docs" is the lightweight/legacy route; "code"
    # requires an approved contract digest before dispatch.
    scope: Literal["docs", "code"] = "docs"
    acceptance_ids: tuple[str, ...] = ()
    adapter_sha256: str = Field(default="", max_length=64)
    contract_sha256: str = Field(default="", max_length=MAX_CONTRACT_CHARS)
    report_id: str = ""
    gate: str = ""
    changed_paths: tuple[str, ...] = ()
    artifact_sha256: str = ""
    merge_report_id: str = ""
    failure_detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)
    #: Crash-recovery reconciliation outcome for a recovered attempt
    #: ("" when none ran, else a bounded label such as
    #: ``reconciled_artifact_found: ...`` or ``needs_investigation``).
    recovery: str = Field(default="", max_length=MAX_DETAIL_CHARS)
    cost_usd: float = Field(default=0.0, ge=0)
    heartbeat_at: str = ""
    lease_owner: str = Field(default="", max_length=MAX_LEASE_OWNER_CHARS)
    trace: JobTrace | None = None
    created_at: str = ""
    updated_at: str = ""

    @model_validator(mode="before")
    @classmethod
    def _legacy_apprentice_job_class(cls, data: Any) -> Any:
        # Legacy documents predate job_class. A blank class on an apprentice
        # job (role defaults to "apprentice") resolves to "standard",
        # mirroring submit(); an explicit class is never rewritten, so a
        # risky apprentice job still reaches policy refusal at dispatch.
        if isinstance(data, dict):
            role = str(data.get("role") or "apprentice").strip().lower()
            if role == "apprentice" and not str(data.get("job_class") or "").strip():
                data = {**data, "job_class": "standard"}
        return data


@dataclass(frozen=True, slots=True)
class LinearStep:
    """One single-role step of an FA-6 linear split (see BlacksmithOps)."""

    title: str
    task: str
    role: str = "apprentice"
    job_class: str = ""
    acceptance: tuple[str, ...] = ()
    test_paths: tuple[str, ...] = ()
    scope: str | None = None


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
    lease_gen  INTEGER NOT NULL DEFAULT 0,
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


def _effective_strike_count(job: ForgeJob) -> int:
    """Structured strike count, with the legacy substring marker as fallback.

    Old persisted jobs predate ``strike_count`` (default 0) but carry the
    ``apprentice_fallback`` marker in ``failure_detail`` from their spent
    strike; that counts as one strike so the budget survives the upgrade.
    """
    legacy = 1 if "apprentice_fallback" in (job.failure_detail or "") else 0
    return max(job.strike_count, legacy)


#: What to do with a failure, decided from evidence before any retry. Only
#: ``retry`` and ``repair`` may launch the worker again.
RetryAction = Literal["setup", "stop", "uncertain", "repair", "retry"]

#: Ordered evidence -> action. Policy refusal is checked before a missing tool
#: (a refusal is a decision, not a setup problem); an unknown effect before a
#: transient one (a timeout says nothing about the provider).
_RETRY_EVIDENCE: tuple[tuple[RetryAction, tuple[str, ...]], ...] = (
    (
        "stop",
        ("policy", "not allowed", "assignmentrefused", "apprentice_refuses", "denied"),
    ),
    (
        "setup",
        (
            "worker command not found",
            "not available",
            "credential",
            "api key",
            "unauthorized",
            "authentication",
            "401",
        ),
    ),
    (
        "uncertain",
        (
            "timeout",
            "timed out",
            "uncertain",
            "unknown",
            "no result",
            "interrupted",
            "worker_exception",
        ),
    ),
    (
        "retry",
        (
            "econnrefused",
            "econnreset",
            "rate limit",
            "429",
            "502",
            "503",
            "504",
            "temporarily",
            "provider",
            "connection reset",
            "overloaded",
        ),
    ),
    (
        "repair",
        (
            "assert",
            "tests=fail",
            "test gate",
            "inspection=fail",
            "security=fail",
            "review=fail",
            "gate fail",
            "failed",
        ),
    ),
)


def classify_failure(*, failure_detail: str = "", gate: str = "", state: str = "") -> RetryAction:
    """Classify existing failure evidence into the action before any retry.

    ``setup`` = missing tool/credentials, ``stop`` = policy violation,
    ``uncertain`` = unknown external outcome (also the default: never
    blind-retry an unknown effect), ``repair`` = reproducible assertion, and
    ``retry`` = transient provider failure.
    """
    if (state or "").upper() == JobState.UNCERTAIN.value:
        return "uncertain"
    detail = (failure_detail or "").lower()
    for action, tokens in _RETRY_EVIDENCE:
        if any(token in detail for token in tokens):
            return action
    return "uncertain"


#: Documented failure_detail convention for a BLOCKED job: the next human
#: action is stated in the same bounded field (no new schema needed).
NEXT_HUMAN_ACTION = (
    "next human action: review the failure detail, then approve, reject or "
    "explicitly resurrect the job (attempts exhausted)"
)


def _next_human_action(job: ForgeJob) -> str:
    if job.failure_detail:
        return f"{job.failure_detail} | {NEXT_HUMAN_ACTION}"[:MAX_DETAIL_CHARS]
    return NEXT_HUMAN_ACTION[:MAX_DETAIL_CHARS]


def trace_from_report(report: Any, *, job_id: str) -> JobTrace:
    """Build a trace from what the worker actually reported, nothing invented.

    Agent duration comes from an explicitly reported field or an ``agent``
    phase the worker supplied. Estimated cost and token usage are only read
    from reported fields; Forge never computes tokens or prices from thin air.
    """
    timings = {p.name: p.duration_s for p in (getattr(report, "phases", ()) or ())}
    agent_duration = getattr(report, "agent_duration_s", None)
    if agent_duration is None:
        agent_duration = timings.get("agent")
    estimated_cost = getattr(report, "estimated_cost_usd", None)
    if estimated_cost is None:
        estimated_cost = getattr(report, "cost_usd", None)
    token_usage = getattr(report, "token_usage", None)
    total_tokens = getattr(token_usage, "total_tokens", None)
    if estimated_cost is None:
        estimated_cost = getattr(token_usage, "cost_usd", None)
    return make_trace(
        job_id,
        timings,
        caveats=("agent_output_unverified",),
        agent_duration_s=agent_duration,
        estimated_cost_usd=estimated_cost,
        total_tokens=total_tokens,
    )


class _LeaseHeartbeat:
    """Bounded background refresher for one dispatched job's lease."""

    def __init__(
        self,
        ops: Any,
        job_id: str,
        interval_s: float,
        owner: str,
        lease_gen: int | None = None,
        *,
        attempt: int | None = None,
    ) -> None:
        self._ops = ops
        self._job_id = job_id
        self._interval = interval_s
        self._owner = owner
        self._lease_gen = lease_gen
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
                self._ops.heartbeat(
                    self._job_id,
                    owner=self._owner,
                    lease_gen=self._lease_gen,
                    attempt=self._attempt,
                )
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


def worker_command_found(token: str) -> bool:
    """Default worker preflight: the striker command resolves on ``PATH``."""
    return bool(token) and shutil.which(token) is not None


class BlacksmithOps:
    """Manage Forge build jobs: submit, dispatch, gate, retry, escalate."""

    def __init__(
        self,
        db_path: str | Path = "forge_jobs.db",
        *,
        runner: Callable[..., ExternalAgentReport] | None = None,
        command: tuple[str, ...] | list[str] | None = None,
        model: str = "",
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
        runner_kind: str = RUNNER_EXTERNAL,
        worker_available: Callable[[ForgeJob], tuple[bool, str]] | None = None,
        checkpoints: CheckpointStore | None = None,
        promotion_ledger: PromotionLedger | None = None,
        apprentice_identity: str = "",
        apprentice_rung: str = "A1",
    ) -> None:
        if max_retries < 0 or max_retries > 5:
            raise ValueError("max_retries must be in [0, 5].")
        if not 0 <= heartbeat_interval_s <= MAX_HEARTBEAT_INTERVAL_S:
            raise ValueError(f"heartbeat_interval_s must be in [0, {MAX_HEARTBEAT_INTERVAL_S}].")
        if not 1 <= lease_ttl_s <= 3600:
            raise ValueError("lease_ttl_s must be in [1, 3600].")
        if runner_kind not in (RUNNER_EXTERNAL, RUNNER_INTERNAL):
            raise ValueError(f"runner_kind must be {RUNNER_EXTERNAL!r} or {RUNNER_INTERNAL!r}.")
        normalized_rung = normalize_rung(apprentice_rung)
        if normalized_rung is None:
            raise ValueError(f"apprentice_rung must be A1, A2 or A3, got {apprentice_rung!r}.")
        self._runner_kind = runner_kind
        # Striker runner: injected in tests, real external agent in production.
        from agency.forge.external_agent import run_external_agent

        self._runner = runner if runner is not None else run_external_agent
        # Striker fallback command. Default model is opencode's own free
        # model; an explicit --command/-m pin always wins over this default.
        self._command = (
            tuple(command)
            if command is not None
            else build_worker_command(model=model or "opencode/muse-ember-1.1-free")
        )
        if worker_available is not None:
            self._worker_available = worker_available
        elif runner is not None:
            self._worker_available = lambda _job: (True, "")
        else:
            # Worker preflight: with nothing injected, a missing worker
            # command blocks the job before launch instead of failing
            # inside the runner.
            token = self._command[0] if self._command else ""
            found = worker_command_found(token)
            reason = "" if found else f"worker command not found: {token}"

            def _preflight(job: ForgeJob) -> tuple[bool, str]:
                # Only the striker lane launches this command. An internal
                # Apprentice lane does not need it; a spent striker fallback
                # reports the missing command where it fails.
                if job.role != "striker" or job.apprentice_scaffold:
                    return (True, "")
                return (found, reason)

            self._worker_available = _preflight
        self._promotion_ledger = promotion_ledger
        self._apprentice_identity = apprentice_identity
        self._apprentice_rung = normalized_rung
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)
        # Independent controllers share the file: wait for the write lock
        # instead of failing on a transient contention.
        self._conn.execute("PRAGMA busy_timeout=5000")
        # One connection is shared across heartbeat threads and callers:
        # serialize explicit BEGIN IMMEDIATE / COMMIT sequences in-process.
        self._tx_lock = threading.RLock()
        self._migrate_lease_gen()
        self._model = model
        self._max_attempts = max_retries + 1
        self._worktree_root = worktree_root
        self._shadow_llm = shadow_llm
        self._heartbeat_interval_s = float(heartbeat_interval_s)
        self._lease_ttl_s = float(lease_ttl_s)
        self._worker_id = f"w{os.getpid()}-{uuid4().hex[:6]}"[:MAX_LEASE_OWNER_CHARS]
        self._audit_sink = audit_sink
        self._owned: list[Any] = []
        self.evidence = evidence if evidence is not None else self._own(EvidenceStore(":memory:"))
        # FM-1 checkpoints live in this same jobs db file (own table/connection)
        # so a fresh BlacksmithOps over the db recovers them after a restart.
        self.checkpoints = (
            checkpoints if checkpoints is not None else self._own(CheckpointStore(self._db_path))
        )
        self.merge_queue = (
            merge_queue if merge_queue is not None else self._own(MergeQueueStore(":memory:"))
        )
        self._costs = costs if costs is not None else self._own(CostStore(":memory:"))
        self.backlog = backlog if backlog is not None else self._own(BacklogStore(":memory:"))
        self._recover_uncertain()

    def _own(self, store: Any) -> Any:
        self._owned.append(store)
        return store

    def _migrate_lease_gen(self) -> None:
        """Add the fencing column to pre-lease databases (idempotent).

        Legacy documents already load through ForgeJob defaults; only the
        column used by the compare-and-set needs a schema upgrade.
        """
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(forge_jobs)")}
        if "lease_gen" not in columns:
            self._conn.execute(
                "ALTER TABLE forge_jobs ADD COLUMN lease_gen INTEGER NOT NULL DEFAULT 0"
            )
            self._conn.commit()

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        """Short BEGIN IMMEDIATE window: SELECT/CAS/UPDATE, never the runner."""
        with self._tx_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def _fenced(self, job: ForgeJob, event: str, detail: str) -> None:
        """Honest, append-only audit of a result refused by a stale lease."""
        detail = detail[:MAX_DETAIL_CHARS]
        logger.warning("blacksmith.fenced_write", reason=event, job_id=job.job_id, detail=detail)
        self._event(job, event, job.state.value, job.state.value, detail)
        self._notify(job, event, job.state.value, job.state.value, detail)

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
            self._retire_stale(job, now)

    def _retire_stale(self, job: ForgeJob, now: datetime) -> None:
        age = heartbeat_age_s(job.heartbeat_at, now=now)
        if age is not None and age <= self._lease_ttl_s:
            return
        recovery = self._reconcile_attempt(job)
        self._transition(
            job.model_copy(update={"recovery": recovery}),
            JobState.UNCERTAIN,
            "job_uncertain",
            f"stale or missing lease; not resumed; {recovery}"[:MAX_DETAIL_CHARS],
            retire_lease=True,
        )

    def _reconcile_attempt(self, job: ForgeJob) -> str:
        """Reconcile a dead attempt's on-disk artifacts by attempt ID.

        Evidence written before a verdict is untrusted, but it is never
        discarded: a checkpoint recorded by this job/attempt is reported, and
        an effect that cannot be proven requires investigation. An expired
        lease proves nothing about the write, so nothing is assumed undone.
        Read-only; bounded to a short label.
        """
        try:
            rows = self._conn.execute(
                "SELECT document FROM forge_checkpoints WHERE job_id = ?",
                (job.job_id,),
            ).fetchall()
        except Exception as exc:  # noqa: BLE001 - reconciliation never blocks startup
            return f"needs_investigation: checkpoint read failed ({type(exc).__name__})"
        artifacts: list[str] = []
        for (document,) in rows:
            try:
                checkpoint = Checkpoint.model_validate_json(document)
            except ValueError:
                continue
            if job.attempts and checkpoint.attempt_no == job.attempts:
                artifacts.append(checkpoint.step_key[:120])
        if artifacts:
            return f"reconciled_artifact_found: attempt {job.attempts} wrote {', '.join(artifacts[:5])}"[
                :MAX_DETAIL_CHARS
            ]
        return (
            "needs_investigation: no artifact proves this attempt's effect; "
            "an expired lease does not undo a write"
        )[:MAX_DETAIL_CHARS]

    def heartbeat(
        self,
        job_id: str,
        *,
        owner: str = "",
        lease_gen: int | None = None,
        attempt: int | None = None,
    ) -> ForgeJob | None:
        """Refresh one DISPATCHED job's lease; a bounded, in-place update.

        Validates the id, truncates the owner label, touches one row, and
        emits no events. Non-dispatched or unknown jobs are a no-op. A beat
        carrying a stale generation, attempt, or owner is fenced and writes
        nothing; legacy callers that omit all three keep the historical
        behaviour.
        """
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a nonblank string.")
        owner_text = str(owner or self._worker_id).strip()[:MAX_LEASE_OWNER_CHARS]
        fenced: tuple[ForgeJob, str] | None = None
        updated: ForgeJob | None = None
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT document FROM forge_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                return None
            job = ForgeJob.model_validate_json(row[0])
            if job.state is not JobState.DISPATCHED:
                return None
            if lease_gen is not None and job.lease_gen != lease_gen:
                fenced = (job, f"heartbeat generation {lease_gen} != {job.lease_gen}")
            elif attempt is not None and job.attempts != attempt:
                fenced = (job, f"heartbeat attempt {attempt} != {job.attempts}")
            elif owner and job.lease_owner and job.lease_owner != owner_text:
                fenced = (job, f"heartbeat owner {owner_text!r} != {job.lease_owner!r}")
            if fenced is None:
                candidate = job.model_copy(
                    update={"heartbeat_at": _now(), "lease_owner": owner_text}
                )
                written = conn.execute(
                    "UPDATE forge_jobs SET document = ? WHERE job_id = ?"
                    " AND lease_gen = ? AND attempts = ?",
                    (candidate.model_dump_json(), job_id, job.lease_gen, job.attempts),
                )
                if written.rowcount == 1:
                    updated = candidate
                else:
                    fenced = (job, "lease changed during heartbeat")
        if fenced is not None:
            self._fenced(fenced[0], "heartbeat_fenced", fenced[1])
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
        role: str = "apprentice",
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
        scope: str | None = None,
        acceptance_ids: tuple[str, ...] | list[str] = (),
        contract_sha256: str = "",
        job_class: str = "",
        promotion_evidence: PromotionEvidence | None = None,
        apprentice_identity: str | None = None,
        apprentice_scaffold: bool = False,
        parent_job_id: str = "",
        depends_on: Sequence[str] = (),
        step_index: int = -1,
        container: bool = False,
    ) -> ForgeJob:
        if not isinstance(repo, str) or not Path(repo).is_absolute():
            raise ValueError(f"repo must be an absolute path, got {repo!r}.")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("title must be a nonblank string.")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be a nonblank string.")
        explicit_scope = str(scope).strip() if scope is not None else ""
        if explicit_scope and explicit_scope not in ("docs", "code"):
            raise ValueError("scope must be 'docs' or 'code'.")
        # The manager only assigns approved worker roles. Unknown roles are
        # refused at submission, before a job row or any work can exist.
        normalized_role = normalize_forge_role(str(role or "apprentice"))
        resolved_class = str(job_class).strip().lower() or (
            "trivial"
            if apprentice_scaffold
            else "risky"
            if str(route).strip().lower() == "risky"
            else "standard"
        )
        acc = tuple(str(a) for a in acceptance)[:MAX_ACCEPTANCE]
        tests, ids = _strict_contract_fields(test_paths, acceptance_ids)
        contract = _strict_contract_sha256(contract_sha256)
        scope_text = explicit_scope or derive_intake_scope(
            title,
            task,
            test_paths=tests,
            acceptance_ids=ids,
            contract_sha256=contract,
            route=route,
            job_class=resolved_class,
        )
        if apprentice_scaffold and (
            normalized_role != "apprentice"
            or route != "trivial"
            or scope_text != "code"
            or not tests
        ):
            raise ValueError(
                "an Apprentice scaffold needs explicit code scope, trivial route, and tests."
            )
        now = _now()
        job = ForgeJob(
            job_id=str(uuid4()),
            title=title.strip()[:MAX_TITLE_CHARS],
            task=task.strip()[:MAX_TASK_CHARS],
            repo=repo,
            adapter_sha256=adapter_snapshot(Path(repo))[0],
            acceptance=acc,
            test_paths=tests,
            language=str(language or "").strip()[:32],
            role=normalized_role,
            job_class=resolved_class[:32],
            promotion_evidence=promotion_evidence,
            apprentice_identity=(
                str(apprentice_identity).strip()[:128]
                if apprentice_identity is not None
                else self._apprentice_identity.strip()[:128]
            ),
            apprentice_scaffold=apprentice_scaffold,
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
            scope=scope_text,  # type: ignore[arg-type]
            acceptance_ids=ids,
            contract_sha256=contract,
            parent_job_id=str(parent_job_id or "")[:64],
            depends_on=tuple(str(d).strip() for d in depends_on if str(d).strip())[:16],
            step_index=max(-1, int(step_index)),
            container=bool(container),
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
        scope: Literal["docs", "code"] | None = None,
        acceptance_ids: tuple[str, ...] | list[str] = (),
        contract_sha256: str = "",
        feature: str = "",
        spec_required: bool | None = None,
        apprentice_identity: str | None = None,
        apprentice_scaffold: bool = False,
        role: str = "striker",
        job_class: str = "",
        base_ref: str = "",
        route: str = "standard",
        tool_budget: int = 40,
        parent_job_id: str = "",
        depends_on: Sequence[str] = (),
        step_index: int = -1,
        container: bool = False,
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
        # Choke-point validation: contract-critical fields overflow-raise
        # (no silent truncation), aligned with submit().
        normalized_contract = _strict_contract_sha256(contract_sha256)
        normalized_test_paths, normalized_ids = _strict_contract_fields(test_paths, acceptance_ids)
        normalized_feature = str(feature or "").strip()[:64]
        if spec_required is True and not normalized_feature:
            # Missing identity can never bypass qualification: refusing beats
            # silently skipping the spec gate.
            raise ValueError(
                "a spec-required submission needs a feature identity; "
                "omitting it would silently skip the spec gate"
            )
        with self._transaction():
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
            if scope is not None and scope not in ("docs", "code"):
                raise ValueError("scope must be 'docs' or 'code'.")
            normalized_base_ref = str(base_ref or "").strip()
            if (
                normalized_base_ref
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,120}", normalized_base_ref) is None
            ):
                raise ValueError(f"invalid base ref: {normalized_base_ref!r}")
            effective_scope = scope or derive_intake_scope(
                title,
                task,
                test_paths=normalized_test_paths,
                acceptance_ids=normalized_ids,
                contract_sha256=normalized_contract,
            )
            if apprentice_scaffold and (effective_scope != "code" or not normalized_test_paths):
                raise ValueError(
                    "an Apprentice scaffold needs explicit code scope, trivial route, and tests."
                )
            effective_role = (
                "apprentice" if apprentice_scaffold else normalize_forge_role(str(role))
            )
            now = _now()
            job = ForgeJob(
                job_id=str(uuid4()),
                title=title.strip()[:MAX_TITLE_CHARS],
                task=task.strip()[:MAX_TASK_CHARS],
                repo=repo,
                adapter_sha256=adapter_snapshot(Path(repo))[0],
                acceptance=tuple(str(a) for a in acceptance)[:MAX_ACCEPTANCE],
                test_paths=normalized_test_paths,
                language=str(language or "").strip()[:32],
                base_ref=normalized_base_ref,
                scope=effective_scope,
                acceptance_ids=normalized_ids,
                contract_sha256=normalized_contract,
                parent_job_id=str(parent_job_id or "")[:64],
                depends_on=tuple(str(d).strip() for d in depends_on if str(d).strip())[:16],
                step_index=max(-1, int(step_index)),
                container=bool(container),
                tool_budget=max(1, min(200, int(tool_budget))),
                feature=normalized_feature,
                spec_required=(
                    bool(spec_required) if spec_required is not None else bool(normalized_feature)
                ),
                state=JobState.QUEUED,
                created_at=now,
                updated_at=now,
                role=effective_role,
                route="trivial" if apprentice_scaffold else str(route or "standard")[:32],
                job_class="trivial"
                if apprentice_scaffold
                else str(job_class or "").strip().lower()[:32],
                apprentice_identity=(
                    str(apprentice_identity).strip()[:128]
                    if apprentice_identity is not None
                    else self._apprentice_identity.strip()[:128]
                ),
                apprentice_scaffold=apprentice_scaffold,
            )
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
            self._conn.execute(
                "INSERT INTO forge_request_keys (request_key, job_id, fingerprint)"
                " VALUES (?, ?, ?)",
                (request_key, job.job_id, fingerprint),
            )
        self._event(job, "job_submitted", "", JobState.QUEUED.value, "")
        self._notify(job, "job_submitted", "", JobState.QUEUED.value, "")
        logger.info("blacksmith.job_submitted", job_id=job.job_id, title=job.title)
        return job, False

    def submit_linear_split(
        self,
        *,
        title: str,
        repo: str,
        steps: Sequence[LinearStep | dict[str, Any]],
        parent_task: str = "",
    ) -> tuple[ForgeJob, tuple[ForgeJob, ...]]:
        """FA-6: spawn <=4 single-role children chained by dependency.

        The parent is a container job: ``dispatch_next`` never claims it.
        Each child is created only via :meth:`submit_once` with request key
        ``"{parent}:{step}:{role}"`` and depends on the previous child's
        job id, so dispatch is sequential and the children share the parent
        branch one at a time (no concurrent worktree divergence claim).
        ``_validate_assignment`` refusals (e.g. a missing worker grant)
        block that step without invoking any worker; successors then block
        on the failed dependency instead of dispatching. When every child
        is terminal the parent is forced PASSED (all success) or FAILED.
        """
        normalized: list[LinearStep] = []
        for step in steps:
            if isinstance(step, LinearStep):
                normalized.append(step)
            elif isinstance(step, dict):
                allowed = {
                    "title",
                    "task",
                    "role",
                    "job_class",
                    "acceptance",
                    "test_paths",
                    "scope",
                }
                unknown = set(step) - allowed
                if unknown:
                    raise ValueError(f"unknown linear step fields: {sorted(unknown)}")
                normalized.append(LinearStep(**step))
            else:
                raise TypeError("linear steps must be LinearStep or dict")
        if not 1 <= len(normalized) <= MAX_LINEAR_STEPS:
            raise ValueError(
                f"linear split needs 1..{MAX_LINEAR_STEPS} steps, got {len(normalized)}"
            )
        parent = self.submit(
            title,
            str(parent_task or title),
            repo,
            role=normalized[0].role,
            scope="docs",
            container=True,
        )
        children: list[ForgeJob] = []
        previous_id = ""
        for index, step in enumerate(normalized):
            role = normalize_forge_role(str(step.role or "apprentice"))
            child, _created = self.submit_once(
                request_key=f"{parent.job_id}:{index}:{role}",
                fingerprint=f"linear:{index}:{role}"[:128],
                title=step.title,
                task=step.task,
                repo=repo,
                acceptance=tuple(step.acceptance),
                test_paths=tuple(step.test_paths),
                scope=step.scope if step.scope in ("docs", "code") else None,  # type: ignore[arg-type]
                role=role,
                job_class=step.job_class,
                parent_job_id=parent.job_id,
                depends_on=(previous_id,) if previous_id else (),
                step_index=index,
            )
            children.append(child)
            previous_id = child.job_id
        logger.info(
            "blacksmith.linear_split_submitted",
            parent_job_id=parent.job_id,
            children=len(children),
        )
        return parent, tuple(children)

    def _aggregate_linear_parent(self, parent_id: str) -> ForgeJob | None:
        """Force a container parent from its children once all are terminal.

        Success is PASSED/AWAITING_HUMAN; terminal failure is BLOCKED,
        UNCERTAIN, or FAILED with the attempt budget spent. A retryable
        FAILED child keeps the parent open.
        """
        try:
            parent = self.get(parent_id)
        except KeyError:
            return None
        if not parent.container or parent.state in (JobState.PASSED, JobState.FAILED):
            return parent if parent.container else None
        rows = self._conn.execute("SELECT document FROM forge_jobs").fetchall()
        children = [
            job
            for row in rows
            if (job := ForgeJob.model_validate_json(row[0])).parent_job_id == parent_id
        ]
        if not children:
            return None
        success = (JobState.PASSED, JobState.AWAITING_HUMAN)

        def _terminal_failure(job: ForgeJob) -> bool:
            return job.state in (JobState.BLOCKED, JobState.UNCERTAIN) or (
                job.state is JobState.FAILED and job.attempts >= self._max_attempts
            )

        if any(job.state not in success and not _terminal_failure(job) for job in children):
            return None
        children.sort(key=lambda c: c.step_index)
        detail = "linear children: " + ", ".join(
            f"{c.step_index}:{c.state.value}" for c in children
        )
        target = (
            JobState.PASSED if all(job.state in success for job in children) else JobState.FAILED
        )
        return self._transition(
            parent.model_copy(
                update={
                    "failure_detail": "" if target is JobState.PASSED else detail[:MAX_DETAIL_CHARS]
                }
            ),
            target,
            "linear_parent_aggregated",
            detail[:MAX_DETAIL_CHARS],
        )

    def ingest_backlog(
        self,
        prd_text: str,
        repo: str,
        *,
        test_paths: tuple[str, ...] | list[str] = (),
        scope: str | None = None,
        acceptance_ids: tuple[str, ...] | list[str] = (),
        contract_sha256: str = "",
    ) -> tuple[ForgeJob, ...]:
        """Slice a PRD into bounded backlog items and queue one job per item.

        An explicit scope is carried through; otherwise each item's scope is
        derived at submit so code items without an approved contract still
        block at dispatch.
        """
        report = slice_prd(prd_text)
        self.backlog.save(report)
        jobs: list[ForgeJob] = []
        for item in report.items:
            task = item.body or item.title
            jobs.append(
                self.submit(
                    item.title,
                    task,
                    repo,
                    test_paths=test_paths,
                    scope=scope,
                    acceptance_ids=acceptance_ids,
                    contract_sha256=contract_sha256,
                )
            )
        logger.info("blacksmith.backlog_ingested", report_id=report.report_id, jobs=len(jobs))
        return tuple(jobs)

    def get(self, job_id: str) -> ForgeJob:
        row = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown job {job_id!r}.")
        return ForgeJob.model_validate_json(row[0])

    def _peek_next(self) -> ForgeJob | None:
        """Cheapest-first read of the next eligible job (not a claim)."""
        row = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ?"
            " OR (state = ? AND attempts < ?)"
            " ORDER BY created_at, rowid LIMIT 1",
            (JobState.QUEUED.value, JobState.FAILED.value, self._max_attempts),
        ).fetchone()
        return ForgeJob.model_validate_json(row[0]) if row is not None else None

    def _dependency_state(self, job_id: str) -> str:
        """``success`` | ``failed`` | ``pending`` | ``missing`` for one dependency."""
        row = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return "missing"
        dep = ForgeJob.model_validate_json(row[0])
        if dep.state in (JobState.PASSED, JobState.AWAITING_HUMAN):
            return "success"
        if dep.state in (JobState.BLOCKED, JobState.UNCERTAIN) or (
            dep.state is JobState.FAILED and dep.attempts >= self._max_attempts
        ):
            return "failed"
        return "pending"

    def _select_dispatchable(self) -> tuple[ForgeJob | None, ForgeJob | None]:
        """First QUEUED/retryable job whose dependencies are all met.

        Bounded scan over up to ``DISPATCH_SCAN_LIMIT`` candidates in queue
        order: container jobs are invisible, jobs with unmet (but live)
        dependencies are skipped without head-of-line blocking, and jobs
        whose dependency terminally failed/missing are transitioned to
        BLOCKED (``dependency_blocked``) without any worker invocation —
        the first such job is returned as the fallback outcome when no
        eligible job exists. ``_peek_next`` stays the cheap read; this is
        the selection ``dispatch_next`` actually claims from.
        """
        rows = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ?"
            " OR (state = ? AND attempts < ?)"
            " ORDER BY created_at, rowid LIMIT ?",
            (
                JobState.QUEUED.value,
                JobState.FAILED.value,
                self._max_attempts,
                DISPATCH_SCAN_LIMIT,
            ),
        ).fetchall()
        blocked_fallback: ForgeJob | None = None
        for row in rows:
            job = ForgeJob.model_validate_json(row[0])
            # The state column is authoritative for eligibility (documents
            # can lag it); re-check against the column value we selected.
            if job.container:
                continue
            if job.state is JobState.FAILED:
                action = classify_failure(
                    failure_detail=job.failure_detail, gate=job.gate, state=job.state.value
                )
                if action not in ("retry", "repair"):
                    # Classified before any retry: unknown effects become
                    # UNCERTAIN, everything else blocks for a human.
                    target = JobState.UNCERTAIN if action == "uncertain" else JobState.BLOCKED
                    detail = (
                        f"{job.failure_detail} | classified={action}"
                        if job.failure_detail
                        else f"classified={action}"
                    )[:MAX_DETAIL_CHARS]
                    updated = self._transition(
                        job.model_copy(update={"failure_detail": detail}),
                        target,
                        "job_failure_classified",
                        detail,
                    )
                    if updated is not None and blocked_fallback is None:
                        blocked_fallback = updated
                    continue
            if not job.depends_on:
                return job, blocked_fallback
            outcomes = [(dep, self._dependency_state(dep)) for dep in job.depends_on]
            if all(state == "success" for _dep, state in outcomes):
                return job, blocked_fallback
            failed = [(dep, state) for dep, state in outcomes if state in ("failed", "missing")]
            if failed:
                detail = (
                    "dependency_blocked: " + ", ".join(f"{dep}={state}" for dep, state in failed)
                )[:MAX_DETAIL_CHARS]
                updated = self._transition(
                    job.model_copy(update={"failure_detail": detail}),
                    JobState.BLOCKED,
                    "dependency_blocked",
                    detail,
                )
                if updated is not None and blocked_fallback is None:
                    blocked_fallback = updated
                continue
            # Live-unmet dependency: skip this candidate, keep scanning.
        return None, blocked_fallback

    def _claim_job(self, candidate: ForgeJob) -> ForgeJob | None:
        """Atomically claim ``candidate`` under a short BEGIN IMMEDIATE.

        The compare-and-set on state + attempts + lease_gen is the authority:
        a second controller that read the same row cannot win the same claim.
        The transaction holds only this UPDATE and its event row — never the
        worker. Returns None when another controller won the race.
        """
        claimable = candidate.state is JobState.QUEUED or (
            candidate.state is JobState.FAILED and candidate.attempts < self._max_attempts
        )
        if not claimable:
            return None
        if candidate.state is JobState.FAILED and classify_failure(
            failure_detail=candidate.failure_detail,
            gate=candidate.gate,
            state=candidate.state.value,
        ) not in ("retry", "repair"):
            # Defense in depth: a candidate read before another controller
            # classified it is never claimed.
            return None
        now = _now()
        claimed = candidate.model_copy(
            update={
                "state": JobState.DISPATCHED,
                "attempts": candidate.attempts + 1,
                "parent_attempt": candidate.attempts,
                "lease_gen": candidate.lease_gen + 1,
                "lease_owner": self._worker_id,
                "heartbeat_at": now,
                "updated_at": now,
            }
        )
        detail = f"attempt {claimed.attempts}"
        fenced = False
        with self._transaction() as conn:
            written = conn.execute(
                "UPDATE forge_jobs SET state = ?, attempts = ?, lease_gen = ?, document = ?,"
                " updated_at = ? WHERE job_id = ? AND state = ? AND attempts = ? AND lease_gen = ?",
                (
                    JobState.DISPATCHED.value,
                    claimed.attempts,
                    claimed.lease_gen,
                    claimed.model_dump_json(),
                    now,
                    candidate.job_id,
                    candidate.state.value,
                    candidate.attempts,
                    candidate.lease_gen,
                ),
            )
            if written.rowcount != 1:
                fenced = True
            else:
                conn.execute(
                    "INSERT INTO forge_job_events"
                    " (job_id, event, from_state, to_state, at, detail)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        candidate.job_id,
                        "job_dispatched",
                        candidate.state.value,
                        JobState.DISPATCHED.value,
                        now,
                        detail,
                    ),
                )
        if fenced:
            self._fenced(
                candidate,
                "claim_fenced",
                f"state={candidate.state.value} attempts={candidate.attempts}"
                f" gen={candidate.lease_gen}",
            )
            return None
        self._notify(
            claimed, "job_dispatched", candidate.state.value, JobState.DISPATCHED.value, detail
        )
        return claimed

    def _prepare_repository_map(
        self,
        job: ForgeJob,
        kind: Literal["base", "candidate"],
        *,
        repo_root: str | Path,
        tracked_paths: tuple[str, ...] | list[str] | None = None,
    ) -> tuple[RepositoryMapResult, str]:
        """Attach a bounded map context without changing any gate or verdict.

        The feature is enabled by default and is a no-op only when explicitly
        disabled. Every failure returns an empty context and an honest status;
        it never enters the job lifecycle.
        """
        disabled = RepositoryMapResult(kind=kind, status="unavailable", reason="disabled")
        try:
            config = load_config()
            if not config.enabled:
                return disabled, ""
            workspace_id = FORGE_WORKSPACE_ID
            repo_id = repo_id_for(job.repo)
            paths = (
                tuple(tracked_paths) if tracked_paths is not None else tracked_paths_for(repo_root)
            )
            with RepositoryMapStore(*store_paths(self._db_path)) as store:
                service = RepositoryMapJobs(store)
                if kind == "base":
                    result = service.request_base(
                        job.job_id,
                        job.attempts,
                        job.lease_gen,
                        workspace_id,
                        repo_id,
                        repo_root,
                        paths,
                        config,
                        scratch_root_for(self._db_path),
                    )
                else:
                    result = service.request_candidate(
                        job.job_id,
                        job.attempts,
                        job.lease_gen,
                        workspace_id,
                        repo_id,
                        repo_root,
                        paths,
                        config,
                        scratch_root_for(self._db_path),
                    )
                context = (
                    service.summary(
                        workspace_id,
                        repo_id,
                        job.job_id,
                        job.attempts,
                        job.lease_gen,
                        kind=kind,
                        config=config,
                        query=f"{job.title} {job.task}",
                    )
                    if result.status == "ready"
                    else ""
                )
                if result.status == "ready":
                    reference = f"repository-map:{kind}:{result.snapshot_id}"
                    if result.graph_digest:
                        reference += f":{result.graph_digest[:16]}"
                    # Existing evidence path, explicitly not a gate result.
                    self.evidence.save(
                        EvidenceReport(
                            report_id=map_evidence_report_id(job.job_id, job.attempts, kind),
                            created_at=datetime.now(UTC),
                            root="repository-map",
                            gate="PASS",
                            note=(
                                "Repository map preparation only; not a test, security, review,"
                                " or release gate result."
                            ),
                            caveats=(
                                "repository_map_preparation",
                                "not_a_gate_result",
                                reference,
                            ),
                        )
                    )
                if not context:
                    detail = f"{kind}: status={result.status}"
                    self._event(
                        job,
                        "repository_map_context_absent",
                        job.state.value,
                        job.state.value,
                        detail,
                    )
                    self._notify(
                        job,
                        "repository_map_context_absent",
                        job.state.value,
                        job.state.value,
                        detail,
                    )
                return result, context
        except Exception as exc:  # noqa: BLE001 - map preparation never blocks dispatch
            logger.warning(
                "blacksmith.repository_map_hook_failed",
                kind=kind,
                error=type(exc).__name__,
            )
            return disabled, ""

    def _validate_assignment(self, job: ForgeJob) -> Any:
        """Assignment-policy decision for a job (pure; safe pre- or post-claim)."""
        available, worker_reason = self._worker_available(job)
        # FA-5 gate flip: apprentice+standard+code is ALWAYS promotion-gated
        # (fail-closed when identity is missing or the ledger is absent).
        # The per-job identity stamped at submit wins over the ops identity.
        # Docs/trivial/striker work is never ledger-gated.
        promotion_required = bool(
            job.role == "apprentice" and job.job_class == "standard" and job.scope == "code"
        )
        effective_identity = job.apprentice_identity or self._apprentice_identity
        return validate_forge_assignment(
            role=job.role,
            runner_kind=(
                RUNNER_INTERNAL
                if job.role == "apprentice" or job.apprentice_scaffold
                else self._runner_kind
            ),
            worker_available=available,
            worker_reason=worker_reason,
            job_class=job.job_class,
            promotion_evidence=job.promotion_evidence,
            tool_budget=job.tool_budget,
            promotion_required=promotion_required,
            promotion_ledger=self._promotion_ledger,
            apprentice_identity=effective_identity,
            promotion_rung=required_promotion_rung(job_class=job.job_class, scope=job.scope),
        )

    def dispatch_next(self) -> ForgeJob | None:
        job, dependency_blocked = self._select_dispatchable()
        if job is None:
            return dependency_blocked
        return self._dispatch_job(job)

    def dispatch_submitted(self, job_id: str) -> ForgeJob:
        """Claim only this standalone job. Replays observe the ledger, never retry."""
        job = self.get(job_id)
        if job.container or job.depends_on or job.parent_job_id:
            raise ValueError("dependent jobs require the queue scheduler")
        if job.state is JobState.QUEUED:
            self._dispatch_job(job)
        elif job.state is JobState.DISPATCHED:
            # The linked worker may have died since this controller opened.
            self._retire_stale(job, datetime.now(UTC))
        # Another consumer may have won the claim or advanced the lease.
        return self.get(job_id)

    def _dispatch_job(self, job: ForgeJob) -> ForgeJob | None:
        # Policy refusal surfaces before the contract gate: a job the
        # assignment policy would refuse outright (wrong runner, risky
        # apprentice class, unpromoted rung) should say so, not hide behind
        # a missing-contract message it could never satisfy usefully. This
        # pre-claim check is advisory only — the post-claim validation below
        # remains authoritative under the role-swap fence.
        pre_decision = self._validate_assignment(job)
        if not pre_decision.admitted:
            detail = f"{pre_decision.code}: {pre_decision.reason}"[:MAX_DETAIL_CHARS]
            logger.warning("blacksmith.assignment_refused", job_id=job.job_id, reason=detail)
            return self._transition(
                job.model_copy(update={"failure_detail": detail}),
                JobState.BLOCKED,
                "assignment_refused",
                detail,
            )
        if job.scope == "code" and not job.contract_sha256:
            detail = "code-scope job requires an approved contract_sha256 before dispatch"
            return self._transition(
                job.model_copy(update={"failure_detail": detail}),
                JobState.BLOCKED,
                "contract_gate_blocked",
                detail,
            )
        if job.spec_required:
            try:
                from agency.forge.holdout import run_holdout
                from agency.forge.spec_gate import check_spec_gate, holdout_scenarios

                bundle = check_spec_gate(Path(job.repo), job.feature)
            except ValueError as exc:
                return self._transition(
                    job, JobState.BLOCKED, "spec_gate_blocked", str(exc)[:MAX_DETAIL_CHARS]
                )
            if not bundle.complete:
                detail = f"spec gate failed: {', '.join(bundle.reasons)}"[:MAX_DETAIL_CHARS]
                return self._transition(
                    job.model_copy(update={"failure_detail": detail}),
                    JobState.BLOCKED,
                    "spec_gate_blocked",
                    detail,
                )
            scenarios = holdout_scenarios(bundle, repo=Path(job.repo))
            holdout_report = run_holdout(Path(job.repo), scenarios)
            holdout_detail = f"gate {holdout_report.gate}; report {holdout_report.report_id}"
            self._notify(job, "spec_holdout", job.state.value, job.state.value, holdout_detail)
            if holdout_report.gate != "PASS":
                detail = f"spec gate holdout {holdout_detail}"[:MAX_DETAIL_CHARS]
                return self._transition(
                    job.model_copy(update={"failure_detail": detail}),
                    JobState.BLOCKED,
                    "spec_holdout_blocked",
                    detail,
                )
        # FGA-3: verify adapter is approved before dispatch
        # (gaps.md #22.1 — managed-build identification from trusted queue state).
        if job.scope == "code":
            root = Path(job.repo)
            try:
                approved_adapter(root, job.adapter_sha256, job.route)
            except (OSError, ValueError, RuntimeError):
                detail = (
                    f"code-scope job requires an approved adapter; "
                    f"repo {root} is not a trusted/adapted build"
                )
                return self._transition(
                    job.model_copy(update={"failure_detail": detail}),
                    JobState.BLOCKED,
                    "adapter_gate_blocked",
                    detail,
                )
        claimed = self._claim_job(job)
        if claimed is None:
            return None
        job = claimed
        # Role-swap fence: the claim wrote the approved role into the claimed
        # document. Re-read it before any work so a post-claim mutation cannot
        # swap the worker behind the manager's back.
        stored = self.get(job.job_id)
        if stored is None or stored.role != job.role or stored.lease_gen != job.lease_gen:
            detail = (
                f"role_swap: claimed role={job.role!r} gen={job.lease_gen}, "
                f"stored role={getattr(stored, 'role', 'MISSING')!r}"
            )
            self._fenced(job, "role_swap_refused", detail)
            # Use the original claim for the CAS so a newer lease stays untouched.
            blocked = self._transition(
                job.model_copy(update={"failure_detail": detail[:MAX_DETAIL_CHARS]}),
                JobState.BLOCKED,
                "role_swap_blocked",
                detail,
            )
            return blocked
        # Validate the worker, its runner binding and its capability policy
        # BEFORE rendering a work order or launching any runner. Denials are
        # zero-operation: no worktree, no CLI, no ledger write beyond BLOCKED.
        decision = self._validate_assignment(job)
        if not decision.admitted:
            detail = f"{decision.code}: {decision.reason}"[:MAX_DETAIL_CHARS]
            logger.warning("blacksmith.assignment_refused", job_id=job.job_id, reason=detail)
            return self._transition(
                job.model_copy(update={"failure_detail": detail}),
                JobState.BLOCKED,
                "assignment_refused",
                detail,
            )
        try:
            adapter = approved_adapter(Path(job.repo), job.adapter_sha256, job.route)
            if adapter and job.verify_command and job.verify_command != adapter.test_command:
                raise ValueError("verification command differs from policy")
        except (OSError, ValueError, RuntimeError):
            detail = "Adapter missing, invalid, changed or not approved for this repository"
            return self._transition(
                job.model_copy(update={"failure_detail": detail}),
                JobState.BLOCKED,
                "adapter_gate_blocked",
                detail,
            )
        effective_budget = decision.effective_tool_budget
        # Base map hook: after the claim, before any work order is rendered.
        map_context = self._prepare_repository_map(job, "base", repo_root=job.repo)[1]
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
            scope=job.scope,
            acceptance_ids=job.acceptance_ids,
            contract_sha256=job.contract_sha256,
            adapter_sha256=job.adapter_sha256,
            test_command=adapter.test_command if adapter and adapter.test_command else "",
            job_class=job.job_class,
            tool_budget=effective_budget,
            promotion_evidence=job.promotion_evidence,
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
        runner_kwargs["tool_budget"] = effective_budget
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
        # SG-3/SG-5 ledger for this dispatch: starts at the job's effective
        # count (structured field, legacy marker fallback) and is persisted
        # back through record_verdict / the crash transition below.
        strikes_used = _effective_strike_count(job)
        try:
            # forge run workers refresh the lease while the runner is alive;
            # the refresher stops before any verdict/cost write on this conn.
            with _LeaseHeartbeat(
                self,
                job.job_id,
                self._heartbeat_interval_s,
                self._worker_id,
                job.lease_gen,
                attempt=job.attempts,
            ):
                branch = f"blacksmith-{job.job_id[:8]}-a{job.attempts}"
                # Worker preference (owner decision):
                # - role=striker  -> striker-only (apprentice never runs)
                # - role=apprentice -> apprentice first; fail over to the
                #   striker runner ONLY on infrastructure failure, provider
                #   error, or empty change set -- a genuine verdict is final.
                strike_kwargs = dict(runner_kwargs)
                strike_kwargs["role"] = "striker"
                if job.model:
                    strike_kwargs["model"] = job.model

                def _strike(extra_prompt: str = "") -> ExternalAgentReport:
                    task_text = render_work_order(order, map_context=map_context)
                    if extra_prompt:
                        task_text = f"{task_text}\n\n{extra_prompt}"
                    return self._runner(
                        job.repo,
                        list(self._command),
                        task_text,
                        branch=branch,
                        worktree_root=self._worktree_root,
                        base_ref=job.base_ref or "HEAD",
                        run_tests_flag=bool(job.test_paths),
                        test_paths=list(job.test_paths) or None,
                        **strike_kwargs,
                    )

                def _apprentice(scaffold: bool) -> ExternalAgentReport:
                    if scaffold:
                        from agency.forge.apprentice import run_apprentice

                        return run_apprentice(
                            job.repo,
                            [],
                            job.task,
                            branch=branch,
                            worktree_root=self._worktree_root,
                            base_ref=job.base_ref or "HEAD",
                            run_tests_flag=True,
                            test_paths=list(job.test_paths),
                            language=job.language,
                            acceptance=job.acceptance,
                            checkpoint_store=self.checkpoints,
                            job_id=job.job_id,
                            contract_sha256=job.contract_sha256,
                            attempt_no=job.attempts,
                            lease_gen=job.lease_gen,
                            tool_budget=effective_budget,
                        )
                    from agency.forge.apprentice import run_apprentice_edit

                    return run_apprentice_edit(
                        job.repo,
                        [],
                        job.task,
                        branch=branch,
                        worktree_root=self._worktree_root,
                        base_ref=job.base_ref or "HEAD",
                        run_tests_flag=bool(job.test_paths),
                        test_paths=list(job.test_paths) or None,
                        language=job.language,
                        acceptance=job.acceptance,
                        failure_tail=job.failure_detail if job.attempts > 1 else "",
                        checkpoint_store=self.checkpoints,
                        job_id=job.job_id,
                        contract_sha256=job.contract_sha256,
                        attempt_no=job.attempts,
                        lease_gen=job.lease_gen,
                        tool_budget=effective_budget,
                    )

                def _strike_fallback(reason: str, detail: str) -> ExternalAgentReport:
                    """Bounded striker fallback after an apprentice failure.

                    SG-3/SG-5: an empty-change FAIL (striker explored, 0 edits)
                    earns ONE additional striker call with the sticky
                    edit-now prompt, capped at ``MAX_STRIKES`` total strikes
                    per job (structured ``strike_count``; the legacy marker
                    rides on FAIL reports/exceptions for old rows). Genuine
                    verdicts (changed>0 FAIL) and striker exceptions are
                    final. AssignmentRefused propagates untouched.
                    """
                    nonlocal strikes_used
                    logger.warning(
                        "blacksmith.apprentice_fallback",
                        job_id=job.job_id,
                        reason=reason,
                        detail=detail[:200],
                    )
                    try:
                        strike_report = _strike()
                    except AssignmentRefused:
                        raise
                    except Exception as strike_exc:  # keep both failures
                        strikes_used += 1
                        raise RuntimeError(
                            "apprentice_fallback: "
                            f"{detail} | striker_exception: "
                            f"{type(strike_exc).__name__}: {strike_exc}"
                        ) from strike_exc
                    strikes_used += 1
                    strikes: list[ExternalAgentReport] = [strike_report]
                    if (
                        strike_report.gate != "PASS"
                        and not strike_report.changed_paths
                        and strikes_used < MAX_STRIKES
                    ):
                        logger.warning(
                            "blacksmith.empty_strike_retry",
                            job_id=job.job_id,
                            strike=strikes_used + 1,
                            detail=(strike_report.failure_detail or "")[:200],
                        )
                        try:
                            retry_report = _strike(_EDIT_NOW_PROMPT)
                        except AssignmentRefused:
                            raise
                        except Exception as strike_exc:  # keep both failures
                            strikes_used += 1
                            raise RuntimeError(
                                "apprentice_fallback: "
                                f"{detail} | {(strike_report.failure_detail or '')[:300]}"
                                f" | striker_exception: "
                                f"{type(strike_exc).__name__}: {strike_exc}"
                            ) from strike_exc
                        strikes_used += 1
                        strikes.append(retry_report)
                        strike_report = retry_report
                    if len(strikes) > 1:
                        # The trace records both strikes (phase names ride
                        # through trace_from_report); durations unreported.
                        strike_report = strike_report.model_copy(
                            update={
                                "phases": (
                                    *strike_report.phases,
                                    *(
                                        PhaseTiming(name=f"striker_strike_{index}", duration_s=0.0)
                                        for index in range(1, len(strikes) + 1)
                                    ),
                                ),
                                "caveats": (
                                    *strike_report.caveats,
                                    f"apprentice_fallback_strikes={len(strikes)}",
                                ),
                            }
                        )
                    if strike_report.gate != "PASS":
                        parts = [detail[:300]] if detail else []
                        parts.extend((s.failure_detail or "")[:400] for s in strikes)
                        strike_report = strike_report.model_copy(
                            update={
                                "failure_detail": "apprentice_fallback: "
                                + " | ".join(part for part in parts if part)
                            }
                        )
                    return strike_report

                report: ExternalAgentReport | None = None
                if job.role == "striker" and not job.apprentice_scaffold:
                    report = _strike()
                else:
                    # Bounded strike budget (SG-3/SG-5): at most MAX_STRIKES
                    # striker calls per job, counted structurally with the
                    # legacy substring as fallback. Once spent, identical
                    # infrastructure failures block instead of burning attempts.
                    strike_spent = _effective_strike_count(job) >= MAX_STRIKES
                    apprentice_detail = ""
                    apprentice_exc: Exception | None = None
                    try:
                        report = _apprentice(job.apprentice_scaffold)
                        if job.apprentice_scaffold and report.gate != "PASS":
                            # Scaffold parity: the fixed file-plan lane failed
                            # (typically one file returned unparsable). Give the
                            # bounded-edit lane ONE shot with the same task before
                            # spending the striker fallback — the edit lane's file
                            # phase uses a different contract shape entirely.
                            logger.warning(
                                "blacksmith.scaffold_edit_retry",
                                job_id=job.job_id,
                                detail=report.failure_detail[:200],
                            )
                            retry_report = _apprentice(False)
                            if retry_report.gate == "PASS" or retry_report.changed_paths:
                                report = retry_report
                    except AssignmentRefused:
                        raise
                    except Exception as exc:  # noqa: BLE001 - lane crash fails over below
                        apprentice_exc = exc
                        apprentice_detail = f"apprentice_exception: {type(exc).__name__}: {exc}"
                        if report is not None and report.gate != "PASS" and report.failure_detail:
                            apprentice_detail = f"{report.failure_detail} | {apprentice_detail}"
                        report = None
                    if apprentice_detail:
                        # The internal lane raised (infra-class): settle it,
                        # then spend the one bounded striker fallback.
                        if strike_spent:
                            raise RuntimeError(
                                f"apprentice_fallback: {apprentice_detail}"
                            ) from apprentice_exc
                        report = _strike_fallback(reason="exception", detail=apprentice_detail)
                    elif report is not None and report.gate != "PASS":
                        from agency.forge.fleet import is_infrastructure_failure

                        if (
                            is_infrastructure_failure(report) or not report.changed_paths
                        ) and not strike_spent:
                            report = _strike_fallback(
                                reason="infra"
                                if is_infrastructure_failure(report)
                                else "no-changes",
                                detail=report.failure_detail,
                            )
                assert report is not None
        except Exception as exc:  # noqa: BLE001 - a worker crash must fail the job honestly
            if isinstance(exc, AssignmentRefused):
                # Denied stays denied: no striker fallback, job blocks.
                detail = str(exc)[:MAX_DETAIL_CHARS]
                return self._transition(
                    job.model_copy(
                        update={
                            "failure_detail": detail,
                            "strike_count": max(_effective_strike_count(job), strikes_used),
                        }
                    ),
                    JobState.BLOCKED,
                    "assignment_refused",
                    detail,
                )
            detail = f"worker_exception: {type(exc).__name__}: {exc}"[:MAX_DETAIL_CHARS]
            failed = self._transition(
                job.model_copy(
                    update={
                        "failure_detail": detail,
                        "strike_count": max(_effective_strike_count(job), strikes_used),
                    }
                ),
                JobState.FAILED,
                "job_failed",
                detail,
            )
            if failed is None:
                return None
            return self._maybe_block(failed)
        # Candidate map hook: the report froze the candidate; index exactly that
        # file set while the worktree still exists. Never changes the verdict.
        self._prepare_repository_map(
            job,
            "candidate",
            repo_root=report.worktree_path,
            tracked_paths=report.changed_paths,
        )
        # Dispatch ledger: one entry per attempt. External CLI agents expose no
        # token metering, so cost stays 0.0 — an honest "not metered", never a
        # fabricated bill. The label names the runner that actually produced
        # the report (fleet dispatches may land on any member).
        runner_label = " ".join(report.command[:2]).strip() or self._model or "apprentice"
        run_key = f"{job.job_id[:40]}#a{job.attempts}"[:128]
        record_cost(
            self._costs,
            run_id=run_key,
            model=runner_label[:128],
            attempt=job.attempts,
            status=(
                "success"
                if report.gate == "PASS"
                else ("timeout" if report.exit_code == 124 else "failed")
            ),
            idempotency_key=run_key,
        )
        return self.record_verdict(
            job.job_id,
            report,
            lease_gen=job.lease_gen,
            attempt=job.attempts,
            owner=job.lease_owner,
            strike_count=strikes_used,
        )

    def record_verdict(
        self,
        job_id: str,
        report: ExternalAgentReport,
        *,
        lease_gen: int | None = None,
        attempt: int | None = None,
        owner: str | None = None,
        strike_count: int | None = None,
    ) -> ForgeJob | None:
        """Record a worker verdict, refusing results from a superseded lease.

        ``lease_gen``/``attempt``/``owner`` are the tokens the worker held at
        claim. When supplied, a late result from an expired and re-dispatched
        lease cannot overwrite the newer attempt. Legacy single-process callers
        that omit them keep the historical behaviour. ``strike_count`` is the
        SG-3/SG-5 structured fallback ledger; it merges by max with the stored
        count (and the legacy substring marker) so it can never regress.
        """
        job = self.get(job_id)
        fenced = False
        if lease_gen is not None and job.lease_gen != lease_gen:
            fenced = True
        if attempt is not None and job.attempts != attempt:
            fenced = True
        if owner and job.lease_owner != owner:
            fenced = True
        # A verdict is only ever valid for a live dispatched attempt: a
        # terminal or crash-recovered row never accepts one, even from a
        # legacy caller that presents no fencing tokens.
        if job.state is not JobState.DISPATCHED:
            fenced = True
        if fenced:
            self._fenced(
                job,
                "result_fenced",
                f"result generation {lease_gen}/{attempt}/{owner} vs"
                f" {job.lease_gen}/{job.attempts}/{job.lease_owner} state={job.state.value}",
            )
            return None
        # Bind the result to the accepted contract, not just to the report.
        digest = hashlib.sha256(
            (
                report.model_dump_json()
                + "|"
                + job.scope
                + "|"
                + ",".join(job.acceptance_ids)
                + "|"
                + job.contract_sha256
            ).encode("utf-8")
        ).hexdigest()
        base = {
            "report_id": report.report_id,
            "gate": str(report.gate),
            "changed_paths": tuple(report.changed_paths),
            "artifact_sha256": digest,
            "trace": trace_from_report(report, job_id=job_id),
            "strike_count": max(_effective_strike_count(job), int(strike_count or 0)),
        }
        if report.isolation_violations:
            detail = "isolation violations: " + ", ".join(report.isolation_violations)
            failed = self._transition(
                job.model_copy(update={**base, "failure_detail": detail[:MAX_DETAIL_CHARS]}),
                JobState.FAILED,
                "job_failed",
                detail[:MAX_DETAIL_CHARS],
            )
            if failed is None:
                return None
            return self._maybe_block(failed)
        if str(report.gate) != "PASS":
            existing = report.failure_detail or f"gate {report.gate}"
            detail = f"{gate_breakdown(report)} | {existing}"
            # Bounded-strike ledger: once the striker fallback has been spent
            # for this job, the marker survives retry overwrites so the next
            # attempt does not strike again (see dispatch fallback budget).
            if (
                "apprentice_fallback" in (job.failure_detail or "")
                and "apprentice_fallback" not in detail
            ):
                detail = f"apprentice_fallback | {detail}"
            citations = _review_citations(report.review)
            if citations:
                detail = f"{detail} | review findings: {citations}"
            detail = detail[:MAX_DETAIL_CHARS]
            failed = self._transition(
                job.model_copy(update={**base, "failure_detail": detail}),
                JobState.FAILED,
                "job_failed",
                detail,
            )
            if failed is None:
                return None
            return self._maybe_block(failed)
        passed = self._transition(
            job.model_copy(update={**base, "failure_detail": ""}),
            JobState.PASSED,
            "job_passed",
            f"report {report.report_id}",
        )
        if passed is None:
            return None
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
                contract_sha256=job.contract_sha256,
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
        return self._transition(
            passed.model_copy(update={"merge_report_id": mq_id}),
            JobState.AWAITING_HUMAN,
            "job_awaiting_human",
            f"merge queue {mq_id}; human approval required",
        )

    def _maybe_block(self, job: ForgeJob) -> ForgeJob | None:
        if job.state is JobState.FAILED and job.attempts >= self._max_attempts:
            detail = _next_human_action(job)
            return self._transition(
                job.model_copy(update={"failure_detail": detail}),
                JobState.BLOCKED,
                "job_blocked",
                detail,
            )
        return job

    def resurrect_blocked(self, *, human_approved: bool = False) -> tuple[ForgeJob, ...]:
        """Re-queue BLOCKED jobs with a fresh budget (audited).

        Self-reliance: a run may spend two full attempt budgets per job before
        giving up, and a blocked job from this same run is worth one more pass
        without human prodding. UNCERTAIN jobs have an unknown external effect
        and are never blindly re-run: they are revived only with an explicit
        human approval (``human_approved=True``), which the event records.
        """
        rows = self._conn.execute(
            "SELECT document FROM forge_jobs WHERE state = ? OR state = ?",
            (JobState.BLOCKED.value, JobState.UNCERTAIN.value),
        ).fetchall()
        revived: list[ForgeJob] = []
        for document in rows:
            job = ForgeJob.model_validate_json(document[0])
            action = classify_failure(
                failure_detail=job.failure_detail, gate=job.gate, state=job.state.value
            )
            if job.state is JobState.UNCERTAIN and not human_approved:
                continue
            requeued = self._transition(
                job.model_copy(update={"attempts": 0}),
                JobState.QUEUED,
                "job_resurrected",
                f"job re-queued with a fresh attempt budget (classified={action}, "
                f"human_approved={human_approved})",
                expected=job,
            )
            if requeued is not None:
                revived.append(requeued)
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
        passed = result.gate == "PASS" and not result.digest_conflict
        job = ForgeJob(
            job_id=str(uuid4()),
            title=f"tool:{name}"[:MAX_TITLE_CHARS],
            task=f"build tool {name}",
            state=JobState.PASSED if passed else JobState.FAILED,
            attempts=1,
            report_id=result.report_id,
            gate=result.gate,
            artifact_sha256=result.sha256,
            failure_detail="" if passed else result.detail[:MAX_DETAIL_CHARS],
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
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO forge_jobs (job_id, state, attempts, lease_gen, document,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    job.job_id,
                    job.state.value,
                    job.attempts,
                    job.lease_gen,
                    job.model_dump_json(),
                    job.created_at,
                    job.updated_at,
                ),
            )

    def _transition(
        self,
        job: ForgeJob,
        to_state: JobState,
        event: str,
        detail: str = "",
        *,
        retire_lease: bool = False,
        expected: ForgeJob | None = None,
    ) -> ForgeJob | None:
        """Compare-and-set state transition; None means a newer write won.

        The guard is attempts + lease_gen (plus the lease owner for a
        DISPATCHED job), never job_id alone: a late verdict cannot overwrite
        the attempt that superseded its lease. The state column is not part
        of this guard because older callers may have written it without
        updating the document; the claim's CAS checks state explicitly.

        ``retire_lease`` advances the generation in the same guarded write:
        recovery ends the lease, so the dead worker's tokens stop matching
        every later write from that worker.

        ``expected`` is the stored row the guard must match when ``job`` is
        deliberately a modified copy (e.g. a resurrection resetting attempts).
        """
        guard = expected or job
        from_state = job.state.value
        expected_owner = guard.lease_owner if guard.state is JobState.DISPATCHED else None
        updated = job.model_copy(
            update={
                "state": to_state,
                "updated_at": _now(),
                **({"lease_gen": job.lease_gen + 1} if retire_lease else {}),
            }
        )
        stored: tuple[object, ...] | None = None
        with self._transaction() as conn:
            # lease_owner lives in the document, so verify it under the same
            # write lock before the guarded UPDATE rather than in a column.
            if expected_owner is not None or retire_lease:
                row = conn.execute(
                    "SELECT document, state FROM forge_jobs WHERE job_id = ?", (job.job_id,)
                ).fetchone()
                current = ForgeJob.model_validate_json(row[0]) if row is not None else None
                if current is None or current.lease_owner != job.lease_owner:
                    stored = ("OWNER", current.lease_owner if current else "MISSING")
                elif retire_lease and (
                    row[1] != JobState.DISPATCHED.value or current.heartbeat_at != job.heartbeat_at
                ):
                    # A renewal or verdict won after the stale snapshot was read.
                    return None
            sql = (
                "UPDATE forge_jobs SET state = ?, attempts = ?, lease_gen = ?, document = ?,"
                " updated_at = ? WHERE job_id = ? AND attempts = ? AND lease_gen = ?"
            )
            params: list[Any] = [
                to_state.value,
                updated.attempts,
                updated.lease_gen,
                updated.model_dump_json(),
                updated.updated_at,
                job.job_id,
                guard.attempts,
                guard.lease_gen,
            ]
            written = conn.execute(sql, params) if stored is None else None
            if written is not None and written.rowcount != 1:
                row = conn.execute(
                    "SELECT state, attempts, lease_gen FROM forge_jobs WHERE job_id = ?",
                    (job.job_id,),
                ).fetchone()
                stored = tuple(row) if row is not None else ("MISSING",)
            if written is not None and written.rowcount == 1:
                conn.execute(
                    "INSERT INTO forge_job_events"
                    " (job_id, event, from_state, to_state, at, detail)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        job.job_id,
                        event,
                        from_state,
                        to_state.value,
                        _now(),
                        detail[:MAX_DETAIL_CHARS],
                    ),
                )
        if stored is not None:
            self._fenced(
                job,
                f"{event}_fenced",
                f"stored={stored} expected=({job.attempts}, {job.lease_gen})",
            )
            return None
        self._notify(updated, event, from_state, to_state.value, detail)
        if updated.parent_job_id:
            self._aggregate_linear_parent(updated.parent_job_id)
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


def make_blacksmith_ops(
    db: str | Path = "forge_jobs.db",
    *,
    runner: Callable[..., ExternalAgentReport] | None = None,
    command: tuple[str, ...] | list[str] | None = None,
    model: str = "",
    ledger_path: str | Path | None = None,
    promotion_ledger: PromotionLedger | None = None,
    apprentice_identity: str | None = None,
    apprentice_rung: str | None = None,
    env: Mapping[str, str] | None = None,
    **kwargs: Any,
) -> BlacksmithOps:
    """Build production ``BlacksmithOps`` wired to the promotion ledger.

    Reads ``AGENCY_PROMOTION_LEDGER`` (default ``promotions.jsonl``),
    ``AGENCY_APPRENTICE_IDENTITY`` and ``AGENCY_APPRENTICE_RUNG`` (default
    A1) from *env* (defaults to ``os.environ``); explicit arguments win.
    Every dispatch-capable construction site (CLI submit/dispatch/run,
    MCP submit/decide, prototype gateway, local runner) goes through here
    so the dispatch gate is never silently opt-in in production.
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    ledger = promotion_ledger
    if ledger is None:
        resolved_path = ledger_path or environ.get("AGENCY_PROMOTION_LEDGER") or "promotions.jsonl"
        ledger = PromotionLedger(resolved_path)
    identity = (
        apprentice_identity
        if apprentice_identity is not None
        else environ.get("AGENCY_APPRENTICE_IDENTITY", "")
    )
    rung = apprentice_rung or environ.get("AGENCY_APPRENTICE_RUNG") or "A1"
    return BlacksmithOps(
        db,
        runner=runner,
        command=command,
        model=model,
        promotion_ledger=ledger,
        apprentice_identity=identity,
        apprentice_rung=rung,
        **kwargs,
    )


def gate_breakdown(report: ExternalAgentReport) -> str:
    """Render the gate verdicts a FAIL detail must never lose.

    Pure rendering only: inspection/security gates, tests/review gates
    (``not_run`` when absent) and caveats, plus a bounded tests output tail
    when tests did not pass. The truncated worker stdout in
    ``report.failure_detail`` alone is not reproducible — this names which
    gate actually failed.
    """
    tests_gate = report.tests.gate if report.tests is not None else "not_run"
    review_gate = report.review.gate if report.review is not None else "not_run"
    breakdown = (
        f"inspection={report.inspection.gate} security={report.security.gate} "
        f"tests={tests_gate} review={review_gate} "
        f"caveats=[{','.join(report.caveats)}]"
    )
    if report.tests is not None and report.tests.gate != "PASS":
        tail = _failure_detail(report.tests.stdout, report.tests.stderr, limit=300)
        if tail:
            breakdown = f"{breakdown} tests_tail: {tail}"
    return breakdown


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
    "LinearStep",
    "gate_breakdown",
    "heartbeat_age_s",
    "lease_state",
    "make_blacksmith_ops",
    "required_promotion_rung",
    "trace_from_report",
]

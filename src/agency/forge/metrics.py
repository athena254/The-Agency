"""Forge metrics: the forge measures itself (metrics-as-product).

Read-only operational picture computed from the BlacksmithOps job database:
state mix, first-pass rate, rework rate, blocked escalations, average
attempts, and the verdict mix. A forge without these numbers is flying
blind; the numbers come from the stores that already exist — no new
instrumentation, no dashboards.

Cost and token usage are summed only from what workers actually reported in
their job traces. Absent usage stays ``None`` (unmetered), never ``0.0``.
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ForgeMetrics(BaseModel):
    """Immutable read-only metrics snapshot over one job database."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_jobs: int = Field(ge=0)
    by_state: dict[str, int] = Field(default_factory=dict)
    passed: int = Field(ge=0)
    first_pass: int = Field(ge=0)
    rework: int = Field(ge=0)
    blocked: int = Field(ge=0)
    first_pass_rate: float = Field(ge=0.0, le=1.0)
    rework_rate: float = Field(ge=0.0, le=1.0)
    avg_attempts: float = Field(ge=0.0)
    verdict_mix: dict[str, int] = Field(default_factory=dict)
    local_seed_jobs: int = Field(ge=0, default=0)
    # None means no worker metered it - never a fabricated zero.
    total_tokens: int | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    cost_metered: bool = False
    # Additive operational counts; every one is defaulted so existing readers
    # (slo_halts, loop_metrics, CLI, MCP, prototype API) keep working.
    #: True when no real (non-seed) job produced a verdict: an empty
    #: denominator is "no evidence", not a perfect score.
    no_evidence: bool = False
    total_attempts: int = Field(default=0, ge=0)
    failed_jobs: int = Field(default=0, ge=0)
    manual_rescues: int = Field(default=0, ge=0)
    unknown_cost_jobs: int = Field(default=0, ge=0)
    missing_reports: int = Field(default=0, ge=0)
    direct_jobs: int = Field(default=0, ge=0)
    queue_jobs: int = Field(default=0, ge=0)
    cohort_unprovable: int = Field(default=0, ge=0)
    caveats: tuple[str, ...] = ()


_SCHEMA_TABLE = "forge_jobs"


def compute_metrics(db_path: str | Path) -> ForgeMetrics:
    """Compute :class:`ForgeMetrics` from a BlacksmithOps database (read-only).

    ``missing_reports`` counts a job that reached a verdict-bearing state
    (``PASSED``/``AWAITING_HUMAN``/``FAILED``/``BLOCKED``) without a recorded
    ``report_id`` - a verdict nobody can trace back to a report.

    Cohorts come from the existing event log only (the job schema has no
    origin column): ``dispatch_submitted`` is the direct route and
    ``job_dispatched`` is the queue. A job carrying both is counted as
    ``cohort_unprovable`` rather than guessed into one side, and local seed
    jobs are never counted as real cohort evidence.
    """
    path = Path(db_path)
    if not path.is_file():
        return ForgeMetrics(
            total_jobs=0,
            by_state={},
            passed=0,
            first_pass=0,
            rework=0,
            blocked=0,
            first_pass_rate=0.0,
            rework_rate=0.0,
            avg_attempts=0.0,
            verdict_mix={},
            no_evidence=True,
        )
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute(f"SELECT state, attempts, document FROM {_SCHEMA_TABLE}").fetchall()
        try:
            events = conn.execute("SELECT job_id, event, detail FROM forge_job_events").fetchall()
        except sqlite3.OperationalError:
            events = []
    except sqlite3.OperationalError:
        # Fresh/foreign database without the jobs table: honest zeros.
        return ForgeMetrics(
            total_jobs=0,
            by_state={},
            passed=0,
            first_pass=0,
            rework=0,
            blocked=0,
            first_pass_rate=0.0,
            rework_rate=0.0,
            avg_attempts=0.0,
            verdict_mix={},
            no_evidence=True,
        )
    finally:
        conn.close()

    by_state: dict[str, int] = {}
    verdict_mix: dict[str, int] = {}
    passed = first_pass = rework = blocked = local_seed_jobs = 0
    attempts_sum = 0
    tokens_sum = 0
    tokens_jobs = 0
    cost_sum = 0.0
    cost_jobs = 0
    failed_jobs = unknown_cost_jobs = missing_reports = 0
    seed_ids: set[str] = set()
    for state, attempts, document in rows:
        by_state[state] = by_state.get(state, 0) + 1
        attempts_sum += int(attempts or 0)
        # A PASSED job immediately transitions to AWAITING_HUMAN, so both
        # states mean "the gates passed it".
        if state in ("PASSED", "AWAITING_HUMAN"):
            passed += 1
            if int(attempts or 0) <= 1:
                first_pass += 1
            else:
                rework += 1
        if state == "BLOCKED":
            blocked += 1
        try:
            payload = json.loads(document)
            gate = payload.get("gate", "") or "-"
            if payload.get("language") == "local-deterministic":
                local_seed_jobs += 1
                seed_ids.add(str(payload.get("job_id") or ""))
            if state in ("PASSED", "AWAITING_HUMAN", "FAILED", "BLOCKED") and not str(
                payload.get("report_id") or ""
            ):
                missing_reports += 1
            job_cost_metered = False
            trace = payload.get("trace")
            if isinstance(trace, dict):
                tokens = trace.get("total_tokens")
                if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0:
                    tokens_sum += tokens
                    tokens_jobs += 1
                cost = trace.get("estimated_cost_usd")
                if (
                    isinstance(cost, (int, float))
                    and not isinstance(cost, bool)
                    and math.isfinite(cost)
                    and cost >= 0
                ):
                    cost_sum += float(cost)
                    cost_jobs += 1
                    job_cost_metered = True
            if not job_cost_metered:
                unknown_cost_jobs += 1
        except (TypeError, ValueError):
            gate = "-"
        if gate == "FAIL":
            failed_jobs += 1
        verdict_mix[gate] = verdict_mix.get(gate, 0) + 1

    direct_ids: set[str] = set()
    queue_ids: set[str] = set()
    manual_rescues = 0
    for job_id, event, detail in events:
        if event == "dispatch_submitted":
            direct_ids.add(str(job_id))
        elif event == "job_dispatched":
            queue_ids.add(str(job_id))
        elif event == "job_resurrected" and "human_approved=True" in str(detail or ""):
            manual_rescues += 1
    direct_ids -= seed_ids
    queue_ids -= seed_ids

    total = len(rows)
    caveats: list[str] = []
    if local_seed_jobs:
        caveats.append("local_deterministic_jobs")
    if total and not cost_jobs:
        caveats.append("cost_not_metered")
    if tokens_jobs and tokens_jobs < total:
        caveats.append("token_usage_partial")
    real_jobs = total - local_seed_jobs
    no_evidence = passed == 0 or real_jobs <= 0
    if no_evidence:
        caveats.append("no_evidence")
    return ForgeMetrics(
        total_jobs=total,
        by_state=by_state,
        passed=passed,
        first_pass=first_pass,
        rework=rework,
        blocked=blocked,
        first_pass_rate=(first_pass / passed) if passed else 0.0,
        rework_rate=(rework / passed) if passed else 0.0,
        avg_attempts=(attempts_sum / total) if total else 0.0,
        verdict_mix=verdict_mix,
        local_seed_jobs=local_seed_jobs,
        total_tokens=tokens_sum if tokens_jobs else None,
        cost_usd=cost_sum if cost_jobs else None,
        cost_metered=cost_jobs > 0,
        no_evidence=no_evidence,
        total_attempts=attempts_sum,
        failed_jobs=failed_jobs,
        manual_rescues=manual_rescues,
        unknown_cost_jobs=unknown_cost_jobs,
        missing_reports=missing_reports,
        direct_jobs=len(direct_ids - queue_ids),
        queue_jobs=len(queue_ids - direct_ids),
        cohort_unprovable=len(direct_ids & queue_ids),
        caveats=tuple(caveats),
    )


def format_metrics(metrics: ForgeMetrics) -> str:
    """Render the human-readable metrics table."""
    lines = [f"Forge jobs: {metrics.total_jobs}"]
    for state, count in sorted(metrics.by_state.items()):
        lines.append(f"  {state}: {count}")
    if metrics.passed:
        lines.append(
            f"  first-pass rate: {metrics.first_pass_rate:.0%}"
            f" ({metrics.first_pass}/{metrics.passed} passed)"
        )
        lines.append(f"  rework rate: {metrics.rework_rate:.0%}")
    lines.append(f"  avg attempts: {metrics.avg_attempts:.2f}")
    if metrics.blocked:
        lines.append(f"  blocked (escalated to human): {metrics.blocked}")
    if metrics.verdict_mix:
        mix = ", ".join(f"{gate}: {n}" for gate, n in sorted(metrics.verdict_mix.items()))
        lines.append(f"  verdict mix: {mix}")
    if metrics.local_seed_jobs:
        lines.append(
            f"  local deterministic jobs: {metrics.local_seed_jobs} (not live-striker performance)"
        )
    if metrics.total_tokens is not None:
        lines.append(f"  tokens: {metrics.total_tokens}")
    else:
        lines.append("  tokens: not metered")
    if metrics.cost_metered and metrics.cost_usd is not None:
        lines.append(f"  cost: ${metrics.cost_usd:.4f}")
    else:
        lines.append("  cost: not metered")
    if metrics.no_evidence:
        lines.append("  no evidence: no real verdict from a non-seed job")
    if metrics.direct_jobs or metrics.queue_jobs:
        lines.append(f"  cohorts: direct={metrics.direct_jobs} queue={metrics.queue_jobs}")
    if metrics.cohort_unprovable:
        lines.append(f"  cohort unprovable: {metrics.cohort_unprovable}")
    if metrics.manual_rescues:
        lines.append(f"  manual rescues: {metrics.manual_rescues}")
    if metrics.missing_reports:
        lines.append(f"  missing reports: {metrics.missing_reports}")
    return "\n".join(lines)


__all__ = ["ForgeMetrics", "compute_metrics", "format_metrics"]

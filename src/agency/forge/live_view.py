"""Read-only live view over Forge job records.

Deep module: callers inject job records (objects or mappings); the module
extracts state, phase timings, reported cost, gates and stuck reasons without
mutating anything, and flags every missing signal with an honest caveat.

There is no DB access, no orchestration import and no polling here -- this is
a snapshot of records the caller already has. Nothing in this module can
transition a job, approve a gate or dispatch work.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.human_gates import required_human_gates

MAX_DETAIL_CHARS = 200
MAX_GATES = 16
_UNKNOWN = "UNKNOWN"
# FM-1 settling: a DISPATCHED job whose heartbeat is older than this is
# shown as SETTLING. Mirrors orchestration.DEFAULT_LEASE_TTL_S; the value is
# duplicated (no orchestration import here, by design) and injectable.
DEFAULT_HEARTBEAT_TTL_S = 90.0

_STUCK_BASE = {
    "UNCERTAIN": "uncertain_outcome_unresolved",
    "BLOCKED": "blocked_escalated_to_human",
    "FAILED": "failed",
}


class PhaseView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    duration_s: float = Field(ge=0)


class JobView(BaseModel):
    """One job's read-only view; missing signals are caveats, never guesses."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str = Field(min_length=1)
    state: str = Field(min_length=1)
    # Derived display label (FM-1): SETTLING for DISPATCHED + stale
    # heartbeat, otherwise mirrors ``state``. Never a stored JobState.
    display_state: str = ""
    phases: tuple[PhaseView, ...] = ()
    total_s: float = Field(ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    gate: str = ""
    required_gates: tuple[str, ...] = ()
    stuck_reason: str = ""
    caveats: tuple[str, ...] = ()


class JobsView(BaseModel):
    """Snapshot of many jobs plus collection-level honesty caveats."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[JobView, ...] = ()
    caveats: tuple[str, ...] = ("read_only_snapshot", "as_of_render_time")


def _read(obj: object, key: str, default: object) -> object:
    """Read a field from an object or mapping, never raising on absence."""
    value: object
    if isinstance(obj, Mapping):
        value = obj.get(key, default)
    else:
        value = getattr(obj, key, default)
    return value


def _as_text(value: object) -> str:
    """Stringify a plain string or a string-valued enum; else empty string."""
    candidate: object = getattr(value, "value", value)
    return candidate.strip() if isinstance(candidate, str) else ""


def _as_number(value: object) -> float | None:
    """Coerce a reported non-negative finite number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _stuck_reason(record: object, state: str) -> str:
    explicit = _as_text(_read(record, "stuck_reason", ""))
    if explicit:
        return explicit[:MAX_DETAIL_CHARS]
    base = _STUCK_BASE.get(state, "")
    if not base:
        return ""
    detail = _as_text(_read(record, "failure_detail", ""))
    if detail:
        return f"{base}: {detail}"[:MAX_DETAIL_CHARS]
    return base


def _heartbeat_age_s(record: object, now: datetime | None) -> float | None:
    """Age of the record's heartbeat, or None if missing/invalid/future."""
    raw = _read(record, "heartbeat_at", "")
    parsed: datetime | None = raw if isinstance(raw, datetime) else None
    if parsed is None and isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip())
        except ValueError:
            parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    age = (current - parsed).total_seconds()
    return age if age >= 0 else None


def view_job(
    record: object,
    *,
    now: datetime | None = None,
    heartbeat_ttl_s: float = DEFAULT_HEARTBEAT_TTL_S,
) -> JobView:
    """Build one read-only view; the record is never modified."""
    job_id = _as_text(_read(record, "job_id", "")) or "unknown"
    state = _as_text(_read(record, "state", "")).upper() or _UNKNOWN

    caveats: list[str] = []
    if state == _UNKNOWN:
        caveats.append("state_not_reported")

    trace = _read(record, "trace", None)
    raw_phases = _read(trace, "phases", ()) if trace is not None else ()
    if not raw_phases:
        raw_phases = _read(record, "phases", ())
    phases: list[PhaseView] = []
    if isinstance(raw_phases, (list, tuple)):
        for raw in raw_phases:
            name = _as_text(_read(raw, "name", ""))
            duration = _as_number(_read(raw, "duration_s", None))
            if name and duration is not None:
                phases.append(PhaseView(name=name, duration_s=round(duration, 3)))
    if not phases:
        caveats.append("phases_not_reported")
    total_s = round(sum(phase.duration_s for phase in phases), 3)

    cost_usd = _as_number(_read(trace, "estimated_cost_usd", None)) if trace is not None else None
    if cost_usd is None:
        # A default 0.0 on a job record means "not measured"; only a positive
        # record-level value is treated as a real report. A trace value (even
        # 0.0) counts as explicitly reported by the worker.
        record_cost = _as_number(_read(record, "cost_usd", None))
        if record_cost is not None and record_cost > 0:
            cost_usd = record_cost
    if cost_usd is None:
        caveats.append("cost_not_reported")

    gate = _as_text(_read(record, "gate", ""))
    if not gate:
        caveats.append("gate_not_reported")

    raw_paths = _read(record, "changed_paths", ())
    paths: tuple[str, ...] = ()
    if isinstance(raw_paths, (list, tuple)):
        paths = tuple(path for path in raw_paths if isinstance(path, str))
    required = required_human_gates(paths)[:MAX_GATES]

    # FM-1 derived settling label: DISPATCHED with a heartbeat older than
    # the TTL is settling (started checks may still complete), shown as its
    # own display label while the stored state stays DISPATCHED.
    display_state = state
    stuck_reason = _stuck_reason(record, state)
    if state == "DISPATCHED":
        ttl = (
            heartbeat_ttl_s if heartbeat_ttl_s and heartbeat_ttl_s > 0 else DEFAULT_HEARTBEAT_TTL_S
        )
        age = _heartbeat_age_s(record, now)
        if age is not None and age > ttl:
            display_state = "SETTLING"
            caveats.append("settling_heartbeat_age_exceeds_ttl")
            if not stuck_reason:
                stuck_reason = "settling: heartbeat age exceeds TTL"[:MAX_DETAIL_CHARS]

    return JobView(
        job_id=job_id,
        state=state,
        display_state=display_state,
        phases=tuple(phases),
        total_s=total_s,
        cost_usd=round(cost_usd, 6) if cost_usd is not None else None,
        gate=gate,
        required_gates=required,
        stuck_reason=stuck_reason,
        caveats=tuple(caveats),
    )


def build_jobs_view(
    records: Iterable[object],
    *,
    now: datetime | None = None,
    heartbeat_ttl_s: float = DEFAULT_HEARTBEAT_TTL_S,
) -> JobsView:
    """Build a frozen snapshot over injected records without mutating them."""
    return JobsView(
        jobs=tuple(view_job(record, now=now, heartbeat_ttl_s=heartbeat_ttl_s) for record in records)
    )


def render_jobs_view(
    records: Iterable[object],
    *,
    now: datetime | None = None,
    heartbeat_ttl_s: float = DEFAULT_HEARTBEAT_TTL_S,
) -> str:
    """Render the snapshot as human-readable text (for CLI wiring)."""
    collection = build_jobs_view(records, now=now, heartbeat_ttl_s=heartbeat_ttl_s)
    lines = [f"Jobs: {len(collection.jobs)}"]
    for job in collection.jobs:
        cost = f"${job.cost_usd:.4f}" if job.cost_usd is not None else "n/a"
        gates = ",".join(job.required_gates) or "-"
        stuck = job.stuck_reason or "-"
        lines.append(
            f"  {job.job_id}  {(job.display_state or job.state):<14} phases={len(job.phases)} "
            f"total={job.total_s:.3f}s cost={cost} gate={job.gate or '-'} "
            f"gates={gates} stuck={stuck}"
        )
        if job.caveats:
            lines.append("      caveats: " + ", ".join(job.caveats))
    lines.append("  caveats: " + ", ".join(collection.caveats))
    return "\n".join(lines)


__all__ = [
    "DEFAULT_HEARTBEAT_TTL_S",
    "JobView",
    "JobsView",
    "PhaseView",
    "build_jobs_view",
    "render_jobs_view",
    "view_job",
]

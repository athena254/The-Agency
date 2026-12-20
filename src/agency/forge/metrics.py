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
    caveats: tuple[str, ...] = ()


_SCHEMA_TABLE = "forge_jobs"


def compute_metrics(db_path: str | Path) -> ForgeMetrics:
    """Compute :class:`ForgeMetrics` from a BlacksmithOps database (read-only)."""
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
        )
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute(f"SELECT state, attempts, document FROM {_SCHEMA_TABLE}").fetchall()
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
        except (TypeError, ValueError):
            gate = "-"
        verdict_mix[gate] = verdict_mix.get(gate, 0) + 1

    total = len(rows)
    caveats: list[str] = []
    if local_seed_jobs:
        caveats.append("local_deterministic_jobs")
    if total and not cost_jobs:
        caveats.append("cost_not_metered")
    if tokens_jobs and tokens_jobs < total:
        caveats.append("token_usage_partial")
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
    return "\n".join(lines)


__all__ = ["ForgeMetrics", "compute_metrics", "format_metrics"]

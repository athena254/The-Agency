"""Phase 5b SLO halt rules: pure, read-only evaluation of forge metrics.

No process execution, dynamic execution or dynamic imports. Missing or
unmetered cost data is never treated as a safe zero when a cap is configured.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

BoundedText = Annotated[str, StringConstraints(max_length=200)]


class SLOPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_first_pass_regressions: int = Field(default=2, ge=0)
    max_unresolved_blocked: int = Field(default=3, ge=0)
    cost_cap_usd: float | None = Field(default=None, ge=0)
    #: Concurrency slots. ``None`` means the dimension is not configured (not
    #: "unlimited"): a configured limit always needs a real active count.
    max_slots: int | None = Field(default=None, ge=1)
    #: Wall-clock budget in seconds from ``started_at``. ``None`` = not configured.
    deadline_s: float | None = Field(default=None, gt=0)


class HaltDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    halt: bool
    reasons: tuple[BoundedText, ...] = Field(default_factory=tuple, max_length=20)
    cost_reported: bool
    caveats: tuple[BoundedText, ...] = Field(default_factory=tuple, max_length=20)


AdmissionAction = Literal["ADMIT", "WAIT", "HALT"]


class AdmissionDecision(BaseModel):
    """Whether one launch (initial work or a retry) may start now."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: AdmissionAction
    reasons: tuple[BoundedText, ...] = Field(default_factory=tuple, max_length=20)
    cost_reported: bool = False
    slots_used: int = Field(default=0, ge=0)
    slots_limit: int | None = None
    caveats: tuple[BoundedText, ...] = Field(default_factory=tuple, max_length=20)


def _require_count(metrics: Mapping[str, object], key: str) -> int:
    value = metrics.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer")
    return value


def _read_cost(metrics: Mapping[str, object]) -> tuple[bool, int | float | None]:
    metered_flag = metrics.get("cost_metered", False)
    if not isinstance(metered_flag, bool):
        raise ValueError("cost_metered must be a bool")  # noqa: TRY004 - API requires ValueError
    value = metrics.get("cost_usd")
    if value is None:
        # No price was reported (absent or JSON null): unmetered. A claimed
        # flag alone can never turn missing cost into a metered zero.
        return False, None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("cost_usd must be a finite non-negative number")  # noqa: TRY004 - API requires ValueError
    if not math.isfinite(value) or value < 0:
        raise ValueError("cost_usd must be a finite non-negative number")
    return metered_flag, value


def evaluate_slo_halts(metrics: Mapping[str, object], *, policy: SLOPolicy) -> HaltDecision:
    """Evaluate halt rules from a read-only metrics mapping."""
    if not isinstance(metrics, Mapping):
        raise ValueError("metrics must be a Mapping")  # noqa: TRY004 - API requires ValueError

    reasons: list[str] = []
    caveats: list[str] = []
    regressions = _require_count(metrics, "first_pass_regressions")
    blocked = _require_count(metrics, "unresolved_blocked")
    metered, cost_value = _read_cost(metrics)

    if regressions >= policy.max_first_pass_regressions:
        reasons.append("repeated_first_pass_regression")
    if blocked >= policy.max_unresolved_blocked:
        reasons.append("unresolved_blocked_escalations")

    cost_reported = metered and cost_value is not None
    if policy.cost_cap_usd is not None:
        if not cost_reported:
            reasons.append("cost_unmetered_cap_set")
            caveats.append("cost_not_metered")
        elif cost_value is not None and cost_value >= policy.cost_cap_usd:
            reasons.append("cost_cap_exceeded")

    return HaltDecision(
        halt=bool(reasons),
        reasons=tuple(reasons),
        cost_reported=cost_reported,
        caveats=tuple(caveats),
    )


def _require_slots(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("active_slots must be a non-negative integer")
    return value


def _require_time(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(  # noqa: TRY004 - API requires ValueError for untrusted input
            f"{name} must be a finite number"
        )
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def admit(
    metrics: Mapping[str, object],
    *,
    policy: SLOPolicy,
    active_slots: int,
    now: float | None = None,
    started_at: float = 0.0,
) -> AdmissionDecision:
    """Pure admission check for initial work and every retry.

    Boundary semantics: slots below the limit ADMIT, exactly at it WAIT (another
    worker holds the final slot; this module never blocks) and above it HALT
    (the counter is inconsistent). Deadline and cost keep the existing ``>=``
    halt rule: exactly at the limit halts. A missing clock with a configured
    deadline, or unmetered cost with a cap, fails closed.
    """
    if not isinstance(metrics, Mapping):
        raise ValueError("metrics must be a Mapping")  # noqa: TRY004 - API requires ValueError
    slots = _require_slots(active_slots)
    start = _require_time(started_at, "started_at")
    moment = None if now is None else _require_time(now, "now")
    if moment is not None and moment < start:
        raise ValueError("now must not be before started_at")

    reasons: list[str] = []
    caveats: list[str] = []
    halt = False
    wait = False
    metered, cost_value = _read_cost(metrics)
    cost_reported = metered and cost_value is not None

    if policy.max_slots is not None:
        if slots > policy.max_slots:
            reasons.append("slot_limit_exceeded")
            halt = True
        elif slots == policy.max_slots:
            reasons.append("slots_full_wait")
            wait = True
    if policy.deadline_s is not None:
        if moment is None:
            reasons.append("deadline_clock_unavailable")
            halt = True
        elif moment - start >= policy.deadline_s:
            reasons.append("deadline_exceeded")
            halt = True
    if policy.cost_cap_usd is not None:
        if not cost_reported:
            reasons.append("cost_unmetered_cap_set")
            caveats.append("cost_not_metered")
            halt = True
        elif cost_value is not None and cost_value >= policy.cost_cap_usd:
            reasons.append("cost_cap_exceeded")
            halt = True

    return AdmissionDecision(
        action="HALT" if halt else ("WAIT" if wait else "ADMIT"),
        reasons=tuple(reasons),
        cost_reported=cost_reported,
        slots_used=slots,
        slots_limit=policy.max_slots,
        caveats=tuple(caveats),
    )

"""Phase 5b SLO halt rules: pure, read-only evaluation of forge metrics.

No process execution, dynamic execution or dynamic imports. Missing or
unmetered cost data is never treated as a safe zero when a cap is configured.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

BoundedText = Annotated[str, StringConstraints(max_length=200)]


class SLOPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_first_pass_regressions: int = Field(default=2, ge=0)
    max_unresolved_blocked: int = Field(default=3, ge=0)
    cost_cap_usd: float | None = Field(default=None, ge=0)


class HaltDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    halt: bool
    reasons: tuple[BoundedText, ...] = Field(default_factory=tuple, max_length=20)
    cost_reported: bool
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

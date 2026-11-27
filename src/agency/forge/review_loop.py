"""Bounded, deterministic review loop for Phase 2b.

No external processes, no dynamic execution, no dynamic imports and no file writes.
Every recorded score comes from a real ReviewReport returned by the injected
reviewer; the loop never invents or bumps a score. It is a gate, not a human
approval, and never authorizes merge or deploy.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.reviewer import ReviewReport

CAVEATS: tuple[str, ...] = (
    "not_a_human_approval",
    "does_not_authorize_merge_or_deploy",
)


class LoopRound(BaseModel):
    """One real reviewer outcome, recorded verbatim."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    round: int = Field(ge=1)
    score: int
    gate: str
    unresolved_high: int
    finding_ids: tuple[str, ...]


class ReviewLoopReport(BaseModel):
    """Immutable bounded review-loop outcome. Never authorizes merge/deploy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str
    rounds: tuple[LoopRound, ...]
    score: int | None
    gate: str
    stopped_reason: str
    caveats: tuple[str, ...]


def run_bounded_review_loop(
    task_id: str,
    review: Callable[[int], ReviewReport],
    *,
    max_rounds: int = 5,
    score_threshold: int = 4,
    deadline_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ReviewLoopReport:
    """Run at most max_rounds real reviews, stopping honestly on a real PASS."""
    if not 1 <= max_rounds <= 5:
        raise ValueError("max_rounds must be in [1, 5]")
    if not 0 <= score_threshold <= 5:
        raise ValueError("score_threshold must be in [0, 5]")
    rounds: list[LoopRound] = []
    last_score: int | None = None
    for round_no in range(1, max_rounds + 1):
        if deadline_s is not None and clock() > deadline_s:
            return ReviewLoopReport(
                task_id=task_id,
                rounds=tuple(rounds),
                score=last_score,
                gate="FAIL",
                stopped_reason="timeout",
                caveats=CAVEATS,
            )
        try:
            report = review(round_no)
        except Exception:  # noqa: BLE001 - a reviewer failure is never a PASS
            return ReviewLoopReport(
                task_id=task_id,
                rounds=tuple(rounds),
                score=last_score,
                gate="FAIL",
                stopped_reason="reviewer_error",
                caveats=CAVEATS,
            )
        last_score = report.score
        rounds.append(
            LoopRound(
                round=round_no,
                score=report.score,
                gate=report.gate,
                unresolved_high=report.unresolved_high,
                finding_ids=tuple(f.rule_id for f in report.findings),
            )
        )
        actionable = any(
            not finding.resolved and finding.severity in ("high", "critical")
            for finding in report.findings
        )
        if (
            report.score >= score_threshold
            and report.gate == "PASS"
            and report.unresolved_high == 0
            and not actionable
        ):
            return ReviewLoopReport(
                task_id=task_id,
                rounds=tuple(rounds),
                score=report.score,
                gate="PASS",
                stopped_reason="pass",
                caveats=CAVEATS,
            )
    return ReviewLoopReport(
        task_id=task_id,
        rounds=tuple(rounds),
        score=last_score,
        gate="FAIL",
        stopped_reason="round_cap",
        caveats=CAVEATS,
    )


__all__ = ["CAVEATS", "LoopRound", "ReviewLoopReport", "run_bounded_review_loop"]

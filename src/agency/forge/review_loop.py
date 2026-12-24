"""Bounded, deterministic review loop for Phase 2b.

No external processes, no dynamic execution, no dynamic imports and no file writes.
Every recorded score comes from a real ReviewReport returned by the injected
reviewer; the loop never invents or bumps a score. It is a gate, not a human
approval, and never authorizes merge or deploy.

The repair path is optional. When a caller injects ``repair``, the loop is
bounded to one initial attempt plus at most two repairs (matching
orchestration's ``DEFAULT_MAX_RETRIES + 1 = 3`` worker attempts), stops early on
an identical failure or an unchanged diff, and records attempts durably through
an optional injected store so the bound survives a restart.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.reviewer import ReviewReport

CAVEATS: tuple[str, ...] = (
    "not_a_human_approval",
    "does_not_authorize_merge_or_deploy",
)

#: Mirrors orchestration's DEFAULT_MAX_RETRIES (2) + 1 = 3 worker attempts.
MAX_REPAIR_ATTEMPTS = 3
MAX_CONTEXT_CHARS = 400


class LoopRound(BaseModel):
    """One real reviewer outcome, recorded verbatim."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    round: int = Field(ge=1)
    score: int
    gate: str
    unresolved_high: int
    finding_ids: tuple[str, ...]


class RepairContext(BaseModel):
    """Sanitized, public inputs for one repair attempt.

    ``failure`` is redacted; ``allowed_files`` and ``public_reproduction`` are
    caller-supplied public data - never private holdout content or answers.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    attempt: int = Field(ge=2)
    failure: str
    allowed_files: tuple[str, ...] = ()
    public_reproduction: str = ""


class AttemptStore(Protocol):
    """Durable attempt counter so the repair bound survives a restart."""

    def load(self, task_id: str) -> int: ...

    def save(self, task_id: str, attempts: int) -> None: ...


class ReviewLoopReport(BaseModel):
    """Immutable bounded review-loop outcome. Never authorizes merge/deploy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str
    rounds: tuple[LoopRound, ...]
    score: int | None
    gate: str
    stopped_reason: str
    caveats: tuple[str, ...]
    #: Worker attempts spent (the initial attempt plus repairs). Default 1
    #: keeps legacy reports loadable.
    attempts: int = Field(default=1, ge=1)


def _sanitize(text: str) -> str:
    # One redaction path: the external agent's credential patterns. Imported
    # lazily so this pure module adds no import-order constraint.
    from agency.forge.external_agent import _redact_secrets

    return _redact_secrets(text)[:MAX_CONTEXT_CHARS]


def _failure_fingerprint(report: ReviewReport) -> str:
    parts = (
        str(report.score),
        report.gate,
        str(report.unresolved_high),
        ",".join(sorted({finding.rule_id for finding in report.findings})),
        ",".join(finding.message for finding in report.findings),
    )
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _sanitized_failure(report: ReviewReport) -> str:
    lines = [f"{finding.rule_id}: {finding.message}" for finding in report.findings[:8]]
    text = "; ".join(lines) or f"review gate {report.gate} score {report.score}"
    return _sanitize(text)


def run_bounded_review_loop(
    task_id: str,
    review: Callable[[int], ReviewReport],
    *,
    max_rounds: int = 5,
    score_threshold: int = 4,
    deadline_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    repair: Callable[[RepairContext], object] | None = None,
    max_attempts: int = MAX_REPAIR_ATTEMPTS,
    diff_identity: Callable[[], str] | None = None,
    attempt_store: AttemptStore | None = None,
    allowed_files: Sequence[str] = (),
    public_reproduction: str = "",
) -> ReviewLoopReport:
    """Run at most max_rounds real reviews, stopping honestly on a real PASS.

    Without ``repair`` this is the historical loop (max_rounds reviews).
    With it, at most ``max_attempts`` worker attempts run in total (the initial
    attempt plus repairs), ``diff_identity`` stops a repair that changed
    nothing, a repeated failure stops before another call, and ``attempt_store``
    carries the count across a restart.
    """
    if not 1 <= max_rounds <= 5:
        raise ValueError("max_rounds must be in [1, 5]")
    if not 1 <= max_attempts <= 5:
        raise ValueError("max_attempts must be in [1, 5]")
    if not 0 <= score_threshold <= 5:
        raise ValueError("score_threshold must be in [0, 5]")
    attempts = max(1, attempt_store.load(task_id)) if attempt_store is not None else 1
    rounds: list[LoopRound] = []
    last_score: int | None = None
    previous_fingerprint = ""
    previous_diff: str | None = None
    bounded_files = tuple(str(item)[:200] for item in allowed_files)
    reproduction = str(public_reproduction)[:MAX_CONTEXT_CHARS]

    def finish(gate: str, reason: str) -> ReviewLoopReport:
        return ReviewLoopReport(
            task_id=task_id,
            rounds=tuple(rounds),
            score=last_score,
            gate=gate,
            stopped_reason=reason,
            caveats=CAVEATS,
            attempts=attempts,
        )

    for round_no in range(1, max_rounds + 1):
        if deadline_s is not None and clock() > deadline_s:
            return finish("FAIL", "timeout")
        try:
            report = review(round_no)
        except Exception:  # noqa: BLE001 - a reviewer failure is never a PASS
            return finish("FAIL", "reviewer_error")
        last_score = report.score
        rounds.append(
            LoopRound(
                round=round_no,
                score=report.score,
                gate=report.gate,
                unresolved_high=report.unresolved_high,
                finding_ids=tuple(finding.rule_id for finding in report.findings),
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
            return finish("PASS", "pass")
        if repair is None:
            continue
        fingerprint = _failure_fingerprint(report)
        if previous_fingerprint and fingerprint == previous_fingerprint:
            return finish("FAIL", "identical_failure")
        previous_fingerprint = fingerprint
        if diff_identity is not None:
            current_diff = str(diff_identity())
            if previous_diff is not None and current_diff == previous_diff:
                return finish("FAIL", "unchanged_diff")
            previous_diff = current_diff
        if attempts >= max_attempts:
            return finish("FAIL", "attempt_cap")
        repair(
            RepairContext(
                attempt=attempts + 1,
                failure=_sanitized_failure(report),
                allowed_files=bounded_files,
                public_reproduction=reproduction,
            )
        )
        attempts += 1
        if attempt_store is not None:
            attempt_store.save(task_id, attempts)
    return finish("FAIL", "round_cap")


FIVE_POINT_SCORE = 5


class FivePointVerdict(BaseModel):
    """Strict five-point policy outcome; the score is never rounded up."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    passed: bool
    score: int | None = None
    actionable_findings: int = 0
    reason: str = ""


def five_point_verdict(report: ReviewLoopReport) -> FivePointVerdict:
    """Require a real 5/5 and zero actionable findings.

    A 4/5, any actionable finding, or a run that stopped at the round cap is a
    FAIL, and the reported score is the actual one (never rounded up).
    """
    actionable = sum(len(round_.finding_ids) for round_ in report.rounds)
    if report.gate != "PASS" or report.stopped_reason != "pass":
        return FivePointVerdict(
            passed=False,
            score=report.score,
            actionable_findings=actionable,
            reason=f"loop_not_passed:{report.stopped_reason}",
        )
    if report.score != FIVE_POINT_SCORE:
        return FivePointVerdict(
            passed=False,
            score=report.score,
            actionable_findings=actionable,
            reason=f"score_below_five:{report.score}",
        )
    if actionable:
        return FivePointVerdict(
            passed=False,
            score=report.score,
            actionable_findings=actionable,
            reason=f"actionable_findings:{actionable}",
        )
    return FivePointVerdict(passed=True, score=FIVE_POINT_SCORE, reason="five_of_five")


__all__ = [
    "CAVEATS",
    "FIVE_POINT_SCORE",
    "MAX_REPAIR_ATTEMPTS",
    "AttemptStore",
    "FivePointVerdict",
    "LoopRound",
    "RepairContext",
    "ReviewLoopReport",
    "five_point_verdict",
    "run_bounded_review_loop",
]

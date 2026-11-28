"""Phase 6 quarterly audit replay: read-only replay of human-owned gold tasks.

Replays a frozen :class:`GoldSet` against an injected runner and reports drift.
No subprocess, dynamic execution, dynamic import, network or filesystem write.
Nothing here edits the gold set, publishes an artifact or authorizes a release;
the caveat on every report records that this is not a human quarterly review.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agency.forge.correlation import make_key
from agency.forge.ci_feedback import is_valid_approver
from agency.forge.gold_set import Gate, GoldSet, redact_secrets

MAX_TASKS = 50
MAX_OUTPUT_CHARS = 20_000
MAX_OWNER_CHARS = 120
MAX_ID_CHARS = 64
MAX_REF_CHARS = 200
MAX_TEXT_CHARS = 200
MAX_CAVEATS = 20

BoundedRef = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REF_CHARS)]
BoundedOutput = Annotated[str, StringConstraints(max_length=MAX_OUTPUT_CHARS)]
BoundedText = Annotated[str, StringConstraints(max_length=MAX_TEXT_CHARS)]
BoundedOwner = Annotated[str, StringConstraints(min_length=1, max_length=MAX_OWNER_CHARS)]
BoundedReportId = Annotated[str, StringConstraints(min_length=1, max_length=MAX_ID_CHARS)]

CAVEAT_NOT_HUMAN_REVIEW = "not_a_human_quarterly_review"
CAVEAT_NOT_REPLAYED = "not_replayed"
EVIDENCE_RUNNER_UNAVAILABLE = "runner_unavailable"


class ReplayTaskResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: BoundedRef
    expected: BoundedOutput
    observed: BoundedOutput
    gate: Gate
    evidence_ref: BoundedRef


class AuditReplayReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: BoundedReportId
    at: datetime
    owner: BoundedOwner
    tasks: tuple[ReplayTaskResult, ...] = Field(max_length=MAX_TASKS)
    gate: Gate
    drift: tuple[BoundedRef, ...] = Field(default_factory=tuple, max_length=MAX_TASKS)
    caveats: tuple[BoundedText, ...] = Field(default_factory=tuple, max_length=MAX_CAVEATS)


def run_audit_replay(
    gold_set: GoldSet,
    *,
    owner: str,
    runner: Callable[[str], str] | None = None,
    now: datetime | None = None,
) -> AuditReplayReport:
    """Replay each gold task and return a bounded, immutable drift report."""
    if not is_valid_approver(owner):
        raise ValueError("audit replay requires an explicit, named human owner")
    owner = owner.strip()
    if owner != str(gold_set.owner).strip():
        raise ValueError("owner does not match the gold set owner")
    timestamp = now if now is not None else datetime.now(UTC)
    results: list[ReplayTaskResult] = []
    drift: list[str] = []
    for task in gold_set.tasks:
        if runner is None:
            observed = ""
            verdict: Gate = "FAIL"
            evidence_ref = EVIDENCE_RUNNER_UNAVAILABLE
        else:
            observed = redact_secrets(runner(task.task_id))[:MAX_OUTPUT_CHARS]
            verdict = "PASS" if observed == task.expected else "FAIL"
            evidence_ref = f"replay:{task.task_id}" if verdict == "PASS" else f"drift:{task.task_id}"
        results.append(
            ReplayTaskResult(
                task_id=task.task_id,
                expected=task.expected,
                observed=observed,
                gate=verdict,
                evidence_ref=evidence_ref,
            )
        )
        if verdict == "FAIL":
            drift.append(task.task_id)
    gate: Gate = "PASS" if all(item.gate == "PASS" for item in results) and not drift else "FAIL"
    caveats = [CAVEAT_NOT_HUMAN_REVIEW]
    if runner is None:
        caveats.append(CAVEAT_NOT_REPLAYED)
    return AuditReplayReport(
        report_id=make_key(gold_set.set_id, f"audit_replay|{owner}|{timestamp.isoformat()}|{gate}"),
        at=timestamp,
        owner=owner,
        tasks=tuple(results),
        gate=gate,
        drift=tuple(drift),
        caveats=tuple(caveats),
    )


__all__ = [
    "CAVEAT_NOT_HUMAN_REVIEW",
    "MAX_TASKS",
    "AuditReplayReport",
    "ReplayTaskResult",
    "run_audit_replay",
]

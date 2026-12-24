"""Phase 6 quarterly audit replay adapter over the Forge gold-set seam.

The base :func:`agency.forge.gold_set.evaluate_gold_set` grades a frozen
gold set by passing each task's *prompt* to an injected adapter. Quarterly
audit replay instead needs replay keyed by task id (so one task can be
traced across reviews), an explicit named-owner attestation, and a drift
list with audit caveats. This module is a thin adapter that adds only those
audit-report concerns; redaction, bounded output, whitespace-insensitive
comparison and the PASS/FAIL gate semantics are reused from ``gold_set``
rather than reimplemented.

No external process, dynamic execution/import, network or filesystem write.
Nothing here edits the gold set, publishes an artifact or authorizes a
release; every report records that this is not a human quarterly review.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agency.forge.ci_feedback import is_valid_approver
from agency.forge.correlation import make_key
from agency.forge.evidence import EvidenceReport, EvidenceStore
from agency.forge.gold_set import Gate, GoldSet, redact_secrets
from agency.forge.handoff import attempt_report_id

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
CAVEAT_TASK_ID_KEYED = "task_id_keyed_replay"
CAVEAT_NOT_LIVE_TRIAL = "not_a_live_trial"
EVIDENCE_RUNNER_UNAVAILABLE = "runner_unavailable"
EVIDENCE_RUNNER_ERROR = "runner_error"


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
    #: Missing proof is its own explicit field - never folded into drift.
    gaps: tuple[BoundedRef, ...] = Field(default=(), max_length=MAX_TASKS)
    #: An accelerated-clock run is never a live trial.
    simulated: bool = True
    live_trial: bool = False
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
    if len(gold_set.tasks) > MAX_TASKS:
        raise ValueError(f"gold set exceeds the replay bound of {MAX_TASKS} tasks")
    if any(len(task.task_id) > MAX_REF_CHARS for task in gold_set.tasks):
        raise ValueError("gold set task_id exceeds the replay bound")
    timestamp = now if now is not None else datetime.now(UTC)
    results: list[ReplayTaskResult] = []
    drift: list[str] = []
    for task in gold_set.tasks:
        if runner is None:
            observed = ""
            verdict: Gate = "FAIL"
            evidence_ref = EVIDENCE_RUNNER_UNAVAILABLE
        else:
            try:
                raw = runner(task.task_id)
            except Exception:  # noqa: BLE001 - replay failure is drift, not a crash
                raw = ""
                failed_call = True
            else:
                failed_call = False
            if failed_call or not isinstance(raw, str):
                observed = ""
                verdict = "FAIL"
                evidence_ref = EVIDENCE_RUNNER_ERROR
            else:
                observed = redact_secrets(raw)[:MAX_OUTPUT_CHARS]
                verdict = "PASS" if observed.strip() == task.expected.strip() else "FAIL"
                prefix = "replay:" if verdict == "PASS" else "drift:"
                evidence_ref = f"{prefix}{task.task_id}"[:MAX_REF_CHARS]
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
    caveats = [CAVEAT_NOT_HUMAN_REVIEW, CAVEAT_TASK_ID_KEYED, CAVEAT_NOT_LIVE_TRIAL]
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


class OwnerReview(BaseModel):
    """Owner stop/inspect/resume outcome. Read-only unless a claim is injected."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stopped: bool = False
    pending: tuple[BoundedRef, ...] = ()
    claimed: tuple[BoundedRef, ...] = ()


def owner_review(
    *,
    stop_switch: Path | None,
    pending: Sequence[str],
    claim: Callable[[str], bool] | None = None,
) -> OwnerReview:
    """Stop, inspect and resume without duplicate actions.

    The stop switch (the same marker semantics as the trigger runner) is checked
    before every claim: an engaged switch claims nothing while still listing the
    pending work read-only. `claim` is injected; each pending item is claimed
    at most once, so resuming the same remaining list again claims nothing new.
    """
    stopped = stop_switch is not None and Path(stop_switch).exists()
    listed = tuple(str(item)[:MAX_REF_CHARS] for item in pending)[:MAX_TASKS]
    claimed: list[str] = []
    if not stopped and claim is not None:
        for item in listed:
            if claim(item):
                claimed.append(item)
    return OwnerReview(stopped=stopped, pending=listed, claimed=tuple(claimed))


def reconstruct_run(
    store: EvidenceStore,
    *,
    job_id: str,
    attempts: Sequence[int],
    seed: int = 0,
    select: Callable[[Sequence[int]], int] | None = None,
) -> tuple[str, EvidenceReport | None, tuple[str, ...]]:
    """Reconstruct one RANDOMLY SELECTED attempt from recorded evidence.

    Selection uses a local `random.Random(seed)` (or the injected `select`),
    never the global RNG, so the same seed reconstructs the same attempt after a
    restart. Returns `(attempt_ref, report, gaps)`; a missing proof is an
    explicit gap entry, kept distinct from drift.
    """
    options = sorted(int(item) for item in attempts)
    if not options:
        raise ValueError("attempts must not be empty")
    chosen = int(select(options)) if select is not None else random.Random(seed).choice(options)
    if chosen not in options:
        raise ValueError("select must return one of the attempts")
    ref = attempt_report_id(job_id, chosen)
    report = store.load(ref)
    gaps = () if report is not None else (f"missing_proof:{ref}"[:MAX_REF_CHARS],)
    return ref, report, tuple(gaps)


#: The ten factory stages one real run must leave evidence for, in order.
CHAIN_STAGES: tuple[str, ...] = (
    "owner_intent",
    "spec",
    "independent_checks",
    "assignments",
    "tool_grants",
    "attempt_costs",
    "candidate",
    "release_status",
    "monitored_outcome",
    "follow_up",
)

#: The six separate capability claims from the extension plan.
CAPABILITY_CLAIMS: tuple[str, ...] = (
    "repository_adoption",
    "governed_planning",
    "level_4_candidate",
    "staged_delivery",
    "production_operation",
    "selected_level_5_capabilities",
)

Verdict = Literal["PROVEN", "IMPLEMENTED_NEEDS_PROOF", "BLOCKED", "ALREADY_PROVEN"]


class ChainStage(BaseModel):
    """One recorded link of a real run: the stage and its evidence reference."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: BoundedRef
    evidence_ref: BoundedRef


class ChainReport(BaseModel):
    """Result of walking the ten-stage chain. A missing link is an exact gap."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: Gate
    stages: tuple[BoundedRef, ...] = ()
    missing: tuple[BoundedRef, ...] = ()
    gaps: tuple[BoundedRef, ...] = ()


def trace_chain(stages: Sequence[ChainStage]) -> ChainReport:
    """Walk one run through the ten stages in canonical order.

    A deleted evidence link names the EXACT missing step in gaps (never generic
    drift). Duplicate, unknown or out-of-order stages are refused.
    """
    seen: list[str] = []
    for stage in stages[: len(CHAIN_STAGES)]:
        step = stage.step.strip()
        if step not in CHAIN_STAGES:
            raise ValueError(f"unknown chain stage: {step!r}")
        if step in seen:
            raise ValueError(f"duplicate chain stage: {step!r}")
        seen.append(step)
    if seen != [step for step in CHAIN_STAGES if step in set(seen)]:
        raise ValueError("chain stages must follow the canonical order")
    missing = tuple(step for step in CHAIN_STAGES if step not in set(seen))
    return ChainReport(
        gate="PASS" if not missing else "FAIL",
        stages=tuple(seen),
        missing=missing,
        gaps=tuple(f"missing_stage:{step}" for step in missing),
    )


class CapabilityVerdict(BaseModel):
    """One of the six claims with its status and evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim: BoundedRef
    status: Verdict
    route: BoundedRef = ""
    evidence: tuple[BoundedRef, ...] = ()
    reviewer: str = Field(default="", max_length=MAX_OWNER_CHARS)
    remaining: BoundedText = ""
    expires: BoundedText = ""
    live_observed: bool = False


def make_verdict(
    claim: str,
    status: Verdict,
    *,
    live_observed: bool = False,
    evidence: Sequence[str] = (),
    reviewer: str = "",
    route: str = "",
    remaining: str = "",
    expires: str = "",
) -> CapabilityVerdict:
    """Build a bounded verdict; a fixture, seed or dry-run is never PROVEN."""
    normalized = str(claim).strip()
    if normalized not in CAPABILITY_CLAIMS:
        raise ValueError(f"unknown capability claim: {claim!r}")
    if status == "PROVEN" and not live_observed:
        raise ValueError("PROVEN requires observed live evidence, not a fixture, seed or dry-run")
    if status == "PROVEN" and not tuple(evidence):
        raise ValueError("PROVEN requires evidence ids")
    return CapabilityVerdict(
        claim=normalized,
        status=status,
        route=str(route).strip()[:MAX_REF_CHARS] or "unproven",
        evidence=tuple(str(item)[:MAX_REF_CHARS] for item in evidence)[:MAX_TASKS],
        reviewer=str(reviewer)[:MAX_OWNER_CHARS],
        remaining=str(remaining)[:MAX_TEXT_CHARS],
        expires=str(expires)[:MAX_TEXT_CHARS],
        live_observed=bool(live_observed),
    )


#: Role -> demonstrated evidence (an existing test file) or 'unavailable'.
ROLE_EVIDENCE: dict[str, str] = {
    "A01": "tests/test_forge_orchestration_wiring.py",
    "A03": "tests/test_forge_route_wiring.py",
    "A05": "tests/test_forge_cost.py",
    "A08": "tests/test_forge_ecc_eval.py",
    "B02": "tests/test_ideal_spec_gate.py",
    "B06": "tests/test_ideal_spec_gate.py",
    "C01": "tests/test_forge_agent_skills.py",
    "C08": "tests/test_forge_merge_queue.py",
    "D01": "tests/test_forge_reviewer.py",
    "D02": "tests/test_forge_test_runner.py",
}


def role_evidence(role: str) -> str:
    """Evidence for one role, or the explicit word unavailable."""
    return ROLE_EVIDENCE.get(str(role).strip().upper(), "unavailable")


class SevenDayRecord(BaseModel):
    """One seven-day protocol record per candidate (never two)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate_digest: BoundedRef
    elapsed_days: int = Field(default=0, ge=0)
    live_observed: bool = False
    verdict: Verdict = "IMPLEMENTED_NEEDS_PROOF"


def claim_seven_day(
    record: SevenDayRecord | None,
    *,
    candidate_digest: str,
    elapsed_days: int,
    live_observed: bool,
) -> SevenDayRecord:
    """Record the seven-day protocol once per candidate.

    A second run for the same candidate is refused. Fixture or accelerated-clock
    time never counts as live success: only seven elapsed days with a live
    observation can be PROVEN.
    """
    if record is not None and record.candidate_digest == str(candidate_digest):
        raise ValueError(f"seven-day protocol already recorded for {candidate_digest}")
    verdict: Verdict = (
        "PROVEN" if live_observed and int(elapsed_days) >= 7 else "IMPLEMENTED_NEEDS_PROOF"
    )
    return SevenDayRecord(
        candidate_digest=str(candidate_digest)[:MAX_REF_CHARS],
        elapsed_days=max(0, int(elapsed_days)),
        live_observed=bool(live_observed),
        verdict=verdict,
    )


__all__ = [
    "CAVEAT_NOT_HUMAN_REVIEW",
    "CAVEAT_NOT_LIVE_TRIAL",
    "CAVEAT_NOT_REPLAYED",
    "CAVEAT_TASK_ID_KEYED",
    "EVIDENCE_RUNNER_ERROR",
    "EVIDENCE_RUNNER_UNAVAILABLE",
    "MAX_TASKS",
    "AuditReplayReport",
    "OwnerReview",
    "ReplayTaskResult",
    "owner_review",
    "reconstruct_run",
    "run_audit_replay",
]

"""Human-only approval surface for Forge jobs awaiting a decision.

The module records decisions; it never merges, releases or deploys. Those stay
behind the existing gated tools.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.human_gates import required_human_gates
from agency.forge.orchestration import JobState

if TYPE_CHECKING:
    from agency.forge.orchestration import BlacksmithOps, ForgeJob

_NON_HUMAN = frozenset({"agent", "forge", "auto", "system", "cli", "bot", "none"})
MAX_NOTE_CHARS = 1000


class ApprovalError(Exception):
    """Raised when a decision is not allowed."""


class ApprovalBrief(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    title: str
    state: str
    gate: str = ""
    report_id: str = ""
    changed_paths: tuple[str, ...] = ()
    repo: str = ""
    updated_at: str = ""
    caveats: tuple[str, ...] = ("not_a_human_review", "no_auto_merge")
    required_human_gates: tuple[str, ...] = ()


class ApprovalRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    approver: str
    decision: str
    at: str
    note: str = Field(default="", max_length=MAX_NOTE_CHARS)
    state_after: str
    caveats: tuple[str, ...] = ("no_auto_merge", "no_release_authorization")
    #: Consumption bindings; every field is defaulted so old payloads validate.
    environment: str = ""
    expires_at: str = ""
    revoked_at: str | None = None


DEFAULT_DECISION_DEADLINE_S = 3600
MAX_PACKET_TEXT = 400


class DecisionPacket(BaseModel):
    """What a named human needs to decide one mandatory gate.

    It carries the context, evidence, options, recommendation, deadline and a
    default hold - it never decides anything itself.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision_id: str = Field(min_length=1, max_length=128)
    job_id: str = Field(min_length=1, max_length=64)
    category: str = Field(min_length=1, max_length=32)
    context: str = Field(default="", max_length=MAX_PACKET_TEXT)
    evidence: tuple[str, ...] = Field(default=(), max_length=16)
    options: tuple[str, ...] = Field(default=("approve", "reject", "hold"), max_length=8)
    recommendation: str = Field(default="escalate", max_length=32)
    deadline: str = ""
    default_hold: bool = True
    environment: str = ""
    candidate_id: str = ""


def make_decision_packet(
    job: ForgeJob,
    *,
    category: str,
    environment: str = "",
    candidate_id: str = "",
    now: datetime | None = None,
    deadline_s: int = DEFAULT_DECISION_DEADLINE_S,
) -> DecisionPacket:
    """Build the escalation packet for one mandatory human category."""
    from agency.autonomy.decisions import Decision

    gates = required_human_gates(job.changed_paths)
    if category not in gates:
        raise ApprovalError(f"category {category!r} is not required for this job")
    moment = now or datetime.now(UTC)
    deadline = datetime.fromtimestamp(moment.timestamp() + max(1, int(deadline_s)), tz=UTC)
    evidence = tuple(
        item
        for item in (
            f"report:{job.report_id}" if job.report_id else "",
            f"paths:{','.join(job.changed_paths[:8])}" if job.changed_paths else "",
            f"gate:{job.gate}" if job.gate else "",
        )
        if item
    )
    return DecisionPacket(
        decision_id=f"{job.job_id}:{category}:{int(moment.timestamp())}"[:128],
        job_id=job.job_id,
        category=category,
        context=f"{job.title} ({job.state.value}); report={job.report_id or 'none'}"[
            :MAX_PACKET_TEXT
        ],
        evidence=evidence,
        recommendation=Decision.ESCALATE.value,
        deadline=deadline.isoformat(),
        environment=environment,
        candidate_id=candidate_id,
    )


def validate_decision_packet(
    packet: DecisionPacket,
    *,
    environment: str = "",
    candidate_id: str = "",
    now: datetime | None = None,
) -> tuple[str, ...]:
    """Return why a packet cannot be consumed (empty when it can).

    Silence (no options/evidence), a wrong environment and evidence reused for
    a different candidate are all refused; the default is always hold.
    """
    moment = now or datetime.now(UTC)
    findings: list[str] = []
    if packet.default_hold is not True:
        findings.append("default_must_hold")
    if not packet.options or not packet.recommendation:
        findings.append("no_decision")
    if not packet.evidence:
        findings.append("no_evidence")
    if environment and packet.environment != environment:
        findings.append("wrong_environment")
    if candidate_id and packet.candidate_id != candidate_id:
        findings.append("reused_evidence")
    if packet.deadline:
        try:
            deadline = datetime.fromisoformat(packet.deadline)
        except ValueError:
            findings.append("invalid_deadline")
        else:
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            if moment >= deadline:
                findings.append("decision_expired")
    return tuple(findings)


def _brief(job: ForgeJob) -> ApprovalBrief:
    return ApprovalBrief(
        job_id=job.job_id,
        title=job.title,
        state=job.state.value,
        gate=job.gate,
        report_id=job.report_id,
        changed_paths=job.changed_paths,
        repo=job.repo,
        updated_at=job.updated_at,
        required_human_gates=required_human_gates(job.changed_paths),
    )


def list_briefs(ops: BlacksmithOps) -> tuple[ApprovalBrief, ...]:
    return tuple(_brief(job) for job in ops.awaiting_human())


def decide(
    ops: BlacksmithOps,
    job_id: str,
    approver: str,
    decision: str,
    *,
    note: str = "",
) -> ApprovalRecord:
    approver = str(approver).strip()
    decision = str(decision).strip().lower()
    if not approver or approver.lower() in _NON_HUMAN:
        raise ApprovalError("a named human approver is required")
    if decision not in ("approve", "reject"):
        raise ApprovalError("decision must be approve or reject")
    job = ops.get(str(job_id).strip())
    if job is None:
        raise ApprovalError(f"job not found: {job_id}")
    if job.state is not JobState.AWAITING_HUMAN:
        raise ApprovalError(f"job is not awaiting a human decision: {job.state.value}")

    at = datetime.now(UTC).isoformat()
    bounded_note = str(note).strip()[:MAX_NOTE_CHARS]
    gates = required_human_gates(job.changed_paths)
    gate_note = f"human_gates={','.join(gates)}" if gates else "human_gates=none"
    detail = f"approver={approver}; {gate_note}; note={bounded_note}"[:MAX_NOTE_CHARS]
    if decision == "approve":
        # Keep the state as AWAITING_HUMAN until a gated ship actually runs.
        ops._event(ops.get(job.job_id), "human_approval", job.state.value, job.state.value, detail)
        state_after = JobState.AWAITING_HUMAN.value
    else:
        updated = ops._transition(job, JobState.BLOCKED, "human_rejection", detail)
        if updated is None:
            raise ApprovalError("rejection fenced: job state changed before the decision")
        state_after = updated.state.value
    return ApprovalRecord(
        job_id=job.job_id,
        approver=approver,
        decision=decision,
        at=at,
        note=bounded_note,
        state_after=state_after,
        caveats=(
            "no_auto_merge",
            "no_release_authorization",
            *[f"gate_reviewed:{g}" for g in gates],
        ),
    )

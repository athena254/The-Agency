"""Forge provenance: a fail-closed handoff envelope between orchestrator roles.

An envelope is an immutable, self-contained record of *why* a task moved from
one role to another: the spec it implements, the artifacts and acceptance
criteria in scope, the budget, who produced it, and the evidence gathered.
Validation is fail-closed: any missing or ambiguous provenance yields a FAIL
verdict, never a silent pass.

Capture only. This module performs no I/O, schedules nothing, and does not
authorize merge, release, or deploy.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.forge.evidence import EvidenceReport, EvidenceStore

RiskClass = Literal["low", "medium", "high", "critical"]
HandoffStatus = Literal["draft", "ready", "accepted", "rejected"]

MAX_BUDGET_KEYS = 16
MAX_ARTIFACT_REFS = 16
MAX_ATTEMPT_ID_CHARS = 128
_REQUIRED_TEXT = ("task_id", "from_", "to", "spec_ref", "producer")


class HandoffEnvelope(BaseModel):
    """Immutable provenance record attached to a role-to-role handoff."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    task_id: str = Field(min_length=1)
    parent_id: str | None = None
    from_: str = Field(min_length=1, alias="from")
    to: str = Field(min_length=1)
    spec_ref: str = Field(min_length=1)
    risk_class: RiskClass = "medium"
    artifacts: tuple[str, ...] = ()
    acceptance: tuple[str, ...] = ()
    budget: dict[str, int] = Field(default_factory=dict)
    producer: str = Field(min_length=1)
    evidence: tuple[str, ...] = ()
    status: HandoffStatus = "draft"


class HandoffValidation(BaseModel):
    """Result of checking a handoff: gate, stable finding codes, validated value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: Literal["PASS", "FAIL"]
    findings: tuple[str, ...] = ()
    envelope: HandoffEnvelope | None = None

    @property
    def ok(self) -> bool:
        return self.gate == "PASS"

    def __bool__(self) -> bool:
        return self.ok


class HandoffBinding(BaseModel):
    """A packet bound to the exact task and candidate a consumer expected."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: Literal["PASS", "FAIL"]
    findings: tuple[str, ...] = ()
    task_id: str = ""
    resolved_artifacts: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.gate == "PASS"


def bind_handoff(
    packet: HandoffEnvelope | Mapping[str, Any],
    *,
    expected_task_id: str,
    expected_spec_ref: str,
    known_tasks: Collection[str] = (),
    artifact_resolver: Mapping[str, str] | None = None,
    expected_artifact_digest: str = "",
) -> HandoffBinding:
    """Resolve a packet's references and bind them to one expected task/candidate.

    Structural validation is not trust: this consumer checks the task is known,
    the spec revision is the expected one, and every artifact reference
    resolves to the exact expected candidate digest. A missing producer is
    rejected explicitly. Nothing is executed and no builder prose is trusted.
    """
    raw = packet if isinstance(packet, Mapping) else packet.model_dump(by_alias=True)
    validation = validate_handoff(packet)
    if not validation.ok or validation.envelope is None:
        structural = list(validation.findings)
        if not str(raw.get("producer") or "").strip():
            structural.append("missing_producer")
        return HandoffBinding(gate="FAIL", findings=tuple(dict.fromkeys(structural)))

    env = validation.envelope
    findings: list[str] = []
    if env.task_id != expected_task_id:
        findings.append("task_mismatch")
    if env.task_id not in known_tasks:
        findings.append("unknown_task")
    if env.spec_ref != expected_spec_ref:
        findings.append("spec_revision_mismatch")
    resolved: list[str] = []
    for ref in env.artifacts[:MAX_ARTIFACT_REFS]:
        digest = (artifact_resolver or {}).get(ref)
        if digest is None:
            findings.append(f"unresolved_artifact:{ref[:80]}")
            continue
        resolved.append(digest)
        if expected_artifact_digest and digest != expected_artifact_digest:
            findings.append("artifact_mismatch")
    return HandoffBinding(
        gate="FAIL" if findings else "PASS",
        findings=tuple(dict.fromkeys(findings)),
        task_id=env.task_id,
        resolved_artifacts=tuple(resolved),
    )


def attempt_report_id(job_id: str, attempt: int) -> str:
    """Durable evidence key for one attempt: job identity, never a display title."""
    if not _nonblank(job_id) or isinstance(attempt, bool) or attempt < 1:
        raise ValueError("job_id must be nonblank and attempt must be >= 1")
    return f"{job_id.strip()}#a{int(attempt)}"[:MAX_ATTEMPT_ID_CHARS]


def reconstruct_attempt(
    store: EvidenceStore, *, job_id: str, attempt: int
) -> EvidenceReport | None:
    """Load one attempt's stored evidence by durable identity.

    Reads only the injected report store: the builder's prose (packet fields,
    titles) is never consulted, so a restart cannot be spoofed by a claim.
    """
    return store.load(attempt_report_id(job_id, attempt))


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _entries_nonblank(values: tuple[str, ...]) -> bool:
    return all(_nonblank(value) for value in values)


def _budget_valid(budget: dict[str, int]) -> bool:
    if not isinstance(budget, dict) or len(budget) > MAX_BUDGET_KEYS:
        return False
    for key, value in budget.items():
        if not _nonblank(key):
            return False
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return False
    return True


def make_handoff(
    *,
    task_id: str,
    from_: str,
    to: str,
    spec_ref: str,
    producer: str,
    parent_id: str | None = None,
    risk_class: RiskClass = "medium",
    artifacts: Iterable[str] = (),
    acceptance: Iterable[str] = (),
    budget: Mapping[str, int] | None = None,
    evidence: Iterable[str] = (),
    status: HandoffStatus = "draft",
) -> HandoffEnvelope:
    """Build an envelope from small inputs; normalize iterables, no side effects."""
    # Mypy generates __init__ from the alias "from" and cannot see populate_by_name.
    return HandoffEnvelope(  # type: ignore[call-arg]
        task_id=task_id,
        parent_id=parent_id,
        from_=from_,
        to=to,
        spec_ref=spec_ref,
        risk_class=risk_class,
        artifacts=tuple(artifacts),
        acceptance=tuple(acceptance),
        budget=dict(budget or {}),
        producer=producer,
        evidence=tuple(evidence),
        status=status,
    )


def validate_handoff(envelope: HandoffEnvelope | Mapping[str, Any]) -> HandoffValidation:
    """Validate provenance fail-closed; anything malformed or missing fails.

    Accepts an envelope or a raw mapping so callers can gate untrusted input.
    Returns a result (never raises for bad input) and always records why it
    failed. A PASS result carries the validated envelope for downstream use.
    """
    try:
        env = (
            envelope
            if isinstance(envelope, HandoffEnvelope)
            else HandoffEnvelope.model_validate(envelope)
        )
    except (ValidationError, TypeError, ValueError):
        return HandoffValidation(gate="FAIL", findings=("invalid_envelope",))

    findings: list[str] = []

    if any(not _nonblank(getattr(env, name, None)) for name in _REQUIRED_TEXT):
        findings.append("blank_field")
    if env.parent_id is not None and not _nonblank(env.parent_id):
        findings.append("blank_field")

    if not env.acceptance:
        findings.append("no_acceptance")
    elif not _entries_nonblank(env.acceptance):
        findings.append("blank_entry")

    if not env.artifacts:
        findings.append("no_artifacts")
    elif not _entries_nonblank(env.artifacts):
        findings.append("blank_entry")

    if not env.evidence:
        if env.risk_class != "low" or env.status == "accepted":
            findings.append("no_evidence")
    elif not _entries_nonblank(env.evidence):
        findings.append("blank_entry")

    if _nonblank(env.from_) and env.from_ == env.to:
        findings.append("self_handoff")
    if env.parent_id is not None and env.parent_id == env.task_id:
        findings.append("self_parent")
    if not _budget_valid(env.budget):
        findings.append("invalid_budget")

    ordered = tuple(dict.fromkeys(findings))
    return HandoffValidation(
        gate="FAIL" if ordered else "PASS",
        findings=ordered,
        envelope=env if not ordered else None,
    )

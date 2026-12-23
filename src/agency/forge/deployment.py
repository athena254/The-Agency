"""Bounded, deterministic Phase 3a deployment governor.

A deployment plan is a claim about ordered steps, never a release authorization.
This module runs no processes, executes no dynamic code, imports no ship module
and has no external effect unless a caller injects a ``runner``.

The plan carries an ``artifact_sha`` bound to a supplied verification/pipeline
digest when available. ``run_staged_dry_run`` observes each planned step with
one injected runner and promotes only on observed results with proof refs;
caller-supplied status strings are not evidence. Real production rollout and
rollback execution are deliberately out of scope — this records observation
only, never a live deployment.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints

BoundedStr = Annotated[str, StringConstraints(max_length=200)]

CANONICAL_STEPS: tuple[str, ...] = ("staging", "smoke", "canary", "prod")
_NON_HUMAN_APPROVERS = frozenset({"", "human", "owner", "admin", "auto", "system"})
_DIGEST_KEYS = (
    "digest",
    "report_digest",
    "artifact_sha",
    "artifact_sha256",
    "source_sha",
    "sha256",
)
_STAGED_NOTE = (
    "Observation only; no production rollout or rollback executed. "
    "Real rollout, observation windows and rollback remain out of scope."
)


class DeploymentStepResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step: BoundedStr
    status: BoundedStr
    evidence_ref: BoundedStr
    detail: BoundedStr
    artifact_sha: BoundedStr = ""
    at: datetime


class DeploymentPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    release_id: BoundedStr
    target: BoundedStr
    steps: tuple[str, ...] = CANONICAL_STEPS
    approver: BoundedStr = ""
    rollback_ref: BoundedStr = ""
    artifact_sha: BoundedStr = ""
    dry_run: bool = True
    created_at: datetime


class StagedDryRunProof(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    release_id: BoundedStr
    target: BoundedStr
    artifact_sha: BoundedStr
    steps: tuple[DeploymentStepResult, ...] = ()
    decisions: tuple[str, ...] = ()
    gate: BoundedStr
    dry_run: bool = True
    # Rehearsal evidence; defaulted so old reports load unchanged.
    observed_version: str = ""
    restored_at: str = ""
    escalation_required: bool = False
    simulated: bool = True
    environment_id: str = ""
    note: str = _STAGED_NOTE


def _validate_steps(steps: tuple[str, ...], target: str) -> tuple[str, ...]:
    """Return ``steps`` when it is an ordered canonical subsequence ending at target."""
    if not isinstance(steps, tuple) or not steps:
        raise ValueError("steps must be a non-empty tuple")
    for step in steps:
        if step not in CANONICAL_STEPS:
            raise ValueError(f"unknown deployment step: {step!r}")
    indices = [CANONICAL_STEPS.index(step) for step in steps]
    if indices != sorted(indices) or len(set(indices)) != len(indices):
        raise ValueError("steps must follow canonical order without duplicates")
    if steps[-1] != target:
        raise ValueError(f"steps must end at the requested target: {target!r}")
    return steps


def _verification_digest(report: Any) -> str:
    """Read a digest from a verification/pipeline report when one is present."""
    if report is None:
        return ""
    sources: list[Any] = [report]
    if isinstance(report, Mapping):
        for key in ("pipeline", "verification", "report"):
            nested = report.get(key)
            if nested is not None:
                sources.append(nested)
    for source in sources:
        for key in _DIGEST_KEYS:
            value = source.get(key, "") if isinstance(source, Mapping) else getattr(source, key, "")
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def plan_deployment(
    release_id: str,
    target: str,
    *,
    steps: tuple[str, ...] = CANONICAL_STEPS,
    approver: str = "",
    rollback_ref: str = "",
    dry_run: bool = True,
    artifact_sha: str = "",
    verification: Any = None,
) -> DeploymentPlan:
    """Build a bounded deployment plan. Never a release authorization."""
    release_id = str(release_id).strip()
    target = str(target).strip()
    if not release_id:
        raise ValueError("release_id must be non-empty")
    if not target:
        raise ValueError("target must be non-empty")
    steps = _validate_steps(steps, target)
    requested_sha = str(artifact_sha).strip()
    report_digest = _verification_digest(verification)
    if requested_sha and report_digest and requested_sha != report_digest:
        raise ValueError("artifact_sha does not match verification digest")
    return DeploymentPlan(
        release_id=release_id,
        target=target,
        steps=steps,
        approver=approver,
        rollback_ref=rollback_ref,
        artifact_sha=requested_sha or report_digest,
        dry_run=dry_run,
        created_at=datetime.now(UTC),
    )


def execute_deployment_step(
    plan: DeploymentPlan,
    step: str,
    *,
    evidence: Mapping[str, str],
    runner: Callable[[str, str], str] | None = None,
) -> DeploymentStepResult:
    """Execute one step with no external effect unless a runner is injected."""
    at = datetime.now(UTC)

    def make(status: str, ref: str, detail: str) -> DeploymentStepResult:
        return DeploymentStepResult(
            step=step,
            status=status,
            evidence_ref=ref[:200],
            detail=detail[:200],
            artifact_sha=plan.artifact_sha,
            at=at,
        )

    if step not in plan.steps:
        return make("FAIL", "", "step_not_in_plan")
    if evidence.get("artifact_sha", "") and evidence["artifact_sha"] != plan.artifact_sha:
        return make("FAIL", "", "artifact_sha_mismatch")
    position = plan.steps.index(step)
    for earlier in plan.steps[:position]:
        if evidence.get(earlier, "") != "PASS":
            return make("FAIL", "", f"missing_prior_gate:{earlier}")
    if step == "prod":
        approver = plan.approver.strip()
        if approver.lower() in _NON_HUMAN_APPROVERS:
            return make("FAIL", "", "named_approver_required")
        if not plan.rollback_ref.strip():
            return make("FAIL", "", "rollback_ref_required")
    if plan.dry_run:
        return make("SKIP", "dry_run_no_effect", "dry_run_no_effect")
    if runner is None:
        return make("FAIL", "", "runner_unavailable")
    try:
        evidence_ref = str(runner(step, plan.target))
    except Exception as exc:  # noqa: BLE001 - a runner failure is never a PASS
        return make("FAIL", "", f"runner_error:{type(exc).__name__}: {exc}")
    return make("PASS", evidence_ref, "step_executed")


def _observation(value: Any) -> tuple[str, str, str]:
    """Accept only a structured observation with a proof ref, never a bare 'PASS'."""
    if not isinstance(value, Mapping):
        return ("FAIL", "", "observation_not_mapping")
    status = str(value.get("status", "")).strip().upper()
    ref = str(value.get("evidence_ref", "")).strip()
    if status not in ("PASS", "FAIL"):
        return ("FAIL", "", "observation_status_invalid")
    if not ref:
        return ("FAIL", "", "observation_ref_missing")
    return (status, ref, "observed")


def run_staged_dry_run(
    plan: DeploymentPlan,
    runner: Callable[[str, str], Mapping[str, str]] | None,
) -> StagedDryRunProof:
    """Observe one target's planned steps in order using one injected runner.

    Each decision comes from the runner's observation (status plus proof ref),
    never from a caller-supplied status string. Live production rollout and
    rollback are out of scope; a non-dry-run plan is blocked without calls.
    """
    at = datetime.now(UTC)

    def result(step: str, status: str, ref: str, detail: str) -> DeploymentStepResult:
        return DeploymentStepResult(
            step=step,
            status=status,
            evidence_ref=ref[:200],
            detail=detail[:200],
            artifact_sha=plan.artifact_sha,
            at=at,
        )

    if not plan.dry_run:
        return StagedDryRunProof(
            release_id=plan.release_id,
            target=plan.target,
            artifact_sha=plan.artifact_sha,
            dry_run=plan.dry_run,
            steps=(),
            decisions=(),
            gate="BLOCKED",
        )

    results: list[DeploymentStepResult] = []
    decisions: list[str] = []
    for step in plan.steps:
        if runner is None:
            observed = ("FAIL", "", "runner_unavailable")
        else:
            try:
                observed = _observation(runner(step, plan.target))
            except Exception as exc:  # noqa: BLE001 - a runner failure is never a PASS
                observed = ("FAIL", "", f"runner_error:{type(exc).__name__}: {exc}")
        current = result(step, *observed)
        results.append(current)
        decisions.append(f"{step}:{current.status}")
        if current.status != "PASS":
            break
    gate = "PASS" if results and all(item.status == "PASS" for item in results) else "FAIL"
    return StagedDryRunProof(
        release_id=plan.release_id,
        target=plan.target,
        artifact_sha=plan.artifact_sha,
        dry_run=plan.dry_run,
        steps=tuple(results),
        decisions=tuple(decisions),
        gate=gate,
    )


def rehearse_rollback(
    plan: DeploymentPlan,
    target: Any,
    *,
    version_a: str,
    version_b: str,
    environment_id: str = "",
    authorized: bool = False,
    clock: Callable[[], datetime] | None = None,
) -> StagedDryRunProof:
    """Stage A, try B, fail B's health check, then restore A on an injected local target.

    ``target`` exposes ``deploy(version) -> bool``, ``health() -> bool``,
    ``serve() -> str`` and ``fixture_bytes() -> bytes``. This is a rehearsal:
    no remote call is made, no approval is created and no production state
    changes. A refused restore (or changed response/fixtures after it) sets
    ``escalation_required`` and holds promotion - it is never auto-approved.
    ``simulated`` stays True: this is not observed production evidence.
    """
    at = (clock or (lambda: datetime.now(UTC)))()

    steps: list[DeploymentStepResult] = []
    decisions: list[str] = []

    def record(step: str, status: str, detail: str) -> None:
        steps.append(
            DeploymentStepResult(
                step=step,
                status=status,
                evidence_ref=detail[:200],
                detail=detail[:200],
                artifact_sha=plan.artifact_sha,
                at=at,
            )
        )
        decisions.append(f"{step}:{status}")

    def proof(
        gate: str, *, observed: str = "", restored: str = "", escalation: bool = False
    ) -> StagedDryRunProof:
        return StagedDryRunProof(
            release_id=plan.release_id,
            target=plan.target,
            artifact_sha=plan.artifact_sha,
            dry_run=plan.dry_run,
            steps=tuple(steps),
            decisions=tuple(decisions),
            gate=gate,
            observed_version=observed,
            restored_at=restored,
            escalation_required=escalation,
            # Simulated and observed records stay separate: only an authorized
            # staging target produces an observed record.
            simulated=not authorized,
            environment_id=environment_id,
        )

    if not plan.dry_run:
        record("rehearsal", "FAIL", "rehearsal_requires_dry_run")
        return proof("BLOCKED")
    if not target.deploy(version_a) or target.health() is not True:
        record("stage_A", "FAIL", "baseline_unavailable")
        return proof("FAIL")
    record("stage_A", "PASS", f"version:{version_a}")
    original_response = str(target.serve())
    original_fixtures = bytes(target.fixture_bytes())

    target.deploy(version_b)
    if target.health() is True:
        record("health_B", "PASS", f"version:{version_b}")
        return proof("PASS", observed=str(version_b))
    record("health_B", "FAIL", "health_check_failed")

    restored = target.deploy(version_a) and target.health() is True
    if (
        not restored
        or str(target.serve()) != original_response
        or bytes(target.fixture_bytes()) != original_fixtures
    ):
        record("restore_A", "FAIL", "rollback_failed")
        return proof("FAIL", observed=str(getattr(target, "version", "")), escalation=True)
    record("restore_A", "PASS", f"version:{version_a}")
    return proof("PASS", observed=version_a, restored=at.isoformat())


__all__ = [
    "CANONICAL_STEPS",
    "DeploymentPlan",
    "DeploymentStepResult",
    "StagedDryRunProof",
    "execute_deployment_step",
    "plan_deployment",
    "run_staged_dry_run",
]

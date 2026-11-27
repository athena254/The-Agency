"""Bounded, deterministic Phase 3a deployment governor.

A deployment plan is a claim about ordered steps, never a release authorization.
This module runs no processes, executes no dynamic code, imports no ship module
and has no external effect unless a caller injects a ``runner``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

BoundedStr = Annotated[str, StringConstraints(max_length=200)]

CANONICAL_STEPS: tuple[str, ...] = ("staging", "smoke", "canary", "prod")
_NON_HUMAN_APPROVERS = frozenset({"", "human", "owner", "admin", "auto", "system"})


class DeploymentStepResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step: BoundedStr
    status: BoundedStr
    evidence_ref: BoundedStr
    detail: BoundedStr
    at: datetime


class DeploymentPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    release_id: BoundedStr
    target: BoundedStr
    steps: tuple[str, ...] = CANONICAL_STEPS
    approver: BoundedStr = ""
    rollback_ref: BoundedStr = ""
    dry_run: bool = True
    created_at: datetime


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


def plan_deployment(
    release_id: str,
    target: str,
    *,
    steps: tuple[str, ...] = CANONICAL_STEPS,
    approver: str = "",
    rollback_ref: str = "",
    dry_run: bool = True,
) -> DeploymentPlan:
    """Build a bounded deployment plan. Never a release authorization."""
    release_id = str(release_id).strip()
    target = str(target).strip()
    if not release_id:
        raise ValueError("release_id must be non-empty")
    if not target:
        raise ValueError("target must be non-empty")
    steps = _validate_steps(steps, target)
    return DeploymentPlan(
        release_id=release_id,
        target=target,
        steps=steps,
        approver=approver,
        rollback_ref=rollback_ref,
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
            at=at,
        )

    if step not in plan.steps:
        return make("FAIL", "", "step_not_in_plan")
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


__all__ = [
    "CANONICAL_STEPS",
    "DeploymentPlan",
    "DeploymentStepResult",
    "execute_deployment_step",
    "plan_deployment",
]

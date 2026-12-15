"""Pure policy for Forge worker assignment (Phase 3).

Apprentice-preferred Forge (owner decision): the internal Apprentice on the
internal runner is the first choice for every job. An external Striker on
the external CLI runner is admitted when the job asks for one (role ==
"striker") or as the fallback when the apprentice lane cannot work. Role/
runner mismatches and unknown roles are refused here — before a work order
is rendered or a runner is invoked — so a denied assignment performs zero
operations.
"""

from __future__ import annotations

from dataclasses import dataclass

from agency.forge.apprentice_policy import (
    PromotionEvidence,
    enforce_apprentice_policy,
)
from agency.forge.promotion_ledger import PromotionLedger, normalize_rung
from agency.kernel.identity import Role

APPROVED_FORGE_ROLES: frozenset[str] = frozenset({"blacksmith", "striker", "apprentice"})
ASSIGNABLE_WORKER_ROLES: frozenset[str] = frozenset({"striker", "apprentice"})

RUNNER_EXTERNAL = "external"
RUNNER_INTERNAL = "internal"

#: The only role-to-runner bindings the manager may use.
ROLE_RUNNER_BINDING: dict[str, str] = {
    Role.STRIKER.value: RUNNER_EXTERNAL,
    Role.APPRENTICE.value: RUNNER_INTERNAL,
    Role.BLACKSMITH.value: RUNNER_INTERNAL,
}


@dataclass(frozen=True, slots=True)
class AssignmentDecision:
    """Result of an assignment check; never raises for a policy violation."""

    admitted: bool
    code: str = "admitted"
    reason: str = ""
    effective_tool_budget: int = 0

    @classmethod
    def allow(cls, *, effective_tool_budget: int = 0) -> AssignmentDecision:
        return cls(True, "admitted", "", effective_tool_budget)

    @classmethod
    def deny(cls, code: str, reason: str) -> AssignmentDecision:
        return cls(False, code, reason, 0)


class AssignmentRefused(ValueError):
    """Raised by :func:`require_forge_assignment` when a binding is refused."""

    def __init__(self, decision: AssignmentDecision) -> None:
        super().__init__(f"forge assignment refused ({decision.code}): {decision.reason}")
        self.decision = decision


def _norm(value: str) -> str:
    return (value or "").strip().lower()


def normalize_forge_role(role: str) -> str:
    """Normalize a role; unknown values fail closed."""
    normalized = _norm(role)
    if normalized not in APPROVED_FORGE_ROLES:
        raise ValueError(f"unknown forge role {role!r}")
    return normalized


def validate_forge_role(role: str) -> AssignmentDecision:
    """Allow-list check used by job submission."""
    normalized = _norm(role)
    if normalized not in APPROVED_FORGE_ROLES:
        return AssignmentDecision.deny("unknown_role", f"unknown forge role {role!r}")
    return AssignmentDecision.allow()


def validate_forge_assignment(
    *,
    role: str,
    runner_kind: str,
    worker_available: bool = True,
    worker_reason: str = "",
    job_class: str = "",
    promotion_evidence: PromotionEvidence | None = None,
    tool_budget: int = 0,
    promotion_required: bool = False,
    promotion_ledger: PromotionLedger | None = None,
    apprentice_identity: str = "",
    promotion_rung: str = "A1",
) -> AssignmentDecision:
    """Validate the role, its runner binding, worker and capability policy.

    Pure: no store, no runner, no work order. The caller must act on a denial
    by blocking the job before any worker starts.

    Promotion-gated work (``promotion_required``) is an internal Apprentice
    assignment on a rung that requires a recorded human promotion: it is
    refused fail-closed unless the ledger records that identity at
    ``promotion_rung`` or higher. Sufficient ``PromotionEvidence`` counts as
    A1-equivalent only — it never satisfies an A2/A3 gate. Non-promotion work
    (striker/external, trivial/docs) is never gated on the ledger.
    """
    normalized = _norm(role)
    role_check = validate_forge_role(normalized)
    if not role_check.admitted:
        return role_check
    if normalized not in ASSIGNABLE_WORKER_ROLES:
        return AssignmentDecision.deny(
            "role_not_assignable", f"role {normalized!r} is a manager, not a worker"
        )
    expected_runner = ROLE_RUNNER_BINDING[normalized]
    if _norm(runner_kind) != expected_runner:
        return AssignmentDecision.deny(
            "wrong_runner",
            f"role {normalized!r} requires the {expected_runner} runner, not {runner_kind!r}",
        )
    if not worker_available:
        return AssignmentDecision.deny(
            "worker_unavailable", worker_reason or "no approved worker is available"
        )
    if promotion_required and normalized == "apprentice":
        identity = (apprentice_identity or "").strip()
        required_rung = normalize_rung(promotion_rung)
        if required_rung is None:
            return AssignmentDecision.deny(
                "promotion_ledger_refused",
                f"invalid promotion rung {promotion_rung!r}",
            )
        ledger_ok = bool(
            promotion_ledger is not None
            and identity
            and promotion_ledger.is_promoted(identity, required_rung)
        )
        evidence_ok = bool(
            required_rung == "A1"
            and promotion_evidence is not None
            and promotion_evidence.is_sufficient()
        )
        if not (ledger_ok or evidence_ok):
            return AssignmentDecision.deny(
                "promotion_ledger_refused",
                f"apprentice identity {identity!r} is not promoted in the promotion ledger",
            )
    enforcement = enforce_apprentice_policy(
        normalized,
        job_class,
        tool_budget,
        promotion_evidence=promotion_evidence,
    )
    if not enforcement.allowed:
        return AssignmentDecision.deny("apprentice_policy_refused", ", ".join(enforcement.reasons))
    return AssignmentDecision.allow(effective_tool_budget=enforcement.effective_tool_budget)


def require_forge_assignment(
    *,
    role: str,
    runner_kind: str,
    worker_available: bool = True,
    worker_reason: str = "",
    job_class: str = "",
    promotion_evidence: PromotionEvidence | None = None,
    tool_budget: int = 0,
    promotion_required: bool = False,
    promotion_ledger: PromotionLedger | None = None,
    apprentice_identity: str = "",
    promotion_rung: str = "A1",
) -> AssignmentDecision:
    """Raise :class:`AssignmentRefused` unless the assignment is admitted."""
    decision = validate_forge_assignment(
        role=role,
        runner_kind=runner_kind,
        worker_available=worker_available,
        worker_reason=worker_reason,
        job_class=job_class,
        promotion_evidence=promotion_evidence,
        tool_budget=tool_budget,
        promotion_required=promotion_required,
        promotion_ledger=promotion_ledger,
        apprentice_identity=apprentice_identity,
        promotion_rung=promotion_rung,
    )
    if not decision.admitted:
        raise AssignmentRefused(decision)
    return decision


__all__ = [
    "APPROVED_FORGE_ROLES",
    "ASSIGNABLE_WORKER_ROLES",
    "ROLE_RUNNER_BINDING",
    "RUNNER_EXTERNAL",
    "RUNNER_INTERNAL",
    "AssignmentDecision",
    "AssignmentRefused",
    "normalize_forge_role",
    "require_forge_assignment",
    "validate_forge_assignment",
    "validate_forge_role",
]

"""Pure policy for local agent-to-agent delegation (Phase 3).

The hierarchy is Butler -> Domain -> Specialized -> Subagent (leaf). This
module decides whether one *executor* may hand work to one *target* using only
typed identity facts read from Factory-issued metadata. It performs no I/O,
creates no tasks and consumes no fence token: a denial here is a zero-operation
refusal.

The orchestrator calls :func:`require_delegation` before it creates a child
task and calls it again at queue dispatch, so a relationship that changed in
between (revocation, re-parenting, expired lease) is refused before any work
starts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Literal

from agency.kernel.identity import Agent, Role, TaskBinding, utcnow


@dataclass(frozen=True, slots=True)
class DelegationContext:
    """Typed facts about one side of a delegation, read from an identity."""

    agent_id: str
    role: Role
    domain: str
    owner_id: str
    parent_id: str | None = None
    blueprint_id: str = ""
    revoked: bool = False
    binding: TaskBinding | None = None

    @classmethod
    def from_agent(cls, agent: Agent) -> DelegationContext:
        metadata = agent.metadata if isinstance(agent.metadata, dict) else {}
        raw_blueprint = metadata.get("blueprint_id", "")
        blueprint = raw_blueprint.strip() if isinstance(raw_blueprint, str) else ""
        return cls(
            agent_id=agent.id,
            role=agent.role,
            domain=agent.domain,
            owner_id=agent.owner_id,
            parent_id=agent.parent_id,
            blueprint_id=blueprint,
            revoked=agent.revoked,
            binding=agent.task_binding,
        )


@dataclass(frozen=True, slots=True)
class DelegationDecision:
    """Result of a delegation check; never raises for a policy violation."""

    admitted: bool
    code: str = "admitted"
    reason: str = ""

    @classmethod
    def allow(cls) -> DelegationDecision:
        return cls(True, "admitted", "")

    @classmethod
    def deny(cls, code: str, reason: str) -> DelegationDecision:
        return cls(False, code, reason)


class DelegationRefused(ValueError):
    """Raised by :func:`require_delegation` when a relationship is not admitted."""

    def __init__(self, decision: DelegationDecision) -> None:
        super().__init__(f"delegation refused ({decision.code}): {decision.reason}")
        self.decision = decision


def delegation_replay_key(parent_task_id: str, target_agent_id: str, scope: str) -> str:
    """Stable key for one admission: a duplicate yields one outcome, not two."""
    payload = json.dumps(
        [parent_task_id.strip(), target_agent_id.strip(), scope.strip()],
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def validate_delegation(
    parent: DelegationContext,
    target: DelegationContext,
    *,
    parent_task_id: str | None = None,
    now: datetime | None = None,
) -> DelegationDecision:
    """Decide whether ``parent`` may assign one task to ``target``."""
    if not isinstance(parent, DelegationContext) or not isinstance(target, DelegationContext):
        raise TypeError("delegation contexts are required")

    # Liveness is checked on both sides: the old code checked only the target.
    if target.revoked:
        return DelegationDecision.deny("revoked_target", "target identity is revoked")
    if parent.revoked:
        return DelegationDecision.deny("revoked_parent", "parent identity is revoked")

    # A legacy/unclassified identity has no approved role and cannot delegate
    # or receive delegated work. Fail closed rather than route it by name.
    if parent.role is Role.UNCLASSIFIED:
        return DelegationDecision.deny("unclassified_parent", "parent has no approved role")
    if target.role is Role.UNCLASSIFIED:
        return DelegationDecision.deny("unclassified_target", "target has no approved role")

    # A Subagent is a leaf: it returns evidence to its parent and expires. It
    # cannot open a second delegation level, whatever the depth counter says.
    if parent.role is Role.SUBAGENT:
        return DelegationDecision.deny("subagent_is_leaf", "subagent cannot delegate further")
    if parent.role not in (Role.DOMAIN, Role.SPECIALIZED):
        return DelegationDecision.deny(
            "parent_cannot_delegate",
            f"role {parent.role.value!r} cannot delegate local work",
        )
    if target.role not in (Role.SPECIALIZED, Role.SUBAGENT):
        return DelegationDecision.deny(
            "target_not_delegable",
            f"role {target.role.value!r} cannot receive delegated work",
        )

    expected = Role.SPECIALIZED if parent.role is Role.DOMAIN else Role.SUBAGENT
    if target.role is not expected:
        return DelegationDecision.deny(
            "invalid_child_role",
            f"{parent.role.value} may only delegate to {expected.value}",
        )

    # Same owner and domain: a cross-domain jump must return to the owning
    # domain's admission path, not be admitted here.
    if not target.owner_id or target.owner_id != parent.owner_id:
        return DelegationDecision.deny("cross_owner", "target owner differs from parent owner")
    if target.domain.strip().lower() != parent.domain.strip().lower():
        return DelegationDecision.deny("cross_domain", "target domain differs from parent domain")

    parent_refs = {ref for ref in (parent.agent_id, parent.blueprint_id) if ref}
    if not target.parent_id or target.parent_id not in parent_refs:
        return DelegationDecision.deny(
            "wrong_parent", "target is not attached to this parent identity"
        )

    # The single Subagent leaf carries a live, bounded lease on every hop.
    if target.role is Role.SUBAGENT:
        binding = target.binding
        if binding is None or not binding.parent_task_id:
            return DelegationDecision.deny(
                "subagent_requires_binding", "subagent requires a bound parent task"
            )
        if binding.parent_task_id != parent_task_id:
            return DelegationDecision.deny(
                "subagent_wrong_parent_task", "subagent is bound to a different parent task"
            )
        if binding.budget is None:
            return DelegationDecision.deny(
                "subagent_requires_budget", "subagent needs a finite budget"
            )
        if binding.deadline is None or binding.deadline <= (now or utcnow()):
            return DelegationDecision.deny(
                "subagent_lease_expired", "subagent lease has expired; fresh work refused"
            )
    return DelegationDecision.allow()


def require_delegation(
    parent: DelegationContext,
    target: DelegationContext,
    *,
    parent_task_id: str | None = None,
    now: datetime | None = None,
) -> None:
    """Raise :class:`DelegationRefused` unless the relationship is admitted."""
    decision = validate_delegation(parent, target, parent_task_id=parent_task_id, now=now)
    if not decision.admitted:
        raise DelegationRefused(decision)


def classify_delegation_expiry(
    child_status: object,
    *,
    reached_running: bool = False,
    receipt_present: bool = False,
    heartbeat_refreshed: bool = False,
    generation_advanced: bool = False,
) -> Literal["expired", "uncertain"]:
    """Separate a clean lease expiry from work with possible side effects.

    A deadline passing while the child is still PENDING, with no receipt, no
    refreshed heartbeat and no advanced generation, is a clean expiry: it is
    safe to block and re-admit under a new fence token. Any evidence of work
    having started is UNCERTAIN and must never be auto-resumed or reported as
    completed.
    """
    if receipt_present or reached_running or heartbeat_refreshed or generation_advanced:
        return "uncertain"
    status = getattr(child_status, "value", child_status)
    if status == "pending":
        return "expired"
    return "uncertain"


__all__ = [
    "DelegationContext",
    "DelegationDecision",
    "DelegationRefused",
    "classify_delegation_expiry",
    "delegation_replay_key",
    "require_delegation",
    "validate_delegation",
]

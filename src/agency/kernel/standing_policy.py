"""Standing policy — a bounded allow/deny/ask contract over action classes.

A standing policy is one typed, versioned document an owner approves in
advance. For each :class:`~agency.kernel.policies.ActionClass` it records one
verdict:

- ``allow`` — the action may proceed once the kernel's hard gate allows it;
- ``deny``  — the action is refused;
- ``ask``   — the action is refused until one explicit approval is presented.

The standing policy is a *narrowing* layer: it is evaluated only after the
kernel's hard gate (trust, capability, permission, human approval) and it can
never turn a hard-gate denial into an allow. An action class with no rule, an
expired policy, and an approval that does not bind the exact policy ID,
version and action all fail closed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agency.kernel.policies import ActionClass, Decision

_MAX_POLICY_ID_CHARS = 128
_MAX_APPROVER_CHARS = 128
_MAX_VERSION = 1_000_000
_MAX_TTL = timedelta(days=366)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("must be timezone-aware")
    return value.astimezone(UTC)


class PolicyVerdict(str, Enum):
    """One standing-policy verdict: allow, deny or ask."""

    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


class ActionApproval(BaseModel):
    """One explicit approval of an ``ask`` action.

    The approval binds the exact policy ID and version it was given for and
    the exact action class; anything else is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_id: str = Field(min_length=1, max_length=_MAX_POLICY_ID_CHARS)
    policy_version: int = Field(ge=1, le=_MAX_VERSION)
    action: ActionClass
    approved_by: str = Field(min_length=1, max_length=_MAX_APPROVER_CHARS)

    @field_validator("policy_id", "approved_by")
    @classmethod
    def _bounded_text(cls, value: str) -> str:
        value = value.strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError("must be non-blank text without whitespace")
        return value


class StandingOutcome(BaseModel):
    """Effective result of one standing-policy evaluation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: ActionClass
    decision: PolicyVerdict
    reasons: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        """Whether the action may proceed."""
        return self.decision is PolicyVerdict.ALLOW


class StandingPolicy(BaseModel):
    """A bounded, expiring allow/deny/ask document over action classes.

    Only action classes listed in ``rules`` can ever pass; everything else is
    denied. The validity window is bounded and a policy past ``expires_at``
    denies every action.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_id: str = Field(min_length=1, max_length=_MAX_POLICY_ID_CHARS)
    version: int = Field(ge=1, le=_MAX_VERSION)
    issued_at: datetime = Field(default_factory=_utcnow)
    expires_at: datetime | None = Field(default=None)
    rules: dict[ActionClass, PolicyVerdict]

    @field_validator("policy_id")
    @classmethod
    def _bounded_id(cls, value: str) -> str:
        value = value.strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError("must be non-blank text without whitespace")
        return value

    @field_validator("issued_at")
    @classmethod
    def _aware_issued_at(cls, value: datetime) -> datetime:
        return _require_aware(value)

    @field_validator("expires_at")
    @classmethod
    def _aware_expires_at(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_aware(value)

    @model_validator(mode="after")
    def _bounded_window(self) -> Self:
        if self.expires_at is not None:
            if self.expires_at <= self.issued_at:
                raise ValueError("expires_at must be after issued_at")
            if self.expires_at - self.issued_at > _MAX_TTL:
                raise ValueError(f"policy window must not exceed {_MAX_TTL.days} days")
        return self

    def evaluate(
        self,
        action: ActionClass,
        gate: Decision,
        approval: ActionApproval | None = None,
        now: datetime | None = None,
    ) -> StandingOutcome:
        """Decide ``action`` after the kernel's hard-gate ``Decision``.

        The hard gate is authoritative: a denied (or forged, or mismatched)
        gate is denied here no matter what the rules say.
        """
        if not isinstance(action, ActionClass):
            raise TypeError("action must be an ActionClass")
        current = _utcnow() if now is None else now
        if not isinstance(current, datetime):
            return _outcome(action, PolicyVerdict.DENY, "evaluation time is invalid")
        if current.tzinfo is None or current.utcoffset() is None:
            return _outcome(action, PolicyVerdict.DENY, "evaluation time must be timezone-aware")
        if self.expires_at is not None and current >= self.expires_at:
            return _outcome(action, PolicyVerdict.DENY, "standing policy expired")
        if type(gate) is not Decision:
            return _outcome(action, PolicyVerdict.DENY, "hard gate is not a kernel decision")
        if gate.action is not action:
            return _outcome(action, PolicyVerdict.DENY, "hard gate does not bind this action")
        if gate.allowed is not True:
            return _outcome(action, PolicyVerdict.DENY, "hard gate denied the action")
        rule = self.rules.get(action)
        if rule is None:
            return _outcome(action, PolicyVerdict.DENY, f"no standing rule for {action.value}")
        if rule is PolicyVerdict.DENY:
            return _outcome(action, PolicyVerdict.DENY, f"standing policy denies {action.value}")
        if rule is PolicyVerdict.ALLOW:
            return _outcome(action, PolicyVerdict.ALLOW, f"standing policy allows {action.value}")
        if type(approval) is not ActionApproval:
            return _outcome(action, PolicyVerdict.ASK, f"{action.value} requires explicit approval")
        if (
            approval.policy_id != self.policy_id
            or approval.policy_version != self.version
            or approval.action is not action
        ):
            return _outcome(
                action,
                PolicyVerdict.ASK,
                "approval does not bind this policy version and action",
            )
        return _outcome(
            action,
            PolicyVerdict.ALLOW,
            f"{action.value} approved by {approval.approved_by!r}",
        )


def _outcome(action: ActionClass, decision: PolicyVerdict, reason: str) -> StandingOutcome:
    return StandingOutcome(action=action, decision=decision, reasons=(reason,))


__all__ = [
    "ActionApproval",
    "PolicyVerdict",
    "StandingOutcome",
    "StandingPolicy",
]

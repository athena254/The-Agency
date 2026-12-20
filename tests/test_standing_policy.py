"""Standing policy: allow/deny/ask over action classes, bounded and fail-closed.

These are integration tests: the real kernel :class:`PolicyEngine` produces the
hard-gate :class:`Decision` and :class:`StandingPolicy` narrows it. Effects are
counted in the fixture so a refusal is proven by zero effects, not only by an
outcome value.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from pydantic import ValidationError

from agency.kernel.identity import Agent, Capability, TrustLevel
from agency.kernel.policies import ActionClass, Decision, Permission, PolicyEngine
from agency.kernel.standing_policy import (
    ActionApproval,
    PolicyVerdict,
    StandingPolicy,
)

_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_SCOPE = "workspace/synthetic"
_POLICY_ID = "owner-daily-driver"
_VERSION = 3


class _EffectCounter:
    """Counts performed effects; a refused action must leave it at zero."""

    def __init__(self) -> None:
        self.count = 0

    def attempt(
        self,
        policy: StandingPolicy,
        action: ActionClass,
        gate: Decision,
        approval: ActionApproval | None = None,
    ) -> bool:
        outcome = policy.evaluate(action, gate, approval=approval, now=_NOW)
        if not outcome.allowed:
            return False
        self.count += 1
        return True


def _agent() -> Agent:
    return Agent(
        id="research-1",
        name="research-1",
        domain="research",
        trust_level=TrustLevel.HIGH_TRUST,
        capabilities=[Capability(name="analyze", max_level=ActionClass.L5_DESTRUCTIVE)],
    )


def _gate(action: ActionClass, *, human_approved: bool = True) -> Decision:
    engine = PolicyEngine()
    engine.issue(
        Permission(
            agent_id="research-1",
            target_scope=_SCOPE,
            capabilities=["analyze"],
            human_approved=human_approved,
            time_limit=timedelta(minutes=30),
        )
    )
    return engine.evaluate(action, _agent(), _SCOPE)


def _approval(
    *,
    policy_id: str = _POLICY_ID,
    policy_version: int = _VERSION,
    action: ActionClass = ActionClass.L1_SAFE_ANALYSIS,
    approved_by: str = "owner",
) -> ActionApproval:
    return ActionApproval(
        policy_id=policy_id,
        policy_version=policy_version,
        action=action,
        approved_by=approved_by,
    )


def _policy(
    rules: dict[ActionClass, PolicyVerdict] | None = None,
    *,
    policy_id: str = _POLICY_ID,
    version: int = _VERSION,
    issued_at: datetime = _NOW - timedelta(hours=1),
    expires_at: datetime | None = _NOW + timedelta(hours=1),
) -> StandingPolicy:
    return StandingPolicy(
        policy_id=policy_id,
        version=version,
        issued_at=issued_at,
        expires_at=expires_at,
        rules={ActionClass.L1_SAFE_ANALYSIS: PolicyVerdict.ALLOW} if rules is None else rules,
    )


def test_denied_action_is_refused_before_any_effect() -> None:
    gate = _gate(ActionClass.L1_SAFE_ANALYSIS)
    assert gate.allowed is True
    policy = _policy({ActionClass.L1_SAFE_ANALYSIS: PolicyVerdict.DENY})
    effects = _EffectCounter()

    outcome = policy.evaluate(ActionClass.L1_SAFE_ANALYSIS, gate, now=_NOW)

    assert outcome.decision is PolicyVerdict.DENY
    assert outcome.allowed is False
    assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate) is False
    # An approval is irrelevant when the rule itself denies.
    assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate, _approval()) is False
    assert effects.count == 0


def test_ask_action_requires_explicit_approval() -> None:
    gate = _gate(ActionClass.L1_SAFE_ANALYSIS)
    policy = _policy({ActionClass.L1_SAFE_ANALYSIS: PolicyVerdict.ASK})
    effects = _EffectCounter()

    unapproved = policy.evaluate(ActionClass.L1_SAFE_ANALYSIS, gate, now=_NOW)
    assert unapproved.decision is PolicyVerdict.ASK
    assert unapproved.allowed is False
    assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate) is False
    assert effects.count == 0

    for wrong in (
        _approval(action=ActionClass.L2_CONTROLLED_TESTING),
        _approval(policy_version=_VERSION - 1),
        _approval(policy_id="other-policy"),
    ):
        assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate, wrong) is False
        assert effects.count == 0

    assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate, _approval()) is True
    assert effects.count == 1


def test_allowed_action_passes() -> None:
    gate = _gate(ActionClass.L1_SAFE_ANALYSIS)
    policy = _policy({ActionClass.L1_SAFE_ANALYSIS: PolicyVerdict.ALLOW})
    effects = _EffectCounter()

    outcome = policy.evaluate(ActionClass.L1_SAFE_ANALYSIS, gate, now=_NOW)

    assert outcome.decision is PolicyVerdict.ALLOW
    assert outcome.allowed is True
    assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate) is True
    assert effects.count == 1


@pytest.mark.parametrize(
    "expires_at",
    [_NOW, _NOW - timedelta(minutes=1)],
    ids=["at-expiry-boundary", "past-expiry"],
)
def test_expired_policy_fails_closed(expires_at: datetime) -> None:
    gate = _gate(ActionClass.L1_SAFE_ANALYSIS)
    policy = _policy(
        {ActionClass.L1_SAFE_ANALYSIS: PolicyVerdict.ALLOW},
        issued_at=_NOW - timedelta(hours=2),
        expires_at=expires_at,
    )
    effects = _EffectCounter()

    outcome = policy.evaluate(ActionClass.L1_SAFE_ANALYSIS, gate, now=_NOW)

    assert outcome.decision is PolicyVerdict.DENY
    assert effects.attempt(policy, ActionClass.L1_SAFE_ANALYSIS, gate) is False
    assert effects.count == 0


def test_unlisted_action_class_fails_closed() -> None:
    gate = _gate(ActionClass.L1_SAFE_ANALYSIS)
    assert gate.allowed is True
    policy = _policy({ActionClass.L2_CONTROLLED_TESTING: PolicyVerdict.ALLOW})

    outcome = policy.evaluate(ActionClass.L1_SAFE_ANALYSIS, gate, now=_NOW)

    assert outcome.decision is PolicyVerdict.DENY
    assert outcome.allowed is False


def _document() -> dict[str, object]:
    return {
        "policy_id": _POLICY_ID,
        "version": _VERSION,
        "issued_at": (_NOW - timedelta(hours=1)).isoformat(),
        "expires_at": (_NOW + timedelta(hours=1)).isoformat(),
        "rules": {ActionClass.L1_SAFE_ANALYSIS.value: PolicyVerdict.ALLOW.value},
    }


def _malformed_documents() -> list[object]:
    def document(**changes: object) -> dict[str, object]:
        values = _document()
        values.update(changes)
        return values

    return [
        pytest.param(document(policy_id=""), id="empty-id"),
        pytest.param(document(policy_id="   "), id="blank-id"),
        pytest.param(document(policy_id="has space"), id="id-with-space"),
        pytest.param(document(policy_id="p" * 129), id="oversized-id"),
        pytest.param(document(version=0), id="version-zero"),
        pytest.param(document(issued_at="2026-12-20T11:00:00"), id="naive-issued-at"),
        pytest.param(document(expires_at="2026-12-20T13:00:00"), id="naive-expires-at"),
        pytest.param(
            document(expires_at=(_NOW - timedelta(hours=1)).isoformat()),
            id="expiry-before-issue",
        ),
        pytest.param(
            document(expires_at=(_NOW + timedelta(days=367)).isoformat()),
            id="window-too-long",
        ),
        pytest.param(document(rules={"L9_UNKNOWN": "allow"}), id="unknown-action-class"),
        pytest.param(document(rules={"L1_SAFE_ANALYSIS": "maybe"}), id="unknown-verdict"),
        pytest.param(document(rules=["allow"]), id="rules-not-a-mapping"),
        pytest.param(document(owner="someone"), id="extra-field"),
        pytest.param({"rules": {}}, id="missing-id-and-version"),
    ]


@pytest.mark.parametrize("document", _malformed_documents())
def test_malformed_policy_fails_closed(document: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        StandingPolicy.model_validate(document)


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(
            {
                "policy_id": _POLICY_ID,
                "policy_version": _VERSION,
                "action": ActionClass.L1_SAFE_ANALYSIS.value,
                "approved_by": "",
            },
            id="blank-approver",
        ),
        pytest.param(
            {
                "policy_id": _POLICY_ID,
                "policy_version": 0,
                "action": ActionClass.L1_SAFE_ANALYSIS.value,
                "approved_by": "owner",
            },
            id="version-zero",
        ),
        pytest.param(
            {
                "policy_id": _POLICY_ID,
                "policy_version": _VERSION,
                "action": "L9_UNKNOWN",
                "approved_by": "owner",
            },
            id="unknown-action-class",
        ),
        pytest.param(
            {
                "policy_id": _POLICY_ID,
                "policy_version": _VERSION,
                "action": ActionClass.L1_SAFE_ANALYSIS.value,
                "approved_by": "owner",
                "scope": "*",
            },
            id="extra-field",
        ),
    ],
)
def test_malformed_approval_fails_closed(document: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ActionApproval.model_validate(document)


def test_policy_never_widens_a_hard_gate() -> None:
    permissive = _policy({action: PolicyVerdict.ALLOW for action in ActionClass})
    effects = _EffectCounter()

    # The kernel's human gate denies L4 without a human-approved permission.
    denied = _gate(ActionClass.L4_PRODUCTION, human_approved=False)
    assert denied.allowed is False
    assert effects.attempt(permissive, ActionClass.L4_PRODUCTION, denied) is False
    assert effects.count == 0

    # Nor can an ask approval override that denial.
    asking = _policy({ActionClass.L4_PRODUCTION: PolicyVerdict.ASK})
    approval = _approval(action=ActionClass.L4_PRODUCTION)
    assert effects.attempt(asking, ActionClass.L4_PRODUCTION, denied, approval) is False
    assert effects.count == 0

    # A forged gate object and a gate for another action are refused too.
    forged = cast(Decision, object())
    assert permissive.evaluate(ActionClass.L4_PRODUCTION, forged, now=_NOW).allowed is False
    other = _gate(ActionClass.L1_SAFE_ANALYSIS)
    assert other.allowed is True
    assert permissive.evaluate(ActionClass.L4_PRODUCTION, other, now=_NOW).allowed is False

    # Positive control: the same policy passes once the hard gate passes.
    allowed = _gate(ActionClass.L4_PRODUCTION)
    assert allowed.allowed is True
    assert effects.attempt(permissive, ActionClass.L4_PRODUCTION, allowed) is True
    assert effects.count == 1

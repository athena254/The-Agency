"""Pure delegation-policy tests (zero side effects on every denial)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from agency.kernel.delegation_policy import (
    DelegationContext,
    DelegationRefused,
    classify_delegation_expiry,
    delegation_replay_key,
    require_delegation,
    validate_delegation,
)
from agency.kernel.identity import IdentitySource, Role, TaskBinding, utcnow
from agency.kernel.tasks import TaskStatus


def _ctx(
    role: Role,
    *,
    name: str = "a",
    domain: str = "coding",
    owner: str = "owner-1",
    parent: str | None = None,
    blueprint: str = "",
    revoked: bool = False,
    binding: TaskBinding | None = None,
) -> DelegationContext:
    return DelegationContext(
        agent_id=name,
        role=role,
        domain=domain,
        owner_id=owner,
        parent_id=parent,
        blueprint_id=blueprint,
        revoked=revoked,
        binding=binding,
    )


def _subagent_binding(parent_task: str = "parent-task") -> TaskBinding:
    return TaskBinding(
        task_id="child-task",
        parent_task_id=parent_task,
        deadline=utcnow() + timedelta(minutes=5),
        budget=4,
        scope="file:src/a.py",
    )


def test_domain_to_specialized_allowed() -> None:
    domain = _ctx(Role.DOMAIN, name="dom", blueprint="dom-coding")
    specialized = _ctx(
        Role.SPECIALIZED, name="spec", parent="dom-coding", blueprint="spec-frontend"
    )
    decision = validate_delegation(domain, specialized)
    assert decision.admitted is True, decision.reason
    require_delegation(domain, specialized)


def test_specialized_to_one_subagent_allowed() -> None:
    specialized = _ctx(Role.SPECIALIZED, name="spec", blueprint="spec-frontend")
    sub = _ctx(
        Role.SUBAGENT,
        name="leaf",
        parent="spec-frontend",
        binding=_subagent_binding("parent"),
    )
    assert validate_delegation(specialized, sub, parent_task_id="parent").admitted is True


def test_denied_extra_level_from_subagent() -> None:
    leaf = _ctx(Role.SUBAGENT, name="leaf", parent="spec", binding=_subagent_binding())
    other = _ctx(Role.SPECIALIZED, name="other", parent="dom")
    decision = validate_delegation(leaf, other)
    assert decision.admitted is False
    assert decision.code == "subagent_is_leaf"
    with pytest.raises(DelegationRefused, match="subagent cannot delegate"):
        require_delegation(leaf, other)


def test_denied_cross_domain_and_cross_owner() -> None:
    coding = _ctx(Role.DOMAIN, name="dom", domain="coding", blueprint="dom-coding")
    research = _ctx(
        Role.SPECIALIZED,
        name="spec",
        domain="research",
        owner="owner-2",
        parent="dom-coding",
    )
    decision = validate_delegation(coding, research)
    assert decision.admitted is False
    assert decision.code in {"cross_owner", "cross_domain"}


def test_denied_revoked_parent_and_target() -> None:
    domain = _ctx(Role.DOMAIN, name="dom", blueprint="dom-coding")
    specialized = _ctx(Role.SPECIALIZED, name="spec", parent="dom-coding", revoked=True)
    assert validate_delegation(domain, specialized).code == "revoked_target"
    revoked_domain = _ctx(Role.DOMAIN, name="dom", blueprint="dom-coding", revoked=True)
    assert validate_delegation(revoked_domain, specialized).code == "revoked_target"
    assert (
        validate_delegation(
            revoked_domain,
            _ctx(Role.SPECIALIZED, name="spec2", parent="dom-coding"),
        ).code
        == "revoked_parent"
    )


def test_denied_expired_or_unbounded_subagent() -> None:
    specialized = _ctx(Role.SPECIALIZED, name="spec", blueprint="spec")
    expired = _ctx(
        Role.SUBAGENT,
        name="old",
        parent="spec",
        binding=TaskBinding(
            task_id="child",
            parent_task_id="parent",
            deadline=utcnow() - timedelta(seconds=1),
            budget=3,
        ),
    )
    assert (
        validate_delegation(specialized, expired, parent_task_id="parent").code
        == "subagent_lease_expired"
    )
    unbounded = _ctx(
        Role.SUBAGENT,
        name="no-budget",
        parent="spec",
        binding=TaskBinding(
            task_id="child",
            parent_task_id="parent",
            deadline=utcnow() + timedelta(minutes=5),
        ),
    )
    assert (
        validate_delegation(specialized, unbounded, parent_task_id="parent").code
        == "subagent_requires_budget"
    )


def test_unclassified_identities_fail_closed() -> None:
    legacy_parent = _ctx(Role.UNCLASSIFIED, name="legacy")
    legacy_target = _ctx(Role.UNCLASSIFIED, name="worker")
    assert validate_delegation(legacy_parent, legacy_target).code == "unclassified_parent"
    domain = _ctx(Role.DOMAIN, name="dom", blueprint="dom")
    assert validate_delegation(domain, legacy_target).code == "unclassified_target"


def test_replay_key_is_stable_and_scope_sensitive() -> None:
    a = delegation_replay_key("parent", "target", "scope")
    assert a == delegation_replay_key(" parent ", " target ", " scope ")
    assert a != delegation_replay_key("parent", "target", "other scope")
    assert a != delegation_replay_key("parent2", "target", "scope")


def test_expiry_is_distinguished_from_uncertain_side_effects() -> None:
    assert classify_delegation_expiry(TaskStatus.PENDING) == "expired"
    assert classify_delegation_expiry("pending", reached_running=True) == "uncertain"
    assert classify_delegation_expiry("pending", receipt_present=True) == "uncertain"
    assert classify_delegation_expiry("running") == "uncertain"
    assert classify_delegation_expiry("pending", heartbeat_refreshed=True) == "uncertain"
    assert classify_delegation_expiry("pending", generation_advanced=True) == "uncertain"


def test_delegation_context_reads_typed_identity_facts() -> None:
    from agency.kernel.identity import Agent

    agent = Agent(
        id="a1",
        name="spec",
        domain="coding",
        role=Role.SPECIALIZED,
        owner_id="owner-1",
        parent_id="dom-1",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        metadata={"blueprint_id": "spec-frontend"},
    )
    ctx = DelegationContext.from_agent(agent)
    assert ctx.agent_id == "a1"
    assert ctx.role is Role.SPECIALIZED
    assert ctx.blueprint_id == "spec-frontend"
    assert ctx.parent_id == "dom-1"

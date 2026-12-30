"""Direct skill resource checks in an isolated registry."""

from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from agency.skills.executor import OperationRegistry, SkillExecutor
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus

SPEC = SkillSpec(
    "count",
    "1.0.0",
    "Count",
    "Count records",
    permissions=("read",),
    implementation="count.records",
    provenance="fixture",
)


def test_direct_publication_requires_guard_even_with_approver() -> None:
    guard = Mock(side_effect=PermissionError("denied"))
    registry = SkillRegistry(":memory:", {"read"}, resource_guard=guard)
    try:
        registry.register(SPEC)
        pin = SPEC.skill_id, SPEC.version
        testing = registry.transition(*pin, SkillStatus.TESTING)
        events = registry.list_events(*pin)
        with pytest.raises(PermissionError, match="denied"):
            registry.transition(*pin, "APPROVED", "tested", approver="reviewer")
        assert registry.get(*pin) == testing
        assert registry.list_events(*pin) == events
        guard.side_effect = None
        approved = registry.transition(*pin, SkillStatus.APPROVED, "tested", approver="reviewer")
        approval = call(
            "skill.approve",
            {"skill": testing.to_dict(), "evidence": "tested", "approver": "reviewer"},
        )
        assert guard.call_args_list == [approval, approval]
        guard.reset_mock()
        guard.side_effect = PermissionError("denied")
        events = registry.list_events(*pin)
        with pytest.raises(PermissionError, match="denied"):
            registry.transition(
                *pin, SkillStatus.PUBLISHED, "review", approver="alice", authorizer=lambda *_: True
            )
        assert registry.get(*pin) == approved
        assert registry.list_events(*pin) == events
        guard.side_effect = None
        assert registry.publish(*pin, "review", approver="alice").status is SkillStatus.PUBLISHED
        check = call(
            "skill.publish",
            {"skill": approved.to_dict(), "evidence": "review", "approver": "alice"},
        )
        assert guard.call_args_list == [check, check]
    finally:
        registry.close()


@pytest.mark.parametrize("registry_allows", [True, False])
def test_neither_publication_authorizer_can_override_a_denial(registry_allows: bool) -> None:
    guard = Mock()
    registry = SkillRegistry(
        ":memory:", {"read"}, publish_authorizer=lambda *_: registry_allows, resource_guard=guard
    )
    try:
        for status in (SkillStatus.APPROVED, SkillStatus.PUBLISHED):
            with pytest.raises(ValueError, match="DRAFT"):
                registry.register(replace(SPEC, status=status))
        registry.register(SPEC)
        pin = SPEC.skill_id, SPEC.version
        registry.transition(*pin, SkillStatus.TESTING)
        approved = registry.transition(*pin, SkillStatus.APPROVED, "tested", approver="reviewer")
        events = registry.list_events(*pin)
        guard.reset_mock()
        with pytest.raises(ValueError, match="denied by authorizer"):
            registry.publish(
                *pin, "review", approver="alice", authorizer=lambda *_: not registry_allows
            )
        guard.assert_not_called()
        assert registry.get(*pin) == approved
        assert registry.list_events(*pin) == events
    finally:
        registry.close()


def test_published_skill_needs_independent_execution_grant() -> None:
    published = replace(SPEC, status=SkillStatus.PUBLISHED)
    operation = Mock(return_value=1)
    operations = OperationRegistry()
    operations.register(published.implementation, operation)
    guard = Mock(side_effect=PermissionError("denied"))
    executor = SkillExecutor(operations, frozenset({"read"}), resource_guard=guard)
    inputs = {"records": [1]}
    with pytest.raises(PermissionError, match="denied"):
        executor.run(published, inputs)
    guard.assert_called_once_with("skill.execute", {"skill": published.to_dict(), "inputs": inputs})
    operation.assert_not_called()
    guard.side_effect = None
    assert executor.run(published, inputs).output == 1
    operation.assert_called_once_with(inputs)

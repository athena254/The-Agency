"""Direct factory calls respect optional resource authorization."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from agency.factory.service import AgentFactory, Blueprint
from agency.kernel.identity import IdentitySource, Role


def _draft(factory: AgentFactory, version: str = "1.0.0") -> Blueprint:
    return factory.create(
        blueprint_id="analyst",
        version=version,
        name="Analyst",
        domain="research",
        capabilities=["inspect"],
        role=Role.DOMAIN,
        owner_id="owner-a",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        creator="creator",
    )


def _payload(bp: Blueprint) -> dict[str, Any]:
    return {k: v for k, v in bp.to_dict().items() if k not in {"created_at", "updated_at"}}


def test_guard_before_create_activate_reversion_and_recovery(tmp_path: Path) -> None:
    path = str(tmp_path / "factory.db")
    guard = Mock(side_effect=PermissionError)
    options: dict[str, Any] = {
        "authorizer": lambda *_: True,
        "resource_guard": guard,
        "allowed_capabilities": {"inspect"},
    }
    key = ("analyst", "1.0.0")
    factory = AgentFactory(path, **options)
    try:
        with pytest.raises(PermissionError):
            _draft(factory)
        assert factory.list_ids() == []

        guard.side_effect = None
        draft = _draft(factory)
        guard.assert_called_with("factory.create", _payload(draft))
        approved = factory.approve(*key, approver="lead", evidence="review")
        guard.side_effect = PermissionError
        with pytest.raises(PermissionError):
            factory.activate(*key)
        assert factory.get(*key) == approved
        guard.side_effect = None
        agent = factory.activate(*key)
        guard.assert_called_with("factory.activate", _payload(approved))
        active = factory.get(*key)

        new = _draft(factory, "2.0.0")
        replacement = factory.approve("analyst", new.version, approver="lead", evidence="review")
        guard.side_effect = PermissionError
        with pytest.raises(PermissionError):
            factory.reversion("analyst", new.version, active.version, evidence="upgrade")
        guard.assert_called_with(
            "factory.reversion",
            dict(
                _payload(replacement),
                old_version=active.version,
                old_runtime_id=agent.id,
                evidence="upgrade",
            ),
        )
        assert factory.get(*key) == active
        assert factory.kernel_registry.get(agent.id) is agent
        assert not agent.revoked
        events = factory.list_events(*key)
    finally:
        factory.close()

    restarted = AgentFactory(path, **options)
    try:
        with pytest.raises(PermissionError):
            restarted.recover_active(*key, actor="lead", evidence="restart")
        assert restarted.kernel_registry.get(agent.id) is None
        assert restarted.runtime_registry.get_agent(agent.id) is None
        assert restarted.list_events(*key) == events
        guard.side_effect = None
        recovered = restarted.recover_active(*key, actor="lead", evidence="restart")
        guard.assert_called_with(
            "factory.recover", dict(_payload(active), actor="lead", evidence="restart")
        )
        assert recovered.id == agent.id
    finally:
        restarted.close()


def test_guard_before_approval_and_live_classification(tmp_path: Path) -> None:
    guard = Mock()
    factory = AgentFactory(
        str(tmp_path / "legacy.db"), authorizer=lambda *_: True, resource_guard=guard
    )
    key = ("legacy", "1.0.0")
    try:
        draft = factory.create(*key, name="Legacy", domain="research", creator="creator")
        events = factory.list_events(*key)
        guard.reset_mock()
        guard.side_effect = PermissionError
        with pytest.raises(ValueError, match="self-approval"):
            factory.approve(*key, approver="creator", evidence="review")
        guard.assert_not_called()
        with pytest.raises(PermissionError):
            factory.approve(*key, approver=" lead ", evidence="review")
        guard.assert_called_once_with(
            "factory.approve", dict(_payload(draft), approver="lead", evidence="review")
        )
        assert factory.get(*key) == draft
        assert factory.list_events(*key) == events

        guard.side_effect = None
        factory.approve(*key, approver="lead", evidence="review")
        live = factory.activate(*key)
        active = factory.get(*key)
        events = factory.list_events(*key)
        guard.side_effect = PermissionError

        def classify() -> Blueprint:
            return factory.classify(
                *key, role=Role.DOMAIN, owner_id="owner-a", actor=" lead ", evidence="mapping"
            )

        with pytest.raises(PermissionError):
            classify()
        assert factory.get(*key) == active
        assert factory.list_events(*key) == events
        assert factory.kernel_registry.get(live.id) is live
        assert factory.runtime_registry.get_agent(live.id).agent is live
        guard.side_effect = None
        typed = classify()
        guard.assert_called_with(
            "factory.classify",
            dict(_payload(typed), actor="lead", classification_evidence="mapping"),
        )
        assert typed.evidence == "review"
        assert factory.kernel_registry.get(live.id).role is Role.DOMAIN
        guard.reset_mock()
        guard.side_effect = PermissionError
        factory.revoke(*key, evidence="emergency stop")
        guard.assert_not_called()
    finally:
        factory.close()


def test_classification_invalidates_pending_draft_approval(tmp_path: Path) -> None:
    path = str(tmp_path / "legacy.db")
    key = ("legacy", "1.0.0")
    other = AgentFactory(path, authorizer=lambda *_: True)

    def classify_during_review(action: str, payload: Any) -> None:
        assert action == "factory.approve"
        assert payload["role"] == Role.UNCLASSIFIED.value
        other.classify(*key, role=Role.DOMAIN, owner_id="owner-a", actor="lead", evidence="mapping")

    factory = AgentFactory(path, authorizer=lambda *_: True, resource_guard=classify_during_review)
    try:
        draft = other.create(*key, name="Legacy", domain="research", creator="creator")
        with pytest.raises(ValueError, match="concurrent"):
            factory.approve(*key, approver="lead", evidence="review")
        current = factory.get(*key)
        assert current.role is Role.DOMAIN
        assert current.status == draft.status
    finally:
        factory.close()
        other.close()

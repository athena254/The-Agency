"""Bounded online promotion: configured non-self authorizer, fail-closed gates."""

from __future__ import annotations

from agency.agents.registry import AgentRegistry as RuntimeRegistry
from agency.autonomy.factory_auto import (
    AUTO_APPROVAL_PERMISSIONS,
    AUTO_APPROVER,
    AUTO_CREATOR,
    configure_auto_authorizer,
)
from agency.factory.service import AgentFactory
from agency.kernel.registry import AgentRegistry as KernelRegistry


def _factory(authorizer: object = None) -> AgentFactory:
    return AgentFactory(
        ":memory:",
        kernel_registry=KernelRegistry(),
        runtime_registry=RuntimeRegistry(),
        authorizer=authorizer,  # type: ignore[arg-type]
    )


def test_auto_authorizer_is_bounded_and_non_self() -> None:
    factory = _factory()
    configure_auto_authorizer(factory)
    authorizer = factory._authorizer

    assert authorizer is not None
    assert authorizer(AUTO_APPROVER, "agent.approve") is True
    assert authorizer(AUTO_APPROVER, "agent.self_improve") is True
    assert authorizer(AUTO_CREATOR, "agent.approve") is False
    assert authorizer(AUTO_APPROVER, "agent.approve_all") is False
    factory.close()


def test_existing_human_authorizer_is_not_replaced() -> None:
    human = lambda actor, permission: actor == "human"
    factory = _factory(human)
    configure_auto_authorizer(factory)

    assert factory._authorizer is human
    factory.close()


def test_promotion_permissions_are_exactly_two() -> None:
    assert AUTO_APPROVAL_PERMISSIONS == frozenset({"agent.approve", "agent.self_improve"})


def test_api_built_factory_accepts_bounded_auto_promotion() -> None:
    from agency.api.server import _build_requested_agent_service

    service = _build_requested_agent_service(KernelRegistry(), RuntimeRegistry())
    authorizer = service._factory._authorizer
    assert authorizer is not None
    assert authorizer(AUTO_APPROVER, "agent.approve") is True
    assert authorizer(AUTO_APPROVER, "agent.self_improve") is True
    assert authorizer("untrusted", "agent.approve") is False
    assert service._self_improve_authorizer is not None
    assert service._self_improve_authorizer(AUTO_APPROVER, "agent.self_improve") is True

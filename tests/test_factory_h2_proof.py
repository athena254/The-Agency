"""H-2 proof tests: legacy migration, Butler singleton, parent resolution.

Wave-0 PARTIAL verdicts (gaps.md:596): a pre-upgrade unclassified ACTIVE
default row must be classified explicitly at startup instead of aborting
recovery; two activated Butler versions for one owner must leave exactly
ONE active Butler; parent lookup after a Domain Agent version replacement
must never select the revoked parent.
"""

from __future__ import annotations

import pytest

from agency.factory.default_agents import (
    DEFAULT_AGENT_CREATOR,
    DEFAULT_AGENT_OWNER,
    default_agent_blueprint_id,
    default_agent_prompt_refs,
    seed_default_agent_blueprints,
)
from agency.factory.requested_agent import RequestedAgentRequest, RequestedAgentService
from agency.factory.service import BlueprintStatus
from agency.kernel.identity import Agent, IdentitySource, Role
from agency.kernel.registry import AgentRegistry as KernelRegistry
from agency.skills.registry import SkillRegistry
from tests.test_factory_default_agents import _default_factory


def _allow_all(actor: str, permission: str) -> bool:
    return permission in {"agent.approve", "agent.recover", "agent.classify"}


# --------------------------------------------------------------------------- #
# H-2(a): pre-upgrade unclassified ACTIVE default row at startup
# --------------------------------------------------------------------------- #


def test_startup_classifies_unclassified_active_default_without_aborting(tmp_path) -> None:
    """Restart seeding classifies the legacy row (DOMAIN/owner/source) and
    recovers the same runtime identity instead of raising at recover_active."""
    factory, prompts = _default_factory(tmp_path, authorizer=_allow_all)
    research_id = default_agent_blueprint_id("research")
    try:
        factory.create(
            research_id,
            "1.0.0",
            research_id,
            domain="research",
            capabilities=["research", "respond"],
            prompt_refs=default_agent_prompt_refs("research"),
            creator=DEFAULT_AGENT_CREATOR,
        )
        assert factory.get(research_id, "1.0.0").role is Role.UNCLASSIFIED
        factory.approve(
            research_id, "1.0.0", approver="human-lead", evidence="legacy import approved"
        )
        legacy_agent = factory.activate(research_id, "1.0.0")
    finally:
        factory.close()
        prompts.close()

    # Restart: same persisted DBs, fresh in-memory kernel/runtime registries.
    restarted_factory, restarted_prompts = _default_factory(tmp_path, authorizer=_allow_all)
    try:
        issued = seed_default_agent_blueprints(
            restarted_factory, restarted_prompts, _allow_all, approver="human-lead"
        )
        bp = restarted_factory.get(research_id, "1.0.0")
        assert bp.role is Role.DOMAIN
        assert bp.owner_id == DEFAULT_AGENT_OWNER
        assert bp.identity_source is IdentitySource.FACTORY_BLUEPRINT
        assert issued["research"].id == legacy_agent.id
        assert issued["research"].role is Role.DOMAIN
        assert restarted_factory.kernel_registry.get(legacy_agent.id) is not None
        assert restarted_factory.kernel_registry.get(legacy_agent.id).revoked is False
        classify_events = [
            event
            for event in restarted_factory.list_events(research_id, "1.0.0")
            if "classified" in event["evidence"]
        ]
        assert classify_events and classify_events[0]["actor"] == "human-lead"
    finally:
        restarted_factory.close()
        restarted_prompts.close()


# --------------------------------------------------------------------------- #
# H-2(b): singleton Butler — second activation supersedes the first
# --------------------------------------------------------------------------- #


def test_second_butler_activation_supersedes_first_exactly_one_active(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path, authorizer=_allow_all)
    try:
        for version in ("1.0.0", "1.0.1"):
            factory.create(
                "butler",
                version,
                "butler",
                domain="general",
                capabilities=["respond"],
                role=Role.BUTLER,
                owner_id="owner-1",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                creator="maker",
            )
            factory.approve("butler", version, approver="approver-1", evidence="approved")
        first = factory.activate("butler", "1.0.0")
        second = factory.activate("butler", "1.0.1")

        assert factory.get("butler", "1.0.0").status is BlueprintStatus.REVOKED
        assert factory.get("butler", "1.0.1").status is BlueprintStatus.ACTIVE
        active_butlers = [
            agent
            for agent in factory.kernel_registry.list_agents()
            if agent.role is Role.BUTLER and agent.owner_id == "owner-1"
        ]
        assert [agent.id for agent in active_butlers] == [second.id]
        assert factory.kernel_registry.get(first.id).revoked is True

        # A second, distinct Butler blueprint for the same owner is refused
        # at approval: the singleton survives across blueprint ids too.
        factory.create(
            "butler-two",
            "1.0.0",
            "butler-two",
            domain="general",
            capabilities=["respond"],
            role=Role.BUTLER,
            owner_id="owner-1",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            creator="maker",
        )
        with pytest.raises(ValueError, match="singleton"):
            factory.approve("butler-two", "1.0.0", approver="approver-1", evidence="approved")
    finally:
        factory.close()
        prompts.close()


# --------------------------------------------------------------------------- #
# H-2(c): parent lookup after Domain Agent version replacement
# --------------------------------------------------------------------------- #


def test_specialty_issuance_after_parent_upgrade_resolves_active_parent(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path, authorizer=_allow_all)
    try:
        issued = seed_default_agent_blueprints(factory, prompts, _allow_all, approver="human-lead")
        old_parent = issued["research"]
        bid = default_agent_blueprint_id("research")
        factory.create(
            bid,
            "1.0.1",
            bid,
            domain="research",
            capabilities=["research", "respond"],
            prompt_refs=default_agent_prompt_refs("research"),
            role=Role.DOMAIN,
            owner_id=DEFAULT_AGENT_OWNER,
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            creator=DEFAULT_AGENT_CREATOR,
        )
        factory.approve(bid, "1.0.1", approver="human-lead", evidence="parent upgrade")
        new_parent = factory.reversion(bid, "1.0.1", "1.0.0", evidence="parent upgrade")
        assert factory.kernel_registry.get(old_parent.id).revoked is True

        # Factory specialty issuance binds to the ACTIVE parent revision.
        factory.create(
            "spec-after-upgrade",
            "1.0.0",
            "spec-after-upgrade",
            domain="research",
            capabilities=["research", "respond"],
            role=Role.SPECIALIZED,
            owner_id=DEFAULT_AGENT_OWNER,
            parent_id=bid,
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            creator="maker",
        )
        factory.approve("spec-after-upgrade", "1.0.0", approver="approver-1", evidence="approved")
        child = factory.activate("spec-after-upgrade", "1.0.0")
        assert child.parent_id == bid
        assert factory.kernel_registry.get(child.id) is not None

        # Requested-agent parent resolution (explicit blueprint parent_id)
        # selects the active revision, never the revoked one.
        skills = SkillRegistry(str(tmp_path / "skills.db"))
        try:
            service = RequestedAgentService(
                factory=factory,
                prompt_registry=prompts,
                skill_registry=skills,
                kernel_registry=factory.kernel_registry,
            )
            parent = service._require_domain_parent(
                RequestedAgentRequest(
                    blueprint_id="spec-explicit",
                    name="Explicit",
                    purpose="bounded research specialty",
                    creator="danny",
                    domain="research",
                    parent_id=bid,
                )
            )
            assert parent.id == new_parent.id
            assert parent.revoked is False
        finally:
            skills.close()
    finally:
        factory.close()
        prompts.close()


def test_kernel_registry_child_registration_resolves_active_parent_not_revoked() -> None:
    """Registering a child by parent blueprint id after an upgrade must skip
    the revoked earlier revision and bind to the active parent."""
    registry = KernelRegistry()
    old_parent = registry.register(
        Agent(
            id="parent-v1",
            name="Research v1",
            domain="research",
            role=Role.DOMAIN,
            owner_id="owner-1",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "coding-agent"},
        )
    )
    registry.revoke(old_parent.id)
    new_parent = registry.register(
        Agent(
            id="parent-v2",
            name="Research v2",
            domain="research",
            role=Role.DOMAIN,
            owner_id="owner-1",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "coding-agent"},
        )
    )
    child = registry.register(
        Agent(
            id="child-1",
            name="Child",
            domain="research",
            role=Role.SPECIALIZED,
            owner_id="owner-1",
            parent_id="coding-agent",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "spec-1"},
        )
    )
    assert child.id == "child-1"
    assert registry.get(new_parent.id).revoked is False

    # With only a revoked revision present, issuance is still refused.
    revoked_only = KernelRegistry()
    revoked_only.register(
        Agent(
            id="parent-dead",
            name="Research dead",
            domain="research",
            role=Role.DOMAIN,
            owner_id="owner-1",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "coding-agent"},
        )
    )
    revoked_only.revoke("parent-dead")
    with pytest.raises(ValueError, match="parent identity is revoked"):
        revoked_only.register(
            Agent(
                id="child-2",
                name="Child",
                domain="research",
                role=Role.SPECIALIZED,
                owner_id="owner-1",
                parent_id="coding-agent",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                metadata={"blueprint_id": "spec-2"},
            )
        )

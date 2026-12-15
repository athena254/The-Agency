"""H-2a governor wiring: seed pre-gate, API authorizer, butler lifespan.

The governed default-agent seeding needs one authorizer that grants the
approver all three lifecycle permissions (approve/recover/classify):
``AgentFactory`` re-checks ``agent.classify`` at classify time and
``agent.recover`` at recovery, so an approve-only authorizer could write
blueprints that a later restart could neither classify nor recover.
"""

from __future__ import annotations

import pytest

from agency.agents.registry import AgentRegistry as RuntimeAgentRegistry
from agency.autonomy.factory_auto import AUTO_APPROVER
from agency.factory.default_agents import (
    DEFAULT_AGENT_DOMAINS,
    default_agent_blueprint_id,
    seed_default_agent_blueprints,
)
from agency.kernel.registry import AgentRegistry as KernelRegistry
from tests.test_factory_default_agents import _default_factory

GOVERNOR_PERMISSIONS = frozenset({"agent.approve", "agent.recover", "agent.classify"})


def _governor(actor: str, permission: str) -> bool:
    return actor == "governor-1" and permission in GOVERNOR_PERMISSIONS


@pytest.mark.parametrize("missing", sorted(GOVERNOR_PERMISSIONS))
def test_seed_pregate_requires_all_three_permissions_before_any_write(tmp_path, missing) -> None:
    factory, prompts = _default_factory(tmp_path, authorizer=_governor)
    create_calls: list[tuple] = []
    real_create = factory.create

    def spy_create(*args, **kwargs):  # type: ignore[no-untyped-def]
        create_calls.append(args)
        return real_create(*args, **kwargs)

    factory.create = spy_create  # type: ignore[method-assign]
    try:
        with pytest.raises(PermissionError, match=missing):
            seed_default_agent_blueprints(
                factory,
                prompts,
                lambda actor, permission: (
                    actor == "governor-1" and permission in GOVERNOR_PERMISSIONS - {missing}
                ),
                approver="governor-1",
            )
        assert create_calls == []
        assert factory.list_versions(default_agent_blueprint_id(DEFAULT_AGENT_DOMAINS[0])) == []
    finally:
        factory.close()
        prompts.close()


def test_seed_with_governor_granting_all_three_permissions_seeds(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path, authorizer=_governor)
    try:
        issued = seed_default_agent_blueprints(factory, prompts, _governor, approver="governor-1")
        assert set(issued) == set(DEFAULT_AGENT_DOMAINS)
        for agent in issued.values():
            assert agent.metadata["factory"] == "agent-factory-v1"
    finally:
        factory.close()
        prompts.close()


def test_api_governor_authorizer_grants_three_to_env_approver_only(tmp_path, monkeypatch) -> None:
    from agency.api.server import _build_requested_agent_service

    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "gov-actor")
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(tmp_path / "skills.db"))
    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_ATTESTATION_DB", str(tmp_path / "attestations.db"))
    service = _build_requested_agent_service(KernelRegistry(), RuntimeAgentRegistry())
    try:
        authorizer = service._factory._authorizer
        assert authorizer is not None
        for permission in GOVERNOR_PERMISSIONS:
            assert authorizer("gov-actor", permission) is True
            assert authorizer("someone-else", permission) is False
        # The autonomy auto-approver never gains classify/recover.
        assert authorizer(AUTO_APPROVER, "agent.classify") is False
        assert authorizer(AUTO_APPROVER, "agent.recover") is False
        assert authorizer(AUTO_APPROVER, "agent.approve") is True
        assert authorizer(AUTO_APPROVER, "agent.self_improve") is True
    finally:
        service._factory.close()
        service._prompt_registry.close()
        service._skill_registry.close()


@pytest.mark.asyncio
async def test_butler_lifespan_wires_governed_seeding_not_legacy(tmp_path, monkeypatch) -> None:
    from agency.butler.server import create_app, lifespan
    from agency.orchestrator import AgencyOrchestrator

    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "butler-governor")
    app = create_app()
    app.state.orchestrator = AgencyOrchestrator(memory_db_path=":memory:")
    async with lifespan(app):
        service = app.state.butler
        assert service is not None
        assert service._factory is not None
        assert service._prompt_registry is not None
        assert service._seed_approver == "butler-governor"
        assert service._seed_authorizer is not None
        for permission in GOVERNOR_PERMISSIONS:
            assert service._seed_authorizer("butler-governor", permission) is True
            assert service._seed_authorizer("someone-else", permission) is False
        factory_agents = {
            a.domain: a for a in service.router.list_agents() if "factory" in a.metadata
        }
        assert set(factory_agents) == set(DEFAULT_AGENT_DOMAINS)
        for agent in factory_agents.values():
            assert agent.metadata["factory"] == "agent-factory-v1"
            assert agent.metadata.get("system_prompt")

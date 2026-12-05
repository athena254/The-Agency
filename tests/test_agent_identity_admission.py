"""Phase 2 entry-point coverage for the shared identity admission gate.

Every creator must resolve to an approved role + identity source before its
identity can appear in the kernel, the runtime directory or the Butler router.
These tests exercise each named ingress and the three-store audit.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from agency.agents.coding_identity import register_coding_agent
from agency.agents.install import apply_install_plan, install
from agency.agents.registry import AgentRegistry as RuntimeRegistry
from agency.butler.router import MessageRouter
from agency.butler.service import ButlerService
from agency.factory.manager import InstalledAgent
from agency.kernel.identity import Agent, IdentitySource, Role, TaskBinding
from agency.kernel.identity_admission import (
    assert_admissible,
    audit_active_identities,
    require_admissible,
)
from agency.kernel.registry import AgentRegistry as KernelRegistry
from tests.test_agent_intake_enablement import (
    ENABLE_ENV,
    FINALITY_PROOF,
    FINALITY_STATE,
    _app,
    _client,
    _genesis,
    _grant_header,
)


def _domain_agent(
    agent_id: str = "research-agent",
    *,
    owner: str = "owner-default",
    domain: str = "research",
    source: IdentitySource = IdentitySource.FACTORY_BLUEPRINT,
) -> Agent:
    return Agent(
        id=agent_id,
        name=agent_id,
        domain=domain,
        role=Role.DOMAIN,
        owner_id=owner,
        identity_source=source,
        metadata={"blueprint_id": agent_id},
    )


# ------------------------------------------------------------------ #
# Pure admission policy
# ------------------------------------------------------------------ #


def test_assert_admissible_rejects_unclassified_unknown_and_fixture() -> None:
    base = Agent(name="x", domain="coding")
    assert assert_admissible(base).code == "unclassified_role"
    typed = Agent(
        name="x",
        domain="coding",
        role=Role.DOMAIN,
        owner_id="owner-default",
        identity_source=IdentitySource.UNKNOWN,
    )
    assert assert_admissible(typed).code == "unknown_source"
    fixture = typed.model_copy(update={"identity_source": IdentitySource.FIXTURE})
    assert assert_admissible(fixture).code == "fixture_source"
    assert assert_admissible(_domain_agent()).admitted is True


def test_assert_admissible_rejects_wrong_parent_role_cross_owner_and_revoked() -> None:
    domain = _domain_agent()
    specialized = Agent(
        id="frontend",
        name="frontend",
        domain="research",
        role=Role.SPECIALIZED,
        owner_id="owner-default",
        parent_id="research-agent",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
    )
    assert assert_admissible(specialized, existing=[domain]).admitted is True

    wrong_role = domain.model_copy(update={"role": Role.SPECIALIZED})
    assert assert_admissible(specialized, existing=[wrong_role]).code == "invalid_role_contract"
    cross_owner = domain.model_copy(update={"owner_id": "other-owner"})
    assert assert_admissible(specialized, existing=[cross_owner]).code == "invalid_role_contract"
    revoked = domain.model_copy(update={"revoked": True})
    assert assert_admissible(specialized, existing=[revoked]).code == "invalid_role_contract"


def test_assert_admissible_rejects_duplicate_singleton_and_retired_domain() -> None:
    first = Agent(
        id="butler-1",
        name="butler",
        domain="general",
        role=Role.BUTLER,
        owner_id="owner-default",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
    )
    second = first.model_copy(update={"id": "butler-2"})
    assert assert_admissible(first, existing=[first]).admitted is True
    decision = assert_admissible(second, existing=[first, second])
    assert decision.code == "duplicate_singleton"

    retired = _domain_agent(domain="general")
    assert assert_admissible(retired, existing=[retired]).code == "retired_domain"

    with pytest.raises(ValueError, match="identity not admitted"):
        require_admissible(base := Agent(name="x", domain="coding"), existing=[base])


def test_subagent_lease_is_checked_at_admission() -> None:
    specialized = Agent(
        id="frontend",
        name="frontend",
        domain="coding",
        role=Role.SPECIALIZED,
        owner_id="owner-default",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        metadata={"blueprint_id": "frontend"},
    )
    subagent = Agent(
        id="sub-1",
        name="sub",
        domain="coding",
        role=Role.SUBAGENT,
        owner_id="owner-default",
        parent_id="frontend",
        identity_source=IdentitySource.APPROVED_PROFILE,
        task_binding=TaskBinding(
            task_id="t-1",
            parent_task_id="parent-1",
            deadline=datetime.now(UTC) + timedelta(minutes=5),
            budget=3,
        ),
    )
    assert assert_admissible(subagent, existing=[specialized]).admitted is True
    expired = subagent.model_copy(
        update={
            "task_binding": TaskBinding(
                task_id="t-1",
                parent_task_id="parent-1",
                deadline=datetime.now(UTC) - timedelta(minutes=5),
                budget=3,
            )
        }
    )
    assert assert_admissible(expired, existing=[specialized]).code == "invalid_role_contract"


def test_audit_quarantines_all_three_stores_but_retains_history() -> None:
    kernel = KernelRegistry()
    runtime = RuntimeRegistry()
    router = MessageRouter()
    good = _domain_agent()
    # Legacy/historical shapes leak in with no typed role; they cannot pass
    # admission even when someone gave them trusted-looking provenance.
    rogue_trusted = Agent(id="rogue-trusted", name="rogue", domain="research")
    rogue_untyped = Agent(id="rogue-raw", name="raw", domain="research")
    for agent in (good, rogue_trusted, rogue_untyped):
        kernel.register(agent)
        runtime.register(agent)
        router.register_agent(agent)

    report = audit_active_identities(kernel, runtime, router)
    assert {agent.id for agent in report.admitted} == {good.id}
    assert set(report.quarantined_ids) == {"rogue-trusted", "rogue-raw"}
    assert runtime.get_agent("rogue-trusted") is None
    assert all(a.id not in {x.id for x in router.list_agents()} for a in (rogue_trusted,))
    # History is retained, never deleted.
    assert kernel.get("rogue-trusted") is not None
    retained = kernel.get_required("rogue-trusted")
    assert retained.revoked is True
    retained_raw = kernel.get_required("rogue-raw")
    assert retained_raw.role is Role.UNCLASSIFIED


# ------------------------------------------------------------------ #
# Named creation ingresses
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_http_registration_requires_typed_proposal_and_rejects_grants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids, _membership, genesis = _genesis(tmp_path)
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv(ENABLE_ENV, "1")

    def _prepared() -> tuple[FastAPI, str]:
        app = _app()
        from agency.api.authority import attach_grant_authority

        attach_grant_authority(app)
        setattr(app.state, FINALITY_STATE, lambda proof: True)
        app.state.agent_registry.register(_domain_agent())
        header = _grant_header(app.state.grant_ledger, ids[0])
        return app, header

    headers = {"X-Agency-Grant": "", "X-Agency-Finality": FINALITY_PROOF}
    app, header = _prepared()
    headers["X-Agency-Grant"] = header
    async with _client(app) as client:
        missing = await client.post(
            "/v1/agents", json={"name": "untyped", "domain": "research"}, headers=headers
        )
    assert missing.status_code == 422
    assert len(app.state.agent_registry.list_agents()) == 1

    app, header = _prepared()
    headers["X-Agency-Grant"] = header
    async with _client(app) as client:
        grants = await client.post(
            "/v1/agents",
            json={
                "name": "escalated",
                "domain": "research",
                "role": "specialized",
                "identity_source": "factory_blueprint",
                "owner_id": "owner-default",
                "parent_id": "research-agent",
                "grants": {"inspect": "L2"},
            },
            headers=headers,
        )
    assert grants.status_code == 409
    assert len(app.state.agent_registry.list_agents()) == 1

    app, header = _prepared()
    headers["X-Agency-Grant"] = header
    async with _client(app) as client:
        accepted = await client.post(
            "/v1/agents",
            json={
                "name": "typed",
                "domain": "research",
                "role": "specialized",
                "identity_source": "factory_blueprint",
                "owner_id": "owner-default",
                "parent_id": "research-agent",
            },
            headers=headers,
        )
    assert accepted.status_code == 201
    created = accepted.json()
    assert created["role"] == "specialized"
    assert created["parent_id"] == "research-agent"


def test_install_plan_accepts_only_approved_manifest_source() -> None:
    registry = KernelRegistry()
    approved = InstalledAgent(
        id="research-agent",
        name="research-agent",
        version="1.0.0",
        domain="research",
        prompt_id="research-agent",
        role=Role.DOMAIN,
        owner_id="owner-default",
        identity_source=IdentitySource.APPROVED_MANIFEST,
        source_digest="sha256:pinned",
    )
    assert apply_install_plan(install([approved]), registry) == ["research-agent"]
    agent = registry.get_required("research-agent")
    assert agent.role is Role.DOMAIN
    assert agent.identity_source is IdentitySource.APPROVED_MANIFEST
    assert agent.metadata["source_digest"] == "sha256:pinned"

    unknown = replace(approved, id="rogue", identity_source=IdentitySource.UNKNOWN)
    with pytest.raises(ValueError, match="identity not admitted"):
        apply_install_plan(install([unknown]), registry)
    assert registry.get("rogue") is None

    # Legacy alias resolves to the one canonical identity, never a duplicate.
    legacy = replace(approved, id="legacy-coding-agent")
    registry.register(_domain_agent("coding-agent", domain="coding"))
    assert apply_install_plan(install([legacy]), registry) == ["coding-agent"]


def test_legacy_forge_manifest_resolves_to_canonical_blacksmith() -> None:
    registry = KernelRegistry()
    canonical = Agent(
        id="active-blacksmith-runtime-id",
        name="blacksmith",
        domain="forge",
        role=Role.BLACKSMITH,
        owner_id="forge-owner",
        identity_source=IdentitySource.FORGE_CONFIG,
    )
    registry.register(canonical)
    legacy = InstalledAgent(
        id="auto-71b41d6dd48dc58e",
        name="blacksmith",
        version="1.0.0",
        domain="forge",
        prompt_id="blacksmith",
    )
    assert apply_install_plan(install([legacy]), registry) == [canonical.id]
    assert [agent.id for agent in registry.list_agents()] == [canonical.id]


def test_coding_identity_resolves_to_canonical_domain_agent() -> None:
    kernels = KernelRegistry()
    runtimes = RuntimeRegistry()
    first = register_coding_agent(kernels, runtimes)
    second = register_coding_agent(kernels, runtimes)
    assert first.id == second.id == "coding-agent"
    assert first.role is Role.DOMAIN
    assert first.identity_source is IdentitySource.FACTORY_BLUEPRINT
    assert len(kernels.list_agents(include_revoked=True)) == 1
    assert runtimes.get_required(first.id).agent is first


@pytest.mark.asyncio
async def test_butler_seeds_only_approved_roster() -> None:
    from agency.butler.config import ButlerConfig
    from agency.factory.default_agents import APPROVED_DOMAIN_ROSTER
    from agency.orchestrator import AgencyOrchestrator

    orch = AgencyOrchestrator(memory_db_path=":memory:")
    service = ButlerService(config=ButlerConfig(), orchestrator=orch)
    try:
        await service._seed_legacy_agents(set())
        routed = service.router.list_agents()
        assert {agent.domain for agent in routed} == set(APPROVED_DOMAIN_ROSTER)
        for agent in routed:
            assert agent.role is Role.DOMAIN
            assert agent.identity_source is IdentitySource.FACTORY_BLUEPRINT
            assert assert_admissible(agent, existing=routed).admitted is True
        assert not any(agent.domain in {"general", "security"} for agent in routed)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_lattice_spawn_rejects_unapproved_payload() -> None:
    from agency.orchestrator import AgencyOrchestrator

    orch = AgencyOrchestrator(memory_db_path=":memory:")

    class _FakeLattice:
        async def get_proposal_status(self, proposal_id: str) -> Any:
            return SimpleNamespace(proposal_type="spawn_agent")

        async def get_events(self, **kwargs: Any) -> list[Any]:
            return []

        async def register_agent(self, **kwargs: Any) -> None:
            return None

    orch._lattice = _FakeLattice()  # type: ignore[assignment]
    try:
        bad: dict[str, Any] = {
            "name": "rogue",
            "domain": "general",
            "role": "domain",
            "identity_source": "factory_blueprint",
        }
        await orch._spawn_from_proposal("prop-bad", bad)
        assert await orch.list_agents() == []
        assert orch._spawned_proposals == set()

        untyped = dict(bad, domain="research")
        untyped.pop("role")
        untyped.pop("identity_source")
        await orch._spawn_from_proposal("prop-untyped", untyped)
        assert await orch.list_agents() == []
        assert orch._spawned_proposals == set()

        approved = dict(bad, domain="research", name="typed", owner_id="owner-default")
        await orch._spawn_from_proposal("prop-good", approved)
        agents = await orch.list_agents()
        assert len(agents) == 1
        assert agents[0].domain == "research"
        assert agents[0].role is Role.DOMAIN
        assert "prop-good" in orch._spawned_proposals
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_autonomy_spawn_is_not_admitted_as_active_identity(
    tmp_path: Path,
) -> None:
    from agency.agents.planner import AgentPlanner, SubtaskSpec
    from agency.autonomy.engine import run_autonomous
    from agency.orchestrator import AgencyOrchestrator

    def _strategy(_task: str) -> list[SubtaskSpec]:
        return [
            SubtaskSpec(title="research step", required_capabilities=["research"]),
        ]

    orch = AgencyOrchestrator(memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    try:
        orch._planner = AgentPlanner(orch._runtime_registry, strategy=_strategy)
        result = run_autonomous(
            "Step 1: research.",
            orch._runtime_registry,
            orch._planner,
            {"research"},
            ["research"],
        )
        spawn_ids = [str(r["agent_id"]) for r in result.spawns if r["agent_id"]]
        assert spawn_ids
        for agent_id in spawn_ids:
            assert agent_id.startswith("spawned-")
            assert orch._runtime_registry.get_agent(agent_id) is None
            assert orch._identity_registry.get(agent_id) is None
            assert all(a.id != agent_id for a in MessageRouter().list_agents())
        # If an untyped worker ever leaked into the kernel, audit quarantines it.
        kernel = KernelRegistry()
        for agent_id in spawn_ids:
            kernel.register(Agent(id=agent_id, name=agent_id, domain="general"))
        report = audit_active_identities(kernel, orch._runtime_registry, None)
        assert set(report.quarantined_ids) == set(spawn_ids)
    finally:
        await orch.stop()


def test_legacy_active_reconciliation_requires_classification_and_live_pins(tmp_path) -> None:
    """Legacy records enter the roster via classification and are rechecked on recovery."""
    from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType
    from agency.factory.service import AgentFactory

    live = {"legacy-pin": True}
    kernels = KernelRegistry()
    factory = AgentFactory(
        str(tmp_path / "legacy-factory.db"),
        authorizer=lambda actor, perm: perm in {"agent.approve", "agent.recover", "agent.classify"},
        is_skill_published=lambda sid, ver: live.get(sid, False),
        allowed_capabilities={"respond"},
        kernel_registry=kernels,
        runtime_registry=RuntimeRegistry(),
    )
    try:
        pin = CapabilityRef(CapabilityType.SKILL, "legacy-pin", "1.0.0")
        manifest = CapabilityManifest(
            1, "legacy-profile@1.0.0", "domain", "research", (pin,), (pin,), (), ()
        )
        factory.create(
            "legacy",
            "1.0.0",
            "Legacy",
            domain="research",
            creator="legacy-import",
            capability_manifest=manifest,
        )
        factory.approve("legacy", "1.0.0", approver="governor", evidence="import")
        agent = factory.activate("legacy", "1.0.0")
        report = audit_active_identities(kernels, quarantine=False)
        assert agent.id in report.quarantined_ids
        factory.classify(
            "legacy",
            "1.0.0",
            role=Role.DOMAIN,
            owner_id="owner-default",
            actor="governor",
            evidence="owner reconciliation",
        )
        live["legacy-pin"] = False
        restarted = AgentFactory(
            str(tmp_path / "legacy-factory.db"),
            authorizer=lambda actor, perm: (
                perm in {"agent.approve", "agent.recover", "agent.classify"}
            ),
            is_skill_published=lambda sid, ver: live.get(sid, False),
            allowed_capabilities={"respond"},
            kernel_registry=KernelRegistry(),
            runtime_registry=RuntimeRegistry(),
        )
        try:
            with pytest.raises(ValueError, match="manifest pin|not published"):
                restarted.recover_active(
                    "legacy", "1.0.0", actor="governor", evidence="restart after reconciliation"
                )
            assert restarted.kernel_registry.get(agent.id) is None
        finally:
            restarted.close()
        assert kernels.get_required(agent.id).revoked is False
    finally:
        factory.close()


@pytest.mark.asyncio
async def test_http_classify_binds_actor_to_principal(tmp_path: Path) -> None:
    """The classify route takes the actor from the bearer principal, not the body."""
    from agency.api.auth import Principal, TokenRegistry
    from agency.factory.service import AgentFactory

    factory = AgentFactory(
        str(tmp_path / "http-classify.db"),
        authorizer=lambda actor, permission: actor == "governor" and permission == "agent.classify",
        kernel_registry=KernelRegistry(),
        runtime_registry=RuntimeRegistry(),
    )
    app = _app()
    app.state.token_registry = TokenRegistry(
        [("token-governor-1234567890", Principal("governor", "owner", frozenset({"tasks:write"})))]
    )
    app.state.agent_factory = factory
    try:
        factory.create("legacy-http", "1.0.0", "Legacy Http", domain="research", creator="importer")
        body: dict[str, Any] = {
            "blueprint_id": "legacy-http",
            "version": "1.0.0",
            "role": "domain",
            "owner_id": "owner-default",
            "identity_source": "factory_blueprint",
            "evidence": "owner reconciliation",
        }
        headers = {"Authorization": "Bearer token-governor-1234567890"}
        async with _client(app) as client:
            injected = await client.post(
                "/v1/agents/classify", json=dict(body, actor="intruder"), headers=headers
            )
            assert injected.status_code == 422
            accepted = await client.post("/v1/agents/classify", json=body, headers=headers)
        assert accepted.status_code == 200
        assert accepted.json()["role"] == "domain"
        event = factory.list_events("legacy-http", "1.0.0")[-1]
        assert event["actor"] == "governor"
        assert event["evidence"] == "owner reconciliation"
    finally:
        factory.close()

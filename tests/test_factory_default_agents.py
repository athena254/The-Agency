"""Factory-managed default agents: builtin prompt records, governed blueprint
seeding, and Butler routing through factory-issued identities (slices 1-3 of
docs/PLAN_FACTORY_MANAGED_DEFAULT_AGENTS.md)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from agency.agents.business.agent import BUSINESS_SYSTEM_PROMPT
from agency.agents.coding_domain import CODING_SYSTEM_PROMPT
from agency.agents.general.agent import GENERAL_SYSTEM_PROMPT
from agency.agents.personal.agent import PERSONAL_SYSTEM_PROMPT
from agency.agents.prompts import issued_system_prompt
from agency.agents.registry import AgentRegistry as RuntimeAgentRegistry
from agency.agents.research.agent import RESEARCH_SYSTEM_PROMPT
from agency.agents.security.agent import SECURITY_SYSTEM_PROMPT
from agency.agents.work.agent import WORK_SYSTEM_PROMPT
from agency.capability.adapters import AgentBlueprintCapabilityAdapter, PromptCapabilityAdapter
from agency.capability.attestation import AttestationStore
from agency.capability.contract import CapabilityManifest, CapabilityType, verify_digest
from agency.factory.compose import compose_system_prompt
from agency.factory.default_agents import (
    APPROVED_DOMAIN_ROSTER,
    DEFAULT_AGENT_BLUEPRINT_VERSION,
    DEFAULT_AGENT_CREATOR,
    DEFAULT_AGENT_DOMAINS,
    DEFAULT_AGENT_OWNER,
    default_agent_blueprint_id,
    default_agent_prompt_refs,
    seed_default_agent_blueprints,
)
from agency.factory.prompts import (
    PromptKind,
    PromptRegistry,
    PromptStatus,
)
from agency.factory.prompts_builtin import ensure_builtin_prompts
from agency.factory.requested_agent import (
    BASE_PROMPT_REFS,
    RequestedAgentRequest,
    RequestedAgentService,
)
from agency.factory.service import AgentFactory, BlueprintStatus
from agency.kernel.identity import IdentitySource, Role
from agency.kernel.identity_admission import audit_active_identities
from agency.kernel.registry import AgentRegistry as KernelRegistry
from agency.selfimprove.distiller import TaskTrace
from agency.skills.registry import SkillRegistry

DEFAULT_DOMAIN_PROMPTS: dict[str, str] = {
    "personal": PERSONAL_SYSTEM_PROMPT,
    "work": WORK_SYSTEM_PROMPT,
    "business": BUSINESS_SYSTEM_PROMPT,
    "security": SECURITY_SYSTEM_PROMPT,
    "research": RESEARCH_SYSTEM_PROMPT,
    "general": GENERAL_SYSTEM_PROMPT,
    "coding": CODING_SYSTEM_PROMPT,
}

DEFAULT_DOMAINS: tuple[str, ...] = tuple(DEFAULT_DOMAIN_PROMPTS)


def _normalized(text: str) -> str:
    """Collapse line endings so comparisons hold on LF and CRLF checkouts."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _registry(tmp_path) -> PromptRegistry:
    reg = PromptRegistry(str(tmp_path / "prompts.db"))
    ensure_builtin_prompts(reg)
    return reg


def _allow_governor_permissions(actor: str, permission: str) -> bool:
    # H-2a: seeding pre-gates all three permissions (approve/recover/classify).
    return permission in {"agent.approve", "agent.recover", "agent.classify"}


def _default_factory(
    tmp_path,
    *,
    authorizer: Callable[[str, str], bool] = _allow_governor_permissions,
    kernel_registry: KernelRegistry | None = None,
    factory_db: str = "factory.db",
) -> tuple[AgentFactory, PromptRegistry]:
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    ensure_builtin_prompts(prompts)
    factory = AgentFactory(
        str(tmp_path / factory_db),
        authorizer=authorizer,
        allowed_capabilities=set(DEFAULT_AGENT_DOMAINS) | {"respond"},
        kernel_registry=kernel_registry if kernel_registry is not None else KernelRegistry(),
        runtime_registry=RuntimeAgentRegistry(),
        is_prompt_published=prompts.is_published,
        prompt_resolver=prompts,
    )
    return factory, prompts


# ------------------------------------------------------------------ #
# Slice 1 — builtin prompt records for the default domains
# ------------------------------------------------------------------ #


def test_default_agent_prompt_records_are_published(tmp_path) -> None:
    reg = _registry(tmp_path)
    try:
        for domain in DEFAULT_DOMAINS:
            spec = reg.get(f"default-agent-{domain}", "1.0.0")
            assert spec.status is PromptStatus.PUBLISHED
            assert spec.kind is PromptKind.BASE
            assert spec.domain == domain
            assert (
                spec.provenance == f"builtin:agency-factory/default-agents/default-agent-{domain}"
            )
    finally:
        reg.close()


@pytest.mark.parametrize("domain", DEFAULT_DOMAINS)
def test_composed_default_prompt_carries_segments_and_legacy_body(tmp_path, domain) -> None:
    """Behavior parity: the composed prompt is the three shared segments plus
    the unchanged legacy domain body."""
    reg = _registry(tmp_path)
    try:
        composed = compose_system_prompt(
            list(BASE_PROMPT_REFS) + [(f"default-agent-{domain}", "1.0.0")],
            resolver=reg,
        )
        segment_bodies = [
            reg.get(segment_id, "1.0.0").body.strip() for segment_id, _v in BASE_PROMPT_REFS
        ]
    finally:
        reg.close()
    assert composed.text
    assert composed.prompt_refs == BASE_PROMPT_REFS + ((f"default-agent-{domain}", "1.0.0"),)
    text = _normalized(composed.text)
    for segment_body in segment_bodies:
        assert _normalized(segment_body) in text
    assert _normalized(DEFAULT_DOMAIN_PROMPTS[domain].strip()) in text


# ------------------------------------------------------------------ #
# Slice 2 — governed blueprint seeding for the default domains
# ------------------------------------------------------------------ #


def test_seed_creates_active_blueprints_with_composed_prompts(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        issued = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        assert set(issued) == set(DEFAULT_AGENT_DOMAINS)
        for domain, agent in issued.items():
            assert agent.metadata["factory"] == "agent-factory-v1"
            assert agent.metadata["blueprint_id"] == default_agent_blueprint_id(domain)
            assert [c.name for c in agent.capabilities] == [domain, "respond"]
            prompt = issued_system_prompt(agent)
            assert prompt
            assert agent.metadata["system_prompt"] == prompt
            assert DEFAULT_DOMAIN_PROMPTS[domain].strip() in prompt
            refs = agent.metadata["prompt_refs"]
            assert [tuple(ref) for ref in refs] == list(BASE_PROMPT_REFS) + [
                (f"default-agent-{domain}", "1.0.0")
            ]
            bp = factory.get(default_agent_blueprint_id(domain), "1.0.0")
            assert bp.status is BlueprintStatus.ACTIVE
            assert bp.runtime_agent_id == agent.id
    finally:
        factory.close()
        prompts.close()


def test_seed_is_idempotent(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        first = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        second = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        assert {d: a.id for d, a in second.items()} == {d: a.id for d, a in first.items()}
        for domain in DEFAULT_AGENT_DOMAINS:
            bid = default_agent_blueprint_id(domain)
            assert [bp.version for bp in factory.list_versions(bid)] == ["1.0.0"]
            assert len(factory.list_events(bid, "1.0.0")) == 3  # create, approve, activate
    finally:
        factory.close()
        prompts.close()


def test_seed_fails_closed_without_authorizer(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        with pytest.raises(TypeError, match="authorizer"):
            seed_default_agent_blueprints(factory, prompts, None, approver="human-lead")  # type: ignore[arg-type]
    finally:
        factory.close()
        prompts.close()


def test_seed_fails_closed_on_blank_approver(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        with pytest.raises(ValueError, match="approver"):
            seed_default_agent_blueprints(
                factory, prompts, _allow_governor_permissions, approver="  "
            )
        with pytest.raises(ValueError, match="self-approval"):
            seed_default_agent_blueprints(
                factory,
                prompts,
                _allow_governor_permissions,
                approver="factory-default-agents",
            )
        assert factory.list_versions("personal-agent") == []
    finally:
        factory.close()
        prompts.close()


def test_seed_fails_closed_when_authorizer_denies(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path, authorizer=lambda actor, permission: False)
    try:
        with pytest.raises(PermissionError):
            seed_default_agent_blueprints(
                factory, prompts, lambda actor, permission: False, approver="human-lead"
            )
        assert factory.list_versions("personal-agent") == []
    finally:
        factory.close()
        prompts.close()


def test_seed_records_approver_provenance(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        for domain in DEFAULT_AGENT_DOMAINS:
            bid = default_agent_blueprint_id(domain)
            bp = factory.get(bid, "1.0.0")
            assert bp.creator == "factory-default-agents"
            assert bp.approver == "human-lead"
            events = factory.list_events(bid, "1.0.0")
            approve_events = [e for e in events if e["to_status"] == "APPROVED"]
            assert approve_events and approve_events[0]["actor"] == "human-lead"
    finally:
        factory.close()
        prompts.close()


def test_seed_recovers_active_identity_after_restart(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path, factory_db="persistent-factory.db")
    try:
        first = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
    finally:
        factory.close()
        prompts.close()

    # Restart: same persisted factory DB, fresh in-memory registries.
    restarted_prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    restarted_factory = AgentFactory(
        str(tmp_path / "persistent-factory.db"),
        authorizer=_allow_governor_permissions,
        allowed_capabilities=set(DEFAULT_AGENT_DOMAINS) | {"respond"},
        kernel_registry=KernelRegistry(),
        runtime_registry=RuntimeAgentRegistry(),
        is_prompt_published=restarted_prompts.is_published,
        prompt_resolver=restarted_prompts,
    )
    try:
        recovered = seed_default_agent_blueprints(
            restarted_factory,
            restarted_prompts,
            _allow_governor_permissions,
            approver="human-lead",
        )
        for domain, agent in recovered.items():
            assert agent.id == first[domain].id
            assert restarted_factory.kernel_registry.get(agent.id) is agent
            assert issued_system_prompt(agent) == issued_system_prompt(first[domain])
    finally:
        restarted_factory.close()
        restarted_prompts.close()


# ------------------------------------------------------------------ #
# Phase 2 — approved startup roster and three-store resolution
# ------------------------------------------------------------------ #


def test_startup_roster_is_exactly_approved_domains(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        issued = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        assert set(issued) == {
            "coding",
            "personal",
            "work",
            "business",
            "research",
        }
        for retired in ("general", "security", "demo"):
            assert retired not in issued
            assert factory.list_versions(default_agent_blueprint_id(retired)) == []
        for domain, agent in issued.items():
            assert agent.role is Role.DOMAIN
            assert agent.owner_id == DEFAULT_AGENT_OWNER
            assert agent.parent_id is None
            assert agent.identity_source is IdentitySource.FACTORY_BLUEPRINT
            assert agent.metadata["blueprint_id"] == default_agent_blueprint_id(domain)
            assert agent.metadata["blueprint_version"] == DEFAULT_AGENT_BLUEPRINT_VERSION
    finally:
        factory.close()
        prompts.close()


@pytest.mark.parametrize("bad_domain", ["general", "security", "demo"])
def test_seed_rejects_unapproved_domain(tmp_path, monkeypatch, bad_domain) -> None:
    import agency.factory.default_agents as defaults

    factory, prompts = _default_factory(tmp_path)
    try:
        monkeypatch.setattr(
            defaults,
            "DEFAULT_AGENT_DOMAINS",
            APPROVED_DOMAIN_ROSTER + (bad_domain,),
        )
        with pytest.raises(ValueError, match="unapproved default domains"):
            seed_default_agent_blueprints(
                factory, prompts, _allow_governor_permissions, approver="human-lead"
            )
        assert factory.list_versions(default_agent_blueprint_id(bad_domain)) == []
        assert factory.list_versions(default_agent_blueprint_id("coding")) == []
    finally:
        factory.close()
        prompts.close()


def test_repeat_startup_and_rollback_preserve_logical_roster(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    try:
        first = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        second = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        assert {d: a.id for d, a in second.items()} == {d: a.id for d, a in first.items()}

        bid = default_agent_blueprint_id("coding")
        old = first["coding"]
        factory.create(
            bid,
            "1.0.1",
            bid,
            domain="coding",
            capabilities=["coding", "respond"],
            prompt_refs=default_agent_prompt_refs("coding"),
            role=Role.DOMAIN,
            owner_id=DEFAULT_AGENT_OWNER,
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            creator=DEFAULT_AGENT_CREATOR,
        )
        factory.approve(bid, "1.0.1", approver="human-lead", evidence="approved rollback target")
        new = factory.reversion(bid, "1.0.1", "1.0.0", evidence="approved rollback")
        assert new.role is old.role
        assert new.owner_id == old.owner_id
        assert new.parent_id == old.parent_id
        assert new.identity_source is old.identity_source
        assert set(DEFAULT_AGENT_DOMAINS) <= {
            a.domain for a in factory.kernel_registry.list_agents()
        }
        assert factory.kernel_registry.get(old.id).revoked is True
    finally:
        factory.close()
        prompts.close()


def test_startup_replaces_pre_upgrade_active_default_through_reversion(tmp_path) -> None:
    """A prepared upgrade is committed at startup, keeping one active revision."""
    factory, prompts = _default_factory(tmp_path)
    try:
        first = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        bid = default_agent_blueprint_id("research")
        assert factory.get(bid, "1.0.0").status is BlueprintStatus.ACTIVE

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
        factory.approve(bid, "1.0.1", approver="human-lead", evidence="prepared upgrade")
        upgraded = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        assert factory.get(bid, "1.0.1").status is BlueprintStatus.ACTIVE
        assert factory.get(bid, "1.0.0").status is BlueprintStatus.REVOKED
        assert upgraded["research"].id != first["research"].id
        assert set(upgraded) == set(DEFAULT_AGENT_DOMAINS)
        assert factory.kernel_registry.get(first["research"].id).revoked is True
    finally:
        factory.close()
        prompts.close()


def test_each_issued_identity_resolves_in_all_three_directories(tmp_path) -> None:
    from agency.butler.router import MessageRouter

    factory, prompts = _default_factory(tmp_path)
    router = MessageRouter()
    try:
        issued = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        for agent in issued.values():
            router.register_agent(agent)
        report = audit_active_identities(factory.kernel_registry, factory.runtime_registry, router)
        assert report.quarantined == []
        assert {agent.id for agent in report.admitted} == {agent.id for agent in issued.values()}
        for domain, agent in issued.items():
            kernel_agent = factory.kernel_registry.get(agent.id)
            runtime_record = factory.runtime_registry.get_agent(agent.id)
            routed = next(a for a in router.list_agents() if a.id == agent.id)
            assert kernel_agent is not None and runtime_record is not None
            assert routed.role is agent.role
            assert routed.owner_id == agent.owner_id
            assert routed.identity_source is agent.identity_source
            assert routed.metadata["blueprint_id"] == default_agent_blueprint_id(domain)
    finally:
        factory.close()
        prompts.close()


# ------------------------------------------------------------------ #
# Slice 4 — default-agent prompt refinement creates drafts only
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("auto_promote", [False, True])
def test_improve_default_agent_creates_draft_successors_without_changing_active(
    tmp_path, auto_promote
) -> None:
    factory, prompts = _default_factory(tmp_path)
    skills = SkillRegistry(str(tmp_path / "skills.db"))
    authorizer_calls: list[tuple[str, str]] = []

    def _self_improve_authorizer(actor: str, permission: str) -> bool:
        authorizer_calls.append((actor, permission))
        return True

    service = RequestedAgentService(
        factory=factory,
        prompt_registry=prompts,
        skill_registry=skills,
        auto_promote=auto_promote,
        self_improve_authorizer=_self_improve_authorizer,
    )
    try:
        agent = seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )["coding"]
        bid = default_agent_blueprint_id("coding")
        active_before = factory.get(bid, "1.0.0")
        prompt_before = prompts.get("default-agent-coding", "1.0.0")
        trace = TaskTrace(task_id="task-default-1", title="Fix parser", status="failed")

        first = service.improve_agent(
            agent.id,
            trace,
            prompt_gaps=["Always include a minimal reproduction."],
        )

        assert first.agent_id == agent.id
        assert first.blueprint_version == "1.0.1"
        assert first.prompt_refined is True
        assert first.prompt_version == "1.0.1"
        refined_prompt = prompts.get("default-agent-coding", "1.0.1")
        assert refined_prompt.status is PromptStatus.DRAFT
        assert refined_prompt.body.startswith(prompt_before.body)
        assert "Always include a minimal reproduction." in refined_prompt.body

        successor = factory.get(bid, "1.0.1")
        assert successor.status is BlueprintStatus.DRAFT
        assert successor.runtime_agent_id is None
        assert successor.prompt_refs == BASE_PROMPT_REFS + (("default-agent-coding", "1.0.1"),)
        assert [event["to_status"] for event in factory.list_events(bid, "1.0.1")] == ["DRAFT"]
        manifest = CapabilityManifest.from_dict(json.loads(successor.capability_manifest_json))
        assert manifest.profile_ref == "coding-agent@1.0.1"
        for refs in (manifest.direct_refs, manifest.resolved_refs):
            assert (
                CapabilityType.PROMPT,
                "default-agent-coding",
                "1.0.1",
            ) in {(ref.capability_type, ref.capability_id, ref.version) for ref in refs}

        assert factory.get(bid, "1.0.0").status is BlueprintStatus.ACTIVE
        assert factory.get(bid, "1.0.0").runtime_agent_id == active_before.runtime_agent_id
        assert factory.kernel_registry.get_required(agent.id).revoked is False
        assert (
            issued_system_prompt(agent)
            == compose_system_prompt(active_before.prompt_refs, resolver=prompts).text
        )
        assert authorizer_calls == []

        second = service.improve_agent(
            agent.id,
            TaskTrace(task_id="task-default-2", title="Fix parser", status="failed"),
            prompt_gaps=["Report the failing command."],
        )
        assert second.blueprint_version == "1.0.2"
        assert second.prompt_version == "1.0.2"
        assert prompts.get("default-agent-coding", "1.0.2").status is PromptStatus.DRAFT
        assert (
            "Always include a minimal reproduction."
            in prompts.get("default-agent-coding", "1.0.2").body
        )
        assert "Report the failing command." in prompts.get("default-agent-coding", "1.0.2").body
        assert factory.get(bid, "1.0.2").status is BlueprintStatus.DRAFT
        assert factory.get(bid, "1.0.0").status is BlueprintStatus.ACTIVE
        assert authorizer_calls == []
    finally:
        factory.close()
        prompts.close()
        skills.close()


def test_requested_specialist_without_auto_promote_still_only_handles_skills(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    skills = SkillRegistry(str(tmp_path / "skills.db"))
    service = RequestedAgentService(
        factory=factory,
        prompt_registry=prompts,
        skill_registry=skills,
        auto_promote=False,
    )
    try:
        seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        issued = service.request_agent(
            RequestedAgentRequest(
                blueprint_id="draft-specialist",
                name="Draft Specialist",
                purpose="Research a topic without changing its prompt.",
                creator="owner",
                domain="research",
            )
        )
        report = service.improve_agent(
            issued.agent_id,
            TaskTrace(task_id="task-specialist-1", title="Research", status="completed"),
            prompt_gaps=["This must remain a skill-only gap."],
        )
        assert report.prompt_refined is False
        assert report.blueprint_version == issued.version
        assert report.agent_id == issued.agent_id
        assert report.new_skills
        assert report.distilled_skills
        assert [spec.version for spec in prompts.list_versions("purpose-draft-specialist")] == [
            "1.0.0"
        ]
        assert [bp.version for bp in factory.list_versions("draft-specialist")] == [issued.version]
        assert factory.get("draft-specialist", issued.version).status is BlueprintStatus.ACTIVE
    finally:
        factory.close()
        prompts.close()
        skills.close()


def test_requested_specialist_refinement_preserves_updated_manifest_pins(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path)
    skills = SkillRegistry(str(tmp_path / "skills.db"))
    service = RequestedAgentService(
        factory=factory,
        prompt_registry=prompts,
        skill_registry=skills,
        self_improve_authorizer=lambda actor, permission: permission == "agent.self_improve",
    )
    try:
        seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        issued = service.request_agent(
            RequestedAgentRequest(
                blueprint_id="manifest-specialist",
                name="Manifest Specialist",
                purpose="Research with an auditable prompt pin.",
                creator="owner",
                domain="research",
            )
        )
        service.improve_agent(
            issued.agent_id,
            TaskTrace(task_id="task-specialist-2", title="Research", status="failed"),
            prompt_gaps=["Cite the source for each claim."],
            approver="human-lead",
        )
        successor = factory.get("manifest-specialist", "1.0.1")
        manifest = CapabilityManifest.from_dict(json.loads(successor.capability_manifest_json))
        assert manifest.profile_ref == "manifest-specialist@1.0.1"
        for refs in (manifest.direct_refs, manifest.resolved_refs):
            assert (
                CapabilityType.PROMPT,
                "purpose-manifest-specialist",
                "1.0.1",
            ) in {(ref.capability_type, ref.capability_id, ref.version) for ref in refs}
    finally:
        factory.close()
        prompts.close()
        skills.close()


def test_default_agent_blueprint_projects_to_capability_contract_with_attested_prompts(
    tmp_path,
) -> None:
    factory, prompts = _default_factory(tmp_path)
    attestations = AttestationStore(
        authorizer=lambda actor, permission: permission == "capability.publish"
    )
    try:
        seed_default_agent_blueprints(
            factory, prompts, _allow_governor_permissions, approver="human-lead"
        )
        adapter = AgentBlueprintCapabilityAdapter(factory, list_ids=factory.list_ids)
        contract = adapter.get(default_agent_blueprint_id("coding"), "1.0.0")
        assert contract.native_state == "ACTIVE"
        assert contract.lifecycle_state == "ACTIVE"
        assert {
            (edge.target.capability_type, edge.target.capability_id, edge.target.version)
            for edge in contract.dependencies
        } >= {
            (CapabilityType.PROMPT, prompt_id, version)
            for prompt_id, version in default_agent_prompt_refs("coding")
        }
        verify_digest(contract)

        prompt_adapter = PromptCapabilityAdapter(prompts)
        prompt = prompt_adapter.get("default-agent-coding", "1.0.0")
        assert prompt.native_state == "PUBLISHED"
        assert prompt.lifecycle_state == "PUBLISHED_UNATTESTED"
        attestations.issue(
            prompt.ref,
            prompt.content_digest,
            approver="human-lead",
            decision_ref="default-agent-prompt",
            evidence_ref="factory-default-agents",
        )
        attested = PromptCapabilityAdapter(prompts, attestations.lookup).get(
            "default-agent-coding", "1.0.0"
        )
        assert attested.lifecycle_state == "PUBLISHED"
    finally:
        attestations.close()
        factory.close()
        prompts.close()

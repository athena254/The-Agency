"""Phase 4: approved skill profiles and call-time enforcement.

Six named failure cases: unapproved suggestion, missing required pin, retired
or changed digest, wrong-role invocation, optional unavailable status, and a
copied declaration without a grant. Zero executor calls on every denial.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agency.agents.registry import AgentRegistry as RuntimeRegistry
from agency.capability.adapters import SkillCapabilityAdapter
from agency.capability.attestation import AttestationStore
from agency.capability.contract import CapabilityRef, CapabilityType
from agency.capability.resolver import CapabilityResolver
from agency.factory.prompts import PromptRegistry
from agency.factory.prompts_builtin import ensure_builtin_prompts
from agency.factory.requested_agent import (
    RequestedAgentRequest,
    RequestedAgentService,
)
from agency.factory.service import AgentFactory
from agency.factory.skill_profile import (
    AgentSkillProfile,
    ProfileError,
    ProfileRegistry,
    ProfileResolutionError,
    SkillPin,
    evaluate_skill_call,
)
from agency.forge.agent_skills import skill_for
from agency.kernel.identity import Agent, IdentitySource, Role, TaskBinding
from agency.kernel.identity_admission import APPROVED_DOMAIN_ROSTER
from agency.kernel.registry import AgentRegistry as KernelRegistry
from agency.orchestrator import AgencyOrchestrator
from agency.skills.executor import OperationRegistry
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus


def _publish(skills: SkillRegistry, skill_id: str, version: str = "1.2.3") -> str:
    skills.register(
        SkillSpec(
            skill_id=skill_id,
            version=version,
            name="Text count",
            description="Count text.",
            permissions=(),
            implementation="text.count",
            provenance="test",
            status=SkillStatus.DRAFT,
        )
    )
    skills.transition(skill_id, version, SkillStatus.TESTING)
    skills.transition(skill_id, version, SkillStatus.APPROVED, "review")
    skills.publish(skill_id, version, "review")
    digest = SkillCapabilityAdapter(skills).get(skill_id, version).content_digest
    store = _attestations
    if store is not None:
        store.issue(
            CapabilityRef(CapabilityType.SKILL, skill_id, version),
            digest,
            approver="lead",
            decision_ref="decision-1",
            evidence_ref="evidence-1",
        )
    return digest


_attestations: AttestationStore | None = None


def _resolver(skills: SkillRegistry) -> CapabilityResolver:
    lookup = _attestations.lookup if _attestations is not None else None
    return CapabilityResolver([SkillCapabilityAdapter(skills, attestation_lookup=lookup)])


def _profiles() -> ProfileRegistry:
    return ProfileRegistry(authorizer=lambda actor, perm: perm == "agent.approve")


def _approved_profile(
    profiles: ProfileRegistry,
    *,
    profile_id: str = "frontend-profile",
    role: Role = Role.SPECIALIZED,
    pins: tuple[SkillPin, ...] = (),
) -> AgentSkillProfile:
    draft = AgentSkillProfile(
        profile_id=profile_id,
        version="1.0.0",
        role=role,
        specialty="frontend",
        pins=pins,
        owner_id="owner-default",
        creator="requester",
        provenance="owner decision",
    )
    profiles.register(draft)
    return profiles.approve(profile_id, "1.0.0", approver="owner", evidence="decision-7")


def _service(tmp_path: Path, profiles: ProfileRegistry):
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    ensure_builtin_prompts(prompts)
    skills = SkillRegistry(str(tmp_path / "skills.db"))
    kernels = KernelRegistry()
    factory = AgentFactory(
        str(tmp_path / "factory.db"),
        authorizer=lambda actor, perm: perm == "agent.approve",
        allowed_capabilities=set(APPROVED_DOMAIN_ROSTER) | {"respond", "search"},
        kernel_registry=kernels,
        runtime_registry=RuntimeRegistry(),
        is_prompt_published=prompts.is_published,
        prompt_resolver=prompts,
        is_skill_published=lambda sid, ver: skills.get(sid, ver).status is SkillStatus.PUBLISHED,
    )
    service = RequestedAgentService(
        factory=factory,
        prompt_registry=prompts,
        skill_registry=skills,
        profile_registry=profiles,
        attestation_store=_attestations,
    )
    return service, factory, prompts, skills, kernels


def _request(**over: Any) -> RequestedAgentRequest:
    args: dict[str, Any] = {
        "blueprint_id": "scout",
        "name": "Scout",
        "purpose": "Count text for accessibility.",
        "creator": "owner",
        "domain": "research",
        "capabilities": ("search",),
    }
    args.update(over)
    return RequestedAgentRequest(**args)


@pytest.fixture(autouse=True)
def _attestation_fixture():
    global _attestations
    _attestations = AttestationStore(authorizer=lambda actor, perm: perm == "capability.publish")
    yield
    _attestations = None


def _orchestrator(tmp_path: Path, authorizer: Callable[[str, str], bool] | None = None):
    calls: list[dict[str, object]] = []
    ops = OperationRegistry()
    ops.register("text.count", lambda payload: calls.append(payload) or {"ok": True})
    orch = AgencyOrchestrator(
        config={"skill_authorizer": authorizer} if authorizer is not None else None,
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "runtime-skills.db"),
        skill_operations=ops,
    )
    domain = Agent(
        id="domain-research",
        name="Research",
        domain="research",
        role=Role.DOMAIN,
        owner_id="owner-default",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        metadata={"blueprint_id": "domain-research"},
    )
    specialized = Agent(
        id="parent-specialized",
        name="Specialized",
        domain="research",
        role=Role.SPECIALIZED,
        owner_id="owner-default",
        parent_id="domain-research",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        metadata={"blueprint_id": "parent-specialized"},
    )
    orch._identity_registry.register(domain)
    orch._identity_registry.register(specialized)
    return orch, calls


def _call_pin(
    digest: str,
    *,
    role: Role = Role.SPECIALIZED,
    approved: bool = True,
    form: str = "executable",
    eligible_roles: tuple[str, ...] = ("specialized",),
    min_scope: str = "",
    permissions: tuple[str, ...] = (),
    profile_ref: str = "frontend-profile@1.0.0",
) -> dict[str, object]:
    return {
        "skill_id": "text-count",
        "version": "1.2.3",
        "digest": digest,
        "required": True,
        "form": form,
        "eligible_roles": list(eligible_roles),
        "min_scope": min_scope,
        "permissions": list(permissions),
        "approved": approved,
        "profile_ref": profile_ref,
        "native_status": "PUBLISHED",
    }


def _agent(
    pin: dict[str, object],
    *,
    role: Role = Role.SPECIALIZED,
    parent_id: str | None = "domain-research",
    scope: str = "",
    grants: object = None,
) -> Agent:
    metadata: dict[str, Any] = {
        "factory": "agent-factory-v1",
        "role": role.value,
        "skill_refs": [["text-count", "1.2.3"]],
        "skills": [pin],
        "approved_profiles": [pin["profile_ref"]],
    }
    if grants is not None:
        metadata["grants"] = grants
    binding: TaskBinding | None = None
    if role is Role.SUBAGENT:
        parent_id = "parent-specialized"
        binding = TaskBinding(
            task_id="task-1",
            parent_task_id="task-parent",
            deadline=datetime.now(UTC) + timedelta(hours=1),
            budget=5,
            scope=scope,
        )
    return Agent(
        id=f"agent-{role.value}",
        name=role.value,
        domain="research",
        role=role,
        owner_id="owner-default",
        parent_id=None if role is Role.BUTLER else parent_id,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        task_binding=binding,
        metadata=metadata,
    )


def test_unapproved_suggestion_is_not_a_pin(tmp_path: Path) -> None:
    profiles = _profiles()
    _approved_profile(profiles)
    service, factory, prompts, skills, kernels = _service(tmp_path, profiles)
    try:
        digest = _publish(skills, "text-count")
        assert digest
        service._skill_registry = skills
        result = service.request_agent(
            _request(profile_id="frontend-profile", profile_version="1.0.0")
        )
        assert result.attached_skills == ()
        assert ("text-count", "1.2.3") in result.suggestions
        assert ("text-count", "1.2.3") in result.ignored_suggestions
        assert any(event["kind"] == "unapproved_suggestion_ignored" for event in profiles.events)
        bp = factory.get("scout", "1.0.0")
        assert bp.skill_refs == ()
        assert "skills" not in prompts.get("purpose-scout", "1.0.0").body.split("## Pinned Skills")
        agent = kernels.get_required(result.agent_id)
        assert agent.metadata["skill_refs"] == []
        assert agent.metadata["skills"] == []
    finally:
        factory.close()
        prompts.close()
        skills.close()


@pytest.mark.asyncio
async def test_job_issues_specialist_dispatches_and_learns(tmp_path, monkeypatch):
    profiles = _profiles()
    _, factory, prompts, skills, _ = _service(tmp_path, profiles)
    digest = _publish(skills, "text-count")
    _approved_profile(
        profiles,
        pins=(SkillPin(skill_id="text-count", version="1.2.3", digest=digest, form="executable"),),
    )
    calls = []
    ops = OperationRegistry()
    ops.register("text.count", lambda args: calls.append(args) or {"count": len(args["text"])})
    orch = AgencyOrchestrator(
        config={
            "agent_factory": factory,
            "prompt_registry": prompts,
            "profile_registry": profiles,
            "attestation_store": _attestations,
        },
        memory_db_path=str(tmp_path / "memory.db"),
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=ops,
    )
    action = '{"action":{"name":"agency_skill","args":{"skill_id":"text-count","version":"1.2.3","inputs":{"text":"a b"}}}}'
    replies = iter([action, action, '{"final":"Three characters, including the space."}'])
    sent = []

    async def generate(prompt, context=None):
        sent.append(prompt)
        return next(replies)

    monkeypatch.setattr(orch.llm_adapter, "generate", generate)
    await orch.start()
    try:
        with pytest.raises(ValueError, match="dispatcher"):
            await orch.submit_autonomous_task("Count", requested_agent=_request())
        await orch.start_dispatcher()
        with pytest.raises(ValueError, match="budget"):
            await orch.submit_autonomous_task("Count", requested_agent=_request(), budget=0)
        with pytest.raises(ProfileResolutionError):
            await orch.submit_autonomous_task(
                "Count", requested_agent=_request(profile_id="missing")
            )
        assert not factory.list_versions("scout")
        assert not calls
        result = await orch.submit_autonomous_task(
            "Count a b twice", requested_agent=_request(profile_id="frontend-profile")
        )
        assert len(result.dispatches) == 1
        dispatch = result.dispatches[0]
        assert dispatch["status"] == "completed", dispatch
        child = await orch.get_task(dispatch["child_task_id"])
        assert child.created_by == factory.get("scout", "1.0.0").runtime_agent_id
        assert result.assignments[0]["agent_id"] == child.created_by
        assert (await orch.get_task(child.parent_id)).created_by == factory.get(
            "research-agent", "1.0.0"
        ).runtime_agent_id
        assert calls == [{"text": "a b"}] * 2
        assert "Count text for accessibility." in sent[0] and "text-count" in sent[0]
        original, successor = skills.list_versions("text-count")
        assert original.status is SkillStatus.PUBLISHED
        assert successor.status is SkillStatus.DRAFT
        assert successor.provenance == f"evolved:text-count@1.2.3:task:{child.task_id}"
        assert "Three characters" in successor.description
        from agency.skills.executor import SkillExecutor

        doc, executable = skills.list_versions("learned-scout")
        assert doc.implementation == "documentation-only"
        assert executable.implementation == original.implementation
        assert executable.permissions == original.permissions
        assert executable.status is SkillStatus.DRAFT
        executor = SkillExecutor(ops, frozenset(original.permissions))
        assert not executor.run(executable, {"text": "test"}).success
        key = (executable.skill_id, executable.version)
        skills.transition(*key, SkillStatus.TESTING)
        skills.transition(*key, SkillStatus.APPROVED, "verified")
        published = skills.publish(*key, "verified")
        assert executor.run(published, {"text": "test"}).output == {"count": 4}

        from agency.agents.staffing import StaffingPolicy

        orch.configure_staffing(StaffingPolicy(frozenset({"owner"}), ("research",), {}))
        msg = "Create a new research agent using profile frontend-profile to "
        before = factory.list_ids()
        with pytest.raises(PermissionError):
            await orch.submit_staffing_request(msg + "private job", actor="outsider")
        with pytest.raises(PermissionError):
            await orch.submit_staffing_request(
                "Create a new coding agent to check tests", actor="owner"
            )
        assert before == factory.list_ids()
        replies = iter(['{"final":"First"}', '{"final":"Second"}'])
        first = await orch.submit_staffing_request(msg + "check ALPHA", actor="owner")
        second = await orch.submit_staffing_request(msg + "check BRAVO", actor="owner")
        assert first.status.value == second.status.value == "completed"
        assert first.created_by == second.created_by and first.task_id != second.task_id
        assert len(factory.list_ids()) == len(before) + 1
        assert "BRAVO" in sent[-1] and "ALPHA" not in sent[-1]
        factory.kernel_registry.revoke(first.created_by)
        with pytest.raises(ValueError):
            await orch.submit_staffing_request(msg + "check CHARLIE", actor="owner")
        assert len(factory.list_ids()) == len(before) + 1
    finally:
        await orch.stop()
        orch.skill_registry.close()
        skills.close()
        prompts.close()
        factory.close()


def test_missing_required_pin_fails_at_approval(tmp_path: Path) -> None:
    profiles = _profiles()
    _approved_profile(
        profiles,
        pins=(SkillPin(skill_id="a11y-check", version="1.2.0", required=True),),
    )
    service, factory, prompts, skills, _ = _service(tmp_path, profiles)
    try:
        with pytest.raises(ProfileResolutionError) as exc:
            service.request_agent(_request(profile_id="frontend-profile", profile_version="1.0.0"))
        assert exc.value.reason == "missing_required_pin"
        assert factory.list_versions("scout") == []
    finally:
        factory.close()
        prompts.close()
        skills.close()


def test_retired_and_changed_digest_deny_without_execution(tmp_path: Path) -> None:
    profiles = _profiles()
    service, factory, prompts, skills, kernels = _service(tmp_path, profiles)
    try:
        digest = _publish(skills, "text-count")
        pin = SkillPin(skill_id="text-count", version="1.2.3", digest=digest, form="executable")
        _approved_profile(profiles, pins=(pin,))
        result = service.request_agent(
            _request(profile_id="frontend-profile", profile_version="1.0.0")
        )
        assert result.attached_skills == (("text-count", "1.2.3"),)
        agent = kernels.get_required(result.agent_id)

        orch, calls = _orchestrator(tmp_path)
        try:
            orch._skill_registry = skills
            skills.transition("text-count", "1.2.3", SkillStatus.DEPRECATED)
            skills.transition("text-count", "1.2.3", SkillStatus.RETIRED)
            domain_parent = Agent(
                id="domain-parent",
                name="Research parent",
                domain="research",
                role=Role.DOMAIN,
                owner_id="owner-default",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                metadata={"blueprint_id": str(agent.parent_id)},
            )
            orch._identity_registry.register(domain_parent)
            orch._identity_registry.register(agent)
            retired = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "hi"})
            assert retired.success is False
            assert retired.error == "skill_retired"
            assert calls == []

            skills_data = dict(SkillCapabilityAdapter(skills).get("text-count", "1.2.3").to_dict())
            live_digest = skills_data["content_digest"]
            agent.metadata["skills"][0]["digest"] = "sha256:" + "1" * 64
            changed = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "hi"})
            assert changed.success is False
            assert changed.error == "skill_retired" or changed.error == "digest_mismatch"
            assert live_digest
        finally:
            if orch._skill_registry is not None:
                orch._skill_registry.close()
    finally:
        factory.close()
        prompts.close()
        skills.close()


def test_changed_digest_denies_on_live_skill(tmp_path: Path) -> None:
    orch, calls = _orchestrator(tmp_path)
    try:
        digest = _publish(orch.skill_registry, "text-count")  # type: ignore[arg-type]
        pin = _call_pin(digest)
        pin["digest"] = "sha256:" + "2" * 64
        agent = _agent(pin)
        orch._identity_registry.register(agent)
        result = orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "hi"})
        assert result.success is False
        assert result.error == "digest_mismatch"
        assert calls == []
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


def test_wrong_role_and_scope_deny_without_execution(tmp_path: Path) -> None:
    orch, calls = _orchestrator(tmp_path)
    try:
        digest = _publish(orch.skill_registry, "text-count")  # type: ignore[arg-type]
        wrong = _agent(_call_pin(digest), role=Role.BUTLER)
        allowed = _agent(_call_pin(digest), role=Role.SPECIALIZED)
        scoped = _agent(
            _call_pin(digest, eligible_roles=("subagent",), min_scope="form-a"),
            role=Role.SUBAGENT,
            scope="form-b",
        )
        for agent in (wrong, allowed, scoped):
            orch._identity_registry.register(agent)

        denied = orch.execute_skill(wrong.id, "text-count", "1.2.3", {"text": "x"})
        assert denied.success is False
        assert denied.error == "role_not_eligible"
        scoped_denied = orch.execute_skill(scoped.id, "text-count", "1.2.3", {"text": "x"})
        assert scoped_denied.error == "scope_exceeded"
        assert calls == []

        ok = orch.execute_skill(allowed.id, "text-count", "1.2.3", {"text": "hello"})
        assert ok.success is True
        assert calls == [{"text": "hello"}]
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


def test_optional_unavailable_status_is_reported_not_dispatched(tmp_path: Path) -> None:
    profiles = _profiles()
    service, factory, prompts, skills, kernels = _service(tmp_path, profiles)
    try:
        digest = _publish(skills, "text-count")
        skills.transition("text-count", "1.2.3", SkillStatus.DEPRECATED)
        skills.transition("text-count", "1.2.3", SkillStatus.RETIRED)
        pin = SkillPin(skill_id="text-count", version="1.2.3", digest=digest, required=False)
        _approved_profile(profiles, pins=(pin,))
        result = service.request_agent(
            _request(profile_id="frontend-profile", profile_version="1.0.0")
        )
        assert result.attached_skills == ()
        agent = kernels.get_required(result.agent_id)
        rows = agent.metadata["skills"]
        assert len(rows) == 1
        assert rows[0]["available"] is False
        assert rows[0]["unavailable_reason"] == "skill_retired"
        assert agent.metadata["skill_refs"] == []
    finally:
        factory.close()
        prompts.close()
        skills.close()


def test_copied_declaration_without_grant_and_permission_denial(tmp_path: Path) -> None:
    orch, calls = _orchestrator(tmp_path)
    try:
        digest = _publish(orch.skill_registry, "text-count")  # type: ignore[arg-type]
        copied = _agent(_call_pin(digest, approved=False))
        orch._identity_registry.register(copied)
        denied = orch.execute_skill(copied.id, "text-count", "1.2.3", {"text": "x"})
        assert denied.success is False
        assert denied.error == "profile_grant_missing"
        assert calls == []

        denied_orch, denied_calls = _orchestrator(
            tmp_path, authorizer=lambda actor, permission: False
        )
        try:
            pin = _call_pin(digest, permissions=("text.read",))
            agent = _agent(pin)
            denied_orch._identity_registry.register(agent)
            result = denied_orch.execute_skill(agent.id, "text-count", "1.2.3", {"text": "x"})
            assert result.success is False
            assert result.error == "permission_denied"
            assert denied_calls == []
        finally:
            if denied_orch._skill_registry is not None:
                denied_orch._skill_registry.close()
    finally:
        if orch._skill_registry is not None:
            orch._skill_registry.close()


def test_skill_forge_unknown_role_fails_closed() -> None:
    with pytest.raises(ValueError, match="unknown forge role"):
        skill_for("wizard")
    text = skill_for("striker")
    assert "SKILL: striker" in text
    assert "1.0.0" in text


def test_direct_evaluate_skill_call_is_distinguishable() -> None:
    digest = "sha256:" + "3" * 64
    pin = _call_pin(digest)
    agent = _agent(pin)
    assert (
        evaluate_skill_call(
            pin, agent, current_digest=digest, skill_status="PUBLISHED", authorizer=lambda *_: True
        )
        is None
    )
    assert (
        evaluate_skill_call(
            pin,
            agent,
            current_digest=digest,
            skill_status="RETIRED",
            authorizer=lambda *_: True,
        )
        == "skill_retired"
    )
    assert isinstance(ProfileError(), ValueError)


def test_reference_selection_prefers_specific_phrase_and_rejects_ambiguity():
    from agency.agents.staffing import select_profile
    from agency.butler.config import ReferenceProfile

    policy = ReferenceProfile(
        skill_id="guide",
        version="1.0.0",
        digest="sha256:" + "a" * 64,
        domains=("research",),
        phrases=("research",),
    )
    specific = policy.model_copy(update={"phrases": ("market research",)})
    profiles = {"general": policy, "market": specific}
    job = _request(purpose="Do MARKET-research on packaging")
    assert select_profile(job, profiles).profile_id == "market"
    assert select_profile(_request(purpose="researcher"), profiles).profile_id == ""
    assert select_profile(_request(purpose="research", domain="coding"), profiles).profile_id == ""
    with pytest.raises(ValueError, match="outside domain"):
        select_profile(_request(profile_id="market", domain="coding"), profiles)
    with pytest.raises(ValueError, match="ambiguous"):
        select_profile(job, {**profiles, "another": specific})
    explicit = _request(profile_id="general", profile_version="1.0.0", purpose=job.purpose)
    assert select_profile(explicit, profiles) is explicit


def test_reference_registry_requires_published_attested_instruction(tmp_path):
    from agency.agents.staffing import reference_registry
    from agency.butler.config import ReferenceProfile

    skills = SkillRegistry(str(tmp_path / "refs.db"))
    try:
        sid, v = "guide", "1.0.0"
        skills.register(
            SkillSpec(
                skill_id=sid,
                version=v,
                name="Guide",
                description="Reference",
                implementation="documentation-only",
                provenance="test",
            )
        )
        skills.transition(sid, v, SkillStatus.TESTING)
        skills.transition(sid, v, SkillStatus.APPROVED, "review")
        skills.publish(sid, v, "review")
        digest = SkillCapabilityAdapter(skills).get(sid, v).content_digest
        policy = ReferenceProfile(
            skill_id=sid, version=v, digest=digest, domains=("research",), phrases=("research",)
        )
        executable = policy.model_copy(
            update={"skill_id": "counter", "digest": _publish(skills, "counter", v)}
        )
        reg = reference_registry(
            {"guide": policy, "counter": executable},
            skills,
            "lead",
            lambda a, p: a == "lead" and p == "agent.approve",
        )
        with pytest.raises(ProfileResolutionError):
            reg.get("counter", v)
        with pytest.raises(ProfileResolutionError):
            reg.resolve("guide", v, resolver=_resolver(skills))
        _attestations.issue(
            CapabilityRef(CapabilityType.SKILL, sid, v),
            digest,
            approver="lead",
            decision_ref="test",
            evidence_ref="test",
        )
        resolved = reg.resolve("guide", v, resolver=_resolver(skills))
        assert resolved.attached_skills == ((sid, v),)
        assert resolved.pins[0].form == "instructions"
    finally:
        skills.close()

"""Tests for Agent Factory v1 (bounded governed slice, no LLM/exec)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from threading import Event, Thread

import pytest
from pydantic import ValidationError

from agency.agents.registry import AgentRegistry as RuntimeRegistry
from agency.capability.contract import CapabilityManifest
from agency.factory.service import AgentFactory, BlueprintStatus
from agency.kernel.identity import (
    Capability,
    IdentitySource,
    Role,
    TaskBinding,
    TrustLevel,
)
from agency.kernel.policies import ActionClass, PolicyEngine
from agency.kernel.registry import AgentRegistry as KernelRegistry


def _allow(actor: str, perm: str) -> bool:
    return perm == "agent.approve" and actor in {"approver", "lead"}


def _deny(actor: str, perm: str) -> bool:
    return False


def _factory(tmp_path, **over) -> tuple[AgentFactory, KernelRegistry, RuntimeRegistry]:
    kernels = KernelRegistry()
    runtimes = RuntimeRegistry()
    params = {
        "authorizer": _allow,
        "is_skill_published": lambda sid, ver: True,
        "is_workflow_published": lambda wid, ver: True,
        "allowed_capabilities": {"inspect", "summarize"},
        "kernel_registry": kernels,
        "runtime_registry": runtimes,
    }
    params.update(over)
    fac = AgentFactory(str(tmp_path / "factory.db"), **params)
    return fac, kernels, runtimes


def _draft(fac: AgentFactory, **over):
    args = {
        "blueprint_id": "analyst",
        "version": "1.0.0",
        "name": "Analyst",
        "domain": "research",
        "capabilities": ["inspect"],
        "role": Role.DOMAIN,
        "owner_id": "owner-a",
        "identity_source": IdentitySource.FACTORY_BLUEPRINT,
        "creator": "creator",
    }
    args.update(over)
    return fac.create(**args)


def test_create_validate_approve_activate_happy_path(tmp_path) -> None:
    fac, kernels, runtimes = _factory(tmp_path)
    try:
        bp = _draft(fac)
        assert bp.status is BlueprintStatus.DRAFT
        assert fac.validate("analyst", "1.0.0").status is BlueprintStatus.DRAFT
        approved = fac.approve("analyst", "1.0.0", approver="approver", evidence="review-1")
        assert approved.status is BlueprintStatus.APPROVED
        assert approved.approver == "approver"
        assert approved.creator != approved.approver
        agent = fac.activate("analyst", "1.0.0")
        assert agent.trust_level is TrustLevel.UNKNOWN
        assert agent.name == "Analyst"
        assert kernels.get(agent.id) is not None
        assert runtimes.get_agent(agent.id) is not None
        assert runtimes.get_agent(agent.id).agent.has_capability("inspect")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.0").runtime_agent_id == agent.id
    finally:
        fac.close()


def test_activation_is_l0_only_and_grants_no_permission(tmp_path) -> None:
    fac, kernels, _ = _factory(tmp_path)
    try:
        _draft(fac, capabilities=["inspect", "summarize"])
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        agent = fac.activate("analyst", "1.0.0")
        for cap in agent.capabilities:
            assert cap.max_level is ActionClass.L0_OBSERVATION
        engine = PolicyEngine()
        assert engine.permissions_for(agent.id) == []
        assert kernels.get_required(agent.id).trust_level is TrustLevel.UNKNOWN
    finally:
        fac.close()


def test_capability_above_l0_rejected(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        with pytest.raises(ValueError):
            _draft(
                fac,
                capabilities=[
                    Capability(name="simulate", max_level=ActionClass.L2_CONTROLLED_TESTING)
                ],
            )
    finally:
        fac.close()


def test_restart_persistence(tmp_path) -> None:
    db = str(tmp_path / "factory.db")
    kernels, runtimes = KernelRegistry(), RuntimeRegistry()
    fac = AgentFactory(
        db,
        authorizer=_allow,
        allowed_capabilities={"inspect"},
        kernel_registry=kernels,
        runtime_registry=runtimes,
    )
    fac.create(
        blueprint_id="analyst",
        version="1.0.0",
        name="Analyst",
        capabilities=["inspect"],
        creator="creator",
    )
    fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
    agent = fac.activate("analyst", "1.0.0")
    runtime_id = agent.id
    assert fac.list_events("analyst", "1.0.0")
    fac.close()
    # Restart: new empty registries (ephemeral), same SQLite file.
    fac2 = AgentFactory(
        db,
        authorizer=_allow,
        allowed_capabilities={"inspect"},
        kernel_registry=KernelRegistry(),
        runtime_registry=RuntimeRegistry(),
    )
    try:
        reopened = fac2.get("analyst", "1.0.0")
        assert reopened.status is BlueprintStatus.ACTIVE
        assert reopened.runtime_agent_id == runtime_id
        events = fac2.list_events("analyst", "1.0.0")
        assert [e["to_status"] for e in events] == ["DRAFT", "APPROVED", "ACTIVE"]
        # Fail closed: cannot re-activate a recorded ACTIVE row after restart.
        with pytest.raises(ValueError):
            fac2.activate("analyst", "1.0.0")
    finally:
        fac2.close()


def test_duplicate_version_rejected(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        _draft(fac)
        with pytest.raises(ValueError):
            _draft(fac)
        _draft(fac, version="1.0.1")
        assert len(fac.list_versions("analyst")) == 2
    finally:
        fac.close()


@pytest.mark.parametrize("bad", ["1.0", "v1.0.0", "latest", "", "1..0", "1.0.0.0"])
def test_malformed_version_rejected(tmp_path, bad: str) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        with pytest.raises(ValueError):
            _draft(fac, version=bad)
    finally:
        fac.close()


@pytest.mark.parametrize("bad", ["", "  ", "../evil", "/bin/x", "has space"])
def test_malformed_ids_rejected(tmp_path, bad: str) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        with pytest.raises(ValueError):
            _draft(fac, blueprint_id=bad)
        if not bad.strip():
            with pytest.raises(ValueError):
                _draft(fac, blueprint_id="ok", name=bad)
    finally:
        fac.close()


def test_default_capability_allowlist_denies_claims(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path, allowed_capabilities=None)
    try:
        with pytest.raises(ValueError, match="unrecognized capability"):
            _draft(fac)
        assert (
            _draft(fac, capabilities=[], name="Security / Analysis").name == "Security / Analysis"
        )
    finally:
        fac.close()


def test_unpinned_refs_rejected_at_create(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        with pytest.raises(ValueError):
            _draft(fac, skill_refs=["summarize-docs"])
        with pytest.raises(ValueError):
            _draft(fac, skill_refs=[{"skill_id": "s"}])
        with pytest.raises(ValueError):
            _draft(fac, workflow_refs=["demo"])
    finally:
        fac.close()


def test_missing_callbacks_fail_closed_for_requested_refs(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path, is_skill_published=None, is_workflow_published=None)
    try:
        fac.create(
            blueprint_id="a",
            version="1.0.0",
            name="A",
            skill_refs=[("s", "1.0.0")],
            creator="creator",
        )
        with pytest.raises(ValueError):
            fac.validate("a", "1.0.0")
        fac.create(
            blueprint_id="b",
            version="1.0.0",
            name="B",
            workflow_refs=[("w", "1.0.0")],
            creator="creator",
        )
        with pytest.raises(ValueError):
            fac.validate("b", "1.0.0")
        # No refs at all validates fine without callbacks.
        fac.create(blueprint_id="c", version="1.0.0", name="C", creator="creator")
        assert fac.validate("c", "1.0.0").status is BlueprintStatus.DRAFT
    finally:
        fac.close()


def test_unpublished_pin_rejected(tmp_path) -> None:
    fac, _, _ = _factory(
        tmp_path,
        is_skill_published=lambda sid, ver: False,
        is_workflow_published=lambda wid, ver: (wid, ver) != ("ghost", "9.9.9"),
    )
    try:
        _draft(fac, skill_refs=[("s", "1.0.0")])
        with pytest.raises(ValueError):
            fac.validate("analyst", "1.0.0")
        with pytest.raises(ValueError):
            fac.approve("analyst", "1.0.0", approver="approver", evidence="e")
    finally:
        fac.close()


def test_pinned_refs_checked_against_real_registries(tmp_path) -> None:
    from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus
    from agency.workflows.registry import WorkflowDefinition, WorkflowRegistry, WorkflowStep

    skills = SkillRegistry(str(tmp_path / "s.db"), allowed_permissions=frozenset())
    skills.register(
        SkillSpec(
            skill_id="sum",
            version="1.0.0",
            name="Sum",
            description="d",
            implementation="sum.docs",
            provenance="team",
        )
    )
    skills.transition("sum", "1.0.0", SkillStatus.TESTING)
    skills.transition("sum", "1.0.0", SkillStatus.APPROVED, "tests pass")
    skills.publish("sum", "1.0.0", "review ok")
    flows = WorkflowRegistry(str(tmp_path / "w.db"))
    flows.register(
        WorkflowDefinition(
            workflow_id="demo", version="1.0.0", steps=(WorkflowStep(step_id="a", operation="op"),)
        )
    )
    fac, _, _ = _factory(
        tmp_path,
        is_skill_published=lambda sid, ver: skills.get(sid, ver).status is SkillStatus.PUBLISHED,
        is_workflow_published=lambda wid, ver: flows.get(wid, ver) is not None,
    )
    try:
        fac.create(
            blueprint_id="a",
            version="1.0.0",
            name="A",
            skill_refs=[("sum", "1.0.0")],
            workflow_refs=[("demo", "1.0.0")],
            creator="creator",
        )
        assert fac.validate("a", "1.0.0").status is BlueprintStatus.DRAFT
        # Draft (unpublished) skill version fails closed.
        skills.register(
            SkillSpec(
                skill_id="sum",
                version="1.0.1",
                name="Sum",
                description="d",
                implementation="sum.docs",
                provenance="team",
            )
        )
        fac.create(
            blueprint_id="b",
            version="1.0.0",
            name="B",
            skill_refs=[("sum", "1.0.1")],
            creator="creator",
        )
        with pytest.raises(ValueError):
            fac.validate("b", "1.0.0")
    finally:
        fac.close()
        skills.close()
        flows.close()


def test_self_approval_denied(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        _draft(fac, creator="creator")
        with pytest.raises(ValueError):
            fac.approve("analyst", "1.0.0", approver="creator", evidence="e1")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.DRAFT
    finally:
        fac.close()


def test_unauthorized_approver_denied(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path, authorizer=_deny)
    try:
        _draft(fac)
        with pytest.raises(PermissionError):
            fac.approve("analyst", "1.0.0", approver="mallory", evidence="e1")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.DRAFT
    finally:
        fac.close()


def test_approve_without_authorizer_fails_closed(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path, authorizer=None)
    try:
        _draft(fac)
        with pytest.raises(PermissionError):
            fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
    finally:
        fac.close()


def test_approve_requires_evidence(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        _draft(fac)
        with pytest.raises(ValueError):
            fac.approve("analyst", "1.0.0", approver="approver", evidence="  ")
    finally:
        fac.close()


def test_no_preapproval_activation(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        _draft(fac)
        with pytest.raises(ValueError):
            fac.activate("analyst", "1.0.0")
    finally:
        fac.close()


def test_double_activation_rejected(tmp_path) -> None:
    fac, kernels, _ = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        fac.activate("analyst", "1.0.0")
        with pytest.raises(ValueError):
            fac.activate("analyst", "1.0.0")
        assert kernels.count(include_revoked=True) == 1
    finally:
        fac.close()


def test_activation_event_failure_rolls_back_both_registries(tmp_path) -> None:
    fac, kernels, runtimes = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        fac._conn.execute(
            "CREATE TRIGGER reject_activation_event BEFORE INSERT ON factory_events "
            "WHEN NEW.to_status = 'ACTIVE' BEGIN SELECT RAISE(FAIL, 'audit unavailable'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
            fac.activate("analyst", "1.0.0")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.APPROVED
        assert fac.get("analyst", "1.0.0").runtime_agent_id is None
        assert kernels.count() == 0
        assert not runtimes.list_agents()
        assert [e["to_status"] for e in fac.list_events("analyst", "1.0.0")] == [
            "DRAFT",
            "APPROVED",
        ]
    finally:
        fac.close()


def test_revoke_during_activation_cleans_up_identity(tmp_path) -> None:
    kernels = KernelRegistry()
    ready = Event()
    registered = Event()
    started = Event()
    activation_done = Event()
    completed = Event()
    errors: list[Exception] = []

    class PausingRevoker(AgentFactory):
        def get(self, blueprint_id, version):
            bp = super().get(blueprint_id, version)
            if not started.is_set():
                started.set()
                assert activation_done.wait(5), "activation did not finish"
            return bp

    def revoke_in_thread() -> None:
        revoker = None
        try:
            revoker = PausingRevoker(
                str(tmp_path / "factory.db"),
                kernel_registry=kernels,
                runtime_registry=racing,
            )
            ready.set()
            assert registered.wait(5), "activation did not register"
            revoker.revoke("analyst", "1.0.0", evidence="incident")
        except Exception as exc:  # noqa: BLE001 - report worker failures to test thread
            errors.append(exc)
        finally:
            if revoker is not None:
                revoker.close()
            completed.set()

    class RacingRuntimeRegistry(RuntimeRegistry):
        def register(self, agent, *, metadata=None):
            result = super().register(agent, metadata=metadata)
            registered.set()
            # Old revoke reads APPROVED and pauses; serialized revoke waits
            # until activation commits before it can read the row.
            started.wait(0.2)
            return result

    racing = RacingRuntimeRegistry()
    fac, _, _ = _factory(tmp_path, kernel_registry=kernels, runtime_registry=racing)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        thread = Thread(target=revoke_in_thread)
        thread.start()
        assert ready.wait(5), "revoker did not initialize"
        agent = fac.activate("analyst", "1.0.0")
        activation_done.set()
        assert completed.wait(5), "revocation did not finish"
        assert not errors
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.REVOKED
        assert kernels.get_required(agent.id).revoked
        assert racing.get_agent(agent.id) is None
    finally:
        activation_done.set()
        registered.set()
        fac.close()


def test_revocation_marks_row_and_kernel_identity(tmp_path) -> None:
    fac, kernels, runtimes = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        agent = fac.activate("analyst", "1.0.0")
        revoked = fac.revoke("analyst", "1.0.0", evidence="incident-7")
        assert revoked.status is BlueprintStatus.REVOKED
        assert kernels.get_required(agent.id).revoked is True
        assert agent.id not in runtimes
        # Provenance retained: events survive, row still readable.
        kinds = [e["to_status"] for e in fac.list_events("analyst", "1.0.0")]
        assert kinds == ["DRAFT", "APPROVED", "ACTIVE", "REVOKED"]
        # Idempotent second revoke.
        again = fac.revoke("analyst", "1.0.0", evidence="incident-7")
        assert again.status is BlueprintStatus.REVOKED
    finally:
        fac.close()


def test_revocation_audit_failure_keeps_active_identity(tmp_path) -> None:
    fac, kernels, runtimes = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        agent = fac.activate("analyst", "1.0.0")
        fac._conn.execute("""
            CREATE TRIGGER fail_revoke_event BEFORE INSERT ON factory_events
            WHEN NEW.to_status = 'REVOKED'
            BEGIN SELECT RAISE(ABORT, 'audit failure'); END
        """)
        with pytest.raises(Exception, match="audit failure"):
            fac.revoke("analyst", "1.0.0", evidence="incident")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert not kernels.get_required(agent.id).revoked
        assert runtimes.get_agent(agent.id) is not None
        assert "REVOKED" not in [e["to_status"] for e in fac.list_events("analyst", "1.0.0")]
    finally:
        fac.close()


def test_revoke_draft_without_runtime(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        _draft(fac)
        revoked = fac.revoke("analyst", "1.0.0", evidence="withdrawn")
        assert revoked.status is BlueprintStatus.REVOKED
        with pytest.raises(ValueError):
            fac.approve("analyst", "1.0.0", approver="approver", evidence="e")
    finally:
        fac.close()


def test_version_isolation_new_version_needs_approval(tmp_path) -> None:
    fac, kernels, _ = _factory(tmp_path)
    try:
        _draft(fac, version="1.0.0")
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        first = fac.activate("analyst", "1.0.0")
        _draft(fac, version="1.0.1", capabilities=["inspect", "summarize"])
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.DRAFT
        with pytest.raises(ValueError):
            fac.activate("analyst", "1.0.1")
        fac.approve("analyst", "1.0.1", approver="lead", evidence="e2")
        # A stale plain activation is routed through the governed replacement
        # path, so it cannot leave two ACTIVE revisions behind.
        second = fac.activate("analyst", "1.0.1")
        assert second.id != first.id
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.REVOKED
        assert kernels.get_required(first.id).revoked is True
        assert {c.name for c in second.capabilities} == {"inspect", "summarize"}
    finally:
        fac.close()


def test_unknown_blueprint_raises_keyerror(tmp_path) -> None:
    fac, _, _ = _factory(tmp_path)
    try:
        with pytest.raises(KeyError):
            fac.get("missing", "1.0.0")
        with pytest.raises(KeyError):
            fac.validate("missing", "1.0.0")
        with pytest.raises(KeyError):
            fac.activate("missing", "1.0.0")
    finally:
        fac.close()


def test_explicit_recovery_rehydrates_active_identity_with_authorization(tmp_path) -> None:
    db = str(tmp_path / "factory.db")
    fac, _, _ = _factory(tmp_path)
    _draft(fac)
    fac.approve("analyst", "1.0.0", approver="approver", evidence="approval")
    original = fac.activate("analyst", "1.0.0")
    fac.close()

    kernels, runtimes = KernelRegistry(), RuntimeRegistry()
    recovered_factory = AgentFactory(
        db,
        authorizer=lambda actor, permission: (
            actor == "recovery-operator" and permission == "agent.recover"
        ),
        is_skill_published=lambda _sid, _version: True,
        is_workflow_published=lambda _wid, _version: True,
        allowed_capabilities={"inspect", "summarize"},
        kernel_registry=kernels,
        runtime_registry=runtimes,
    )
    try:
        with pytest.raises(PermissionError):
            recovered_factory.recover_active(
                "analyst", "1.0.0", actor="intruder", evidence="restart incident"
            )
        assert kernels.get(original.id) is None

        recovered = recovered_factory.recover_active(
            "analyst", "1.0.0", actor="recovery-operator", evidence="restart incident"
        )
        assert recovered.id == original.id
        assert recovered.trust_level is TrustLevel.UNKNOWN
        assert all(cap.max_level is ActionClass.L0_OBSERVATION for cap in recovered.capabilities)
        assert kernels.get_required(original.id) is recovered
        assert runtimes.get_agent(original.id) is not None
        assert recovered_factory.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert recovered_factory.list_events("analyst", "1.0.0")[-1]["to_status"] == "ACTIVE"
        assert recovered_factory.list_events("analyst", "1.0.0")[-1]["actor"] == "recovery-operator"
        assert (
            recovered_factory.recover_active(
                "analyst", "1.0.0", actor="recovery-operator", evidence="repeat recovery"
            ).id
            == original.id
        )
    finally:
        recovered_factory.close()


def test_recovery_rejects_conflicting_identity_and_blank_evidence(tmp_path) -> None:
    fac, kernels, runtimes = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="approval")
        original = fac.activate("analyst", "1.0.0")
        with pytest.raises(ValueError, match="evidence"):
            fac.recover_active("analyst", "1.0.0", actor="approver", evidence=" ")
        assert kernels.get_required(original.id).revoked is False
        assert runtimes.get_agent(original.id) is not None
    finally:
        fac.close()


class _FailingRuntimeRegistry:
    """Runtime registry whose register fails after the first call."""

    def __init__(self) -> None:
        self.calls = 0

    def register(self, agent: object) -> None:
        self.calls += 1
        if self.calls > 1:
            raise RuntimeError("runtime registration unavailable")

    def deregister(self, agent_id: str) -> None:
        return None

    def get_agent(self, agent_id: str) -> None:
        return None


def test_reversion_activates_new_and_revokes_old_atomically(tmp_path) -> None:
    fac, kernels, runtimes = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        old_agent = fac.activate("analyst", "1.0.0")
        _draft(fac, version="1.0.1")
        fac.approve("analyst", "1.0.1", approver="approver", evidence="e2")
        agent = fac.reversion("analyst", "1.0.1", "1.0.0", evidence="superseded by 1.0.1")
        assert agent.id != old_agent.id
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.1").runtime_agent_id == agent.id
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.REVOKED
        assert fac.get("analyst", "1.0.0").runtime_agent_id == old_agent.id
        assert kernels.get_required(agent.id).metadata["blueprint_version"] == "1.0.1"
        assert kernels.get_required(old_agent.id).revoked is True
        assert runtimes.get_agent(agent.id) is not None
        assert runtimes.get_agent(old_agent.id) is None
        assert [e["to_status"] for e in fac.list_events("analyst", "1.0.1")] == [
            "DRAFT",
            "APPROVED",
            "ACTIVE",
        ]
        last_old = fac.list_events("analyst", "1.0.0")[-1]
        assert last_old["to_status"] == "REVOKED"
        assert last_old["evidence"] == "superseded by 1.0.1"
    finally:
        fac.close()


def test_reversion_requires_active_old_and_approved_new(tmp_path) -> None:
    fac, _kernels, _ = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        _draft(fac, version="1.0.1")
        with pytest.raises(ValueError, match="ACTIVE old version"):
            fac.reversion("analyst", "1.0.1", "1.0.0", evidence="superseded")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.APPROVED
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.DRAFT
        fac.activate("analyst", "1.0.0")
        with pytest.raises(ValueError, match="APPROVED"):
            fac.reversion("analyst", "1.0.1", "1.0.0", evidence="superseded")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.DRAFT
    finally:
        fac.close()


def test_reversion_rolls_back_registration_failure_atomically(tmp_path) -> None:
    fac, kernels, _ = _factory(tmp_path, runtime_registry=_FailingRuntimeRegistry())
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="e1")
        old_agent = fac.activate("analyst", "1.0.0")
        _draft(fac, version="1.0.1")
        fac.approve("analyst", "1.0.1", approver="approver", evidence="e2")
        with pytest.raises(ValueError, match="runtime registration failed closed"):
            fac.reversion("analyst", "1.0.1", "1.0.0", evidence="superseded")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.0").runtime_agent_id == old_agent.id
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.APPROVED
        assert fac.get("analyst", "1.0.1").runtime_agent_id is None
        assert kernels.get_required(old_agent.id).revoked is False
    finally:
        fac.close()


# ---------------------------------------------------------------------------
# Phase 1 — typed role contract and issuance protection
# ---------------------------------------------------------------------------


def _role_authorizer(actor: str, permission: str) -> bool:
    return permission in {"agent.approve", "agent.recover", "agent.classify"} and actor in {
        "approver",
        "lead",
        "recovery-operator",
    }


def _typed_factory(tmp_path, **over):
    kernels = KernelRegistry()
    runtimes = RuntimeRegistry()
    params = {
        "authorizer": _role_authorizer,
        "is_skill_published": lambda sid, ver: True,
        "is_workflow_published": lambda wid, ver: True,
        "allowed_capabilities": {"inspect", "summarize"},
        "kernel_registry": kernels,
        "runtime_registry": runtimes,
    }
    params.update(over)
    fac = AgentFactory(str(tmp_path / "typed-factory.db"), **params)
    return fac, kernels, runtimes


def _issue_parent(fac, bid: str, role: Role, *, owner: str = "owner-a", domain: str = "coding"):
    fac.create(
        bid,
        "1.0.0",
        bid.replace("-", " ").title(),
        role=role,
        owner_id=owner,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        domain=domain,
        creator="creator",
    )
    fac.approve(bid, "1.0.0", approver="approver", evidence="parent approval")
    return fac.activate(bid, "1.0.0")


def _typed_draft(
    fac,
    bid: str,
    role: Role | str,
    *,
    parent_id: str | None = None,
    owner: str = "owner-a",
    domain: str = "coding",
    version: str = "1.0.0",
    task_binding: TaskBinding | None = None,
    source: IdentitySource = IdentitySource.FACTORY_BLUEPRINT,
    **over,
):
    return fac.create(
        bid,
        version,
        bid.replace("-", " ").title(),
        role=role,
        owner_id=owner,
        parent_id=parent_id,
        identity_source=source,
        task_binding=task_binding,
        domain=domain,
        creator="creator",
        **over,
    )


def _approve_activate(fac, bid: str, version: str = "1.0.0"):
    fac.approve(bid, version, approver="approver", evidence="typed approval")
    return fac.activate(bid, version)


def test_role_matrix_legal_paths_issue_typed_identities(tmp_path) -> None:
    fac, kernels, runtimes = _typed_factory(tmp_path)
    try:
        butler = _approve_activate(
            fac,
            _typed_draft(fac, "butler", Role.BUTLER, domain="general").blueprint_id,
        )
        domain = _issue_parent(fac, "coding-domain", Role.DOMAIN)
        specialized = _approve_activate(
            fac,
            _typed_draft(fac, "frontend", Role.SPECIALIZED, parent_id="coding-domain").blueprint_id,
        )
        sub_binding = TaskBinding(
            task_id="task-1",
            parent_task_id="assignment-1",
            deadline=datetime.now(UTC) + timedelta(minutes=30),
            budget=3,
        )
        subagent = _approve_activate(
            fac,
            _typed_draft(
                fac,
                "a11y-sub",
                Role.SUBAGENT,
                parent_id="frontend",
                task_binding=sub_binding,
            ).blueprint_id,
        )
        blacksmith = _approve_activate(
            fac,
            _typed_draft(fac, "forge-manager", Role.BLACKSMITH, domain="forge").blueprint_id,
        )
        forge_binding = TaskBinding(task_id="job-1", attempt_id="attempt-1", budget=5)
        striker = _approve_activate(
            fac,
            _typed_draft(
                fac,
                "external-striker",
                Role.STRIKER,
                parent_id="forge-manager",
                domain="forge",
                task_binding=forge_binding,
            ).blueprint_id,
        )
        apprentice = _approve_activate(
            fac,
            _typed_draft(
                fac,
                "internal-apprentice",
                Role.APPRENTICE,
                parent_id="forge-manager",
                domain="forge",
                task_binding=forge_binding,
            ).blueprint_id,
        )
        expected = {
            butler.id: (Role.BUTLER, None),
            domain.id: (Role.DOMAIN, None),
            specialized.id: (Role.SPECIALIZED, "coding-domain"),
            subagent.id: (Role.SUBAGENT, "frontend"),
            blacksmith.id: (Role.BLACKSMITH, None),
            striker.id: (Role.STRIKER, "forge-manager"),
            apprentice.id: (Role.APPRENTICE, "forge-manager"),
        }
        for agent_id, (role, parent_id) in expected.items():
            agent = kernels.get_required(agent_id)
            assert agent.role is role
            assert agent.parent_id == parent_id
            assert agent.owner_id == "owner-a"
            assert agent.identity_source is IdentitySource.FACTORY_BLUEPRINT
            assert agent.metadata["role"] == role.value
            assert runtimes.get_agent(agent_id).agent is agent
        assert subagent.task_binding == sub_binding
        assert striker.task_binding == forge_binding
        assert apprentice.task_binding == forge_binding
    finally:
        fac.close()


@pytest.mark.parametrize("role", [Role.SPECIALIZED, Role.SUBAGENT, Role.STRIKER, Role.APPRENTICE])
def test_child_roles_require_a_parent(tmp_path, role: Role) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        with pytest.raises(ValueError, match="parent"):
            _typed_draft(fac, "orphan-" + role.value, role)
    finally:
        fac.close()


def test_unknown_role_rejected_at_create_and_at_identity_level(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        with pytest.raises(ValueError, match="unknown role"):
            _typed_draft(fac, "wizard", "wizard")
        with pytest.raises(ValidationError):
            from agency.kernel.identity import Agent

            Agent(name="bad", role="wizard")  # type: ignore[arg-type]
    finally:
        fac.close()


@pytest.mark.parametrize(
    ("parent_role", "child_role", "match"),
    [
        (Role.BUTLER, Role.SPECIALIZED, "parent role"),
        (Role.DOMAIN, Role.SUBAGENT, "parent role"),
        (Role.DOMAIN, Role.STRIKER, "parent role"),
    ],
)
def test_wrong_parent_role_rejected(tmp_path, parent_role, child_role, match) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _issue_parent(fac, "parent-" + parent_role.value, parent_role)
        with pytest.raises(ValueError, match=match):
            _typed_draft(
                fac,
                "child-" + child_role.value,
                child_role,
                parent_id="parent-" + parent_role.value,
            )
    finally:
        fac.close()


def test_wrong_parent_domain_and_cross_owner_rejected(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _issue_parent(fac, "research-domain", Role.DOMAIN, domain="research")
        with pytest.raises(ValueError, match="domain"):
            _typed_draft(fac, "frontend", Role.SPECIALIZED, parent_id="research-domain")
        _issue_parent(fac, "other-domain", Role.DOMAIN, owner="owner-b")
        with pytest.raises(ValueError, match="owner"):
            _typed_draft(fac, "frontend", Role.SPECIALIZED, parent_id="other-domain")
    finally:
        fac.close()


def test_revoked_parent_cannot_issue_child(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _issue_parent(fac, "coding-domain", Role.DOMAIN)
        fac.revoke("coding-domain", "1.0.0", evidence="incident")
        with pytest.raises(ValueError, match="revoked"):
            _typed_draft(fac, "frontend", Role.SPECIALIZED, parent_id="coding-domain")
    finally:
        fac.close()


def test_caller_supplied_role_metadata_or_grants_rejected(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        with pytest.raises(ValidationError):
            from agency.kernel.identity import Agent

            Agent(name="x", role=Role.BUTLER, grants={"inspect": "L2"})  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            fac.create(
                "butler",
                "1.0.0",
                "Butler",
                role=Role.BUTLER,
                creator="creator",
                grants={"inspect": "L2"},  # type: ignore[arg-type]
            )
    finally:
        fac.close()


@pytest.mark.parametrize("role", [Role.BUTLER, Role.BLACKSMITH])
def test_duplicate_singletons_rejected_for_same_owner(tmp_path, role: Role) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _approve_activate(
            fac, _typed_draft(fac, "first-" + role.value, role, domain="general").blueprint_id
        )
        _typed_draft(fac, "second-" + role.value, role, domain="general")
        with pytest.raises(ValueError, match="singleton"):
            fac.approve("second-" + role.value, "1.0.0", approver="approver", evidence="e")
    finally:
        fac.close()


def test_role_change_under_historical_id_refused_on_recovery(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _approve_activate(fac, _typed_draft(fac, "coding-domain", Role.DOMAIN).blueprint_id)
        assert fac.get("coding-domain", "1.0.0").role is Role.DOMAIN
        # Tamper with the durable record underneath a live identity.
        fac._conn.execute(
            "UPDATE blueprints SET role = ? WHERE blueprint_id = ?",
            (Role.BUTLER.value, "coding-domain"),
        )
        fac._conn.commit()
        with pytest.raises(ValueError, match="conflicts|role"):
            fac.recover_active(
                "coding-domain", "1.0.0", actor="recovery-operator", evidence="tampered"
            )
    finally:
        fac.close()


def test_reversion_rejects_role_or_owner_change(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _approve_activate(fac, _typed_draft(fac, "coding-domain", Role.DOMAIN).blueprint_id)
        _typed_draft(
            fac, "coding-domain", Role.SPECIALIZED, version="1.0.1", parent_id="coding-domain"
        )
        fac.approve("coding-domain", "1.0.1", approver="approver", evidence="typed approval")
        with pytest.raises(ValueError, match="role|logical identity"):
            fac.reversion("coding-domain", "1.0.1", "1.0.0", evidence="superseded")
    finally:
        fac.close()


def test_legacy_blueprint_rows_stay_readable_but_need_classification(tmp_path) -> None:
    db = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db)
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "CREATE TABLE blueprints (blueprint_id TEXT NOT NULL, version TEXT NOT NULL, "
        "name TEXT NOT NULL, domain TEXT NOT NULL, capabilities_json TEXT NOT NULL, "
        "capability_ceilings_json TEXT NOT NULL DEFAULT '[]', tools_json TEXT NOT NULL DEFAULT '[]', "
        "skills_json TEXT NOT NULL, workflows_json TEXT NOT NULL, prompts_json TEXT NOT NULL DEFAULT '[]', "
        "prompt_params_json TEXT NOT NULL DEFAULT '{}', prompt_override TEXT NOT NULL DEFAULT '', "
        "creator TEXT NOT NULL, status TEXT NOT NULL, approver TEXT, evidence TEXT NOT NULL, "
        "runtime_agent_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (blueprint_id, version))"
    )
    conn.execute(
        "INSERT INTO blueprints VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "legacy",
            "1.0.0",
            "Legacy",
            "research",
            '["inspect"]',
            "[]",
            "[]",
            "[]",
            "[]",
            "[]",
            "{}",
            "",
            "creator",
            "ACTIVE",
            "approver",
            "old evidence",
            "legacy-runtime-id",
            now,
            now,
        ),
    )
    conn.commit()
    conn.close()

    fac = AgentFactory(
        db,
        authorizer=_role_authorizer,
        allowed_capabilities={"inspect"},
        kernel_registry=KernelRegistry(),
        runtime_registry=RuntimeRegistry(),
    )
    try:
        bp = fac.get("legacy", "1.0.0")
        assert bp.role is Role.UNCLASSIFIED
        with pytest.raises(ValueError, match="UNCLASSIFIED|classification"):
            fac.recover_active("legacy", "1.0.0", actor="recovery-operator", evidence="restart")
        classified = fac.classify(
            "legacy",
            "1.0.0",
            role=Role.DOMAIN,
            owner_id="owner-a",
            actor="lead",
            evidence="legacy mapping approved",
        )
        assert classified.role is Role.DOMAIN
        agent = fac.recover_active("legacy", "1.0.0", actor="recovery-operator", evidence="restart")
        assert agent.role is Role.DOMAIN
    finally:
        fac.close()


def test_kernel_registry_rejects_typed_role_mismatch() -> None:
    registry = KernelRegistry()
    from agency.kernel.identity import Agent

    registry.register(
        agent := Agent(
            name="domain",
            role=Role.DOMAIN,
            owner_id="owner-a",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            metadata={"blueprint_id": "coding-domain"},
        )
    )
    with pytest.raises(ValueError, match="parent"):
        registry.register(
            Agent(
                name="orphan",
                role=Role.SPECIALIZED,
                owner_id="owner-a",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                parent_id="missing-parent",
            )
        )
    with pytest.raises(ValueError, match="owner"):
        registry.register(
            Agent(
                name="cross-owner",
                role=Role.DOMAIN,
                owner_id="owner-b",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                metadata={"blueprint_id": "coding-domain"},
            )
        )
    assert len(registry) == 1
    assert agent.role is Role.DOMAIN


def test_legacy_blueprint_requires_explicit_manifest_adoption(tmp_path) -> None:
    import json

    from agency.capability.contract import CapabilityManifest
    from agency.capability.resolver import build_capability_manifest

    db = str(tmp_path / "legacy-manifest.db")
    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE blueprints (blueprint_id TEXT NOT NULL, version TEXT NOT NULL, "
        "name TEXT NOT NULL, domain TEXT NOT NULL, capabilities_json TEXT NOT NULL, "
        "capability_ceilings_json TEXT NOT NULL DEFAULT '[]', tools_json TEXT NOT NULL DEFAULT '[]', "
        "skills_json TEXT NOT NULL, workflows_json TEXT NOT NULL, prompts_json TEXT NOT NULL DEFAULT '[]', "
        "prompt_params_json TEXT NOT NULL DEFAULT '{}', prompt_override TEXT NOT NULL DEFAULT '', "
        "creator TEXT NOT NULL, status TEXT NOT NULL, approver TEXT, evidence TEXT NOT NULL, "
        "runtime_agent_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (blueprint_id, version))"
    )
    for bid in ("legacy-plain", "legacy-adopt"):
        conn.execute(
            "INSERT INTO blueprints (blueprint_id, version, name, domain, capabilities_json,"
            " capability_ceilings_json, tools_json, skills_json, workflows_json, prompts_json,"
            " prompt_params_json, prompt_override, creator, status, approver, evidence,"
            " runtime_agent_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                bid,
                "1.0.0",
                bid,
                "general",
                "[]",
                "[]",
                "[]",
                "[]",
                "[]",
                "[]",
                "{}",
                "",
                "creator",
                "DRAFT",
                None,
                "",
                None,
                now,
                now,
            ),
        )
    conn.commit()
    conn.close()

    fac = AgentFactory(
        db,
        authorizer=_allow,
        is_skill_published=lambda sid, ver: True,
        allowed_capabilities={"inspect"},
    )
    try:
        for bid in ("legacy-plain", "legacy-adopt"):
            bp = fac.get(bid, "1.0.0")
            assert bp.capability_manifest_json == ""
            assert bp.to_dict()["capability_manifest_json"] == ""
            assert fac.list_versions(bid)[0].capability_manifest_json == ""
        approved = fac.approve("legacy-plain", "1.0.0", approver="approver", evidence="legacy")
        assert approved.capability_manifest_json == ""

        manifest = build_capability_manifest(
            (), profile_ref="legacy-adopt@1.0.0", role="domain", domain="general"
        )
        adopted = fac.approve(
            "legacy-adopt",
            "1.0.0",
            approver="approver",
            evidence="explicit manifest adoption",
            capability_manifest=manifest,
        )
        loaded = CapabilityManifest.from_dict(json.loads(adopted.capability_manifest_json))
        assert loaded.digest == manifest.digest
    finally:
        fac.close()


def test_capability_manifest_payload_bounds_and_digest(tmp_path) -> None:
    from agency.factory.service import MAX_JSON_BYTES

    fac, _, _ = _factory(tmp_path)
    try:
        with pytest.raises(ValueError, match="capability manifest exceeds 64KB"):
            fac.create(
                "oversized",
                "1.0.0",
                "Oversized",
                creator="creator",
                capability_manifest={"blob": "x" * (MAX_JSON_BYTES + 1)},
            )
        with pytest.raises(ValueError, match="digest"):
            fac.create(
                "tampered",
                "1.0.0",
                "Tampered",
                creator="creator",
                capability_manifest={
                    "schema_version": 1,
                    "profile_ref": "tampered@1.0.0",
                    "role": "domain",
                    "domain": "general",
                    "direct_refs": [],
                    "resolved_refs": [],
                    "graph_digests": [],
                    "requested_permissions": [],
                    "digest": "sha256:" + "0" * 64,
                },
            )
    finally:
        fac.close()


# ---------------------------------------------------------------------------
# Task 2 — governed manifest activation, recovery and rollback
# ---------------------------------------------------------------------------


def _manifest_with_pin(version: str, skill_id: str) -> CapabilityManifest:
    from agency.capability.contract import CapabilityRef, CapabilityType

    pin = CapabilityRef(CapabilityType.SKILL, skill_id, "1.0.0")
    return CapabilityManifest(
        1,
        f"analyst-profile@{version}",
        "domain",
        "research",
        (pin,),
        (pin,),
        (),
        ("inspect",),
    )


def test_required_pin_retired_after_approval_keeps_old_active(tmp_path) -> None:
    live = {"required-skill": True}
    fac, kernels, _ = _factory(
        tmp_path,
        authorizer=lambda actor, perm: perm == "agent.approve",
        is_skill_published=lambda sid, ver: live.get(sid, False),
    )
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="review-1")
        old = fac.activate("analyst", "1.0.0")
        _draft(
            fac, version="1.0.1", capability_manifest=_manifest_with_pin("1.0.1", "required-skill")
        )
        fac.approve("analyst", "1.0.1", approver="approver", evidence="review-2")
        live["required-skill"] = False
        with pytest.raises(ValueError, match="manifest pin|not published"):
            fac.reversion("analyst", "1.0.1", "1.0.0", evidence="upgrade")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.APPROVED
        assert fac.get("analyst", "1.0.1").runtime_agent_id is None
        assert kernels.get_required(old.id).revoked is False
    finally:
        fac.close()


def test_interrupted_replacement_is_retryable_and_recoverable(tmp_path) -> None:
    state = {"fail": False}

    def published(sid: str, ver: str) -> bool:
        if state["fail"]:
            raise RuntimeError("capability registry unavailable")
        return True

    fac, _kernels, _runtimes = _factory(
        tmp_path,
        authorizer=lambda actor, perm: perm in {"agent.approve", "agent.recover"},
        is_skill_published=published,
    )
    try:
        _draft(fac, capability_manifest=_manifest_with_pin("1.0.0", "stable-skill"))
        fac.approve("analyst", "1.0.0", approver="approver", evidence="review-1")
        fac.activate("analyst", "1.0.0")
        _draft(
            fac,
            version="1.0.1",
            capability_manifest=_manifest_with_pin("1.0.1", "stable-skill"),
        )
        fac.approve("analyst", "1.0.1", approver="approver", evidence="review-2")
        state["fail"] = True
        with pytest.raises(ValueError, match="failed closed"):
            fac.reversion("analyst", "1.0.1", "1.0.0", evidence="interrupted upgrade")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.APPROVED
        assert fac.get("analyst", "1.0.1").runtime_agent_id is None
        state["fail"] = False
        replacement = fac.reversion("analyst", "1.0.1", "1.0.0", evidence="retried upgrade")

        restarted = AgentFactory(
            str(tmp_path / "factory.db"),
            authorizer=lambda actor, perm: perm in {"agent.approve", "agent.recover"},
            is_skill_published=published,
            allowed_capabilities={"inspect", "summarize"},
            kernel_registry=KernelRegistry(),
            runtime_registry=RuntimeRegistry(),
        )
        try:
            recovered = restarted.recover_active(
                "analyst", "1.0.1", actor="recovery-operator", evidence="restart"
            )
            assert recovered.id == replacement.id
        finally:
            restarted.close()
    finally:
        fac.close()


def test_stale_activation_cannot_create_a_second_active_revision(tmp_path) -> None:
    fac, kernels, _runtimes = _factory(tmp_path)
    try:
        _draft(fac)
        fac.approve("analyst", "1.0.0", approver="approver", evidence="review-1")
        fac.activate("analyst", "1.0.0")
        _draft(fac, version="1.0.1")
        fac.approve("analyst", "1.0.1", approver="approver", evidence="review-2")
        replacement = fac.reversion("analyst", "1.0.1", "1.0.0", evidence="upgrade")
        _draft(fac, version="1.0.2")
        fac.approve("analyst", "1.0.2", approver="approver", evidence="review-3")
        stale = fac.activate("analyst", "1.0.2")
        assert [
            bp.version for bp in fac.list_versions("analyst") if bp.status is BlueprintStatus.ACTIVE
        ] == ["1.0.2"]
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.REVOKED
        assert stale.id != replacement.id
        assert (
            sum(
                1
                for agent in kernels.list_agents()
                if agent.metadata.get("blueprint_id") == "analyst"
            )
            == 1
        )
        assert kernels.get_required(replacement.id).revoked is True
    finally:
        fac.close()


def test_recovery_and_rollback_revalidate_revoked_dependency(tmp_path) -> None:
    live = {"dep-a": True, "dep-b": True}
    fac, kernels, _runtimes = _factory(
        tmp_path,
        authorizer=lambda actor, perm: perm in {"agent.approve", "agent.recover"},
        is_skill_published=lambda sid, ver: live.get(sid, False),
    )
    try:
        _draft(fac, capability_manifest=_manifest_with_pin("1.0.0", "dep-a"))
        fac.approve("analyst", "1.0.0", approver="approver", evidence="review-1")
        old = fac.activate("analyst", "1.0.0")
        _draft(
            fac,
            version="1.0.1",
            capability_manifest=_manifest_with_pin("1.0.1", "dep-b"),
        )
        fac.approve("analyst", "1.0.1", approver="approver", evidence="review-2")
        live["dep-b"] = False
        with pytest.raises(ValueError, match="manifest pin|not published"):
            fac.reversion("analyst", "1.0.1", "1.0.0", evidence="rollback target revoked")
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
        assert fac.get("analyst", "1.0.1").status is BlueprintStatus.APPROVED
        live["dep-a"] = False
        with pytest.raises(ValueError, match="manifest pin|not published"):
            fac.recover_active("analyst", "1.0.0", actor="recovery-operator", evidence="restart")
        assert kernels.get_required(old.id).revoked is False
        assert fac.get("analyst", "1.0.0").status is BlueprintStatus.ACTIVE
    finally:
        fac.close()


# ---------------------------------------------------------------------------
# Classification hardening (gaps.md:583)
# ---------------------------------------------------------------------------


def _legacy_row(fac: AgentFactory, bid: str, **over):
    args = {
        "blueprint_id": bid,
        "version": "1.0.0",
        "name": bid.replace("-", " ").title(),
        "domain": "research",
        "creator": "legacy-import",
    }
    args.update(over)
    return fac.create(**args)


def test_classify_refuses_active_typed_blueprint(tmp_path) -> None:
    fac, kernels, _ = _typed_factory(tmp_path)
    try:
        _approve_activate(fac, _typed_draft(fac, "coding-domain", Role.DOMAIN).blueprint_id)
        with pytest.raises(ValueError, match="ACTIVE"):
            fac.classify(
                "coding-domain",
                "1.0.0",
                role=Role.BUTLER,
                owner_id="owner-a",
                actor="lead",
                evidence="attempted rewrite",
            )
        assert fac.get("coding-domain", "1.0.0").role is Role.DOMAIN
        assert kernels.list_agents()[0].role is Role.DOMAIN
    finally:
        fac.close()


@pytest.mark.parametrize("role", [Role.BUTLER, Role.BLACKSMITH])
def test_classify_refuses_duplicate_singleton(tmp_path, role: Role) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _approve_activate(fac, _typed_draft(fac, "first-" + role.value, role).blueprint_id)
        _legacy_row(fac, "legacy-" + role.value)
        with pytest.raises(ValueError, match="singleton|already"):
            fac.classify(
                "legacy-" + role.value,
                "1.0.0",
                role=role,
                owner_id="owner-a",
                actor="lead",
                evidence="roster mapping",
            )
        assert fac.get("legacy-" + role.value, "1.0.0").role is Role.UNCLASSIFIED
    finally:
        fac.close()


def test_classify_refuses_revoked_live_parent(tmp_path) -> None:
    fac, kernels, _ = _typed_factory(tmp_path)
    try:
        parent = _approve_activate(
            fac, _typed_draft(fac, "coding-domain", Role.DOMAIN).blueprint_id
        )
        kernels.revoke(parent.id)
        _legacy_row(fac, "legacy-child", domain="coding")
        with pytest.raises(ValueError, match="parent|revoked|admitted"):
            fac.classify(
                "legacy-child",
                "1.0.0",
                role=Role.SPECIALIZED,
                owner_id="owner-a",
                parent_id="coding-domain",
                actor="lead",
                evidence="child mapping",
            )
        assert fac.get("legacy-child", "1.0.0").role is Role.UNCLASSIFIED
    finally:
        fac.close()


def test_classify_reconciles_stale_live_identity(tmp_path) -> None:
    from agency.kernel.identity_admission import assert_admissible

    fac, kernels, runtimes = _typed_factory(tmp_path)
    try:
        _legacy_row(fac, "legacy-live")
        fac.approve("legacy-live", "1.0.0", approver="approver", evidence="legacy approval")
        stale = fac.activate("legacy-live", "1.0.0")
        assert stale.role is Role.UNCLASSIFIED
        classified = fac.classify(
            "legacy-live",
            "1.0.0",
            role=Role.DOMAIN,
            owner_id="owner-a",
            actor="lead",
            evidence="owner-approved mapping",
        )
        assert classified.role is Role.DOMAIN
        live = kernels.get_required(stale.id)
        assert live.role is Role.DOMAIN
        assert live.revoked is False
        assert assert_admissible(live).admitted is True
        assert runtimes.get_agent(stale.id).agent is live
        assert len(kernels.list_agents(include_revoked=True)) == 1
    finally:
        fac.close()


@pytest.mark.parametrize(
    ("actor", "evidence"),
    [("", "evidence"), ("  ", "evidence"), ("lead", ""), ("lead", "   ")],
)
def test_classify_requires_actor_and_nonblank_evidence(tmp_path, actor: str, evidence: str) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _legacy_row(fac, "legacy-fields")
        with pytest.raises(ValueError):
            fac.classify(
                "legacy-fields",
                "1.0.0",
                role=Role.DOMAIN,
                owner_id="owner-a",
                actor=actor,
                evidence=evidence,
            )
    finally:
        fac.close()


def test_classify_evidence_length_bound(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _legacy_row(fac, "legacy-long")
        with pytest.raises(ValueError, match="4096"):
            fac.classify(
                "legacy-long",
                "1.0.0",
                role=Role.DOMAIN,
                owner_id="owner-a",
                actor="lead",
                evidence="x" * 4097,
            )
    finally:
        fac.close()


def test_classify_authorizer_is_mandatory_and_fail_closed(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path, authorizer=None)
    try:
        _legacy_row(fac, "legacy-no-auth")
        with pytest.raises(PermissionError):
            fac.classify(
                "legacy-no-auth",
                "1.0.0",
                role=Role.DOMAIN,
                owner_id="owner-a",
                actor="lead",
                evidence="mapping",
            )
    finally:
        fac.close()

    def _approve_only(actor: str, permission: str) -> bool:
        return permission == "agent.approve"

    def _broken(actor: str, permission: str) -> bool:
        raise RuntimeError("authorizer unavailable")

    for label, authorizer in (("wrong-permission", _approve_only), ("broken", _broken)):
        second, _, _ = _typed_factory(tmp_path / label, authorizer=authorizer)
        try:
            _legacy_row(second, "legacy-denied")
            with pytest.raises(PermissionError):
                second.classify(
                    "legacy-denied",
                    "1.0.0",
                    role=Role.DOMAIN,
                    owner_id="owner-a",
                    actor="lead",
                    evidence="mapping",
                )
        finally:
            second.close()


def test_classify_writes_factory_event(tmp_path) -> None:
    fac, _, _ = _typed_factory(tmp_path)
    try:
        _legacy_row(fac, "legacy-event")
        fac.classify(
            "legacy-event",
            "1.0.0",
            role=Role.DOMAIN,
            owner_id="owner-a",
            actor="lead",
            evidence="mapped",
        )
        events = fac.list_events("legacy-event", "1.0.0")
        assert events[-1]["actor"] == "lead"
        assert events[-1]["evidence"] == "mapped"
        assert events[-1]["from_status"] == events[-1]["to_status"] == "DRAFT"
    finally:
        fac.close()

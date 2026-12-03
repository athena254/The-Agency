from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from agency.capability.attestation import AttestationStore
from agency.capability.composition import (
    AgentCompositionRequest,
    CompositionEngine,
    CompositionError,
)
from agency.capability.contract import (
    CapabilityContract,
    CapabilityNotFoundError,
    CapabilityRef,
    CapabilityType,
    DependencyEdge,
    DependencyRelation,
    ProvenanceRef,
    compute_content_digest,
)
from agency.capability.resolver import (
    CapabilityResolver,
    ResolvedCapabilityGraph,
    ResolverError,
    validate_graph,
)
from agency.factory.service import AgentFactory, BlueprintStatus
from agency.kernel.identity import IdentitySource, Role


def _contract(
    cid: str,
    ctype: CapabilityType,
    lifecycle: str = "PUBLISHED",
    deps: tuple[DependencyEdge, ...] = (),
) -> CapabilityContract:
    base = CapabilityContract(
        1,
        CapabilityRef(ctype, cid, "1.0.0"),
        cid,
        "desc",
        lifecycle,
        lifecycle,
        None,
        None,
        (),
        None,
        deps,
        (),
        ProvenanceRef("agency_native", source_id="src-1"),
        "sha256:" + "0" * 64,
        None,
    )
    return dataclasses.replace(base, content_digest=compute_content_digest(base))


class FakeAdapter:
    def __init__(self, ctype: CapabilityType, store: dict[tuple[str, str], CapabilityContract]):
        self.capability_type = ctype
        self._store = store

    def get(self, capability_id: str, version: str) -> CapabilityContract:
        try:
            return self._store[(capability_id, version)]
        except KeyError:
            raise CapabilityNotFoundError(f"unknown: {(capability_id, version)!r}") from None

    def list_refs(self) -> list[CapabilityRef]:
        return [CapabilityRef(self.capability_type, cid, ver) for cid, ver in self._store]


def _engine(
    store: dict[tuple[str, str], CapabilityContract] | None = None,
    lifecycle: str = "PUBLISHED",
) -> CompositionEngine:
    store = (
        store
        if store is not None
        else {("s1", "1.0.0"): _contract("s1", CapabilityType.SKILL, lifecycle)}
    )
    skill = FakeAdapter(CapabilityType.SKILL, store)
    workflow = FakeAdapter(CapabilityType.WORKFLOW, {})
    prompt = FakeAdapter(CapabilityType.PROMPT, {})
    factory = AgentFactory(
        ":memory:",
        authorizer=lambda *a: True,
        is_skill_published=lambda *a: True,
        is_workflow_published=lambda *a: True,
        allowed_capabilities={"inspect", "summarize"},
    )
    return CompositionEngine(CapabilityResolver([skill, workflow, prompt]), factory)


def _req(**over: Any) -> AgentCompositionRequest:
    kwargs: dict[str, Any] = {
        "blueprint_id": "analyst",
        "version": "1.0.0",
        "name": "Analyst",
        "domain": "research",
        "creator": "creator",
        "skill_refs": (CapabilityRef(CapabilityType.SKILL, "s1", "1.0.0"),),
        "capabilities": ("inspect",),
    }
    kwargs.update(over)
    return AgentCompositionRequest(**kwargs)


def test_happy_compose_draft() -> None:
    draft = _engine().compose_agent(_req())
    assert draft.blueprint.status is BlueprintStatus.DRAFT
    assert draft.blueprint.runtime_agent_id is None
    assert draft.blueprint.skill_refs == (("s1", "1.0.0"),)
    assert draft.requested_permissions == ("inspect",)
    assert draft.requested_only is True
    assert len(draft.graphs) == 1
    assert draft.graphs[0].root.capability_id == "s1"


def test_wrong_type_ref_rejected() -> None:
    eng = _engine()
    bad = CapabilityRef(CapabilityType.WORKFLOW, "s1", "1.0.0")
    with pytest.raises(CompositionError):
        eng.compose_agent(_req(skill_refs=(bad,)))


def test_too_many_refs_rejected() -> None:
    eng = _engine()
    refs = tuple(CapabilityRef(CapabilityType.SKILL, "s1", "1.0.0") for _ in range(33))
    with pytest.raises(CompositionError):
        eng.compose_agent(_req(skill_refs=refs))


def test_unattested_component_rejected() -> None:
    eng = _engine(lifecycle="PUBLISHED_UNATTESTED")
    with pytest.raises(ResolverError):
        eng.compose_agent(_req())


def _profile_engine(
    lifecycle: str = "PUBLISHED",
) -> tuple[object, object, object]:
    from agency.factory.skill_profile import AgentSkillProfile, ProfileRegistry, SkillPin
    from agency.kernel.identity import Role

    ctype = CapabilityType.SKILL
    store = {("s1", "1.0.0"): _contract("s1", ctype, lifecycle)}
    skill = FakeAdapter(ctype, store)
    resolver = CapabilityResolver(
        [skill, FakeAdapter(CapabilityType.WORKFLOW, {}), FakeAdapter(CapabilityType.PROMPT, {})]
    )
    profiles = ProfileRegistry(authorizer=lambda actor, perm: perm == "agent.approve")
    profiles.register(
        AgentSkillProfile(
            profile_id="analyst-profile",
            version="1.0.0",
            role=Role.SPECIALIZED,
            pins=(SkillPin(skill_id="s1", version="1.0.0", form="executable"),),
            owner_id="owner-default",
            creator="requester",
        )
    )
    profiles.approve("analyst-profile", "1.0.0", approver="owner", evidence="decision")
    return profiles, resolver, store


def test_approved_profile_digests_feed_composition() -> None:
    from agency.kernel.identity import Role

    profiles, resolver, _ = _profile_engine()
    resolution = profiles.resolve(
        "analyst-profile", "1.0.0", resolver=resolver, role=Role.SPECIALIZED
    )
    pin = resolution.pins[0]
    assert pin.available is True
    draft = _engine().compose_agent(
        _req(
            skill_refs=(
                CapabilityRef(CapabilityType.SKILL, pin.skill_id, pin.version, digest=pin.digest),
            )
        )
    )
    assert draft.graphs[0].root.digest == pin.digest
    assert draft.graphs[0].graph_digest == pin.graph_digest


def test_optional_pin_unavailable_does_not_block_composition() -> None:
    from agency.factory.skill_profile import (
        AgentSkillProfile,
        ProfileRegistry,
        ProfileResolutionError,
        SkillPin,
    )
    from agency.kernel.identity import Role

    store = {("missing", "1.0.0"): _contract("missing", CapabilityType.SKILL, "PUBLISHED")}
    resolver = CapabilityResolver([FakeAdapter(CapabilityType.SKILL, store)])
    profiles = ProfileRegistry(authorizer=lambda actor, perm: perm == "agent.approve")
    profiles.register(
        AgentSkillProfile(
            profile_id="optional-profile",
            version="1.0.0",
            role=Role.SPECIALIZED,
            pins=(
                SkillPin(skill_id="absent", version="1.0.0", required=True),
                SkillPin(skill_id="missing", version="1.0.0", required=False),
            ),
            owner_id="owner-default",
            creator="requester",
        )
    )
    profiles.approve("optional-profile", "1.0.0", approver="owner", evidence="decision")
    with pytest.raises(ProfileResolutionError) as exc:
        profiles.resolve("optional-profile", "1.0.0", resolver=resolver, role=Role.SPECIALIZED)
    assert exc.value.reason == "missing_required_pin"

    profiles2 = ProfileRegistry(authorizer=lambda actor, perm: perm == "agent.approve")
    profiles2.register(
        AgentSkillProfile(
            profile_id="optional-profile",
            version="1.0.0",
            role=Role.SPECIALIZED,
            pins=(SkillPin(skill_id="absent", version="1.0.0", required=False),),
            owner_id="owner-default",
            creator="requester",
        )
    )
    profiles2.approve("optional-profile", "1.0.0", approver="owner", evidence="decision")
    resolution = profiles2.resolve(
        "optional-profile", "1.0.0", resolver=resolver, role=Role.SPECIALIZED
    )
    assert resolution.attached_skills == ()
    assert resolution.pins[0].unavailable_reason == "missing_required_pin"
    assert _engine().compose_agent(_req(skill_refs=())).blueprint.skill_refs == ()


def _published_chain(
    tmp_path: Any,
) -> tuple[dict[tuple[str, str], CapabilityContract], AttestationStore]:
    dep = _contract("dep-skill", CapabilityType.SKILL)
    root = _contract(
        "root-skill",
        CapabilityType.SKILL,
        deps=(
            DependencyEdge(
                DependencyRelation.REQUIRES,
                CapabilityRef(CapabilityType.SKILL, "dep-skill", "1.0.0"),
            ),
        ),
    )
    contracts = {("dep-skill", "1.0.0"): dep, ("root-skill", "1.0.0"): root}
    store = AttestationStore(
        authorizer=lambda actor, permission: permission == "capability.publish",
        db_path=str(tmp_path / "attestations.db"),
    )
    for (cid, _version), contract in contracts.items():
        ref = CapabilityRef(CapabilityType.SKILL, cid, "1.0.0")
        attestation = store.issue(
            ref,
            contract.content_digest,
            approver="governor",
            decision_ref=f"dec-{cid}",
            evidence_ref=f"ev-{cid}",
        )
        assert attestation.content_digest == contract.content_digest
    return contracts, store


def _skill_adapters(
    contracts: dict[tuple[str, str], CapabilityContract],
) -> list[Any]:
    return [
        FakeAdapter(CapabilityType.SKILL, contracts),
        FakeAdapter(CapabilityType.WORKFLOW, {}),
        FakeAdapter(CapabilityType.PROMPT, {}),
    ]


def _disk_factory(tmp_path: Any) -> AgentFactory:
    from agency.agents.registry import AgentRegistry as RuntimeRegistry
    from agency.kernel.registry import AgentRegistry as KernelRegistry

    return AgentFactory(
        str(tmp_path / "composition-factory.db"),
        authorizer=lambda actor, permission: permission == "agent.approve",
        is_skill_published=lambda sid, ver: True,
        is_workflow_published=lambda wid, ver: True,
        allowed_capabilities={"inspect"},
        kernel_registry=KernelRegistry(),
        runtime_registry=RuntimeRegistry(),
    )


def test_resolved_manifest_survives_factory_restart(tmp_path: Any) -> None:
    from agency.capability.contract import CapabilityManifest, compute_manifest_digest

    contracts, store = _published_chain(tmp_path)
    fac = _disk_factory(tmp_path)
    try:
        root_ref = CapabilityRef(CapabilityType.SKILL, "root-skill", "1.0.0")
        profile = {
            "profile_id": "composer-profile",
            "version": "1.0.0",
            "role": "domain",
            "pins": [
                {
                    "skill_id": "root-skill",
                    "version": "1.0.0",
                    "digest": contracts[("root-skill", "1.0.0")].content_digest,
                    "required": True,
                    "form": "instructions",
                    "eligible_roles": [],
                    "min_scope": "",
                }
            ],
        }
        draft = CompositionEngine(
            CapabilityResolver(_skill_adapters(contracts)), fac
        ).compose_agent(
            _req(
                blueprint_id="composer-agent",
                skill_refs=(root_ref,),
                role=Role.DOMAIN,
                owner_id="owner-a",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                skill_profile=profile,
                profile_ref="composer-profile@1.0.0",
            )
        )
        expected_pins = (
            CapabilityRef(
                CapabilityType.SKILL,
                "dep-skill",
                "1.0.0",
                digest=contracts[("dep-skill", "1.0.0")].content_digest,
            ),
            CapabilityRef(
                CapabilityType.SKILL,
                "root-skill",
                "1.0.0",
                digest=contracts[("root-skill", "1.0.0")].content_digest,
            ),
        )
        assert draft.manifest.direct_refs == (expected_pins[1],)
        assert draft.manifest.resolved_refs == expected_pins
        assert draft.manifest.graph_digests == (draft.graphs[0].graph_digest,)
        assert draft.blueprint.capability_manifest_json
        fac.approve("composer-agent", "1.0.0", approver="approver", evidence="review-1")
    finally:
        fac.close()
        store.close()

    fac2 = _disk_factory(tmp_path)
    try:
        saved = fac2.get("composer-agent", "1.0.0")
        loaded = CapabilityManifest.from_dict(json.loads(saved.capability_manifest_json))
        assert loaded == draft.manifest
        assert loaded.resolved_refs == expected_pins
        assert loaded.direct_refs == (expected_pins[1],)
        assert loaded.graph_digests == (draft.graphs[0].graph_digest,)
        assert loaded.digest == compute_manifest_digest(loaded) == draft.manifest.digest
        assert saved.to_dict()["capability_manifest_json"] == saved.capability_manifest_json
        assert (
            fac2.list_versions("composer-agent")[0].capability_manifest_json
            == saved.capability_manifest_json
        )
        assert saved.skill_refs == (("root-skill", "1.0.0"),)
        assert json.loads(saved.skill_profile_json)["profile_id"] == "composer-profile"
    finally:
        fac2.close()


@pytest.mark.parametrize(
    ("relation", "target_id", "expected"),
    [
        (DependencyRelation.CONFLICTS_WITH, "ghost-skill", "UNKNOWN"),
        (DependencyRelation.CONFLICTS_WITH, "dep-skill", "INCOMPATIBLE"),
    ],
)
def test_blocking_compatibility_produces_no_approvable_profile(
    tmp_path: Any, relation: DependencyRelation, target_id: str, expected: str
) -> None:
    contracts, store = _published_chain(tmp_path)
    adapters = _skill_adapters(contracts)
    root_ref = CapabilityRef(CapabilityType.SKILL, "root-skill", "1.0.0")

    class BlockingResolver(CapabilityResolver):
        def resolve(self, root, *, purpose="governed_composition"):
            graph = super().resolve(root, purpose=purpose)
            edge = DependencyEdge(relation, CapabilityRef(CapabilityType.SKILL, target_id, "1.0.0"))
            blocked = ResolvedCapabilityGraph(
                graph.root, graph.nodes, graph.edges + (edge,), graph.graph_digest
            )
            assert validate_graph(blocked).overall.value == expected
            return blocked

    fac = _disk_factory(tmp_path)
    try:
        with pytest.raises(CompositionError, match=expected):
            CompositionEngine(BlockingResolver(adapters), fac).compose_agent(
                _req(blueprint_id="blocked", skill_refs=(root_ref,))
            )
        with pytest.raises(KeyError):
            fac.get("blocked", "1.0.0")
        assert fac.list_versions("blocked") == []
    finally:
        fac.close()
        store.close()

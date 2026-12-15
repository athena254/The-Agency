"""Capability bundle lifecycle (C-1): versioned sets of pinned members."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agency.capability.adapters import (
    PromptCapabilityAdapter,
    SkillCapabilityAdapter,
    WorkflowCapabilityAdapter,
)
from agency.capability.bundles import BundleStatus, CapabilityBundleRegistry
from agency.factory.prompts import PromptKind, PromptRegistry, PromptSpec, PromptStatus
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus
from agency.workflows.registry import (
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
)

CREATOR = "creator-1"
APPROVER = "approver-1"


def authorize(actor: str, permission: str) -> bool:
    return permission == "capability.publish" and actor == APPROVER


def _published_skill(path: Path, skill_id: str = "skill-a") -> SkillRegistry:
    registry = SkillRegistry(str(path))
    registry.register(
        SkillSpec(
            skill_id=skill_id,
            version="1.0.0",
            name=f"Skill {skill_id}",
            description="Deterministic test skill",
            inputs={"task": {"type": "string"}},
            outputs={"result": {"type": "string"}},
            permissions=(),
            implementation="documentation-only",
            provenance="test",
            status=SkillStatus.DRAFT,
        )
    )
    registry.transition(skill_id, "1.0.0", SkillStatus.TESTING, evidence="test")
    registry.transition(skill_id, "1.0.0", SkillStatus.APPROVED, evidence="test")
    registry.publish(skill_id, "1.0.0", evidence="test")
    return registry


def _published_prompt(registry: PromptRegistry) -> None:
    registry.seed_builtin(
        PromptSpec(
            prompt_id="tone-guide",
            version="1.0.0",
            name="Tone Guide",
            description="Style guide",
            domain="general",
            kind=PromptKind.BASE,
            body="Be clear.",
            provenance="builtin:test",
            status=PromptStatus.PUBLISHED,
        ),
        evidence="test",
    )


def _workflow(registry: WorkflowRegistry) -> None:
    registry.register(
        WorkflowDefinition(
            workflow_id="wf-a",
            version="1.0.0",
            steps=(WorkflowStep("s0", "op_safe"),),
        )
    )


def _skill_ref(skills: SkillRegistry, skill_id: str = "skill-a", version: str = "1.0.0") -> dict:
    digest = SkillCapabilityAdapter(skills).get(skill_id, version).content_digest
    return {"type": "skill", "id": skill_id, "version": version, "digest": digest}


def _prompt_ref(prompts: PromptRegistry) -> dict:
    digest = PromptCapabilityAdapter(prompts).get("tone-guide", "1.0.0").content_digest
    return {"type": "prompt", "id": "tone-guide", "version": "1.0.0", "digest": digest}


def _workflow_ref(workflows: WorkflowRegistry) -> dict:
    digest = WorkflowCapabilityAdapter(workflows).get("wf-a", "1.0.0").content_digest
    return {"type": "workflow", "id": "wf-a", "version": "1.0.0", "digest": digest}


def _bundle_store(
    tmp_path: Path,
    *,
    skills: SkillRegistry,
    prompts: PromptRegistry,
    workflows: WorkflowRegistry,
    authorizer=authorize,
    name: str = "bundles.db",
) -> CapabilityBundleRegistry:
    return CapabilityBundleRegistry(
        str(tmp_path / name),
        authorizer=authorizer,
        skill_registry=skills,
        prompt_registry=prompts,
        workflow_registry=workflows,
    )


def _approve(store: CapabilityBundleRegistry, bundle_id: str, version: str) -> None:
    store.transition(bundle_id, version, BundleStatus.TESTING, actor=CREATOR, evidence="test")
    store.transition(bundle_id, version, BundleStatus.APPROVED, actor=APPROVER, evidence="approved")


def test_bundle_lifecycle_happy_path(tmp_path: Path) -> None:
    skills = _published_skill(tmp_path / "skills.db")
    prompts = PromptRegistry(":memory:")
    _published_prompt(prompts)
    workflows = WorkflowRegistry(str(tmp_path / "workflows.db"))
    _workflow(workflows)
    store = _bundle_store(tmp_path, skills=skills, prompts=prompts, workflows=workflows)
    definition = {"refs": [_skill_ref(skills), _prompt_ref(prompts), _workflow_ref(workflows)]}
    bundle = store.register("bundle-a", "1.0.0", "Bundle A", definition, creator=CREATOR)
    assert bundle.status is BundleStatus.DRAFT
    assert bundle.digest.startswith("sha256:")
    assert {ref["type"] for ref in bundle.definition["refs"]} == {"skill", "prompt", "workflow"}

    _approve(store, "bundle-a", "1.0.0")
    published = store.publish("bundle-a", "1.0.0", actor=APPROVER, evidence="publish bundle-a")
    assert published.status is BundleStatus.PUBLISHED
    active = store.get_active("bundle-a")
    assert active is not None
    assert active.version == "1.0.0"
    assert active.digest == published.digest

    store.transition(
        "bundle-a", "1.0.0", BundleStatus.DEPRECATED, actor=APPROVER, evidence="deprecated"
    )
    retired = store.retire("bundle-a", "1.0.0", actor=APPROVER, evidence="retired")
    assert retired.status is BundleStatus.RETIRED
    assert store.get_active("bundle-a") is None
    # Bundle operations never transition members.
    assert skills.get("skill-a", "1.0.0").status is SkillStatus.PUBLISHED
    assert prompts.get("tone-guide", "1.0.0").status is PromptStatus.PUBLISHED
    assert workflows.get("wf-a", "1.0.0").workflow_id == "wf-a"
    store.close()
    skills.close()
    workflows.close()


def test_creator_cannot_approve_bundle(tmp_path: Path) -> None:
    skills = _published_skill(tmp_path / "skills.db")
    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
    )
    store.register("bundle-a", "1.0.0", "Bundle A", {"refs": [_skill_ref(skills)]}, creator=CREATOR)
    store.transition("bundle-a", "1.0.0", BundleStatus.TESTING, actor=CREATOR, evidence="t")
    with pytest.raises(ValueError, match="differ from creator"):
        store.transition("bundle-a", "1.0.0", BundleStatus.APPROVED, actor=CREATOR, evidence="self")
    store.close()
    skills.close()


def test_publish_without_authorizer_refused(tmp_path: Path) -> None:
    skills = _published_skill(tmp_path / "skills.db")
    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
        authorizer=None,
    )
    store.register("bundle-a", "1.0.0", "Bundle A", {"refs": [_skill_ref(skills)]}, creator=CREATOR)
    _approve(store, "bundle-a", "1.0.0")
    with pytest.raises(PermissionError, match="authorizer"):
        store.publish("bundle-a", "1.0.0", actor=APPROVER, evidence="publish")
    assert store.get("bundle-a", "1.0.0").status is BundleStatus.APPROVED
    assert store.get_active("bundle-a") is None
    store.close()
    skills.close()


def test_duplicate_bundle_version_refused(tmp_path: Path) -> None:
    skills = _published_skill(tmp_path / "skills.db")
    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
    )
    definition = {"refs": [_skill_ref(skills)]}
    store.register("bundle-a", "1.0.0", "Bundle A", definition, creator=CREATOR)
    with pytest.raises(ValueError, match="duplicate bundle version"):
        store.register("bundle-a", "1.0.0", "Bundle A again", definition, creator=CREATOR)
    store.close()
    skills.close()


def test_unknown_member_type_refused(tmp_path: Path) -> None:
    skills = _published_skill(tmp_path / "skills.db")
    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
    )
    bogus = {
        "refs": [
            {
                "type": "tool_adapter",
                "id": "utc_time",
                "version": "1.0.0",
                "digest": "sha256:" + "0" * 64,
            }
        ]
    }
    with pytest.raises(ValueError, match="unknown bundle member type"):
        store.register("bundle-a", "1.0.0", "Bundle A", bogus, creator=CREATOR)
    store.close()
    skills.close()


def test_member_retired_between_approve_and_publish_refused_active_unchanged(
    tmp_path: Path,
) -> None:
    skills = _published_skill(tmp_path / "skills.db", "skill-a")
    # Second published skill in the same registry file.
    skills.register(
        SkillSpec(
            skill_id="skill-b",
            version="1.0.0",
            name="Skill skill-b",
            description="Deterministic test skill",
            inputs={"task": {"type": "string"}},
            outputs={"result": {"type": "string"}},
            permissions=(),
            implementation="documentation-only",
            provenance="test",
            status=SkillStatus.DRAFT,
        )
    )
    skills.transition("skill-b", "1.0.0", SkillStatus.TESTING, evidence="test")
    skills.transition("skill-b", "1.0.0", SkillStatus.APPROVED, evidence="test")
    skills.publish("skill-b", "1.0.0", evidence="test")

    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
    )
    store.register(
        "bundle-a", "1.0.0", "V1", {"refs": [_skill_ref(skills, "skill-a")]}, creator=CREATOR
    )
    _approve(store, "bundle-a", "1.0.0")
    store.publish("bundle-a", "1.0.0", actor=APPROVER, evidence="v1")
    assert store.get_active("bundle-a").version == "1.0.0"  # type: ignore[union-attr]

    store.register(
        "bundle-a", "2.0.0", "V2", {"refs": [_skill_ref(skills, "skill-b")]}, creator=CREATOR
    )
    _approve(store, "bundle-a", "2.0.0")

    # Member retired after approval: publish must revalidate and refuse.
    skills.transition("skill-b", "1.0.0", SkillStatus.DEPRECATED, evidence="deprecated")
    skills.transition("skill-b", "1.0.0", SkillStatus.RETIRED, evidence="retired")
    with pytest.raises(ValueError, match="not PUBLISHED"):
        store.publish("bundle-a", "2.0.0", actor=APPROVER, evidence="v2")
    assert store.get("bundle-a", "2.0.0").status is BundleStatus.APPROVED
    assert store.get_active("bundle-a").version == "1.0.0"  # type: ignore[union-attr]
    store.close()
    skills.close()


def test_rollback_to_prior_published_and_tamper_refused(tmp_path: Path) -> None:
    skills_path = tmp_path / "skills.db"
    skills = _published_skill(skills_path, "skill-a")
    skills.register(
        SkillSpec(
            skill_id="skill-b",
            version="1.0.0",
            name="Skill skill-b",
            description="Deterministic test skill",
            inputs={"task": {"type": "string"}},
            outputs={"result": {"type": "string"}},
            permissions=(),
            implementation="documentation-only",
            provenance="test",
            status=SkillStatus.DRAFT,
        )
    )
    skills.transition("skill-b", "1.0.0", SkillStatus.TESTING, evidence="test")
    skills.transition("skill-b", "1.0.0", SkillStatus.APPROVED, evidence="test")
    skills.publish("skill-b", "1.0.0", evidence="test")

    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
    )
    store.register(
        "bundle-a", "1.0.0", "V1", {"refs": [_skill_ref(skills, "skill-a")]}, creator=CREATOR
    )
    _approve(store, "bundle-a", "1.0.0")
    store.publish("bundle-a", "1.0.0", actor=APPROVER, evidence="v1")
    store.register(
        "bundle-a", "2.0.0", "V2", {"refs": [_skill_ref(skills, "skill-b")]}, creator=CREATOR
    )
    _approve(store, "bundle-a", "2.0.0")
    store.publish("bundle-a", "2.0.0", actor=APPROVER, evidence="v2")
    assert store.get_active("bundle-a").version == "2.0.0"  # type: ignore[union-attr]

    rolled = store.rollback("bundle-a", "1.0.0", actor=APPROVER, evidence="rollback to v1")
    assert rolled.version == "1.0.0"
    assert store.get_active("bundle-a").version == "1.0.0"  # type: ignore[union-attr]

    # Tamper with the v1 member's stored content: its digest no longer matches
    # the snapshot pinned in the bundle definition.
    conn = sqlite3.connect(str(skills_path))
    try:
        conn.execute(
            "UPDATE skills SET description = 'tampered' "
            "WHERE skill_id = 'skill-a' AND version = '1.0.0'"
        )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(ValueError, match="digest"):
        store.rollback("bundle-a", "1.0.0", actor=APPROVER, evidence="rollback again")
    assert store.get_active("bundle-a").version == "1.0.0"  # type: ignore[union-attr]
    store.close()
    skills.close()


def test_bundle_transition_is_single_step_only(tmp_path: Path) -> None:
    skills = _published_skill(tmp_path / "skills.db")
    store = _bundle_store(
        tmp_path,
        skills=skills,
        prompts=PromptRegistry(":memory:"),
        workflows=WorkflowRegistry(str(tmp_path / "workflows.db")),
    )
    store.register("bundle-a", "1.0.0", "Bundle A", {"refs": [_skill_ref(skills)]}, creator=CREATOR)
    with pytest.raises(ValueError, match="illegal transition"):
        store.transition(
            "bundle-a", "1.0.0", BundleStatus.APPROVED, actor=APPROVER, evidence="skip"
        )
    store.close()
    skills.close()

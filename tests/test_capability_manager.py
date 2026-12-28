from datetime import UTC, datetime, timedelta

import pytest

from agency.capability.index import CapabilityQuery
from agency.capability.manager import Change, local_manager
from agency.factory.service import AgentFactory


@pytest.fixture
def manager(tmp_path, monkeypatch):
    for var in (
        "AGENCY_ATTESTATION_DB",
        "AGENCY_SKILL_DB_PATH",
        "AGENCY_WORKFLOWS_DB",
        "AGENCY_PROMPTS_DB",
        "AGENCY_FACTORY_DB",
    ):
        monkeypatch.setenv(var, str(tmp_path / (var + ".db")))
    with local_manager() as service:
        service.catalog = tmp_path / "catalog.db"
        yield service


def test_create_and_evolve(manager):
    changes = [
        Change(
            kind="skill",
            id="brief",
            version="1.0.0",
            spec={
                "name": "Brief",
                "description": "Short summary",
                "implementation": "summarize",
                "provenance": "local",
            },
        ),
        Change(
            kind="workflow",
            id="pipeline",
            version="1.0.0",
            spec={"steps": [{"step_id": "a", "operation": "summarize"}]},
        ),
        Change(
            kind="agent",
            id="editor",
            version="1.0.0",
            spec={
                "name": "Editor",
                "owner_id": "owner",
                "workflow_refs": [["pipeline", "1.0.0"]],
                "skill_refs": [["brief", "1.0.0"]],
            },
        ),
    ]
    for change in changes:
        manager.apply(change, evolve=False)
        with pytest.raises(ValueError):
            manager.apply(change, evolve=False)
        with pytest.raises(ValueError):
            manager.apply(change, evolve=True)
        revised = change.model_copy(deep=True, update={"version": "1.1.0"})
        if change.kind == "workflow":
            revised.spec["steps"].append(
                {"step_id": "b", "operation": "check", "depends_on": ["a"]}
            )
        else:
            revised.spec["name"] += " Plus"
        manager.apply(revised, evolve=True)
    assert manager.factory.get("editor", "1.0.0").name == "Editor"
    assert manager.factory.get("editor", "1.1.0").status.value == "DRAFT"
    index = manager.index()
    hits = index.search(CapabilityQuery(include_unverified=True))
    assert {"brief", "editor", "pipeline", "shell"} <= {
        hit.contract.ref.capability_id for hit in hits
    }
    assert manager.evaluate("agent", "editor", "1.0.0")["status"] == "FAILED"
    with pytest.raises(ValueError):
        manager.apply(Change(kind="tool", id="shared_sample", spec={}), evolve=False)


def test_subagent_parent_and_lease(manager):
    child = Change(
        kind="subagent",
        id="writer",
        version="1.0.0",
        spec={
            "name": "Writer",
            "owner_id": "owner",
            "parent_id": "specialist",
            "task_binding": {
                "task_id": "child",
                "parent_task_id": "parent",
                "budget": 2,
                "deadline": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        },
    )
    with pytest.raises(ValueError):
        manager.apply(child, evolve=False)
    factory = AgentFactory(":memory:", authorizer=lambda a, p: p == "agent.approve")
    manager.factory = factory
    try:
        for key, role, parent in [
            ("domain", "domain", None),
            ("specialist", "specialized", "domain"),
        ]:
            manager.apply(
                Change(
                    kind="agent",
                    id=key,
                    version="1.0.0",
                    spec={"name": key, "role": role, "owner_id": "owner", "parent_id": parent},
                ),
                evolve=False,
            )
            factory.approve(key, "1.0.0", approver="reviewer", evidence="tested")
            factory.activate(key, "1.0.0")
        assert manager.apply(child, evolve=False)["state"] == "DRAFT"
        child.version = "1.1.0"
        child.spec["task_binding"]["budget"] = 1
        assert manager.apply(child, evolve=True)["state"] == "DRAFT"
        child.version = "1.2.0"
        child.spec["task_binding"].pop("deadline")
        with pytest.raises(ValueError):
            manager.apply(child, evolve=True)
    finally:
        factory.close()


def test_attest_published_capability_enables_evaluation(tmp_path, monkeypatch):
    from agency.capability.attestation import AttestationError
    from agency.skills.registry import SkillStatus

    for var in (
        "AGENCY_ATTESTATION_DB",
        "AGENCY_SKILL_DB_PATH",
        "AGENCY_WORKFLOWS_DB",
        "AGENCY_PROMPTS_DB",
        "AGENCY_FACTORY_DB",
    ):
        monkeypatch.setenv(var, str(tmp_path / (var + ".db")))

    with local_manager() as unauthed:
        unauthed.apply(
            Change(
                kind="skill",
                id="brief",
                version="1.0.0",
                spec={
                    "name": "Brief",
                    "description": "Short summary",
                    "implementation": "documentation-only",
                    "provenance": "local",
                },
            ),
            evolve=False,
        )
        # DRAFT cannot be attested
        with pytest.raises(ValueError, match="PUBLISHED"):
            unauthed.attest(
                "skill", "brief", "1.0.0", approver="owner", decision_ref="d1", evidence_ref="e1"
            )
        unauthed.skills.transition("brief", "1.0.0", SkillStatus.TESTING)
        unauthed.skills.transition(
            "brief", "1.0.0", SkillStatus.APPROVED, evidence="tested", approver="reviewer"
        )
        unauthed.skills.transition("brief", "1.0.0", SkillStatus.PUBLISHED, evidence="published")
        # Missing authorizer fails closed
        with pytest.raises(AttestationError, match="authorizer"):
            unauthed.attest(
                "skill", "brief", "1.0.0", approver="owner", decision_ref="d1", evidence_ref="e1"
            )
        assert unauthed.evaluate("skill", "brief", "1.0.0")["status"] == "FAILED"

    with local_manager(attestation_authorizer=lambda _a, p: p == "capability.publish") as authed:
        res = authed.attest(
            "skill", "brief", "1.0.0", approver="owner", decision_ref="d1", evidence_ref="e1"
        )
        assert res["already_attested"] is False
        # Idempotent re-attest
        res2 = authed.attest(
            "skill", "brief", "1.0.0", approver="owner", decision_ref="d1", evidence_ref="e1"
        )
        assert res2["already_attested"] is True
        # Now discoverable without include_unverified=True and passes evaluation
        hits = authed.index().search(CapabilityQuery(text="brief", include_unverified=False))
        assert [h.contract.ref.capability_id for h in hits] == ["brief"]
        assert authed.evaluate("skill", "brief", "1.0.0")["status"] == "PASSED"

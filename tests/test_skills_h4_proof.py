"""H-4 proof tests: required skill-pin enforcement on the task path.

(a) A required pin that is missing, retired after assignment, or whose live
    digest changed after assignment refuses dispatch with zero operations.
(b) A valid required pin dispatches and the effective skills are recorded
    on the persisted task assignment.
(c) The owner capability view resolves a factory-pinned skill from the
    dual-written ``skills`` metadata instead of showing "Unknown"
    (test_ui_spec_agent_capabilities.py::test_factory_identity_pin_resolves_in_capability_view).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from agency.orchestrator import AgencyOrchestrator
from agency.skills.executor import OperationRegistry
from agency.skills.registry import SkillStatus
from tests.test_orchestrator_skills import (
    _capture_skill_call,
    _governed_agent,
    _pin,
    _publish_governed_skill,
)


def _orchestrator(tmp_path, operations: OperationRegistry) -> AgencyOrchestrator:
    return AgencyOrchestrator(
        config={"skill_authorizer": lambda _actor, _permission: True},
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
        skill_operations=operations,
    )


@pytest.mark.asyncio
async def test_missing_required_pin_refuses_submission_without_task(tmp_path, monkeypatch) -> None:
    """A governed agent whose required pin names an unpublished skill is
    refused at assignment: no task is created and no operation runs."""
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = _orchestrator(tmp_path, operations)
    await orch.start()
    try:
        bogus = "sha256:411e713049db288ff649cd04efa11481c7ed7705bb9d3861b1118510ec0f5efb"
        agent = _governed_agent(orch, [_pin("text-count", "1.2.3", bogus)])
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver, "run", AsyncMock(side_effect=_capture_skill_call(orch, args))
        )

        with pytest.raises(ValueError, match="missing_required_pin|digest"):
            await orch.submit_task("Count", "Count hello", agent.id)

        assert calls == []
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_retired_required_pin_refuses_dispatch_after_assignment(
    tmp_path, monkeypatch
) -> None:
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = _orchestrator(tmp_path, operations)
    await orch.start()
    try:
        digest = _publish_governed_skill(orch)
        agent = _governed_agent(orch, [_pin("text-count", "1.2.3", digest)])
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver, "run", AsyncMock(side_effect=_capture_skill_call(orch, args))
        )
        task = await orch.submit_task("Count", "Count hello", agent.id)

        assert orch.skill_registry is not None
        orch.skill_registry.transition("text-count", "1.2.3", SkillStatus.DEPRECATED)
        orch.skill_registry.transition("text-count", "1.2.3", SkillStatus.RETIRED)

        result = await orch.execute_task(task.task_id)
        stored = await orch.get_task(task.task_id)

        assert result.status.value == "failed"
        assert calls == []
        assert "skill_retired" in (stored.error or "")
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_digest_changed_required_pin_refuses_dispatch_after_assignment(
    tmp_path, monkeypatch
) -> None:
    """Mutating the live skill content after assignment changes its digest;
    dispatch must refuse against the pinned digest with zero operations."""
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = _orchestrator(tmp_path, operations)
    await orch.start()
    try:
        digest = _publish_governed_skill(orch)
        agent = _governed_agent(orch, [_pin("text-count", "1.2.3", digest)])
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver, "run", AsyncMock(side_effect=_capture_skill_call(orch, args))
        )
        task = await orch.submit_task("Count", "Count hello", agent.id)

        assert orch.skill_registry is not None
        conn = orch.skill_registry._conn  # tamper the live row directly
        conn.execute(
            "UPDATE skills SET description = 'tampered after assignment' "
            "WHERE skill_id = 'text-count' AND version = '1.2.3'"
        )
        conn.commit()

        result = await orch.execute_task(task.task_id)
        stored = await orch.get_task(task.task_id)

        assert result.status.value == "failed"
        assert calls == []
        assert "digest" in (stored.error or "")
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()


@pytest.mark.asyncio
async def test_valid_required_pin_dispatches_with_effective_skills_recorded(
    tmp_path, monkeypatch
) -> None:
    calls: list[dict[str, object]] = []
    operations = OperationRegistry()
    operations.register("text.count", lambda payload: calls.append(payload) or {"count": 5})
    orch = _orchestrator(tmp_path, operations)
    await orch.start()
    try:
        digest = _publish_governed_skill(orch)
        agent = _governed_agent(orch, [_pin("text-count", "1.2.3", digest)])
        args = {"skill_id": "text-count", "version": "1.2.3", "inputs": {"text": "hello"}}
        monkeypatch.setattr(
            orch._tool_driver, "run", AsyncMock(side_effect=_capture_skill_call(orch, args))
        )
        task = await orch.submit_task("Count", "Count hello", agent.id)

        result = await orch.execute_task(task.task_id)
        stored = await orch.get_task(task.task_id)
        assignment = stored.input["_capability_assignment"]

        assert result.status.value != "failed"
        assert calls == [{"text": "hello"}]
        assert [pin["skill_id"] for pin in assignment["pins"]] == ["text-count"]
        assert assignment["pins"][0]["digest"] == digest
        assert assignment["executor_id"] == agent.id
        assert assignment["unavailable"] == []
    finally:
        await orch.stop()
        if orch._skill_registry is not None:
            orch._skill_registry.close()

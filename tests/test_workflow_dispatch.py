"""C-2 workflow dispatch seam: exact blueprint pin, recoverable resume."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.agents.registry import AgentRegistry as RuntimeRegistry
from agency.factory.service import Blueprint
from agency.kernel.registry import AgentRegistry as KernelRegistry
from agency.workflows.dispatch import WorkflowDispatcher
from agency.workflows.registry import (
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
)


def _registry(tmp_path: Path, name: str = "workflows.db") -> WorkflowRegistry:
    registry = WorkflowRegistry(str(tmp_path / name))
    registry.register(
        WorkflowDefinition(
            workflow_id="wf",
            version="1.0.0",
            steps=(WorkflowStep("s0", "op_safe"), WorkflowStep("s1", "op_safe")),
        )
    )
    return registry


def _blueprint(*refs: tuple[str, str]) -> Blueprint:
    return Blueprint(
        blueprint_id="bp-wf",
        version="1.0.0",
        name="Workflow Agent",
        domain="general",
        workflow_refs=tuple(refs),
        creator="creator-1",
    )


def test_dispatch_runs_pinned_workflow_ops_once(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    calls: list[dict] = []

    def op_safe(inputs: dict, prev: dict) -> object:
        calls.append(dict(prev))
        return {"n": len(calls)}

    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": op_safe},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    run = dispatcher.dispatch(
        "wf",
        "1.0.0",
        {"x": 1},
        "alice",
        blueprint=_blueprint(("wf", "1.0.0")),
    )
    assert run.status == "COMPLETED"
    assert len(calls) == 2
    assert calls[1] == {"s0": {"n": 1}}
    registry.close()


def test_wrong_pin_dispatch_refused_zero_ops(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    calls: list[dict] = []

    def op_safe(inputs: dict, prev: dict) -> object:
        calls.append(dict(prev))
        return {"n": 1}

    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": op_safe},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    with pytest.raises(ValueError, match="pin"):
        dispatcher.dispatch(
            "wf",
            "1.0.0",
            {"x": 1},
            "alice",
            blueprint=_blueprint(("wf", "2.0.0")),
        )
    assert calls == []
    assert registry.list_recoverable_runs() == []
    registry.close()


def test_reopen_reconcile_resume_without_rerunning_ok_steps(tmp_path: Path) -> None:
    db_path = str(tmp_path / "workflows.db")
    registry = _registry(tmp_path)
    crash_calls: list[str] = []

    def crashing_op(inputs: dict[str, object], prev: dict[str, object]) -> object:
        if "s0" not in prev:
            crash_calls.append("s0")
            return {"n": 1}
        crash_calls.append("s1-crash")
        raise KeyboardInterrupt

    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": crashing_op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    with pytest.raises(KeyboardInterrupt):
        dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0")))
    assert crash_calls == ["s0", "s1-crash"]
    crashed = registry.list_recoverable_runs("RUNNING")
    assert len(crashed) == 1
    run_id = crashed[0].run_id
    registry.close()

    # Reopen on the same file DB: startup reconcile marks the crashed run
    # INDETERMINATE; resume replays only the not-yet-ok replay-safe step.
    reopened = WorkflowRegistry(db_path)
    resume_calls: list[list[str]] = []

    def good_op(inputs: dict, prev: dict) -> object:
        resume_calls.append(sorted(prev.keys()))
        return {"n": 2}

    resumed_dispatcher = WorkflowDispatcher(
        reopened,
        {"op_safe": good_op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    reconciled = resumed_dispatcher.reconcile()
    assert [run.run_id for run in reconciled] == [run_id]
    assert reopened.get_recoverable_run(run_id).status == "INDETERMINATE"

    resumed = resumed_dispatcher.resume(run_id, {"x": 1}, "alice")
    assert resumed.status == "COMPLETED"
    assert resumed.step_results["s0"] == {"status": "ok", "output": {"n": 1}, "error": None}
    assert resumed.step_results["s1"]["output"] == {"n": 2}
    assert resume_calls == [["s0"]]
    reopened.close()


def test_pinned_dispatch_executes_exactly_the_pinned_revision(tmp_path: Path) -> None:
    """A run pinned to 1.0.0 executes 1.0.0's steps, never a later revision's."""
    registry = WorkflowRegistry(str(tmp_path / "workflows.db"))
    registry.register(
        WorkflowDefinition(
            workflow_id="wf",
            version="1.0.0",
            steps=(WorkflowStep("s0", "op_v1"), WorkflowStep("s1", "op_v1")),
        )
    )
    registry.register(
        WorkflowDefinition(
            workflow_id="wf",
            version="2.0.0",
            steps=(WorkflowStep("s0", "op_v2"),),
        )
    )
    executed: list[str] = []

    def op_v1(inputs: dict[str, object], prev: dict[str, object]) -> object:
        executed.append("v1")
        return {"rev": "v1"}

    def op_v2(inputs: dict[str, object], prev: dict[str, object]) -> object:
        executed.append("v2")
        return {"rev": "v2"}

    dispatcher = WorkflowDispatcher(
        registry,
        {"op_v1": op_v1, "op_v2": op_v2},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_v1", "op_v2"}),
    )
    run = dispatcher.dispatch(
        "wf", "1.0.0", {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0"))
    )
    assert run.status == "COMPLETED"
    assert run.version == "1.0.0"
    assert executed == ["v1", "v1"]
    assert set(run.step_results) == {"s0", "s1"}
    registry.close()


def test_crash_recover_resumes_same_run_without_second_execution(tmp_path: Path) -> None:
    """After a simulated crash, recovery resumes the same run; ok steps run once."""
    db_path = str(tmp_path / "workflows.db")
    registry = _registry(tmp_path)
    executions: list[str] = []

    def crashing_op(inputs: dict[str, object], prev: dict[str, object]) -> object:
        if "s0" not in prev:
            executions.append("s0")
            return {"n": 1}
        executions.append("s1-crash")
        raise KeyboardInterrupt

    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": crashing_op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    with pytest.raises(KeyboardInterrupt):
        dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0")))
    assert executions == ["s0", "s1-crash"]
    [crashed] = registry.list_recoverable_runs("RUNNING")
    run_id = crashed.run_id
    registry.close()

    # Reopen the same file DB: this is a new process after the crash.
    reopened = WorkflowRegistry(db_path)
    resumed_executions: list[str] = []

    def resumed_op(inputs: dict[str, object], prev: dict[str, object]) -> object:
        # The recovered step sees s0's persisted output; s0 never re-executes.
        assert set(prev) == {"s0"}
        resumed_executions.append("s1")
        return {"n": 2}

    resumed_dispatcher = WorkflowDispatcher(
        reopened,
        {"op_safe": resumed_op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    [reconciled] = resumed_dispatcher.reconcile_startup()
    assert reconciled.run_id == run_id
    assert reconciled.status == "INDETERMINATE"

    resumed = resumed_dispatcher.resume(
        run_id, {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0"))
    )
    assert resumed.run_id == run_id
    assert resumed.status == "COMPLETED"
    assert resumed.version == "1.0.0"
    assert resumed.step_results["s0"] == {"status": "ok", "output": {"n": 1}, "error": None}
    assert resumed_executions == ["s1"]
    # Recovery resumes the run in place: exactly one run row, never a second run.
    assert [r.run_id for r in reopened.list_recoverable_runs()] == [run_id]
    assert reopened.get_recoverable_run(run_id).status == "COMPLETED"
    reopened.close()


def test_changed_pinned_revision_is_refused(tmp_path: Path) -> None:
    """A drifted definition under the pinned revision refuses recovery with zero ops."""
    registry = _registry(tmp_path)

    def crashing_op(inputs: dict[str, object], prev: dict[str, object]) -> object:
        if "s0" not in prev:
            return {"n": 1}
        raise KeyboardInterrupt

    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": crashing_op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    with pytest.raises(KeyboardInterrupt):
        dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0")))
    [reconciled] = dispatcher.reconcile_startup()
    run_id = reconciled.run_id

    # Simulate the pinned revision changing underneath the stored run.
    conn = sqlite3.connect(registry.db_path)
    try:
        row = conn.execute(
            "SELECT definition_json FROM workflow_definitions "
            "WHERE workflow_id = ? AND version = ?",
            ("wf", "1.0.0"),
        ).fetchone()
        payload = json.loads(row[0])
        payload["steps"].append(
            {
                "step_id": "evil",
                "operation": "op_safe",
                "depends_on": [],
                "permissions": [],
            }
        )
        conn.execute(
            "UPDATE workflow_definitions SET definition_json = ? "
            "WHERE workflow_id = ? AND version = ?",
            (json.dumps(payload, sort_keys=True), "wf", "1.0.0"),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[dict[str, object]] = []

    def drifted_op(inputs: dict[str, object], prev: dict[str, object]) -> object:
        calls.append(dict(prev))
        return {"n": 9}

    drifted = WorkflowDispatcher(
        registry,
        {"op_safe": drifted_op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    with pytest.raises(ValueError, match="definition"):
        drifted.resume(run_id, {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0")))
    assert calls == []
    assert registry.get_recoverable_run(run_id).status == "INDETERMINATE"
    registry.close()


def test_dispatch_memory_registry_refused(tmp_path: Path) -> None:
    registry = WorkflowRegistry(":memory:")
    registry.register(
        WorkflowDefinition(
            workflow_id="wf",
            version="1.0.0",
            steps=(WorkflowStep("s0", "op_safe"),),
        )
    )
    calls: list[dict] = []
    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": lambda i, p: calls.append(dict(p)) or {"n": 1}},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    with pytest.raises(ValueError, match=":memory:"):
        dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice", blueprint=_blueprint(("wf", "1.0.0")))
    assert calls == []
    registry.close()


def test_lifespan_factory_accepts_registered_workflow_and_refuses_ghost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_build_requested_agent_service`` threads existence-as-published.

    The workflow registry is immutable in v1 (register-is-publish), so the
    ``is_workflow_published`` callback is plain existence of the exact
    ``(workflow_id, version)`` pin.
    """
    from agency.api.server import _build_requested_agent_service

    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(tmp_path / "skills.db"))
    monkeypatch.setenv("AGENCY_ATTESTATION_DB", str(tmp_path / "attestations.db"))
    monkeypatch.setenv("AGENCY_WORKFLOWS_DB", str(tmp_path / "workflows.db"))

    workflows = WorkflowRegistry(str(tmp_path / "workflows.db"))
    workflows.register(
        WorkflowDefinition(
            workflow_id="wf",
            version="1.0.0",
            steps=(WorkflowStep("s0", "op_safe"),),
        )
    )
    service = _build_requested_agent_service(
        KernelRegistry(), RuntimeRegistry(), workflow_registry=workflows
    )
    factory = service._factory

    factory.create(
        "bp-real",
        "1.0.0",
        "Real Workflow Agent",
        domain="general",
        workflow_refs=[("wf", "1.0.0")],
        creator="creator-1",
    )
    approved = factory.approve(
        "bp-real", "1.0.0", approver="factory-improvement", evidence="pinned workflow exists"
    )
    assert approved.status.value == "APPROVED"

    factory.create(
        "bp-ghost",
        "1.0.0",
        "Ghost Workflow Agent",
        domain="general",
        workflow_refs=[("ghost", "9.9.9")],
        creator="creator-1",
    )
    with pytest.raises(ValueError, match="workflow ref"):
        factory.approve(
            "bp-ghost",
            "1.0.0",
            approver="factory-improvement",
            evidence="ghost workflow must not approve",
        )
    workflows.close()


def test_dispatch_accepts_mapping_blueprint(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": lambda _i, _p: {"n": 1}},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    run = dispatcher.dispatch(
        "wf",
        "1.0.0",
        {"x": 1},
        "alice",
        blueprint=SimpleNamespace(workflow_refs=[["wf", "1.0.0"]]),
    )
    assert run.status == "COMPLETED"
    registry.close()

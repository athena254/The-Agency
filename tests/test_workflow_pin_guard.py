"""H-4 executor pin guard: ``required_workflow_ref`` defence in depth.

Default ``None`` preserves legacy behaviour for script/test callers; when a
pin is required, a mismatched ``(workflow_id, version)`` is refused before
any operation runs or any run is recorded.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.factory.service import Blueprint
from agency.workflows.dispatch import WorkflowDispatcher
from agency.workflows.executor import WorkflowExecutor
from agency.workflows.registry import (
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
)


def _registry(tmp_path: Path) -> WorkflowRegistry:
    registry = WorkflowRegistry(str(tmp_path / "workflows.db"))
    for version in ("1.0.0", "2.0.0"):
        registry.register(
            WorkflowDefinition(
                workflow_id="wf",
                version=version,
                steps=(WorkflowStep("s0", "op_safe"), WorkflowStep("s1", "op_safe")),
            )
        )
    return registry


def _executor(registry: WorkflowRegistry, op, **kwargs) -> WorkflowExecutor:
    return WorkflowExecutor(
        registry,
        {"op_safe": op},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
        **kwargs,
    )


def test_executor_wrong_pin_run_recoverable_zero_ops(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    calls: list[dict] = []
    executor = _executor(
        registry,
        lambda i, p: calls.append(dict(p)) or {"n": 1},
        required_workflow_ref=("wf", "1.0.0"),
    )
    with pytest.raises(ValueError, match="pin"):
        executor.run_recoverable("wf", "2.0.0", {"x": 1}, "alice")
    assert calls == []
    assert registry.list_recoverable_runs() == []
    registry.close()


def test_executor_wrong_pin_run_zero_ops(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    calls: list[dict] = []
    executor = _executor(
        registry,
        lambda i, p: calls.append(dict(p)) or {"n": 1},
        required_workflow_ref=("wf", "1.0.0"),
    )
    with pytest.raises(ValueError, match="pin"):
        executor.run("wf", "2.0.0", {"x": 1}, "alice")
    assert calls == []
    registry.close()


def test_executor_correct_pin_runs(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    executor = _executor(
        registry,
        lambda _i, _p: {"n": 1},
        required_workflow_ref=("wf", "1.0.0"),
    )
    run = executor.run_recoverable("wf", "1.0.0", {"x": 1}, "alice")
    assert run.status == "COMPLETED"
    registry.close()


def test_executor_default_no_pin_runs_any_registered_version(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    executor = _executor(registry, lambda _i, _p: {"n": 1})
    run = executor.run_recoverable("wf", "2.0.0", {"x": 1}, "alice")
    assert run.status == "COMPLETED"
    assert run.version == "2.0.0"
    registry.close()


def test_executor_invalid_required_ref_rejected(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    with pytest.raises((TypeError, ValueError)):
        _executor(registry, lambda _i, _p: {"n": 1}, required_workflow_ref=("wf",))  # type: ignore[arg-type]
    with pytest.raises((TypeError, ValueError)):
        _executor(registry, lambda _i, _p: {"n": 1}, required_workflow_ref=("", "1.0.0"))
    registry.close()


def test_executor_wrong_pin_resume_zero_ops(tmp_path: Path) -> None:
    registry = _registry(tmp_path)

    def crashing_op(inputs: dict, prev: dict) -> object:
        if "s0" not in prev:
            return {"n": 1}
        raise KeyboardInterrupt

    crasher = _executor(registry, crashing_op)
    with pytest.raises(KeyboardInterrupt):
        crasher.run_recoverable("wf", "1.0.0", {"x": 1}, "alice")
    [crashed] = registry.list_recoverable_runs("RUNNING")
    crasher.reconcile()
    assert registry.get_recoverable_run(crashed.run_id).status == "INDETERMINATE"

    calls: list[dict] = []
    pinned_elsewhere = _executor(
        registry,
        lambda i, p: calls.append(dict(p)) or {"n": 2},
        required_workflow_ref=("wf", "2.0.0"),
    )
    with pytest.raises(ValueError, match="pin"):
        pinned_elsewhere.resume(crashed.run_id, {"x": 1}, "alice")
    assert calls == []
    assert registry.get_recoverable_run(crashed.run_id).status == "INDETERMINATE"
    registry.close()


def test_seam_wrong_pin_zero_ops(tmp_path: Path) -> None:
    """Dispatch seam refuses before ops when the blueprint pin differs."""
    registry = _registry(tmp_path)
    calls: list[dict] = []
    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": lambda i, p: calls.append(dict(p)) or {"n": 1}},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    blueprint = Blueprint(
        blueprint_id="bp-wf",
        version="1.0.0",
        name="Workflow Agent",
        domain="general",
        workflow_refs=(("wf", "2.0.0"),),
        creator="creator-1",
    )
    with pytest.raises(ValueError, match="pin"):
        dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice", blueprint=blueprint)
    assert calls == []
    assert registry.list_recoverable_runs() == []
    registry.close()


def test_seam_mapping_blueprint_and_unreadable_refs(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    calls: list[dict] = []
    dispatcher = WorkflowDispatcher(
        registry,
        {"op_safe": lambda i, p: calls.append(dict(p)) or {"n": 1}},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    run = dispatcher.dispatch(
        "wf",
        "1.0.0",
        {"x": 1},
        "alice",
        blueprint={"workflow_refs": [{"workflow_id": "wf", "version": "1.0.0"}]},
    )
    assert run.status == "COMPLETED"
    calls.clear()
    for bad in (
        SimpleNamespace(workflow_refs="wf@1.0.0"),
        SimpleNamespace(workflow_refs=[123]),
        SimpleNamespace(),
    ):
        with pytest.raises(ValueError, match="pin"):
            dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice", blueprint=bad)
    assert calls == []
    with pytest.raises(TypeError, match="WorkflowRegistry"):
        WorkflowDispatcher(object(), {})  # type: ignore[arg-type]
    registry.close()


def test_seam_resume_wrong_blueprint_pin_zero_ops(tmp_path: Path) -> None:
    registry = _registry(tmp_path)

    def crashing_op(inputs: dict, prev: dict) -> object:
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
        dispatcher.dispatch("wf", "1.0.0", {"x": 1}, "alice")
    assert [r.run_id for r in dispatcher.reconcile_startup()] != []
    assert {r.status for r in dispatcher.incomplete_runs()} == {"INDETERMINATE"}
    [run] = dispatcher.incomplete_runs()

    calls: list[dict] = []
    good = WorkflowDispatcher(
        registry,
        {"op_safe": lambda i, p: calls.append(dict(p)) or {"n": 2}},
        authorizer=lambda _a, _p: True,
        replay_safe=frozenset({"op_safe"}),
    )
    wrong = SimpleNamespace(workflow_refs=[("wf", "2.0.0")])
    with pytest.raises(ValueError, match="pin"):
        good.resume(run.run_id, {"x": 1}, "alice", blueprint=wrong)
    assert calls == []
    registry.close()

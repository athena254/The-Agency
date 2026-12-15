"""Forge orchestration wiring: exact-job dispatch and autonomous dependencies."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from agency.forge.evidence import EvidenceStore
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.security_scan import SecurityReport
from agency.orchestrator import AgencyOrchestrator


def _external_report(task: str) -> ExternalAgentReport:
    now = datetime.now(UTC)
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path="C:/tmp/worktree",
        branch="forge-test",
        command=("opencode", "run"),
        task=task,
        changed_paths=("README.md",),
        inspection=InspectionReport(report_id="i", created_at=now, root="C:/tmp", gate="PASS"),
        security=SecurityReport(report_id="s", created_at=now, root="C:/tmp", gate="PASS"),
        gate="PASS",
    )


def test_dispatch_job_targets_exact_submitted_job(tmp_path) -> None:
    seen: list[str] = []

    def runner(repo: str, command: list[str], task: str, **_kwargs: object) -> object:
        seen.append(task)
        return _external_report(task)

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(":memory:"),
    )
    try:
        older, _ = ops.submit_once(
            request_key="older",
            fingerprint="fp-older",
            title="older",
            task="older task",
            repo=str(tmp_path),
        )
        newer, replayed = ops.submit_once(
            request_key="newer",
            fingerprint="fp-newer",
            title="newer",
            task="newer task",
            repo=str(tmp_path),
        )
        assert not replayed
        # A prior controller already owns the older job; the CAS claim excludes it.
        assert ops._claim_job(ops.get(older.job_id)) is not None

        claimed = ops.dispatch_next()

        assert claimed is not None and claimed.job_id == newer.job_id
        assert len(seen) == 1
        assert any("newer task" in text for text in seen)
        assert not any("older task" in text for text in seen)
        assert ops.get(older.job_id).state is JobState.DISPATCHED
    finally:
        ops.close()


def test_autonomous_task_passes_forge_dependencies(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(*_args: object, **kwargs: object) -> object:
        captured.update(kwargs)
        return SimpleNamespace(spawns=[], assignments=[], dispatches=[])

    async def fake_dispatch(result: object, *_args: object, **_kwargs: object) -> object:
        return result

    async def fake_submit_task(**_kwargs: object) -> object:
        return SimpleNamespace(task_id="parent")

    from agency.autonomy import engine

    monkeypatch.setattr(engine, "run_autonomous", fake_run)
    monkeypatch.setattr(engine, "dispatch_assignments", fake_dispatch)

    orch = AgencyOrchestrator(factory=object(), tool_specs={"x": ("code", "tests")})
    monkeypatch.setattr(orch, "submit_task", fake_submit_task)

    async def fake_update_status(task_id: object, status: object, **_kwargs: object) -> None:
        # §20 umbrella parent: BLOCKED hold, then terminalized from outcomes.
        assert task_id == "parent"

    monkeypatch.setattr(orch._task_manager, "update_status", fake_update_status)

    result = asyncio.run(orch.submit_autonomous_task("probe", required_tools=["x"]))

    assert result is not None
    assert captured["factory"] is orch._factory
    assert captured["ops"] is orch._blacksmith_ops
    assert captured["tool_specs"] == {"x": ("code", "tests")}
    assert "tool_registry" in captured

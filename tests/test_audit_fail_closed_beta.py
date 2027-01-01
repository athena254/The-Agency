"""B-13 regression: a durable beta audit append failure must fail the task closed.

The task-level completion audit is the last required write before a task is
reported COMPLETED and distilled into success memory. A beta audit sink that
cannot acknowledge that write must never yield a success status or a success
memory claim. Non-beta append failures keep their original exception behavior.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.forge.orchestration import JobState
from agency.kernel.audit import AuditEntry, BetaAuditLog
from agency.orchestrator import AgencyOrchestrator


async def _beta_orchestrator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AgencyOrchestrator:
    orch = AgencyOrchestrator()
    beta_log = BetaAuditLog(tmp_path / "beta-audit.db")
    await beta_log.initialize()
    orch._audit_log = beta_log
    await orch.start()

    async def _append_fails(entry: AuditEntry) -> str:
        _ = entry
        raise RuntimeError("audit disk unavailable")

    monkeypatch.setattr(beta_log, "append_beta", _append_fails)
    return orch


@pytest.mark.asyncio
async def test_beta_audit_append_failure_has_no_success_status_or_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch = await _beta_orchestrator(tmp_path, monkeypatch)
    try:
        agent = await orch.register_agent(name="beta-classic", domain="test", capabilities=["test"])
        task = await orch.submit_task("Beta task", "Do bounded work", agent.id)

        result = await orch.execute_task(task.task_id)

        assert result.status.value == "failed"
        assert "audit" in (result.error or "").lower()
        stored = await orch.get_task(task.task_id)
        assert stored.status.value == "failed"
        assert stored.output["execution_status"] == "failed"
        assert stored.output["error"] == "beta_audit_unavailable"
        recalled = await orch.search_memory("Beta task", agent_id=agent.id)
        assert all("execution=completed" not in item.content for item in recalled)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_beta_audit_acknowledged_append_still_completes(tmp_path: Path) -> None:
    """Control: a durable beta audit that acknowledges keeps the success path."""
    orch = AgencyOrchestrator()
    beta_log = BetaAuditLog(tmp_path / "beta-ok.db")
    await beta_log.initialize()
    orch._audit_log = beta_log
    await orch.start()
    try:
        agent = await orch.register_agent(name="beta-ok", domain="test", capabilities=["test"])
        task = await orch.submit_task("Beta ok", "Do bounded work", agent.id)

        result = await orch.execute_task(task.task_id)

        assert result.status.value == "completed"
        recalled = await orch.search_memory("Beta ok", agent_id=agent.id)
        assert any("execution=completed" in item.content for item in recalled)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_forge_task_also_fails_closed_on_beta_audit_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-13 covers the Forge branch too, not only the classic execution path."""
    orch = AgencyOrchestrator(config={"forge_repo": "C:/repo"})
    beta_log = BetaAuditLog(tmp_path / "beta-forge.db")
    await beta_log.initialize()
    orch._audit_log = beta_log

    async def _append_fails(entry: AuditEntry) -> str:
        raise RuntimeError("audit disk unavailable")

    monkeypatch.setattr(beta_log, "append_beta", _append_fails)

    class FakeOps:
        def submit_once(self, **_kwargs: object) -> tuple[SimpleNamespace, bool]:
            return SimpleNamespace(job_id="job-1"), False

        def dispatch_submitted(self, job_id: str) -> SimpleNamespace:
            assert job_id == "job-1"
            return SimpleNamespace(
                job_id="job-1",
                state=JobState.PASSED,
                gate="PASS",
                report_id="report-1",
                failure_detail="",
                attempts=1,
            )

    orch._blacksmith_ops = FakeOps()  # type: ignore[assignment]
    await orch.start()
    try:
        task = await orch.submit_task("Forge beta", "Build a thing")
        result = await orch._execute_forge(task)
        assert result.status.value == "failed"
        assert result.error == "beta_audit_unavailable"
        assert "withheld" in result.output.lower()
        stored = await orch.get_task(task.task_id)
        assert stored.status.value == "failed"
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_nonbeta_audit_append_failure_still_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: non-beta append failure keeps its original exception behavior."""
    orch = AgencyOrchestrator(audit_db_path=str(tmp_path / "ordinary.db"))
    await orch.start()

    async def _append_fails(entry: AuditEntry) -> str:
        _ = entry
        raise RuntimeError("ordinary audit unavailable")

    monkeypatch.setattr(orch._audit_log, "append", _append_fails)
    try:
        agent = await orch.register_agent(name="nonbeta", domain="test", capabilities=["test"])
        task = await orch.submit_task("Nonbeta task", "Do bounded work", agent.id)
        with pytest.raises(RuntimeError, match="ordinary audit unavailable"):
            await orch.execute_task(task.task_id)
        stored = await orch.get_task(task.task_id)
        assert stored.status.value == "failed"
    finally:
        await orch.stop()

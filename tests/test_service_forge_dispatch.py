"""Check queue service integration without invoking a real build provider."""

import asyncio
import threading

import pytest

from agency.forge.orchestration import BlacksmithOps, JobState
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator
from tests.test_forge_routing import _pass_report


@pytest.mark.asyncio
async def test_service_forge_keeps_loop_live_and_persists_report(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    monkeypatch.setenv("AGENCY_TASKS_FORGE", "1")
    monkeypatch.setenv("AGENCY_TASKS_FORGE_DB", str(db))
    monkeypatch.setenv("AGENCY_TASKS_FORGE_REPO", str(tmp_path))
    loop = asyncio.get_running_loop()
    responded = threading.Event()

    def runner(*args, **kwargs):
        loop.call_soon_threadsafe(responded.set)
        assert responded.wait(5), "build stalled the event loop"
        return _pass_report()

    def controller(path):
        assert path == db
        return BlacksmithOps(path, runner=runner)

    monkeypatch.setattr("agency.orchestrator.make_blacksmith_ops", controller)
    orch = AgencyOrchestrator(memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    try:
        agent = await orch.register_agent("blacksmith", "forge", ["forge"])
        await orch.start_dispatcher()
        task = await orch.submit_task("Update docs", "Fix documentation typo", agent_id=agent.id)
        final = await orch.wait_task_result(task.task_id, timeout=30)
        assert final.status is TaskStatus.COMPLETED, final.error
        assert final.output["approval_required"] is True
        assert final.output["state"] == JobState.AWAITING_HUMAN.value
        assert final.output["report_id"]
        assert final.output["job_id"] in final.output["summary"]
        assert final.output["duration_seconds"] > 0
    finally:
        await orch.stop()
    assert orch._blacksmith_ops is None


def test_replay_rechecks_lease_without_restart(tmp_path, monkeypatch):
    ops = BlacksmithOps(tmp_path / "jobs.db")
    try:
        job = ops.submit("Update docs", "Fix typo", str(tmp_path))
        claimed = ops._claim_job(job)
        assert claimed is not None
        assert ops.dispatch_submitted(job.job_id).state is JobState.DISPATCHED
        monkeypatch.setattr("agency.forge.orchestration.heartbeat_age_s", lambda *a, **k: 9999)
        recovered = ops.dispatch_submitted(job.job_id)
        assert recovered.state is JobState.UNCERTAIN
        assert recovered.lease_gen > claimed.lease_gen
        assert recovered.attempts == claimed.attempts
    finally:
        ops.close()


def test_recovery_cannot_retire_a_renewed_lease(tmp_path):
    ops = BlacksmithOps(tmp_path / "jobs.db")
    try:
        job = ops.submit("Update docs", "Fix typo", str(tmp_path))
        claimed = ops._claim_job(job)
        assert claimed is not None
        stale = claimed.model_copy(update={"heartbeat_at": "2000-01-01T00:00:00+00:00"})
        assert (
            ops._transition(stale, JobState.UNCERTAIN, "job_uncertain", retire_lease=True) is None
        )
        assert ops.get(job.job_id) == claimed
    finally:
        ops.close()

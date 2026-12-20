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

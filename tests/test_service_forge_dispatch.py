"""Check queue service integration without invoking a real build provider."""

import asyncio
import json
import threading
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator
from tests.test_forge_routing import _pass_report

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
_SHOPPING_LIST = "Create a small web app: a single-page shopping list with add and remove items."


def _owner_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """The owner-authenticated HTTP route, unwired (no Forge gateway)."""
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    app = create_app()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    app.state.orchestrator = orchestrator
    app.state.butler = ButlerService(config=ButlerConfig(), orchestrator=orchestrator, llm=None)
    return app, orchestrator


@pytest.mark.asyncio
async def test_owner_app_request_is_an_actionable_turn_without_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legitimate app request must not become the generic no-agent 400."""
    app, orchestrator = _owner_app(tmp_path, monkeypatch)
    service: ButlerService = app.state.butler
    route_calls: list[str] = []
    original_route = service.route

    async def spy_route(message: str, context: dict) -> object:
        route_calls.append(message)
        return await original_route(message, context)

    monkeypatch.setattr(service, "route", spy_route)
    before = await orchestrator._task_manager.list_tasks()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/v1/message",
                json={"message": _SHOPPING_LIST, "context": {"request_id": "req-b02"}},
                headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert "gateway" in body["response"].lower()
        # A concrete next action, not a dead end.
        assert "/v1/forge/drafts" in body["response"]
        assert body["agent_id"] is None
        # No worker/dispatcher routing and no queued task.
        assert route_calls == []
        after = await orchestrator._task_manager.list_tasks()
        assert len(after) == len(before)
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_message_route_denies_unauthorized_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, orchestrator = _owner_app(tmp_path, monkeypatch)
    service: ButlerService = app.state.butler
    route_calls: list[str] = []
    original_route = service.route

    async def spy_route(message: str, context: dict) -> object:
        route_calls.append(message)
        return await original_route(message, context)

    monkeypatch.setattr(service, "route", spy_route)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/v1/message", json={"message": _SHOPPING_LIST})
        assert response.status_code == 401
        assert route_calls == []
        assert await orchestrator._task_manager.list_tasks() == []
    finally:
        await service.stop()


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

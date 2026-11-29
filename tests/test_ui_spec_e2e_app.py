"""Smoke tests for the Playwright-only uvicorn factory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.prototype.e2e_app import OWNER_TOKEN, create_e2e_app


@pytest.fixture
async def e2e_api() -> AsyncIterator[tuple[AsyncClient, FastAPI]]:
    app = create_e2e_app()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, app


async def test_health_and_capabilities_are_real(e2e_api: tuple[AsyncClient, FastAPI]) -> None:
    client, _ = e2e_api
    health = await client.get("/api/health")
    assert health.status_code == 200, health.text
    assert health.json()["status"] in {"ok", "starting"}
    assert health.json()["version"]
    caps = await client.get("/api/pilot/capabilities")
    assert caps.status_code == 200, caps.text
    body = caps.json()
    assert body["enabled"] is True and body["ready"] is True
    assert body["direct_chat"] is True
    assert body["group_chat"] is True
    assert body["collaboration_runs"] is True
    assert body["subsystems"]["planning"]["available"] is True
    assert body["subsystems"]["calendar"]["available"] is True
    assert body["subsystems"]["approvals"]["available"] is False


async def test_threads_tasks_planning_calendar_and_runs(
    e2e_api: tuple[AsyncClient, FastAPI],
) -> None:
    client, _ = e2e_api
    made = await client.post(
        "/api/pilot/threads", json={"request_id": "e2e-thread", "title": "E2E smoke"}
    )
    assert made.status_code == 201, made.text
    thread_id = made.json()["thread"]["id"]
    assert made.json()["thread"]["kind"] == "butler"
    group = await client.post(
        "/api/pilot/threads",
        json={
            "request_id": "e2e-group",
            "title": "E2E group",
            "kind": "group",
            "participant_agent_ids": ["research", "coding"],
        },
    )
    assert group.status_code == 201, group.text
    group_id = group.json()["thread"]["id"]

    admitted = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "e2e-task",
            "thread_id": thread_id,
            "message": "hello from e2e",
        },
    )
    assert admitted.status_code == 202, admitted.text
    task_id = admitted.json()["task_id"]
    async with asyncio.timeout(10):
        while True:
            task = await client.get(f"/api/pilot/tasks/{task_id}")
            assert task.status_code == 200, task.text
            if task.json()["state"] not in {"ADMITTED", "RUNNING"}:
                break
            await asyncio.sleep(0.01)
    assert task.json()["state"] == "COMPLETED", task.json()
    messages = await client.get(f"/api/pilot/threads/{thread_id}/messages")
    assert messages.status_code == 200, messages.text
    assert [row["role"] for row in messages.json()["messages"]] == ["user", "assistant"]

    planning = await client.post(
        "/api/pilot/planning-items",
        json={"request_id": "e2e-plan", "title": "E2E planning item"},
    )
    assert planning.status_code in (200, 202), planning.text
    if planning.status_code == 202:
        item_id = planning.json()["item"]["id"]
        moved = await client.patch(
            f"/api/pilot/planning-items/{item_id}", json={"version": 1, "status": "done"}
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["status"] == "done"
    calendar = await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-31")
    assert calendar.status_code == 200, calendar.text
    event = await client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "e2e-event",
            "title": "E2E review",
            "all_day": True,
            "date": "2026-12-02",
        },
    )
    assert event.status_code == 202, event.text
    calendar = await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-31")
    assert any(row["title"] == "E2E review" for row in calendar.json()["entries"])

    roster = await client.get("/api/pilot/observe/agents")
    assert roster.status_code == 200, roster.text
    roster_body = roster.json()
    assert roster_body["available"] is True
    assert {"research", "coding"} <= {row["id"] for row in roster_body["agents"]}

    run = await client.post(
        f"/api/pilot/threads/{group_id}/runs",
        json={
            "request_id": "e2e-run",
            "goal": "compare options",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert run.status_code == 202, run.text
    run_id = run.json()["id"]
    async with asyncio.timeout(15):
        while True:
            detail = await client.get(f"/api/pilot/threads/{group_id}/runs/{run_id}")
            assert detail.status_code == 200, detail.text
            state = detail.json()["run"]["state"]
            if state in {"completed", "failed", "blocked", "cancelled", "uncertain"}:
                break
            await asyncio.sleep(0.02)
    assert state == "completed", detail.json()
    assert detail.json()["run"]["completed_turns"] == 2


async def test_wrong_bearer_is_rejected(e2e_api: tuple[AsyncClient, FastAPI]) -> None:
    client, _ = e2e_api
    denied = await client.get(
        "/api/pilot/capabilities", headers={"Authorization": "Bearer wrong-token"}
    )
    assert denied.status_code == 401, denied.text
    assert denied.json()["code"] == "unauthorized"
    write = await client.post(
        "/api/pilot/threads",
        json={"request_id": "e2e-forged", "title": "Forged"},
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert write.status_code == 401, write.text
    threads = await client.get("/api/pilot/threads")
    assert threads.json()["threads"] == []


async def test_data_dir_holds_no_bearer_value(e2e_api: tuple[AsyncClient, FastAPI]) -> None:
    _, app = e2e_api
    directory = Path(app.state.e2e_data_dir)
    for path in directory.rglob("*"):
        if not path.is_file() or path.name.endswith(".lock"):
            continue
        try:
            content = path.read_bytes()
        except OSError:
            continue
        assert OWNER_TOKEN.encode("utf-8") not in content, path

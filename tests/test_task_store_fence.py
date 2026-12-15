"""Gap-19 store fence: claimed RUNNING rows refuse lease-less writes.

A row claimed RUNNING (``lease_owner`` stamped by ``claim_next_pending`` /
``claim_task``) may only be written by a caller presenting BOTH halves of its
lease snapshot. Bare or partially-snapshotted writes are STALE at the store
and stale ``ValueError`` at the manager (PATCH -> 409), in-memory included.
Legacy unleased rows (pre-lease rows, and rows stamped RUNNING by a bare
status write) are unaffected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agency.api.server import create_app
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskStatus, TaskWriteResult

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"


async def _claimed(tmp_path: Path):
    db = str(tmp_path / "tasks.db")
    store_a = TaskStore(db, owner_id="proc-a")
    store_b = TaskStore(db, owner_id="proc-b")
    await store_a.initialize()
    await store_b.initialize()
    manager_a = TaskManager(store_a)
    task = await manager_a.create_task(title="fenced", created_by="api")
    claimed = await TaskManager(store_b).take_next_pending()
    assert claimed is not None and claimed.status is TaskStatus.RUNNING
    assert claimed.lease_owner == "proc-b"
    return store_a, store_b, manager_a, task, claimed


@pytest.mark.asyncio
async def test_bare_store_write_on_claimed_running_is_stale(tmp_path) -> None:
    store_a, store_b, manager_a, task, claimed = await _claimed(tmp_path)
    try:
        outcome = await store_a.update_task(
            task.task_id,
            status=TaskStatus.COMPLETED,
            output={"summary": "bare"},
            expected_status=TaskStatus.RUNNING,
        )
        assert outcome is TaskWriteResult.STALE
        # Partial snapshots are not a fence either.
        for kwargs in (
            {"expected_lease_gen": claimed.lease_gen},
            {"expected_lease_owner": claimed.lease_owner},
        ):
            outcome = await store_a.update_task(
                task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "partial"},
                expected_status=TaskStatus.RUNNING,
                **kwargs,
            )
            assert outcome is TaskWriteResult.STALE
        seen = await manager_a.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING and seen.output == {}
    finally:
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_zombie_supplied_stale_snapshot_refused_at_store(tmp_path) -> None:
    store_a, store_b, manager_a, task, claimed = await _claimed(tmp_path)
    try:
        # Recovery requeues and proc-b reclaims: generation advances.
        assert await store_a.requeue_running(note="recovered", expired_only=False) == 1
        reclaimed = await TaskManager(store_b).take_next_pending()
        assert reclaimed is not None and reclaimed.lease_gen > claimed.lease_gen

        outcome = await store_b.update_task(
            task.task_id,
            status=TaskStatus.COMPLETED,
            output={"summary": "zombie"},
            expected_status=TaskStatus.RUNNING,
            expected_lease_owner=claimed.lease_owner,
            expected_lease_gen=claimed.lease_gen,
        )
        assert outcome is TaskWriteResult.STALE
        seen = await manager_a.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING and seen.output == {}

        # The live snapshot applies.
        outcome = await store_b.update_task(
            task.task_id,
            status=TaskStatus.COMPLETED,
            output={"summary": "live"},
            expected_status=TaskStatus.RUNNING,
            expected_lease_owner=reclaimed.lease_owner,
            expected_lease_gen=reclaimed.lease_gen,
        )
        assert outcome is TaskWriteResult.APPLIED
    finally:
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_bare_manager_write_on_claimed_running_raises_stale(tmp_path) -> None:
    store_a, store_b, manager_a, task, claimed = await _claimed(tmp_path)
    try:
        manager_b = TaskManager(store_b)
        with pytest.raises(ValueError, match="stale task write"):
            await manager_b.update_status(
                task.task_id, TaskStatus.COMPLETED, output={"summary": "bare"}
            )
        with pytest.raises(ValueError, match="stale task write"):
            await manager_b.update_status(
                task.task_id,
                TaskStatus.COMPLETED,
                output={"summary": "partial"},
                expected_lease_gen=claimed.lease_gen,
            )
        seen = await manager_a.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING and seen.output == {}

        done = await manager_b.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "live"},
            expected_lease_owner=claimed.lease_owner,
            expected_lease_gen=claimed.lease_gen,
        )
        assert done.status is TaskStatus.COMPLETED and done.output == {"summary": "live"}
    finally:
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_legacy_unleased_rows_still_apply(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db"), owner_id="proc-a") as store:
        manager = TaskManager(store)
        pending = await manager.create_task(title="legacy-pending", created_by="api")
        done = await manager.update_status(
            pending.task_id, TaskStatus.COMPLETED, output={"summary": "ok"}
        )
        assert done.status is TaskStatus.COMPLETED

        stamped = await manager.create_task(title="legacy-running", created_by="api")
        await manager.update_status(stamped.task_id, TaskStatus.RUNNING)
        seen = await manager.get_task(stamped.task_id)
        assert seen is not None and seen.lease_owner is None
        done = await manager.update_status(
            stamped.task_id, TaskStatus.COMPLETED, output={"summary": "ok"}
        )
        assert done.status is TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_in_memory_parity_bare_claimed_write_refused() -> None:
    manager = TaskManager()
    task = await manager.create_task(title="mem", created_by="api")
    claimed = await manager.claim_task(task.task_id)
    assert claimed is not None and claimed.lease_owner

    with pytest.raises(ValueError, match="stale task write"):
        await manager.update_status(task.task_id, TaskStatus.COMPLETED)
    with pytest.raises(ValueError, match="stale task write"):
        await manager.update_status(
            task.task_id, TaskStatus.COMPLETED, expected_lease_gen=claimed.lease_gen
        )
    seen = await manager.get_task(task.task_id)
    assert seen is not None and seen.status is TaskStatus.RUNNING

    done = await manager.update_status(
        task.task_id,
        TaskStatus.COMPLETED,
        expected_lease_owner=claimed.lease_owner,
        expected_lease_gen=claimed.lease_gen,
    )
    assert done.status is TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_patch_bare_on_claimed_running_409_snapshot_applies(tmp_path, monkeypatch) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    app = create_app()
    store = TaskStore(str(tmp_path / "tasks.db"), owner_id="proc-a", lease_seconds=60)
    await store.initialize()
    manager = TaskManager(store)
    app.state.task_manager = manager
    headers = {"Authorization": f"Bearer {OWNER_TOKEN}"}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post("/v1/tasks", json={"title": "patch me"}, headers=headers)
            assert created.status_code == 201, created.text
            task_id = created.json()["task_id"]
            claimed = await manager.claim_task(task_id)
            assert claimed is not None and claimed.lease_owner

            bare = await client.patch(
                f"/v1/tasks/{task_id}/status",
                json={"status": "completed"},
                headers=headers,
            )
            assert bare.status_code == 409
            seen = await manager.get_task(task_id)
            assert seen is not None and seen.status is TaskStatus.RUNNING

            applied = await client.patch(
                f"/v1/tasks/{task_id}/status",
                json={
                    "status": "completed",
                    "expected_lease_owner": claimed.lease_owner,
                    "expected_lease_gen": claimed.lease_gen,
                },
                headers=headers,
            )
            assert applied.status_code == 200, applied.text
            body = applied.json()
            assert body["status"] == "completed"
            assert "lease_owner" not in body and "lease_gen" not in body
    finally:
        await store.close()

"""Recover leases that expire after the service is already running."""

import asyncio

import pytest

from agency.dispatch import TaskDispatcher
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskStatus


@pytest.mark.asyncio
async def test_recover_after_startup_preserves_live_claim(tmp_path, monkeypatch):
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="lost", lease_seconds=1) as lost,
        TaskStore(db, owner_id="live", lease_seconds=120) as live,
        TaskStore(db, owner_id="replacement", lease_seconds=1) as replacement,
    ):
        manager = TaskManager(replacement)
        stale = await manager.create_task(title="lost", created_by="user")
        fresh = await manager.create_task(title="live", created_by="user")
        await lost.claim_task(stale.task_id)
        await live.claim_task(fresh.task_id)
        seen = []

        async def finish(task):
            seen.append(task.task_id)
            await manager.update_status(
                task.task_id,
                TaskStatus.COMPLETED,
                expected_lease_owner=task.lease_owner,
                expected_lease_gen=task.lease_gen,
            )

        monkeypatch.setenv("AGENCY_TASKS_RECOVER", "1")
        dispatcher = TaskDispatcher(manager, finish, poll_interval=0.02)
        dispatcher.start()
        try:
            final = await dispatcher.wait(stale.task_id, timeout=8)
            assert final.status is TaskStatus.COMPLETED
            assert final.lease_gen == 2
            assert seen == [stale.task_id]
            assert (await manager.get_task(fresh.task_id)).status is TaskStatus.RUNNING
        finally:
            await dispatcher.stop()


@pytest.mark.asyncio
async def test_recovery_is_opt_in(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENCY_TASKS_RECOVER", raising=False)
    async with TaskStore(str(tmp_path / "tasks.db"), lease_seconds=1) as store:
        manager = TaskManager(store)
        stale = await manager.create_task(title="lost", created_by="user")
        await store.claim_task(stale.task_id)
        seen = asyncio.Event()

        async def record(task):
            seen.set()

        dispatcher = TaskDispatcher(manager, record, poll_interval=0.02)
        dispatcher.start()
        try:
            await asyncio.sleep(1.6)
            assert not seen.is_set()
            assert (await manager.get_task(stale.task_id)).lease_gen == 1
        finally:
            await dispatcher.stop()


@pytest.mark.asyncio
async def test_cancel_confirms_worker_exit_and_withdraws_pending_child(tmp_path):
    from agency.orchestrator import AgencyOrchestrator

    manager = TaskManager()
    started = asyncio.Event()
    exited = asyncio.Event()

    async def worker(task):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    orch = AgencyOrchestrator(task_manager=manager, memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    orch._dispatcher = TaskDispatcher(manager, worker, max_concurrency=1)
    orch._dispatcher.start()
    try:
        root = await manager.create_task(title="root", created_by="u")
        await asyncio.wait_for(started.wait(), 5)
        child = await manager.create_task(title="child", created_by="u", parent_id=root.task_id)
        assert await orch.cancel_task(root.task_id)
        assert exited.is_set()
        assert (await manager.get_task(root.task_id)).error == "cancelled during execution"
        assert (await manager.get_task(child.task_id)).error == "cancelled before execution"
        assert not await orch.cancel_task(root.task_id)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_cancel_leaves_remote_worker_untouched(tmp_path):
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="remote", created_by="u")
        await store.claim_task(task.task_id)

        async def never_called(task):
            pytest.fail("unexpected dispatch")

        dispatcher = TaskDispatcher(manager, never_called)
        assert not await dispatcher.cancel(task.task_id)
        assert (await manager.get_task(task.task_id)).status is TaskStatus.RUNNING


@pytest.mark.asyncio
async def test_remote_stop_reaches_only_owning_worker(tmp_path):
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="gateway") as source,
        TaskStore(db, owner_id="worker") as worker,
    ):
        manager = TaskManager(worker)
        task = await manager.create_task(title="job", created_by="agent")
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def run(_task):
            started.set()
            try:
                await asyncio.sleep(6)
            finally:
                stopped.set()

        dispatcher = TaskDispatcher(manager, run, poll_interval=0.02)
        dispatcher.start()
        try:
            await asyncio.wait_for(started.wait(), 2)
            await source.request_stop(task.task_id)
            assert not await source.requested_stops()
            await asyncio.wait_for(stopped.wait(), 3)
            final = await source.get_task(task.task_id)
            assert final.error == "cancelled during execution"
            assert not await worker.requested_stops()
        finally:
            await dispatcher.stop()

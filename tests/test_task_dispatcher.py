"""TaskDispatcher: bounded concurrency, priority order, wait(), graceful drain."""

from __future__ import annotations

import asyncio

import pytest

from agency.dispatch import TaskDispatcher
from agency.kernel.tasks import Task, TaskManager, TaskStatus


class ConcurrencyProbe:
    """Fake execute callable recording peak concurrency and completion order."""

    def __init__(self, delay: float = 0.05) -> None:
        self._delay = delay
        self.current = 0
        self.peak = 0
        self.completed: list[str] = []

    async def __call__(self, task: Task) -> None:
        self.current += 1
        self.peak = max(self.peak, self.current)
        await asyncio.sleep(self._delay)
        self.current -= 1
        self.completed.append(task.task_id)


@pytest.mark.asyncio
async def test_bounded_concurrency_and_drain() -> None:
    manager = TaskManager()
    probe = ConcurrencyProbe()
    dispatcher = TaskDispatcher(manager, probe, max_concurrency=2, poll_interval=0.01)
    dispatcher.start()
    tasks = [await manager.create_task(title=f"t{i}", created_by="u") for i in range(5)]
    try:
        for task in tasks:
            await dispatcher.wait(task.task_id, timeout=10)
        assert sorted(probe.completed) == sorted(t.task_id for t in tasks)
        assert probe.peak <= 2
    finally:
        await dispatcher.stop()
    assert dispatcher.in_flight_count == 0


@pytest.mark.asyncio
async def test_priority_order_with_serial_pool() -> None:
    manager = TaskManager()
    probe = ConcurrencyProbe(delay=0.02)
    dispatcher = TaskDispatcher(manager, probe, max_concurrency=1, poll_interval=0.01)
    dispatcher.start()
    low = await manager.create_task(title="low", created_by="u", priority=1)
    high = await manager.create_task(title="high", created_by="u", priority=10)
    mid = await manager.create_task(title="mid", created_by="u", priority=5)
    for task in (low, mid, high):
        await dispatcher.wait(task.task_id, timeout=10)
    try:
        assert probe.completed == [high.task_id, mid.task_id, low.task_id]
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_wait_before_claim_and_unknown_task_timeout() -> None:
    manager = TaskManager()
    started = asyncio.Event()

    async def slow_execute(task: Task) -> None:
        started.set()
        await asyncio.sleep(0.15)

    dispatcher = TaskDispatcher(manager, slow_execute, max_concurrency=2, poll_interval=0.01)
    dispatcher.start()
    try:
        task = await manager.create_task(title="slow", created_by="u")
        waiter = asyncio.create_task(dispatcher.wait(task.task_id, timeout=10))
        await started.wait()
        # wait() registered before/while the dispatcher owns the task still
        # resolves when the run finishes — the bare callable leaves it RUNNING.
        final = await waiter
        assert final.status is TaskStatus.RUNNING
        assert final.task_id == task.task_id
        with pytest.raises(TimeoutError):
            await dispatcher.wait("no-such-task", timeout=0.05)
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_wait_returns_terminal_state_after_prune_window_is_irrelevant() -> None:
    """wait() on an already-terminal task resolves without a completion event."""
    manager = TaskManager()
    probe = ConcurrencyProbe(delay=0.01)
    dispatcher = TaskDispatcher(manager, probe, max_concurrency=1, poll_interval=0.01)
    task = await manager.create_task(title="quick", created_by="u")
    dispatcher.start()
    try:
        await dispatcher.wait(task.task_id, timeout=5)
    finally:
        await dispatcher.stop()
    # The bare probe leaves the status RUNNING (execute_fn owns status);
    # mark terminal, prune the event, then wait must fall back to the store.
    await manager.update_status(task.task_id, TaskStatus.COMPLETED)
    short_ttl = TaskDispatcher(manager, probe, max_concurrency=1, event_ttl=0.05)
    final = await short_ttl.wait(task.task_id, timeout=5)
    assert final.status is TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_execute_failure_is_contained() -> None:
    manager = TaskManager()

    async def failing(task: Task) -> None:
        raise RuntimeError("boom")

    dispatcher = TaskDispatcher(manager, failing, max_concurrency=1, poll_interval=0.01)
    dispatcher.start()
    try:
        task = await manager.create_task(title="bad", created_by="u")
        final = await dispatcher.wait(task.task_id, timeout=5)
        # execute_fn owns status; the dispatcher loop survives the failure.
        assert final.status is TaskStatus.RUNNING  # marked at claim, error not fatal to loop
        nxt = await manager.create_task(title="next", created_by="u")
        probe_task = await dispatcher.wait(nxt.task_id, timeout=5)
        assert probe_task.task_id == nxt.task_id
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_invalid_concurrency_rejected() -> None:
    manager = TaskManager()
    with pytest.raises(ValueError, match="max_concurrency"):

        async def noop(task: Task) -> None:
            return None

        TaskDispatcher(manager, noop, max_concurrency=0)


@pytest.mark.asyncio
async def test_dispatcher_renews_in_flight_leases(tmp_path) -> None:
    """The heartbeat loop pushes a running task's lease forward (gaps.md #19a)."""
    import sqlite3
    from datetime import datetime

    from agency.kernel.task_store import TaskStore

    db = str(tmp_path / "tasks.db")
    store = TaskStore(db, owner_id="proc-a", lease_seconds=60)
    await store.initialize()
    manager = TaskManager(store)
    samples: list[datetime] = []

    async def sampling_run(task: Task) -> None:
        for _ in range(4):
            await asyncio.sleep(0.12)
            conn = sqlite3.connect(db)
            try:
                row = conn.execute(
                    "SELECT lease_expires_at FROM tasks WHERE task_id = ?", (task.task_id,)
                ).fetchone()
            finally:
                conn.close()
            assert row is not None and row[0] is not None
            samples.append(datetime.fromisoformat(row[0]))

    dispatcher = TaskDispatcher(manager, sampling_run, poll_interval=0.01, heartbeat_interval=0.05)
    task = await manager.create_task(title="t", created_by="u")
    dispatcher.start()
    try:
        await dispatcher.wait(task.task_id, timeout=15)
    finally:
        await dispatcher.stop()
    # Four samples over >=0.36 s with a 0.05 s heartbeat: renewals push the
    # expiry forward (an unrenewed lease would show the same claim-time
    # expiry in every sample).
    assert len(samples) == 4
    assert samples[-1] > samples[0]
    await store.close()


@pytest.mark.asyncio
async def test_wait_resolves_work_done_by_another_dispatcher(tmp_path) -> None:
    """A waiter sees tasks another process's dispatcher executed (shared store)."""
    from agency.kernel.task_store import TaskStore

    db = str(tmp_path / "tasks.db")
    store_a = TaskStore(db, owner_id="proc-a")
    await store_a.initialize()
    manager_a = TaskManager(store_a)
    store_b = TaskStore(db, owner_id="proc-b")
    await store_b.initialize()
    manager_b = TaskManager(store_b)

    async def complete(task: Task) -> None:
        await manager_a.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "done elsewhere"},
            expected_lease_owner=task.lease_owner,
            expected_lease_gen=task.lease_gen,
        )

    async def noop(task: Task) -> None:
        return None

    task = await manager_a.create_task(title="cross", created_by="u")
    # Process B waits on its own (never-fired) event while process A's
    # dispatcher claims and completes the task in the shared store.
    waiter_dispatcher = TaskDispatcher(manager_b, noop, wait_poll_interval=0.05)
    waiter = asyncio.create_task(waiter_dispatcher.wait(task.task_id, timeout=15))
    await asyncio.sleep(0.05)
    runner = TaskDispatcher(manager_a, complete, poll_interval=0.01)
    runner.start()
    try:
        final = await waiter
        assert final.status is TaskStatus.COMPLETED
        assert final.output == {"summary": "done elsewhere"}
    finally:
        await runner.stop()
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_cross_process_child_result_lands_on_parent(tmp_path) -> None:
    """Cross-process completion of a child records its result on the parent."""
    from agency.kernel.task_store import TaskStore

    db = str(tmp_path / "tasks.db")
    store_a = TaskStore(db, owner_id="proc-a")
    await store_a.initialize()
    manager_a = TaskManager(store_a)
    store_b = TaskStore(db, owner_id="proc-b")
    await store_b.initialize()
    manager_b = TaskManager(store_b)

    parent = await manager_a.create_task(title="parent", created_by="coord")
    child = await manager_a.create_task(
        title="child", created_by="worker", parent_id=parent.task_id
    )

    async def complete(task: Task) -> None:
        await manager_b.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "ok"},
            expected_lease_owner=task.lease_owner,
            expected_lease_gen=task.lease_gen,
        )

    async def noop(task: Task) -> None:
        return None

    runner = TaskDispatcher(manager_b, complete, poll_interval=0.01)
    runner.start()
    try:
        final = await TaskDispatcher(manager_a, noop, wait_poll_interval=0.05).wait(
            child.task_id, timeout=15
        )
        assert final.status is TaskStatus.COMPLETED
    finally:
        await runner.stop()
        await store_a.close()
        await store_b.close()
    # The result was recorded on the parent record even though process B
    # executed the child: the submitter reads it from the parent task.
    reopened = TaskStore(db, owner_id="proc-c")
    await reopened.initialize()
    try:
        seen = await TaskManager(reopened).get_task(parent.task_id)
        assert seen is not None
        results = [m for m in seen.messages if m.type == "child_result"]
        assert len(results) == 1
        assert results[0].content["child_task_id"] == child.task_id
        assert results[0].content["summary"] == "ok"
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_dispatcher_passes_claimed_task_and_zombie_snapshot_is_fenced(tmp_path) -> None:
    """Dispatcher A claims gen 1 and blocks (hung zombie: heartbeat parked);
    its lease lapses, process B requeues + reclaims gen 2 and completes
    live. When A wakes, its terminal write carrying the claim snapshot it
    received from the dispatcher is refused stale."""
    from agency.kernel.task_store import TaskStore

    db = str(tmp_path / "tasks.db")
    store_a = TaskStore(db, owner_id="proc-a", lease_seconds=1)
    await store_a.initialize()
    manager_a = TaskManager(store_a)
    store_b = TaskStore(db, owner_id="proc-b", lease_seconds=60)
    await store_b.initialize()
    manager_b = TaskManager(store_b)

    claimed_seen: list[Task] = []
    zombie_errors: list[ValueError] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def zombie_execute(task: Task) -> None:
        claimed_seen.append(task)
        started.set()
        await release.wait()
        try:
            await manager_a.update_status(
                task.task_id,
                TaskStatus.COMPLETED,
                output={"summary": "zombie"},
                expected_lease_owner=task.lease_owner,
                expected_lease_gen=task.lease_gen,
            )
        except ValueError as exc:
            zombie_errors.append(exc)

    dispatcher = TaskDispatcher(
        manager_a,
        zombie_execute,
        max_concurrency=1,
        poll_interval=0.25,
        heartbeat_interval=60.0,  # hung claimer never renews
    )
    task = await manager_a.create_task(title="t", created_by="u")
    dispatcher.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        assert claimed_seen[0].lease_owner == "proc-a"
        assert claimed_seen[0].lease_gen == 1

        await asyncio.sleep(1.1)  # gen-1 lease lapses
        assert await store_b.requeue_running(note="recover", expired_only=True) == 1
        claimed_b = await manager_b.take_next_pending()
        assert claimed_b is not None
        assert (claimed_b.lease_owner, claimed_b.lease_gen) == ("proc-b", 2)

        # Zombie wakes while the live gen-2 attempt is still RUNNING: its
        # terminal write carrying the gen-1 snapshot must fence STALE.
        release.set()
        await dispatcher.wait(task.task_id, timeout=10)
        assert len(zombie_errors) == 1
        assert "stale task write" in str(zombie_errors[0])

        await manager_b.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "live"},
            expected_lease_owner=claimed_b.lease_owner,
            expected_lease_gen=claimed_b.lease_gen,
        )
    finally:
        await dispatcher.stop()
        await store_a.close()
        await store_b.close()

    assert len(zombie_errors) == 1
    assert "stale task write" in str(zombie_errors[0])
    reopened = TaskStore(db, owner_id="proc-c")
    await reopened.initialize()
    try:
        final = await TaskManager(reopened).get_task(task.task_id)
        assert final is not None and final.status is TaskStatus.COMPLETED
        assert final.output == {"summary": "live"}
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_concurrent_waiters_share_local_completion() -> None:
    manager = TaskManager()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_execute(task: Task) -> None:
        started.set()
        await release.wait()

    dispatcher = TaskDispatcher(manager, slow_execute, max_concurrency=1, poll_interval=0.01)
    dispatcher.start()
    try:
        task = await manager.create_task(title="slow", created_by="u")
        w1 = asyncio.create_task(dispatcher.wait(task.task_id, timeout=10))
        w2 = asyncio.create_task(dispatcher.wait(task.task_id, timeout=10))
        await started.wait()
        release.set()
        r1, r2 = await asyncio.gather(w1, w2)
        assert r1.task_id == task.task_id
        assert r2.task_id == task.task_id
        # Local execute_fn left status RUNNING; both waiters observe it.
        assert r1.status is TaskStatus.RUNNING
        assert r2.status is TaskStatus.RUNNING
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_wait_timeout_then_later_waiter_succeeds() -> None:
    manager = TaskManager()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_execute(task: Task) -> None:
        started.set()
        await release.wait()

    dispatcher = TaskDispatcher(manager, slow_execute, max_concurrency=1, poll_interval=0.01)
    dispatcher.start()
    try:
        task = await manager.create_task(title="slow", created_by="u")
        with pytest.raises(TimeoutError):
            await dispatcher.wait(task.task_id, timeout=0.05)
        await started.wait()
        # After timeout, a new waiter must still observe local completion.
        waiter = asyncio.create_task(dispatcher.wait(task.task_id, timeout=10))
        release.set()
        final = await waiter
        assert final.task_id == task.task_id
        assert final.status is TaskStatus.RUNNING
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_wait_cancellation_then_later_waiter_succeeds() -> None:
    manager = TaskManager()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_execute(task: Task) -> None:
        started.set()
        await release.wait()

    dispatcher = TaskDispatcher(manager, slow_execute, max_concurrency=1, poll_interval=0.01)
    dispatcher.start()
    try:
        task = await manager.create_task(title="slow", created_by="u")
        cancelled_waiter = asyncio.create_task(dispatcher.wait(task.task_id, timeout=10))
        await started.wait()
        cancelled_waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled_waiter
        # Cancellation must not poison the shared completion event.
        waiter = asyncio.create_task(dispatcher.wait(task.task_id, timeout=10))
        release.set()
        final = await waiter
        assert final.task_id == task.task_id
        assert final.status is TaskStatus.RUNNING
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_remote_completion_resolves_concurrent_waiters(tmp_path) -> None:
    from agency.kernel.task_store import TaskStore

    db = str(tmp_path / "tasks.db")
    store_a = TaskStore(db, owner_id="proc-a")
    await store_a.initialize()
    manager_a = TaskManager(store_a)
    store_b = TaskStore(db, owner_id="proc-b")
    await store_b.initialize()
    manager_b = TaskManager(store_b)

    async def complete(task: Task) -> None:
        await manager_a.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "done elsewhere"},
            expected_lease_owner=task.lease_owner,
            expected_lease_gen=task.lease_gen,
        )

    async def noop(task: Task) -> None:
        return None

    task = await manager_a.create_task(title="cross", created_by="u")
    waiter_dispatcher = TaskDispatcher(manager_b, noop, wait_poll_interval=0.05)
    w1 = asyncio.create_task(waiter_dispatcher.wait(task.task_id, timeout=15))
    w2 = asyncio.create_task(waiter_dispatcher.wait(task.task_id, timeout=15))
    await asyncio.sleep(0.05)
    runner = TaskDispatcher(manager_a, complete, poll_interval=0.01)
    runner.start()
    try:
        r1, r2 = await asyncio.gather(w1, w2)
        assert r1.status is TaskStatus.COMPLETED
        assert r2.status is TaskStatus.COMPLETED
        assert r1.output == {"summary": "done elsewhere"}
        assert r2.output == {"summary": "done elsewhere"}
    finally:
        await runner.stop()
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_heartbeat_continues_during_drain(tmp_path) -> None:
    import sqlite3
    from datetime import datetime

    from agency.kernel.task_store import TaskStore

    db = str(tmp_path / "tasks.db")
    store = TaskStore(db, owner_id="proc-a", lease_seconds=60)
    await store.initialize()
    manager = TaskManager(store)
    release = asyncio.Event()
    started = asyncio.Event()

    async def blocking(task: Task) -> None:
        started.set()
        await release.wait()

    dispatcher = TaskDispatcher(manager, blocking, poll_interval=0.01, heartbeat_interval=0.05)
    task = await manager.create_task(title="t", created_by="u")
    dispatcher.start()
    await asyncio.wait_for(started.wait(), timeout=10)

    def read_lease() -> datetime:
        conn = sqlite3.connect(db)
        try:
            row = conn.execute(
                "SELECT lease_expires_at FROM tasks WHERE task_id = ?",
                (task.task_id,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None and row[0] is not None
        return datetime.fromisoformat(row[0])

    stop_task = asyncio.create_task(dispatcher.stop(drain_timeout=10))
    await asyncio.sleep(0.15)
    during_drain_1 = read_lease()
    await asyncio.sleep(0.15)
    during_drain_2 = read_lease()
    release.set()
    await stop_task
    # Heartbeat must keep renewing leases while stop() is draining in-flight work.
    await store.close()
    assert during_drain_2 > during_drain_1


@pytest.mark.asyncio
async def test_abandoned_waits_release_events_immediately():
    dispatcher = TaskDispatcher(TaskManager(), ConcurrencyProbe())
    for index in range(100):
        with pytest.raises(TimeoutError):
            await dispatcher.wait(str(index), timeout=0)
    assert not dispatcher._done_events
    assert not dispatcher._waiters


# --------------------------------------------------------------------------- #
# D07: cancellation across layers
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_cancel_queued_task_never_runs() -> None:
    manager = TaskManager()
    executed: list[str] = []

    async def execute(task: Task) -> None:
        executed.append(task.task_id)

    dispatcher = TaskDispatcher(manager, execute, max_concurrency=1, poll_interval=0.01)
    queued = await manager.create_task(title="queued", created_by="u")
    other = await manager.create_task(title="other", created_by="u")

    cancelled = await dispatcher.cancel(queued.task_id)

    assert cancelled is not None
    assert cancelled.status is TaskStatus.FAILED
    assert "cancelled" in (cancelled.error or "")
    dispatcher.start()
    try:
        await dispatcher.wait(other.task_id, timeout=10)
    finally:
        await dispatcher.stop()
    assert queued.task_id not in executed, "a cancelled queued task must never run"
    assert other.task_id in executed  # unrelated work is not drained


@pytest.mark.asyncio
async def test_cancel_active_worker_and_late_result_is_fenced() -> None:
    manager = TaskManager()
    started = asyncio.Event()
    late_errors: list[Exception] = []

    async def execute(task: Task) -> None:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            # The worker wakes late and tries to record its result with the
            # claim snapshot it was given.
            try:
                await manager.update_status(
                    task.task_id,
                    TaskStatus.COMPLETED,
                    output={"summary": "late"},
                    expected_lease_owner=task.lease_owner,
                    expected_lease_gen=task.lease_gen,
                )
            except Exception as exc:  # noqa: BLE001 - recorded for the assertion
                late_errors.append(exc)
            raise

    dispatcher = TaskDispatcher(manager, execute, max_concurrency=1, poll_interval=0.01)
    dispatcher.start()
    try:
        task = await manager.create_task(title="active", created_by="u")
        await asyncio.wait_for(started.wait(), timeout=10)
        assert dispatcher.in_flight_count == 1

        cancelled = await dispatcher.cancel(task.task_id)

        assert cancelled is not None and cancelled.status is TaskStatus.FAILED
        assert dispatcher.in_flight_count == 0
        final = await manager.get_task(task.task_id)
        assert final is not None
        assert final.status is TaskStatus.FAILED
        assert final.output != {"summary": "late"}
        assert late_errors, "the late result must be refused"
        assert "late" not in str(final.output)
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_cancel_delegated_job_with_unknown_remote_status() -> None:
    manager = TaskManager()

    async def noop(task: Task) -> None:
        return None

    dispatcher = TaskDispatcher(manager, noop, poll_interval=0.01)
    parent = await manager.create_task(title="parent", created_by="u")
    delegated = await manager.create_task(
        title="delegated", created_by="u", parent_id=parent.task_id
    )

    cancelled = await dispatcher.cancel(delegated.task_id, remote_known=False)

    assert cancelled is not None
    assert cancelled.status is TaskStatus.FAILED
    error = (cancelled.error or "").lower()
    assert "uncertain" in error
    assert "remote" in error
    assert "investigate" in error


@pytest.mark.asyncio
async def test_cancel_unknown_task_returns_none() -> None:
    manager = TaskManager()

    async def noop(task: Task) -> None:
        return None

    assert await TaskDispatcher(manager, noop).cancel("no-such-task") is None


def test_lease_recovery_settings_are_read_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the recovery defaults without enabling anything process-wide."""
    import inspect

    from agency.kernel import task_store

    assert task_store.DEFAULT_LEASE_SECONDS == 300
    monkeypatch.delenv(task_store.LEASE_SECONDS_ENV_VAR, raising=False)
    assert task_store._resolve_lease_seconds(None) == 300
    assert (
        inspect.signature(task_store.TaskStore.requeue_running).parameters["expired_only"].default
        is False
    )
    with monkeypatch.context() as scoped:
        scoped.setenv(task_store.LEASE_SECONDS_ENV_VAR, "42")
        assert task_store._resolve_lease_seconds(None) == 42
    # The override was scoped: the default is back, and no recovery loop ran.
    assert task_store._resolve_lease_seconds(None) == 300


@pytest.mark.asyncio
async def test_reserved_jobs_wake_idle_dispatcher_without_duplicate_claims(tmp_path):
    from agency.kernel.task_store import TaskStore

    async with TaskStore(str(tmp_path / "staffing.db")) as store:
        manager = TaskManager(store)
        probe = ConcurrencyProbe(delay=0.01)
        dispatcher = TaskDispatcher(
            manager, probe, max_concurrency=1, poll_interval=60, wait_poll_interval=0.02
        )
        dispatcher.start()
        try:
            await asyncio.sleep(0.05)
            jobs = [
                await manager.create_task(created_by="local", prefer_local=True) for _ in range(2)
            ]
            await asyncio.gather(
                *(dispatcher.wait(job.task_id, timeout=3) for job in jobs for _ in range(2))
            )
            assert probe.completed == [job.task_id for job in jobs]
            assert probe.peak == 1
        finally:
            await dispatcher.stop()

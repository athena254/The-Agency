"""Task claim leases: ownership stamp, heartbeat renewal, lease-aware recovery.

gaps.md #19 (a): startup recovery must not requeue a second live process's
running tasks. Claims carry an owner id + expiry; the dispatcher heartbeats
in-flight tasks; ``requeue_running(expired_only=True)`` requeues only expired
(or pre-lease) claims and leaves live claimers alone.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta

import pytest

from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskStatus


def _lease_row(db: str, task_id: str) -> tuple[str | None, str | None]:
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT lease_owner, lease_expires_at FROM tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        assert row is not None
        return row[0], row[1]
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_claim_stamps_owner_and_lease_expiry(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db, owner_id="proc-a", lease_seconds=60) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        claimed = await manager.take_next_pending()
        assert claimed is not None
        assert claimed.status is TaskStatus.RUNNING
        owner, expires = _lease_row(db, task.task_id)
        assert owner == "proc-a"
        assert expires is not None
        expiry = datetime.fromisoformat(expires)
        now = datetime.now(expiry.tzinfo)
        assert now + timedelta(seconds=50) < expiry < now + timedelta(seconds=70)


@pytest.mark.asyncio
async def test_heartbeat_renews_own_running_claim(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db, owner_id="proc-a", lease_seconds=30) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        claimed = await manager.take_next_pending()
        assert claimed is not None
        before = datetime.fromisoformat(_lease_row(db, task.task_id)[1])
        await asyncio.sleep(0.01)
        assert await manager.heartbeat_many([task.task_id]) == 1
        after = datetime.fromisoformat(_lease_row(db, task.task_id)[1])
        assert after > before
        # Terminal transition clears the lease and refuses further renewal.
        await manager.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "x"},
            expected_lease_owner=claimed.lease_owner,
            expected_lease_gen=claimed.lease_gen,
        )
        assert await manager.heartbeat_many([task.task_id]) == 0
        assert _lease_row(db, task.task_id) == (None, None)


@pytest.mark.asyncio
async def test_heartbeat_ignores_other_owners_and_states(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db, owner_id="proc-a", lease_seconds=60) as store_a:
        manager_a = TaskManager(store_a)
        task = await manager_a.create_task(title="t", created_by="u")
        await manager_a.take_next_pending()
    async with TaskStore(db, owner_id="proc-b", lease_seconds=60) as store_b:
        manager_b = TaskManager(store_b)
        # Wrong owner: never renewed.
        assert await manager_b.heartbeat_many([task.task_id]) == 0
        # Wrong state (pending, not RUNNING): never renewed either.
        await store_b.requeue_running(note="requeue", expired_only=False)
        assert await manager_b.heartbeat_many([task.task_id]) == 0


@pytest.mark.asyncio
async def test_recovery_leaves_live_claimer_alone(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db, owner_id="proc-a", lease_seconds=120) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        await manager.take_next_pending()
    # A recovering process (different owner id): the fresh lease means the
    # claimer is live, so the task must NOT be requeued.
    async with TaskStore(db, owner_id="proc-b", lease_seconds=120) as store_b:
        assert await store_b.requeue_running(note="recover", expired_only=True) == 0
        seen = await TaskManager(store_b).get_task(task.task_id)
        assert seen is not None
        assert seen.status is TaskStatus.RUNNING


@pytest.mark.asyncio
async def test_recovery_requeues_expired_claim(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db, owner_id="proc-a", lease_seconds=1) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        await manager.take_next_pending()
        await asyncio.sleep(1.1)  # let the lease lapse (1 s TTL)
    async with TaskStore(db, owner_id="proc-b", lease_seconds=120) as store_b:
        assert await store_b.requeue_running(note="recover", expired_only=True) == 1
        manager_b = TaskManager(store_b)
        seen = await manager_b.get_task(task.task_id)
        assert seen is not None
        assert seen.status is TaskStatus.PENDING
        assert _lease_row(db, task.task_id) == (None, None)
        notes = [m for m in seen.messages if m.type == "system"]
        assert notes and "recover" in str(notes[-1].content)
        # The requeued task is claimable again — by either process.
        claimed = await manager_b.take_next_pending()
        assert claimed is not None
        assert claimed.task_id == task.task_id


@pytest.mark.asyncio
async def test_unqualified_recovery_keeps_single_process_semantics(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db, owner_id="proc-a", lease_seconds=600) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        await manager.take_next_pending()
        # Historical behaviour (single-process deployments): everything RUNNING.
        assert await store.requeue_running(note="recover-all") == 1
        seen = await manager.get_task(task.task_id)
        assert seen is not None
        assert seen.status is TaskStatus.PENDING


@pytest.mark.asyncio
async def test_pre_lease_database_is_migrated_and_recoverable(tmp_path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            """
            CREATE TABLE tasks (
                task_id    TEXT PRIMARY KEY,
                title      TEXT NOT NULL DEFAULT '',
                status     TEXT NOT NULL DEFAULT 'pending',
                created_by TEXT NOT NULL DEFAULT '',
                input      TEXT NOT NULL DEFAULT '{}',
                output     TEXT NOT NULL DEFAULT '{}',
                error      TEXT,
                parent_id  TEXT,
                priority   INTEGER NOT NULL DEFAULT 0,
                seq        INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO tasks (task_id, title, status, created_by, seq, created_at, updated_at)
            VALUES ('legacy-1', 'old', 'running', 'u', 1,
                    '2026-11-20T00:00:00+00:00', '2026-11-20T00:00:00+00:00');
            """
        )
        conn.commit()
    finally:
        conn.close()
    # Opening the store migrates the schema; the legacy RUNNING row has no
    # lease, so lease-aware recovery treats it as expired and requeues it.
    async with TaskStore(str(db), owner_id="proc-b") as store:
        assert await store.requeue_running(note="recover", expired_only=True) == 1
        manager = TaskManager(store)
        seen = await manager.get_task("legacy-1")
        assert seen is not None
        assert seen.status is TaskStatus.PENDING
        claimed = await manager.take_next_pending()
        assert claimed is not None
        assert _lease_row(str(db), "legacy-1")[0] == "proc-b"


def test_lease_resolution_defaults_and_clamps(monkeypatch: pytest.MonkeyPatch) -> None:
    from agency.kernel.task_store import DEFAULT_LEASE_SECONDS, _resolve_lease_seconds

    monkeypatch.delenv("AGENCY_TASKS_LEASE_SECONDS", raising=False)
    assert _resolve_lease_seconds(None) == DEFAULT_LEASE_SECONDS
    monkeypatch.setenv("AGENCY_TASKS_LEASE_SECONDS", "45")
    assert _resolve_lease_seconds(None) == 45
    monkeypatch.setenv("AGENCY_TASKS_LEASE_SECONDS", "not-a-number")
    assert _resolve_lease_seconds(None) == DEFAULT_LEASE_SECONDS
    monkeypatch.setenv("AGENCY_TASKS_LEASE_SECONDS", "0")
    assert _resolve_lease_seconds(None) == 1
    assert _resolve_lease_seconds(10) == 10


def test_default_owner_id_is_unique_per_instance() -> None:
    from agency.kernel.task_store import _default_owner_id

    first, second = _default_owner_id(), _default_owner_id()
    assert first != second
    assert ":" in first


@pytest.mark.asyncio
async def test_stale_snapshot_error_excludes_lease_values_in_memory() -> None:
    manager = TaskManager()
    task = await manager.create_task(title="t", created_by="u")
    claimed = await manager.claim_task(task.task_id)
    assert claimed is not None and claimed.lease_owner
    zombie_owner = "zombie-host:4242:instance"
    zombie_gen = 987654321
    with pytest.raises(ValueError) as excinfo:
        await manager.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            expected_lease_owner=zombie_owner,
            expected_lease_gen=zombie_gen,
        )
    message = str(excinfo.value)
    assert "stale task write" in message
    assert zombie_owner not in message
    assert str(zombie_gen) not in message
    assert claimed.lease_owner not in message
    assert f"gen={claimed.lease_gen}" not in message


@pytest.mark.asyncio
async def test_stale_snapshot_error_excludes_lease_values_with_store(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    zombie_owner = "zombie-host:4242:instance"
    zombie_gen = 987654321
    async with TaskStore(db, owner_id="proc-a", lease_seconds=60) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        claimed = await manager.claim_task(task.task_id)
        assert claimed is not None and claimed.lease_owner == "proc-a"
        with pytest.raises(ValueError) as excinfo:
            await manager.update_status(
                task.task_id,
                TaskStatus.COMPLETED,
                expected_lease_owner=zombie_owner,
                expected_lease_gen=zombie_gen,
            )
    message = str(excinfo.value)
    assert "stale task write" in message
    assert zombie_owner not in message
    assert str(zombie_gen) not in message
    assert "proc-a" not in message


@pytest.mark.asyncio
async def test_orchestrator_pending_to_running_stamps_lease(tmp_path) -> None:
    """Inline execute_task on a PENDING store-backed task claims it with a
    lease (owner/gen/expiry) instead of a lease-less RUNNING stamp."""
    from agency.orchestrator import AgencyOrchestrator

    db = str(tmp_path / "tasks.db")
    store = TaskStore(db, owner_id="proc-orch", lease_seconds=60)
    await store.initialize()
    manager = TaskManager(store)
    orch = AgencyOrchestrator(
        task_manager=manager, memory_db_path=":memory:", skill_db_path=":memory:"
    )
    await orch.start()
    try:
        agent = await orch.register_agent(name="analyst", domain="security", capabilities=["x"])
        task = await orch.submit_task(title="lease me", description="scan it", agent_id=agent.id)
        seen_at_execution: dict[str, object] = {}
        real_running = orch._execute_running

        async def spy_running(*args: object, **kwargs: object) -> object:
            conn = sqlite3.connect(db)
            try:
                row = conn.execute(
                    "SELECT lease_owner, lease_gen, lease_expires_at FROM tasks WHERE task_id = ?",
                    (task.task_id,),
                ).fetchone()
            finally:
                conn.close()
            assert row is not None
            seen_at_execution.update(owner=row[0], gen=row[1], expires=row[2])
            return await real_running(*args, **kwargs)

        orch._execute_running = spy_running
        result = await orch.execute_task(task.task_id)
        assert result.status.value == "completed"
    finally:
        await orch.stop()
        await store.close()

    assert seen_at_execution["owner"] == "proc-orch"
    assert isinstance(seen_at_execution["gen"], int) and seen_at_execution["gen"] >= 1
    assert seen_at_execution["expires"] is not None


@pytest.mark.asyncio
async def test_orchestrator_zombie_snapshot_cannot_terminalize_reclaimed_task(
    tmp_path,
) -> None:
    """The orchestrator carries the claim snapshot it was handed: after the
    task is reclaimed under gen 2, a gen-1 execution's terminal write is
    refused and the live record stands."""
    from agency.orchestrator import AgencyOrchestrator

    db = str(tmp_path / "tasks.db")
    store_a = TaskStore(db, owner_id="proc-a", lease_seconds=60)
    await store_a.initialize()
    manager_a = TaskManager(store_a)
    store_b = TaskStore(db, owner_id="proc-b", lease_seconds=60)
    await store_b.initialize()
    manager_b = TaskManager(store_b)
    orch = AgencyOrchestrator(
        task_manager=manager_a, memory_db_path=":memory:", skill_db_path=":memory:"
    )
    await orch.start()
    try:
        agent = await orch.register_agent(name="analyst", domain="security", capabilities=["x"])
        task = await orch.submit_task(title="doomed", description="scan it", agent_id=agent.id)
        claimed_a = await manager_a.take_next_pending()
        assert claimed_a is not None and claimed_a.lease_gen == 1

        # Lease lapses administratively: requeue + reclaim under gen 2.
        assert await store_b.requeue_running(note="recover", expired_only=False) == 1
        claimed_b = await manager_b.take_next_pending()
        assert claimed_b is not None and claimed_b.lease_gen == 2

        # The pre-execution lease check cancels the stale worker before any write.
        with pytest.raises(asyncio.CancelledError, match="no longer active on this worker"):
            await orch.execute_task(claimed_a)

        seen = await manager_b.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING and seen.output == {}
        await manager_b.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "live"},
            expected_lease_owner=claimed_b.lease_owner,
            expected_lease_gen=claimed_b.lease_gen,
        )
        final = await manager_b.get_task(task.task_id)
        assert final is not None and final.output == {"summary": "live"}
    finally:
        await orch.stop()
        await store_a.close()
        await store_b.close()


@pytest.mark.asyncio
async def test_pending_specialist_claim_prefers_issuer_until_expiry(tmp_path):
    db = str(tmp_path / "jobs.db")
    async with TaskStore(db, owner_id="butler") as issuer, TaskStore(db, owner_id="api") as peer:
        tasks = TaskManager(issuer)
        local = await tasks.create_task(created_by="specialist", prefer_local=True)
        shared = await tasks.create_task(created_by="shared")
        assert await peer.claim_task(local.task_id) is None
        assert (await peer.claim_next_pending()).task_id == shared.task_id
        assert await peer.claim_next_pending() is None
        assert (await issuer.claim_next_pending()).task_id == local.task_id
        expired = await tasks.create_task(created_by="specialist", prefer_local=True)
        await issuer.connection.execute(
            "UPDATE tasks SET lease_expires_at='2000-01-01' WHERE task_id=?", (expired.task_id,)
        )
        await issuer.connection.commit()
        assert (await peer.claim_next_pending()).task_id == expired.task_id

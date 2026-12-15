"""TaskStore: SQLite persistence, atomic claims, and restart requeue."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import pytest

from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskMessage, TaskStatus, TaskWriteResult


@pytest.mark.asyncio
async def test_roundtrip_and_messages(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        task = await manager.create_task(
            title="Ship it", created_by="agent-1", input={"description": "do the thing"}, priority=3
        )
        await manager.add_message(task.task_id, TaskMessage(task_id="", type="note", content="hi"))

        loaded = await manager.get_task(task.task_id)
        assert loaded is not None
        assert loaded.title == "Ship it"
        assert loaded.status is TaskStatus.PENDING
        assert loaded.priority == 3
        assert [m.content for m in loaded.messages] == ["hi"]


@pytest.mark.asyncio
async def test_status_and_output_persist(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        await manager.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "all done"},
        )
    # A brand-new manager over the same file sees the terminal state + payload.
    async with TaskStore(db) as fresh_store:
        fresh = TaskManager(fresh_store)
        seen = await fresh.get_task(task.task_id)
        assert seen is not None
        assert seen.status is TaskStatus.COMPLETED
        assert seen.output == {"summary": "all done"}


@pytest.mark.asyncio
async def test_list_filters(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        mine = await manager.create_task(title="mine", created_by="agent-1")
        await manager.create_task(title="theirs", created_by="agent-2")
        listed = await manager.list_tasks(created_by="agent-1")
        assert [t.task_id for t in listed] == [mine.task_id]
        pending = await manager.list_tasks(status=TaskStatus.PENDING)
        assert len(pending) == 2


@pytest.mark.asyncio
async def test_duplicate_task_id_rejected(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        await manager.create_task(task_id="dup", title="first", created_by="u")
        with pytest.raises(ValueError, match="already exists"):
            await manager.create_task(task_id="dup", title="second", created_by="u")


@pytest.mark.asyncio
async def test_claim_is_priority_ordered_and_marks_running(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        low = await manager.create_task(title="low", created_by="u", priority=1)
        high = await manager.create_task(title="high", created_by="u", priority=10)
        mid = await manager.create_task(title="mid", created_by="u", priority=5)

        claimed = []
        while (task := await manager.take_next_pending()) is not None:
            claimed.append(task.task_id)
        assert claimed == [high.task_id, mid.task_id, low.task_id]
        for task_id in claimed:
            seen = await manager.get_task(task_id)
            assert seen is not None and seen.status is TaskStatus.RUNNING
        assert await manager.take_next_pending() is None


@pytest.mark.asyncio
async def test_claim_across_managers_sharing_one_file(tmp_path) -> None:
    """Two managers on one DB share the queue; claims never hand out twice."""
    db = str(tmp_path / "tasks.db")
    async with TaskStore(db) as store_a, TaskStore(db) as store_b:
        first = TaskManager(store_a)
        second = TaskManager(store_b)
        task = await first.create_task(title="shared", created_by="api")
        claimed = await second.take_next_pending()
        assert claimed is not None and claimed.task_id == task.task_id
        # Already RUNNING -> not claimable again.
        assert await first.take_next_pending() is None


@pytest.mark.asyncio
async def test_requeue_running_appends_note(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="crashed", created_by="u")
        await manager.update_status(task.task_id, TaskStatus.RUNNING)
        requeued = await store.requeue_running(note="requeued after restart")
        assert requeued == 1
        seen = await manager.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.PENDING
        assert any(m.content == "requeued after restart" for m in seen.messages)
        assert await store.requeue_running(note="again") == 0


@pytest.mark.asyncio
async def test_timestamps_roundtrip_timezone_aware(tmp_path) -> None:
    async with TaskStore(str(tmp_path / "tasks.db")) as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="tz", created_by="u")
        seen = await manager.get_task(task.task_id)
        assert seen is not None
        assert seen.created_at.tzinfo is not None
        assert abs(seen.created_at - task.created_at) < timedelta(seconds=1)
        assert isinstance(seen.created_at, datetime)


@pytest.mark.asyncio
async def test_lease_gen_increments_per_claim_across_reclaim(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="proc-a", lease_seconds=60) as store_a,
        TaskStore(db, owner_id="proc-b", lease_seconds=60) as store_b,
    ):
        manager_a = TaskManager(store_a)
        task = await manager_a.create_task(title="t", created_by="u")
        assert task.lease_gen == 0
        assert task.lease_owner is None

        claimed_a = await manager_a.take_next_pending()
        assert claimed_a is not None
        assert (claimed_a.lease_owner, claimed_a.lease_gen) == ("proc-a", 1)

        # Heartbeat renews the lease without changing the generation.
        assert await store_a.heartbeat([task.task_id]) == 1
        after_hb = await manager_a.get_task(task.task_id)
        assert after_hb is not None and after_hb.lease_gen == 1

        # Requeue clears the owner but the generation stays; next claim bumps it.
        manager_b = TaskManager(store_b)
        assert await store_b.requeue_running(note="recover", expired_only=False) == 1
        requeued = await manager_b.get_task(task.task_id)
        assert requeued is not None
        assert (requeued.lease_owner, requeued.lease_gen) == (None, 1)

        claimed_b = await manager_b.take_next_pending()
        assert claimed_b is not None
        assert (claimed_b.lease_owner, claimed_b.lease_gen) == ("proc-b", 2)


@pytest.mark.asyncio
async def test_zombie_lease_gen_write_refused_live_attempt_wins(tmp_path) -> None:
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="proc-a", lease_seconds=1) as store_a,
        TaskStore(db, owner_id="proc-b", lease_seconds=60) as store_b,
    ):
        manager_a = TaskManager(store_a)
        manager_b = TaskManager(store_b)
        task = await manager_a.create_task(title="t", created_by="u")
        claimed_a = await manager_a.take_next_pending()
        assert claimed_a is not None
        assert (claimed_a.lease_owner, claimed_a.lease_gen) == ("proc-a", 1)

        await asyncio.sleep(1.1)  # let proc-a's lease lapse
        assert await store_b.requeue_running(note="recover", expired_only=True) == 1
        claimed_b = await manager_b.take_next_pending()
        assert claimed_b is not None
        assert (claimed_b.lease_owner, claimed_b.lease_gen) == ("proc-b", 2)

        # Zombie proc-a terminal write under its old generation: refused stale,
        # even though the status guard (RUNNING) still matches.
        assert (
            await store_a.update_task(
                task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "zombie"},
                expected_status=TaskStatus.RUNNING,
                expected_lease_owner="proc-a",
                expected_lease_gen=1,
            )
            is TaskWriteResult.STALE
        )
        # The generation alone fences: right owner, wrong generation.
        assert (
            await store_b.update_task(
                task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "zombie"},
                expected_status=TaskStatus.RUNNING,
                expected_lease_owner="proc-b",
                expected_lease_gen=1,
            )
            is TaskWriteResult.STALE
        )
        seen = await manager_b.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING and seen.output == {}

        # The live attempt (proc-b, generation 2) terminalizes successfully.
        assert (
            await store_b.update_task(
                task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "live"},
                expected_status=TaskStatus.RUNNING,
                expected_lease_owner="proc-b",
                expected_lease_gen=2,
            )
            is TaskWriteResult.APPLIED
        )
        final = await manager_a.get_task(task.task_id)
        assert final is not None and final.status is TaskStatus.COMPLETED
        assert final.output == {"summary": "live"}


@pytest.mark.asyncio
async def test_update_without_lease_gen_params_still_applies(tmp_path) -> None:
    """Backwards compat: no expected lease params -> status CAS as before.

    Gap-19 fence: that holds for unleased rows; a claimed RUNNING row
    requires the full lease snapshot (bare -> STALE, snapshot -> APPLIED).
    """
    async with TaskStore(str(tmp_path / "tasks.db"), owner_id="proc-a") as store:
        manager = TaskManager(store)
        task = await manager.create_task(title="t", created_by="u")
        assert (
            await store.update_task(
                task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "done"},
                expected_status=TaskStatus.PENDING,
            )
            is TaskWriteResult.APPLIED
        )

        claimed_task = await manager.create_task(title="claimed", created_by="u")
        claimed = await manager.take_next_pending()
        assert claimed is not None and claimed.task_id == claimed_task.task_id
        assert (
            await store.update_task(
                claimed_task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "bare"},
                expected_status=TaskStatus.RUNNING,
            )
            is TaskWriteResult.STALE
        )
        assert (
            await store.update_task(
                claimed_task.task_id,
                status=TaskStatus.COMPLETED,
                output={"summary": "done"},
                expected_status=TaskStatus.RUNNING,
                expected_lease_owner=claimed.lease_owner,
                expected_lease_gen=claimed.lease_gen,
            )
            is TaskWriteResult.APPLIED
        )


@pytest.mark.asyncio
async def test_manager_running_write_fenced_by_stale_lease_gen(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Manager threads its read record's lease into the CAS: a snapshot taken
    under generation 1 cannot terminalize generation 2's RUNNING attempt."""
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="proc-a", lease_seconds=60) as store_a,
        TaskStore(db, owner_id="proc-b", lease_seconds=60) as store_b,
    ):
        manager_a = TaskManager(store_a)
        manager_b = TaskManager(store_b)
        task = await manager_a.create_task(title="t", created_by="u")
        await manager_a.take_next_pending()
        stale_snapshot = await manager_a.get_task(task.task_id)
        assert stale_snapshot is not None
        assert (stale_snapshot.lease_owner, stale_snapshot.lease_gen) == ("proc-a", 1)

        # Reclaim by proc-b: status returns to RUNNING under generation 2.
        assert await store_b.requeue_running(note="recover", expired_only=False) == 1
        claimed_b = await manager_b.take_next_pending()
        assert claimed_b is not None and claimed_b.lease_gen == 2

        real_get = manager_a.get_task
        used = {"done": False}

        async def stale_then_real(task_id: str, **kwargs: Any) -> Any:
            if not used["done"]:
                used["done"] = True
                return stale_snapshot
            return await real_get(task_id, **kwargs)

        monkeypatch.setattr(manager_a, "get_task", stale_then_real)
        with pytest.raises(ValueError, match="stale task write"):
            await manager_a.update_status(
                task.task_id, TaskStatus.COMPLETED, output={"summary": "zombie"}
            )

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
        assert final is not None and final.status is TaskStatus.COMPLETED
        assert final.output == {"summary": "live"}


@pytest.mark.asyncio
async def test_claim_task_stamps_lease_and_only_one_winner(tmp_path) -> None:
    """claim_task CAS-claims one PENDING task by id, stamping owner/gen/expiry."""
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="proc-a", lease_seconds=60) as store_a,
        TaskStore(db, owner_id="proc-b", lease_seconds=60) as store_b,
    ):
        manager_a = TaskManager(store_a)
        manager_b = TaskManager(store_b)
        task = await manager_a.create_task(title="t", created_by="u")

        claimed = await manager_a.claim_task(task.task_id)
        assert claimed is not None
        assert claimed.status is TaskStatus.RUNNING
        assert (claimed.lease_owner, claimed.lease_gen) == ("proc-a", 1)

        # Second claim (either process) loses: the task is no longer PENDING.
        assert await manager_a.claim_task(task.task_id) is None
        assert await manager_b.claim_task(task.task_id) is None
        assert await manager_b.claim_task("no-such-task") is None

        seen = await manager_b.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING
        assert (seen.lease_owner, seen.lease_gen) == ("proc-a", 1)


@pytest.mark.asyncio
async def test_manager_update_status_caller_snapshot_fences_zombie_writer(tmp_path) -> None:
    """REAL path (no monkeypatching): the claim snapshot captured by the
    original claimer fences its terminal write after expiry + reclaim,
    while the live claimer's snapshot terminalizes successfully."""
    db = str(tmp_path / "tasks.db")
    async with (
        TaskStore(db, owner_id="proc-a", lease_seconds=1) as store_a,
        TaskStore(db, owner_id="proc-b", lease_seconds=60) as store_b,
    ):
        manager_a = TaskManager(store_a)
        manager_b = TaskManager(store_b)
        task = await manager_a.create_task(title="t", created_by="u")
        claimed_a = await manager_a.take_next_pending()
        assert claimed_a is not None
        assert (claimed_a.lease_owner, claimed_a.lease_gen) == ("proc-a", 1)

        await asyncio.sleep(1.1)  # proc-a's lease lapses; its claimer is a zombie
        assert await store_b.requeue_running(note="recover", expired_only=True) == 1
        claimed_b = await manager_b.take_next_pending()
        assert claimed_b is not None
        assert (claimed_b.lease_owner, claimed_b.lease_gen) == ("proc-b", 2)

        # Zombie terminal write carrying ITS claim snapshot: refused stale.
        with pytest.raises(ValueError, match="stale task write"):
            await manager_a.update_status(
                task.task_id,
                TaskStatus.COMPLETED,
                output={"summary": "zombie"},
                expected_lease_owner=claimed_a.lease_owner,
                expected_lease_gen=claimed_a.lease_gen,
            )
        seen = await manager_b.get_task(task.task_id)
        assert seen is not None and seen.status is TaskStatus.RUNNING and seen.output == {}

        # Live claimer carrying ITS claim snapshot: applies.
        done = await manager_b.update_status(
            task.task_id,
            TaskStatus.COMPLETED,
            output={"summary": "live"},
            expected_lease_owner=claimed_b.lease_owner,
            expected_lease_gen=claimed_b.lease_gen,
        )
        assert done.status is TaskStatus.COMPLETED
        final = await manager_a.get_task(task.task_id)
        assert final is not None and final.output == {"summary": "live"}


@pytest.mark.asyncio
async def test_pre_lease_gen_database_migrates_and_claims(tmp_path) -> None:
    """Old-schema DB (no lease columns at all) opens unchanged; claims start gen at 1."""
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
            VALUES ('legacy-1', 'old', 'pending', 'u', 1,
                    '2026-11-20T00:00:00+00:00', '2026-11-20T00:00:00+00:00');
            """
        )
        conn.commit()
    finally:
        conn.close()

    async with TaskStore(str(db), owner_id="proc-b") as store:
        manager = TaskManager(store)
        seen = await manager.get_task("legacy-1")
        assert seen is not None
        assert (seen.lease_owner, seen.lease_gen) == (None, 0)
        claimed = await manager.take_next_pending()
        assert claimed is not None and claimed.task_id == "legacy-1"
        assert (claimed.lease_owner, claimed.lease_gen) == ("proc-b", 1)
        # New inserts also work against the migrated schema.
        await manager.create_task(task_id="new-1", title="new", created_by="u")
        claimed_new = await manager.take_next_pending()
        assert claimed_new is not None and claimed_new.task_id == "new-1"
        assert claimed_new.lease_gen == 1

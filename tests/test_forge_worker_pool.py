"""Tests for the bounded Agency factory worker pool."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agency.forge.worker_pool import DEFAULT_WORKERS, FactoryQueueFull, FactoryWorkerPool
from agency.kernel.tasks import Task, TaskManager, TaskStatus


def test_defaults_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FactoryWorkerPool(TaskManager(), lambda _task_id: asyncio.sleep(0))
    assert pool.max_workers == DEFAULT_WORKERS
    assert pool.max_pending >= 1
    with pytest.raises(ValueError):
        FactoryWorkerPool(TaskManager(), lambda _task_id: asyncio.sleep(0), max_workers=999)
    monkeypatch.setenv("AGENCY_FORGE_MAX_WORKERS", "999")
    assert FactoryWorkerPool(TaskManager(), lambda _task_id: asyncio.sleep(0)).max_workers == 64


def test_submit_claims_and_completes() -> None:
    async def run() -> None:
        manager = TaskManager()
        seen: list[str] = []

        async def execute(task: Task) -> None:
            seen.append(task.task_id)
            await manager.update_status(task.task_id, TaskStatus.COMPLETED)

        pool = FactoryWorkerPool(manager, execute, max_workers=2, poll_interval=0.01)
        task = await pool.submit(created_by="test", title="one")
        pool.start()
        done = await pool.wait(task.task_id, timeout=5)
        await pool.stop()
        assert done.status is TaskStatus.COMPLETED
        assert seen == [task.task_id]

    asyncio.run(run())


def test_pending_ceiling_rejects_extra_requests() -> None:
    async def run() -> None:
        manager = TaskManager()
        pool = FactoryWorkerPool(
            manager, lambda _task_id: asyncio.sleep(0), max_workers=1, max_pending=1
        )
        await pool.submit(created_by="test", title="one")
        assert await pool.pending_count() == 1
        with pytest.raises(FactoryQueueFull):
            await pool.submit(created_by="test", title="two")

    asyncio.run(run())


# --------------------------------------------------------------------------- #
# D08: bound parallel work
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_barrier_three_requests_two_slots_peak_is_two() -> None:
    manager = TaskManager()
    active = 0
    peak = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def execute(_task: Task) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        started.set()
        await release.wait()
        active -= 1

    pool = FactoryWorkerPool(manager, execute, max_workers=2, poll_interval=0.01)
    tasks = [await pool.submit(created_by="t", title=f"t{i}") for i in range(3)]
    pool.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        await asyncio.sleep(0.1)
        assert active == 2, "a third worker must wait for a slot"
        assert peak == 2
        release.set()
        for task in tasks:
            await pool.wait(task.task_id, timeout=10)
    finally:
        release.set()
        await pool.stop()
    assert peak == 2, "the peak never exceeds the slot count"


@pytest.mark.asyncio
async def test_exception_releases_the_slot() -> None:
    manager = TaskManager()
    calls: list[str] = []
    third_done = asyncio.Event()

    async def execute(task: Task) -> None:
        calls.append(task.task_id)
        if len(calls) == 1:
            raise RuntimeError("boom")
        if len(calls) == 3:
            third_done.set()

    pool = FactoryWorkerPool(manager, execute, max_workers=1, poll_interval=0.01)
    for _ in range(3):
        await pool.submit(created_by="t")
    pool.start()
    try:
        await asyncio.wait_for(third_done.wait(), timeout=10)
    finally:
        await pool.stop()
    assert len(calls) == 3, "a raised task must free its slot for the rest"


@pytest.mark.asyncio
async def test_concurrent_submits_cannot_exceed_the_pending_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = TaskManager()
    pool = FactoryWorkerPool(manager, lambda _task: asyncio.sleep(0), max_workers=1, max_pending=2)
    original = pool.pending_count

    async def widened() -> int:
        value = await original()
        await asyncio.sleep(0.01)  # widen the real count-then-create window
        return value

    monkeypatch.setattr(pool, "pending_count", widened)
    results = await asyncio.gather(
        *(pool.submit(created_by="t") for _ in range(5)), return_exceptions=True
    )

    accepted = [r for r in results if isinstance(r, Task)]
    refused = [r for r in results if isinstance(r, FactoryQueueFull)]
    assert len(accepted) == 2
    assert len(refused) == 3


@pytest.mark.asyncio
async def test_conflicting_scopes_serialize_while_disjoint_run_parallel() -> None:
    manager = TaskManager()
    active: dict[str, int] = {}
    peak: dict[str, int] = {}
    global_active = 0
    global_peak = 0

    async def execute(task: Task) -> None:
        nonlocal global_active, global_peak
        paths = task.input.get("paths", [])
        for path in paths:
            active[path] = active.get(path, 0) + 1
            peak[path] = max(peak.get(path, 0), active[path])
        global_active += 1
        global_peak = max(global_peak, global_active)
        await asyncio.sleep(0.1)
        global_active -= 1
        for path in paths:
            active[path] -= 1

    pool = FactoryWorkerPool(
        manager,
        execute,
        max_workers=2,
        poll_interval=0.01,
        scope_of=lambda task: task.input.get("paths", []),
    )
    tasks = [
        await pool.submit(created_by="t", input={"paths": ["src/a.py"]}),
        await pool.submit(created_by="t", input={"paths": ["src/a.py"]}),
        await pool.submit(created_by="t", input={"paths": ["src/b.py"]}),
    ]
    pool.start()
    try:
        for task in tasks:
            await pool.wait(task.task_id, timeout=15)
    finally:
        await pool.stop()
    assert peak["src/a.py"] == 1, "same-path work never overlaps"
    assert global_peak == 2, "disjoint scopes still run in parallel"


@pytest.mark.parametrize(
    "release_order",
    [("task-a", "task-b"), ("task-b", "task-a")],
    ids=["forward-completion", "reversed-completion"],
)
def test_candidates_have_independent_checkouts_and_evidence_ids(
    tmp_path: Path, release_order: tuple[str, str]
) -> None:
    from agency.forge.evidence import EvidenceStore
    from agency.forge.worktree_pool import WorktreePool
    from tests.test_forge_worktree_pool import _repo

    repo = _repo(tmp_path)
    worktrees = WorktreePool(repo, base_dir=tmp_path / "pool", max_slots=4)
    evidence = EvidenceStore(":memory:")
    pool = FactoryWorkerPool(
        TaskManager(),
        lambda _task: asyncio.sleep(0),
        worktree_pool=worktrees,
        evidence_store=evidence,
    )
    try:
        a = pool.open_candidate("task-a", ["src/a.py"])
        b = pool.open_candidate("task-b", ["src/b.py"])
        assert a.gate == b.gate == "PASS"
        assert a.worktree_path != b.worktree_path
        for report, own, other in (
            (a, "src/a.py", "src/b.py"),
            (b, "src/b.py", "src/a.py"),
        ):
            path = Path(report.worktree_path) / own
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(own, encoding="utf-8")
            assert not (Path(report.worktree_path) / other).exists()
        ids = {
            task: pool.record_candidate_evidence(task, root)
            for task, root in (("task-a", a.worktree_path), ("task-b", b.worktree_path))
        }
        assert ids["task-a"] != ids["task-b"]
        assert evidence.load(ids["task-a"]).root == a.worktree_path
        assert evidence.load(ids["task-b"]).root == b.worktree_path
        for task_id in release_order:
            assert pool.close_candidate(task_id) is True
    finally:
        evidence.close()

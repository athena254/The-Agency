"""§18b fencing intent log: durable INTENT before effect, startup reconcile.

A kill between ``begin`` and ``finalize`` must leave a hash-chained INTENT
that startup reconciles to UNCERTAIN (never auto-replayed): the task is
FAILED with a ``fencing_uncertain`` detail and any retry is refused instead
of replaying a success. Kills after ``finalize`` keep the REPLAYED receipt.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from agency.agents.executor import ExecutionStatus
from agency.api.authority import attach_fencing_commit, reconcile_fencing_intents
from agency.consensus.fencing import FencingStateStore, FencingStoreError
from agency.consensus.fencing_commit import FencingCommitOutcome, GrantFencingCommit
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator

DIGEST_A = "a" * 64
TASK = "11111111-2222-3333-4444-555555555555"


def _fencer(path: Path) -> GrantFencingCommit:
    return GrantFencingCommit(store=FencingStateStore(db_path=path))


def test_kill_between_begin_and_finalize_reconciles_uncertain(tmp_path: Path) -> None:
    path = tmp_path / "fencing.db"
    effects: list[str] = []
    fencer = _fencer(path)
    fence = fencer.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    assert fence.outcome is FencingCommitOutcome.COMMITTED
    effects.append("effect-attempted")  # the consequential effect ran once
    await_close = fencer.close()
    # Simulate the kill: store closed without finalize, process restarts.
    import asyncio

    asyncio.run(await_close)

    restarted = _fencer(path)
    marked = restarted.reconcile_uncertain()
    assert [i.grant_digest for i in marked] == [DIGEST_A]
    assert marked[0].state == "UNCERTAIN"
    assert restarted.intent(DIGEST_A).state == "UNCERTAIN"  # type: ignore[union-attr]

    retry = restarted.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    assert retry.outcome is not FencingCommitOutcome.REPLAYED
    assert retry.outcome is FencingCommitOutcome.STORE_ERROR
    assert "fencing_uncertain" in (retry.detail or "")
    assert effects == ["effect-attempted"]  # never replayed


def test_fault_injection_commit_raises_then_restart_uncertain(tmp_path: Path) -> None:
    path = tmp_path / "fencing.db"
    real_store = FencingStateStore(db_path=path)

    class RaisingCommitStore:
        """Store wrapper whose commit always fails (kill/fault injection)."""

        def __getattr__(self, name: str) -> Any:
            return getattr(real_store, name)

        def commit(self, **_kwargs: Any) -> None:
            raise FencingStoreError("injected commit failure")

    fencer = GrantFencingCommit(store=RaisingCommitStore())  # type: ignore[arg-type]
    fence = fencer.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    assert fence.outcome is FencingCommitOutcome.COMMITTED
    with pytest.raises(FencingStoreError):
        fencer.finalize(
            grant_digest=DIGEST_A, resource_id=TASK, token=fence.token or 0, outcome="completed"
        )
    real_store.close()

    restarted = _fencer(path)
    marked = restarted.reconcile_uncertain()
    assert [i.state for i in marked] == ["UNCERTAIN"]
    retry = restarted.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    assert retry.outcome is FencingCommitOutcome.STORE_ERROR


def test_kill_after_finalize_preserves_receipted_intent_and_replay(tmp_path: Path) -> None:
    path = tmp_path / "fencing.db"
    fencer = _fencer(path)
    fence = fencer.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    assert fence.outcome is FencingCommitOutcome.COMMITTED
    recorded = fencer.finalize(
        grant_digest=DIGEST_A, resource_id=TASK, token=fence.token or 0, outcome="completed"
    )

    restarted = _fencer(path)
    assert restarted.reconcile_uncertain() == ()
    intent = restarted.intent(DIGEST_A)
    assert intent is not None and intent.state == "RECEIPTED"
    replay = restarted.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    assert replay.outcome is FencingCommitOutcome.REPLAYED
    assert replay.receipt == recorded


def test_concurrent_duplicate_begin_one_committed_one_refused(tmp_path: Path) -> None:
    store = FencingStateStore(db_path=tmp_path / "fencing.db")
    fencer_a = GrantFencingCommit(store=store)
    fencer_b = GrantFencingCommit(store=store)

    first = fencer_a.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    racing = fencer_b.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)

    assert first.outcome is FencingCommitOutcome.COMMITTED
    assert racing.outcome is FencingCommitOutcome.STORE_ERROR
    fencer_a.finalize(
        grant_digest=DIGEST_A, resource_id=TASK, token=first.token or 0, outcome="completed"
    )
    assert len(store.receipts) == 1


def test_corrupt_intent_chain_open_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "fencing.db"
    fencer = _fencer(path)
    fence = fencer.begin(grant_digest=DIGEST_A, resource_id=TASK, task_id=TASK)
    fencer.finalize(
        grant_digest=DIGEST_A, resource_id=TASK, token=fence.token or 0, outcome="completed"
    )

    conn = sqlite3.connect(str(path))
    conn.execute("UPDATE intent_log SET chain_digest = ? WHERE seq = 1", ("f" * 64,))
    conn.commit()
    conn.close()

    with pytest.raises(FencingStoreError):
        FencingStateStore(db_path=path)


@pytest.mark.asyncio
async def test_startup_reconcile_marks_task_failed_fencing_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "fencing.db"
    manager = TaskManager()
    orch = AgencyOrchestrator(
        task_manager=manager, memory_db_path=":memory:", skill_db_path=":memory:"
    )
    await orch.start()
    try:
        task = await manager.create_task(
            created_by="peer-x",
            input={"description": "noop", "grant_digest": DIGEST_A},
        )
        fencer = _fencer(path)
        fence = fencer.begin(grant_digest=DIGEST_A, resource_id=task.task_id, task_id=task.task_id)
        assert fence.outcome is FencingCommitOutcome.COMMITTED
        await manager.update_status(task.task_id, TaskStatus.RUNNING)
        await fencer.close()  # kill between begin and finalize

        monkeypatch.setenv("AGENCY_FENCING_DB", str(path))
        app = FastAPI()
        app.state.grant_ledger = object()  # attach only needs a non-None ledger
        attached = attach_fencing_commit(app, orch)
        assert attached is not None
        assert attached.intent(DIGEST_A).state == "UNCERTAIN"  # type: ignore[union-attr]

        await reconcile_fencing_intents(app, orch)
        record = await manager.get_task(task.task_id)
        assert record is not None
        assert record.status is TaskStatus.FAILED
        assert "fencing_uncertain" in (record.error or "")
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_execution_context_carries_idempotency_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fencer = GrantFencingCommit(store=FencingStateStore(db_path=":memory:"))
    manager = TaskManager()
    orch = AgencyOrchestrator(
        task_manager=manager,
        memory_db_path=":memory:",
        skill_db_path=":memory:",
        grant_fencing=fencer,
    )
    await orch.start()
    captured: dict[str, Any] = {}
    original = AgencyOrchestrator._execute_running

    async def spy(self: Any, task: Any, context: Any, recalled: Any, **kwargs: Any) -> Any:
        captured.update(dict(context or {}))
        return await original(self, task, context, recalled, **kwargs)

    monkeypatch.setattr(AgencyOrchestrator, "_execute_running", spy)
    try:
        task = await manager.create_task(
            created_by="peer-x",
            input={"description": "harmless noop", "grant_digest": DIGEST_A},
        )
        result = await orch.execute_task(task.task_id)
        assert result.status is ExecutionStatus.COMPLETED
        assert captured.get("execution_idempotency_key") == DIGEST_A
    finally:
        await orch.stop()

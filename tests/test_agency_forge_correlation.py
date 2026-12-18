"""Agency dispatch must observe only the durable job for that task."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import AsyncMock

import pytest

from agency.agents.executor import ExecutionStatus
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.kernel.task_store import TaskStore
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator
from tests._fake_paths import FAKE_REPO
from tests.test_forge_routing import _pass_report


@pytest.mark.asyncio
async def test_older_job_cannot_supply_another_tasks_result(tmp_path, monkeypatch):
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=lambda *a, **k: _pass_report())
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO},
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    await orch.start()
    try:
        first = ops.submit("Update README", "Fix a README typo", FAKE_REPO)
        agent = await orch.register_agent("blacksmith", "forge", ["forge"])
        task = await orch.submit_task("Update docs", "Fix documentation typo", agent_id=agent.id)
        audit = AsyncMock(return_value=True)
        monkeypatch.setattr(orch, "_append_execution_audit", audit)
        result = await orch.execute_task(task.task_id)
        assert result.status.value == "completed"
        assert ops.get(first.job_id).state is JobState.QUEUED
        entry = audit.await_args.args[0]
        linked = ops.get(entry.evidence["job_id"])
        assert linked.title == task.title
        assert linked.job_id in result.output and first.job_id not in result.output
        assert entry.evidence["report_id"] == linked.report_id
        assert linked.attempts == 1
    finally:
        await orch.stop()
        ops.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_restart_after_submission_reuses_job_or_rejects_changed_request(
    tmp_path, monkeypatch, changed
):
    db = str(tmp_path / "jobs.db")
    ops = BlacksmithOps(db)
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO},
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    await orch.start()
    try:
        task = await orch.submit_task("Update README", "Fix README typo")
        ids = []

        def interrupted(job_id):
            ids.append(job_id)
            raise InterruptedError

        monkeypatch.setattr(ops, "dispatch_submitted", interrupted)
        with pytest.raises(InterruptedError):
            await orch._execute_forge(task)
        ops.close()
        ops = BlacksmithOps(db, runner=lambda *a, **k: _pass_report())
        orch._blacksmith_ops = ops
        if changed:
            task = task.model_copy(update={"title": "Different request"})
        result = await orch._execute_forge(task)
        assert ops.status().total == 1
        job = ops.get(ids[0])
        if changed:
            assert result.error == "forge_submission_rejected"
            assert job.state is JobState.QUEUED
        else:
            assert ids[0] in result.output
            assert job.state is JobState.AWAITING_HUMAN
            assert ops.dispatch_submitted(job.job_id).attempts == 1
    finally:
        ops.close()
        await orch.stop()


def test_concurrent_controllers_claim_the_same_submission_once(tmp_path):
    barrier = Barrier(2)
    executions = []

    def run(*args, **kwargs):
        executions.append(1)
        return _pass_report()

    controllers = [BlacksmithOps(str(tmp_path / "jobs.db"), runner=run) for _ in range(2)]

    def submit(ops):
        barrier.wait(timeout=10)
        job, replay = ops.submit_once(
            request_key="agency:task",
            fingerprint="same",
            title="Update README",
            task="Correct README typo",
            repo=FAKE_REPO,
            role="apprentice",
            job_class="standard",
        )
        barrier.wait(timeout=10)
        return ops.dispatch_submitted(job.job_id), replay

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            (a, replay_a), (b, replay_b) = pool.map(submit, controllers)
        assert a.job_id == b.job_id
        assert replay_a != replay_b
        assert executions == [1]
        assert controllers[0].get(a.job_id).state is JobState.AWAITING_HUMAN
    finally:
        for ops in controllers:
            ops.close()


@pytest.mark.asyncio
async def test_second_controller_claim_is_observed_to_completion(tmp_path, monkeypatch):
    """Agency waits (bounded, async) on its linked job instead of abandoning it.

    A second controller claims the job first. The Agency must see
    DISPATCHED, keep observing without blocking the event loop, and
    reconcile the task with that job's report once the verdict is recorded.
    """
    started = threading.Event()
    finish = threading.Event()
    executions = []

    def second_runner(*args, **kwargs):
        started.set()
        assert finish.wait(timeout=10), "second controller was never released"
        executions.append(1)
        return _pass_report()

    def agency_runner(*args, **kwargs):
        raise AssertionError("the Agency must not run a job claimed elsewhere")

    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=agency_runner)
    second = BlacksmithOps(str(tmp_path / "jobs.db"), runner=second_runner)
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO, "forge_observe_timeout": 5.0},
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    pool = ThreadPoolExecutor(max_workers=1)
    await orch.start()
    try:
        agent = await orch.register_agent("blacksmith", "forge", ["forge"])
        task = await orch.submit_task("Update docs", "Fix documentation typo", agent_id=agent.id)
        audit = AsyncMock(return_value=True)
        monkeypatch.setattr(orch, "_append_execution_audit", audit)

        real_submit = ops.submit_once
        claimed: list[str] = []

        def submit_then_claim_elsewhere(*args, **kwargs):
            job, replay = real_submit(*args, **kwargs)
            if not replay:
                pool.submit(second.dispatch_submitted, job.job_id)
                assert started.wait(timeout=10), "second controller never claimed the job"
                claimed.append(job.job_id)
            return job, replay

        monkeypatch.setattr(ops, "submit_once", submit_then_claim_elsewhere)

        real_get = ops.get
        observed: list[JobState] = []

        def observed_get(job_id):
            job = real_get(job_id)
            observed.append(job.state)
            if observed.count(JobState.DISPATCHED) >= 3:
                # Release the other controller only once the Agency has
                # observed DISPATCHED more than the two reads one dispatch
                # does, i.e. from inside its own observation loop.
                finish.set()
            return job

        monkeypatch.setattr(ops, "get", observed_get)

        result = await orch.execute_task(task.task_id)

        assert result.status is ExecutionStatus.COMPLETED
        linked = ops.get(claimed[0])
        assert linked.state is JobState.AWAITING_HUMAN
        assert linked.attempts == 1
        assert executions == [1]
        audit.assert_awaited_once()
        entry = audit.await_args.args[0]
        assert entry.evidence == {"job_id": linked.job_id, "report_id": linked.report_id}
        assert linked.job_id in result.output and linked.report_id in result.output
    finally:
        finish.set()
        pool.shutdown(wait=True)
        await orch.stop()
        ops.close()
        second.close()


@pytest.mark.asyncio
async def test_pending_job_reconciles_after_observer_restart(tmp_path, monkeypatch):
    """Bounded observation expires pending, then a restart resumes from the ledger.

    The second controller keeps the linked job DISPATCHED past the Agency's
    bounded observation window. The task stays RUNNING with no audit or
    terminal write. After the job finishes and the observer restarts, lease
    recovery requeues the task, the durable request key replays to the same
    job, and the task becomes terminal exactly once with that job's report.
    """
    started = threading.Event()
    finish = threading.Event()
    executions = []

    def second_runner(*args, **kwargs):
        started.set()
        assert finish.wait(timeout=10), "second controller was never released"
        executions.append(1)
        return _pass_report()

    forge_db = str(tmp_path / "jobs.db")
    tasks_db = str(tmp_path / "tasks.db")
    ops = BlacksmithOps(forge_db, runner=lambda *a, **k: pytest.fail("Agency ran a claimed job"))
    second = BlacksmithOps(forge_db, runner=second_runner)
    store = TaskStore(tasks_db, owner_id="observer-1", lease_seconds=1)
    manager = TaskManager(store=store)
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO, "forge_observe_timeout": 0.2},
        task_manager=manager,
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    pool = ThreadPoolExecutor(max_workers=1)
    await orch.start()
    claimed: list[str] = []
    task = None
    try:
        agent = await orch.register_agent("blacksmith", "forge", ["forge"])
        task = await orch.submit_task("Update docs", "Fix documentation typo", agent_id=agent.id)
        audit_first = AsyncMock(return_value=True)
        monkeypatch.setattr(orch, "_append_execution_audit", audit_first)

        real_submit = ops.submit_once

        def submit_then_claim_elsewhere(*args, **kwargs):
            job, replay = real_submit(*args, **kwargs)
            if not replay:
                pool.submit(second.dispatch_submitted, job.job_id)
                assert started.wait(timeout=10), "second controller never claimed the job"
                claimed.append(job.job_id)
            return job, replay

        monkeypatch.setattr(ops, "submit_once", submit_then_claim_elsewhere)

        real_get = ops.get
        observed: list[JobState] = []

        def observed_get(job_id):
            job = real_get(job_id)
            observed.append(job.state)
            return job

        monkeypatch.setattr(ops, "get", observed_get)

        loop = asyncio.get_running_loop()
        began = loop.time()
        first = await orch.execute_task(task.task_id)
        elapsed = loop.time() - began

        assert first.status is ExecutionStatus.RUNNING
        assert elapsed >= 0.2, "observation must be bounded, not skipped"
        assert observed.count(JobState.DISPATCHED) >= 3
        assert (await manager.get_task(task.task_id)).status is TaskStatus.RUNNING
        assert executions == []
        audit_first.assert_not_awaited()

        finish.set()
        pool.shutdown(wait=True)
        linked = ops.get(claimed[0])
        assert linked.state is JobState.AWAITING_HUMAN
        assert linked.attempts == 1
        assert executions == [1]
    finally:
        finish.set()
        pool.shutdown(wait=True)
        await orch.stop()
        await store.close()
        ops.close()
        second.close()

    assert task is not None
    # Simulate a real restart: the abandoned RUNNING lease expires first.
    await asyncio.sleep(1.05)
    store2 = TaskStore(tasks_db, owner_id="observer-2", lease_seconds=60)
    manager2 = TaskManager(store=store2)
    ops2 = BlacksmithOps(forge_db, runner=lambda *a, **k: pytest.fail("job already finished"))
    orch2 = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO},
        task_manager=manager2,
        memory_db_path=str(tmp_path / "memory-2.db"),
        blacksmith_ops=ops2,
    )
    await orch2.start()
    try:
        await orch2.register_agent("blacksmith", "forge", ["forge"], agent_id=agent.id)
        assert await store2.requeue_running(note="restart", expired_only=True) == 1
        audit_second = AsyncMock(return_value=True)
        monkeypatch.setattr(orch2, "_append_execution_audit", audit_second)

        result = await orch2.execute_task(task.task_id)

        assert result.status is ExecutionStatus.COMPLETED
        final = await manager2.get_task(task.task_id)
        assert final is not None and final.status is TaskStatus.COMPLETED
        linked = ops2.get(claimed[0])
        assert linked.state is JobState.AWAITING_HUMAN
        assert linked.attempts == 1
        assert ops2.status().total == 1
        assert executions == [1]
        audit_second.assert_awaited_once()
        entry = audit_second.await_args.args[0]
        assert entry.evidence == {"job_id": linked.job_id, "report_id": linked.report_id}
        assert linked.job_id in result.output and linked.report_id in result.output
        with pytest.raises(ValueError, match="illegal task transition"):
            await manager2.update_status(task.task_id, TaskStatus.COMPLETED)
    finally:
        await orch2.stop()
        await store2.close()
        ops2.close()


@pytest.mark.asyncio
async def test_two_owners_reverse_completion_keeps_evidence_isolated(tmp_path, monkeypatch):
    """Two owners share one assigned agent; reverse completion must not mix results.

    The assigned agent id is identical for both tasks and is never proof of
    owner identity: each task's request key links exactly one job, and each
    terminal record carries only that job's report.
    """
    executions = []

    def run(*args, **kwargs):
        executions.append(1)
        return _pass_report()

    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=run)
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO},
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    await orch.start()
    try:
        agent = await orch.register_agent("blacksmith", "forge", ["forge"])
        owner_a = await orch._task_manager.create_task(
            title="Owner A docs",
            created_by="owner-a",
            input={"description": "Fix the A documentation typo", "agent_id": agent.id},
        )
        owner_b = await orch._task_manager.create_task(
            title="Owner B docs",
            created_by="owner-b",
            input={"description": "Fix the B documentation typo", "agent_id": agent.id},
        )
        audit = AsyncMock(return_value=True)
        monkeypatch.setattr(orch, "_append_execution_audit", audit)

        # Reverse completion order: B finishes first, A second.
        result_b = await orch.execute_task(owner_b.task_id)
        result_a = await orch.execute_task(owner_a.task_id)

        assert result_a.status is ExecutionStatus.COMPLETED
        assert result_b.status is ExecutionStatus.COMPLETED
        assert executions == [1, 1]
        assert audit.await_count == 2
        entries = {call.args[0].task: call.args[0] for call in audit.await_args_list}
        job_a, job_b = (
            ops.get(entries[owner_a.task_id].evidence["job_id"]),
            ops.get(entries[owner_b.task_id].evidence["job_id"]),
        )
        assert job_a.job_id != job_b.job_id
        assert job_a.title == owner_a.title and job_b.title == owner_b.title
        assert job_a.attempts == job_b.attempts == 1
        assert job_a.state is job_b.state is JobState.AWAITING_HUMAN
        assert entries[owner_a.task_id].evidence["report_id"] == job_a.report_id
        assert entries[owner_b.task_id].evidence["report_id"] == job_b.report_id
        assert job_a.job_id in result_a.output and job_a.report_id in result_a.output
        assert job_b.job_id not in result_a.output and job_b.report_id not in result_a.output
        assert job_b.job_id in result_b.output and job_b.report_id in result_b.output
        assert job_a.job_id not in result_b.output and job_a.report_id not in result_b.output
    finally:
        await orch.stop()
        ops.close()


@pytest.mark.asyncio
async def test_mismatched_linked_job_is_refused_without_report(tmp_path, monkeypatch):
    """A controller handing back another job's record is denied, never reported."""
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=lambda *a, **k: _pass_report())
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO},
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    await orch.start()
    try:
        task = await orch.submit_task("Update docs", "Fix documentation typo")
        foreign = ops.submit("Other job", "Unrelated task", FAKE_REPO)
        foreign = ops.dispatch_submitted(foreign.job_id)
        assert foreign.report_id
        monkeypatch.setattr(ops, "dispatch_submitted", lambda job_id: ops.get(foreign.job_id))
        audit = AsyncMock(return_value=True)
        monkeypatch.setattr(orch, "_append_execution_audit", audit)

        result = await orch._execute_forge(task)

        assert result.status is ExecutionStatus.FAILED
        assert result.error == "forge_job_mismatch"
        assert foreign.job_id not in result.output
        assert foreign.report_id not in result.output
        audit.assert_not_awaited()
        stored = await orch._task_manager.get_task(task.task_id)
        assert stored is not None and stored.status is TaskStatus.FAILED
        assert stored.error == "forge_job_mismatch"
    finally:
        await orch.stop()
        ops.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation",
    [
        {"created_by": "another-principal"},
        {"input": {"description": "Fix README typo", "contract_sha256": "a" * 64}},
    ],
    ids=["principal", "approved-revision"],
)
async def test_replay_rejects_changed_principal_or_approved_revision(
    tmp_path, monkeypatch, mutation
):
    """The request key binds the principal and approved revision, not just the task id."""
    db = str(tmp_path / "jobs.db")
    ops = BlacksmithOps(db)
    orch = AgencyOrchestrator(
        config={"forge_repo": FAKE_REPO},
        memory_db_path=str(tmp_path / "memory.db"),
        blacksmith_ops=ops,
    )
    await orch.start()
    try:
        task = await orch.submit_task("Update README", "Fix README typo")

        def interrupted(job_id):
            raise InterruptedError

        monkeypatch.setattr(ops, "dispatch_submitted", interrupted)
        with pytest.raises(InterruptedError):
            await orch._execute_forge(task)
        ops.close()
        ops = BlacksmithOps(db, runner=lambda *a, **k: _pass_report())
        orch._blacksmith_ops = ops

        result = await orch._execute_forge(task.model_copy(update=mutation))

        assert result.error == "forge_submission_rejected"
        assert ops.status().total == 1
    finally:
        ops.close()
        await orch.stop()


def test_stale_worker_verdict_cannot_overwrite_the_linked_job(tmp_path):
    """A late result from a superseded lease never replaces the accepted report.

    The Agency reads this one job for its task; fencing at the job is what
    keeps a zombie worker's report out of the task's terminal record.
    """
    started = threading.Event()
    finish = threading.Event()

    def second_runner(*args, **kwargs):
        started.set()
        assert finish.wait(timeout=10), "second controller was never released"
        return _pass_report()

    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=lambda *a, **k: _pass_report())
    second = BlacksmithOps(str(tmp_path / "jobs.db"), runner=second_runner)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        job = ops.submit("Update README", "Fix README typo", FAKE_REPO)
        before_claim = ops.get(job.job_id)
        future = pool.submit(second.dispatch_submitted, job.job_id)
        assert started.wait(timeout=10), "second controller never claimed the job"
        claimed = ops.get(job.job_id)
        assert claimed.state is JobState.DISPATCHED

        stale_report = _pass_report()
        stale = ops.record_verdict(
            job.job_id,
            stale_report,
            lease_gen=before_claim.lease_gen,
            attempt=before_claim.attempts,
            owner=before_claim.lease_owner,
        )

        assert stale is None
        after_stale = ops.get(job.job_id)
        assert after_stale.state is JobState.DISPATCHED
        assert after_stale.report_id == ""

        finish.set()
        accepted = future.result(timeout=10)

        stored = ops.get(job.job_id)
        assert stored.state is JobState.AWAITING_HUMAN
        assert stored.attempts == 1
        assert stored.report_id == accepted.report_id
        assert stored.report_id != stale_report.report_id
    finally:
        finish.set()
        pool.shutdown(wait=True)
        ops.close()
        second.close()

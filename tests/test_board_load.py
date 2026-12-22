from datetime import UTC, datetime, timedelta

import pytest

from scripts.board_load import first_response_delay, hold_slot, run


@pytest.mark.asyncio
async def test_overlap(tmp_path):
    report = await run(tmp_path, 3, 2, 6, 6)
    assert report["completed"] == report["peak"] == 6
    assert report["users"] == 3


@pytest.mark.asyncio
async def test_retry_while_sibling_waits(tmp_path, monkeypatch):
    import asyncio

    from agency.work_queue import WorkQueue

    original = WorkQueue.claim_next
    calls = 0

    def delayed(self, *, worker_id, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            return None
        return original(self, worker_id=worker_id, **kwargs)

    monkeypatch.setattr(WorkQueue, "claim_next", delayed)
    report = await asyncio.wait_for(run(tmp_path, 1, 2, 2, 2), timeout=15)
    assert report["peak"] == report["completed"] == 2


@pytest.mark.asyncio
async def test_throttle_once_while_sibling_waits(tmp_path, monkeypatch):
    import asyncio

    from agency.work_dispatch import Throttled
    from scripts import board_load

    real = board_load.Executor
    raised = set()

    def wrapping(agent_id, model, pool, reservation):
        async def wrapped(message, evidence):
            if agent_id.endswith("item0") and agent_id not in raised:
                raised.add(agent_id)
                raise Throttled()
            return await model(message, evidence)

        return real(agent_id, wrapped, pool, reservation)

    monkeypatch.setattr(board_load, "Executor", wrapping)
    report = await asyncio.wait_for(run(tmp_path, 1, 2, 2, 2), timeout=15)
    assert report["peak"] == report["completed"] == 2
    assert report["retries"] == 1
    assert report["provider_throttles"] == 1
    assert report["read_timeouts"] == 0
    assert report["failures"] == 0
    # The refused call waits out its backoff. A tight reclaim loop would burn the CPU.
    assert report["process_cpu_seconds"] < 1.5


def test_first_response_is_not_the_fastest_item():
    start = datetime(2026, 12, 21, tzinfo=UTC)
    submissions = {
        ("ada", "slow"): start,
        ("ada", "fast"): start + timedelta(seconds=1),
    }
    deliveries = [
        ("ada", "slow", start + timedelta(seconds=10)),
        ("ada", "fast", start + timedelta(seconds=4)),
    ]
    assert first_response_delay(submissions, deliveries) == {"ada": 4.0}


@pytest.mark.asyncio
async def test_barrier_timeout_releases_active_id(monkeypatch):
    import asyncio

    async def expire(awaitable, timeout):
        task = asyncio.ensure_future(awaitable)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        raise TimeoutError

    monkeypatch.setattr("scripts.board_load.asyncio.wait_for", expire)
    active = set()
    peak = set()
    ident = ("user", "item")
    with pytest.raises(TimeoutError):
        await hold_slot(active, ident, asyncio.Event(), 1, peak)
    assert ident not in active
    assert ident in peak


@pytest.mark.asyncio
async def test_read_timeout_is_not_provider_throttle(tmp_path, monkeypatch):
    from agency.butler.board_context import BoardReader
    from agency.work_queue import WorkQueue

    original = BoardReader.context
    seen = {"n": 0}

    async def flaky(self, scope, question, *, purpose, remaining=0.25):
        seen["n"] += 1
        if seen["n"] == 1:
            return "Board status unavailable."
        return await original(self, scope, question, purpose=purpose, remaining=remaining)

    monkeypatch.setattr(BoardReader, "context", flaky)
    requeue = WorkQueue.requeue_with_backoff

    def immediate(self, *, task_id, lease_owner, lease_gen, delay_seconds):
        return requeue(
            self,
            task_id=task_id,
            lease_owner=lease_owner,
            lease_gen=lease_gen,
            delay_seconds=0,
        )

    monkeypatch.setattr(WorkQueue, "requeue_with_backoff", immediate)
    report = await run(tmp_path, 1, 1, 1, 1)
    assert report["read_timeouts"] == 1
    assert report["provider_throttles"] == 0
    assert report["completed"] == 1
    assert report["retries"] == 1
    assert "first_response" in report["milliseconds_p50_p95_p99"]


@pytest.mark.asyncio
async def test_fault_throttle_is_retried_and_completes(tmp_path, monkeypatch):
    import asyncio

    from agency.work_queue import WorkQueue
    from scripts.board_load import Faults

    requeue = WorkQueue.requeue_with_backoff

    def immediate(self, *, task_id, lease_owner, lease_gen, delay_seconds):
        return requeue(
            self,
            task_id=task_id,
            lease_owner=lease_owner,
            lease_gen=lease_gen,
            delay_seconds=0,
        )

    monkeypatch.setattr(WorkQueue, "requeue_with_backoff", immediate)
    report = await asyncio.wait_for(
        run(tmp_path, 1, 2, 2, 1, faults=Faults(throttle_every=2)), timeout=20
    )
    assert report["completed"] == 2
    assert report["provider_throttles"] == 1
    assert report["retries"] == 1
    assert report["read_timeouts"] == 0
    assert report["terminal_outcomes"] == {
        "completed": 2,
        "blocked": 0,
        "uncertain": 0,
        "failed": 0,
    }


@pytest.mark.asyncio
async def test_fault_revocation_terminates_blocked_without_stranded_outbox(tmp_path):
    import asyncio

    from scripts.board_load import Faults

    report = await asyncio.wait_for(
        run(tmp_path, 2, 2, 4, 1, faults=Faults(revoke_after=1, revoke_user=0)),
        timeout=20,
    )
    outcomes = report["item_outcomes"]
    assert outcomes["user1/item0"] == outcomes["user1/item1"] == "completed"
    assert outcomes["user0/item0"] == outcomes["user0/item1"] == "blocked"
    assert report["terminal_outcomes"] == {
        "completed": 2,
        "blocked": 2,
        "uncertain": 0,
        "failed": 0,
    }
    assert report["outbox"] == {"rows": 4, "delivered": 4, "stranded": 0}
    assert report["foreign_markers"] == 0


@pytest.mark.asyncio
async def test_fault_restart_mid_run_delivers_each_item_once(tmp_path):
    import asyncio

    from scripts.board_load import Faults

    report = await asyncio.wait_for(
        run(tmp_path, 1, 2, 2, 1, faults=Faults(throttle_every=2, restart_after=1)),
        timeout=30,
    )
    assert report["restarts"] == 1
    assert report["completed"] == 2
    assert report["provider_throttles"] == 1
    assert report["outbox"] == {"rows": 2, "delivered": 2, "stranded": 0}


@pytest.mark.asyncio
async def test_fault_slow_users_visible_in_latency_without_blocking_others(tmp_path):
    import asyncio

    from scripts.board_load import Faults

    report = await asyncio.wait_for(
        run(tmp_path, 2, 1, 2, 2, faults=Faults(slow_users=(0,), slow_seconds=0.1)),
        timeout=20,
    )
    assert report["completed"] == 2
    slow = report["per_user_model_ms"]["user0"][0]
    fast = report["per_user_model_ms"]["user1"][0]
    assert slow >= 90
    assert fast < slow / 2

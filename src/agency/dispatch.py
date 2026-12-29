"""Task dispatcher — bounded concurrent execution of the pending task queue.

The :class:`TaskDispatcher` is the one consumer the kernel queue was missing:
it polls :meth:`TaskManager.take_next_pending` (atomic, even across processes
sharing a SQLite task store) and runs each claimed task through an injected
execute callable — ``AgencyOrchestrator.execute_task`` — with a bounded
worker pool. Tasks from different submitters therefore execute in parallel
instead of awaiting inline.

One execution authority: the dispatcher claims a task (PENDING -> RUNNING)
before anyone else can; waiters never execute, they await
:meth:`wait_task_result`-style completion via :meth:`TaskDispatcher.wait`.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Final

import structlog

from agency.kernel.tasks import Task, TaskManager, TaskStatus

log = structlog.get_logger(__name__)

DEFAULT_POLL_INTERVAL_S: Final = 0.25
DEFAULT_EVENT_TTL_S: Final = 300.0
DEFAULT_HEARTBEAT_INTERVAL_S: Final = 30.0
DEFAULT_WAIT_POLL_INTERVAL_S: Final = 1.0

_TERMINAL: Final[frozenset[TaskStatus]] = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.BLOCKED}
)

# The executor receives the *claimed* Task (RUNNING, lease stamped at
# claim) so its terminal writes can fence on the claim snapshot
# (``lease_owner``/``lease_gen``) instead of a fresh re-read.
ExecuteFn = Callable[[Task], Awaitable[object]]


class TaskDispatcher:
    """Runs pending tasks concurrently through an injected execute callable.

    While tasks are in flight the dispatcher renews their store leases
    (``heartbeat``) so lease-aware startup recovery on another process can
    tell live claimers from dead ones. ``wait`` resolves via local completion
    events first and falls back to polling the shared store, so a waiter
    observes tasks executed by a *different* process's dispatcher too.

    Usage::

        dispatcher = TaskDispatcher(task_manager, orchestrator.execute_task,
                                    max_concurrency=2)
        dispatcher.start()
        ...
        await dispatcher.stop()  # drains in-flight executions
    """

    def __init__(
        self,
        task_manager: TaskManager,
        execute: ExecuteFn,
        *,
        max_concurrency: int = 2,
        poll_interval: float = DEFAULT_POLL_INTERVAL_S,
        event_ttl: float = DEFAULT_EVENT_TTL_S,
        heartbeat_interval: float | None = None,
        wait_poll_interval: float = DEFAULT_WAIT_POLL_INTERVAL_S,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        self._task_manager = task_manager
        self._execute = execute
        self._max_concurrency = max_concurrency
        self._poll_interval = poll_interval
        self._event_ttl = event_ttl
        self._wait_poll_interval = wait_poll_interval
        self._heartbeat_interval = self._resolve_heartbeat_interval(heartbeat_interval)
        self._running = False
        self._stop_poll = asyncio.Event()
        self._claim_lock = asyncio.Lock()
        self._loop_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._in_flight: dict[str, asyncio.Task[None]] = {}
        # Completion events: created on dispatch, also registered by waiters
        # for tasks that have not been claimed yet. Pruned event_ttl seconds
        # after completion so long-running servers do not accumulate them.
        self._done_events: dict[str, asyncio.Event] = {}
        self._waiters: dict[str, int] = {}

    def _resolve_heartbeat_interval(self, requested: float | None) -> float:
        """Heartbeat cadence: explicit > store lease/3 > conservative default."""

        if requested is not None:
            return max(0.05, requested)
        store = getattr(self._task_manager, "store", None)
        lease_seconds = getattr(store, "lease_seconds", None)
        if isinstance(lease_seconds, int) and lease_seconds > 0:
            return max(0.05, lease_seconds / 3)
        return DEFAULT_HEARTBEAT_INTERVAL_S

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    @property
    def running(self) -> bool:
        return self._running

    @property
    def in_flight_count(self) -> int:
        return len(self._in_flight)

    def start(self) -> None:
        """Start the poll loop (idempotent)."""

        if self._running:
            return
        self._stop_poll.clear()
        self._running = True
        self._loop_task = asyncio.create_task(self._run_loop())
        # In-memory managers have no lease to renew; skip the loop entirely.
        if getattr(self._task_manager, "store", None) is not None:
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        log.info(
            "dispatcher.started",
            max_concurrency=self._max_concurrency,
            heartbeat_interval=self._heartbeat_interval,
        )

    async def stop(self, *, drain_timeout: float = 30.0) -> None:
        """Stop polling and drain in-flight executions (best effort)."""

        self._running = False
        loop_task = self._loop_task
        self._loop_task = None
        heartbeat_task = self._heartbeat_task
        self._heartbeat_task = None
        if loop_task is not None:
            # Let a claim finish. Cancelling while SQLite is starting its
            # transaction can strand both the claim and later heartbeats.
            self._stop_poll.set()
            await asyncio.gather(loop_task, return_exceptions=True)
        async with self._claim_lock:
            in_flight = list(self._in_flight.values())
        if in_flight:
            log.info("dispatcher.draining", count=len(in_flight))
            _, pending = await asyncio.wait(in_flight, timeout=drain_timeout)
            for task in pending:
                task.cancel()
                log.warning("dispatcher.drain_timeout", task=task.get_name())
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
        log.info("dispatcher.stopped")

    # ------------------------------------------------------------------ #
    # Queue consumption
    # ------------------------------------------------------------------ #

    async def _pause_poll(self) -> None:
        try:
            await asyncio.wait_for(self._stop_poll.wait(), self._poll_interval)
        except TimeoutError:
            pass

    async def _run_loop(self) -> None:
        """Poll the pending queue and dispatch claims up to max_concurrency."""

        loop = asyncio.get_running_loop()
        store = self._task_manager.store if os.getenv("AGENCY_TASKS_RECOVER") == "1" else None
        next_recovery = next_stop_check = 0.0
        while self._running:
            try:
                if self._in_flight and loop.time() >= next_stop_check:
                    next_stop_check = loop.time() + 0.5
                    shared = self._task_manager.store
                    if shared is not None:
                        for key in await shared.requested_stops():
                            if key in self._in_flight:
                                await self.cancel(key)
                if store is not None and loop.time() >= next_recovery:
                    # A restart can precede lease expiry. Revisit abandoned
                    # claims even when no further service restart occurs.
                    next_recovery = loop.time() + min(30.0, store.lease_seconds / 3)
                    await store.requeue_running(note="recovered expired lease", expired_only=True)
                if not self._running:
                    break
                if not await self._dispatch_next():
                    await self._pause_poll()
            except asyncio.CancelledError:
                raise
            except Exception:  # the loop must survive bad tasks
                log.exception("dispatcher.poll_failed")
                await self._pause_poll()

    async def _dispatch_next(self) -> bool:
        """Serialize capacity checks with queue claims, including local wakeups."""
        async with self._claim_lock:
            if not self._running or len(self._in_flight) >= self._max_concurrency:
                return False
            task = await self._task_manager.take_next_pending()
            if task is None:
                return False
            self._spawn(task)
            return True

    def _spawn(self, task: Task) -> None:
        """Claim bookkeeping + background execution for one claimed task."""

        done = self._done_events.get(task.task_id)
        if done is None:
            done = asyncio.Event()
            self._done_events[task.task_id] = done
        done.clear()

        async def runner() -> None:
            try:
                await self._execute(task)
            except asyncio.CancelledError:
                # Only the original runner has authority to finish its claim.
                # A fresh read could belong to another process after recovery.
                with suppress(KeyError, ValueError):
                    current = await self._task_manager.get_task(task.task_id)
                    if current is not None and current.status is TaskStatus.RUNNING:
                        await self._task_manager.update_status(
                            task.task_id,
                            TaskStatus.FAILED,
                            error="cancelled during execution",
                            expected_lease_owner=task.lease_owner,
                            expected_lease_gen=task.lease_gen,
                        )
                raise
            except Exception:  # execute_fn owns task status
                log.exception("dispatcher.execute_failed", task_id=task.task_id)
            finally:
                if self._in_flight.get(task.task_id) is asyncio.current_task():
                    self._in_flight.pop(task.task_id, None)
                    done.set()
                loop = asyncio.get_running_loop()
                loop.call_later(self._event_ttl, self._prune_event, task.task_id)

        self._in_flight[task.task_id] = asyncio.create_task(runner())
        log.info(
            "dispatcher.dispatched",
            task_id=task.task_id,
            priority=task.priority,
            in_flight=len(self._in_flight),
        )

    # ------------------------------------------------------------------ #
    # Cancellation
    # ------------------------------------------------------------------ #

    async def cancel(
        self,
        task_id: str,
        *,
        reason: str = "cancelled by owner",
        remote_known: bool = True,
    ) -> Task | None:
        """Cancel one task without draining unrelated work.

        Representation: ``TaskStatus`` has no CANCELLED and the transition
        table has no cancel edge, so a cancelled task becomes terminal
        ``FAILED`` with a ``cancelled`` reason in ``error`` - the smallest
        shape every existing reader handles. A terminal row is immutable, so a
        late worker result cannot resurrect it; the cancel write itself is
        fenced on the claim snapshot (``lease_owner``/``lease_gen``), so a
        reclaimed zombie can never cancel the live attempt.

        A queued task is terminalized before it can be claimed. An active task
        owned by this process is terminalized from its claim snapshot first
        and then has its runner cancelled, so a worker waking from cancellation
        observes a terminal row and its late result is refused. A task owned by
        another process is left untouched unless ``remote_known=False`` (a
        delegated job whose remote status cannot be read): then it is
        terminalized from its stored snapshot and surfaced with an explicit
        uncertain reason - never a false success. Returns the cancelled
        ``Task`` on success (truthy for existing boolean callers), or ``None``
        when the task is unknown, already terminal, or was not stopped.
        """
        task = await self._task_manager.get_task(task_id)
        if task is None or task.status in _TERMINAL:
            return None
        if not remote_known:
            reason_text = str(reason).strip()[:200] or "cancelled by owner"
            error = (
                f"cancelled_uncertain: {reason_text}; remote execution status unknown"
                " - investigate before retrying"
            )
            try:
                final = await self._task_manager.update_status(
                    task_id,
                    TaskStatus.FAILED,
                    error=error,
                    expected_lease_owner=task.lease_owner,
                    expected_lease_gen=task.lease_gen,
                )
            except (KeyError, ValueError):
                stored = await self._task_manager.get_task(task_id)
                if stored is not None and stored.status is TaskStatus.FAILED:
                    final = stored
                else:
                    return None
            runner = self._in_flight.get(task_id)
            if runner is not None and not runner.done():
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            self._prune_event(task_id)
            log.info(
                "dispatcher.cancelled",
                task_id=task_id,
                remote_known=False,
                status=final.status.value,
            )
            return final
        if task.status is TaskStatus.PENDING:
            try:
                final = await self._task_manager.update_status(
                    task_id, TaskStatus.FAILED, error="cancelled before execution"
                )
            except (KeyError, ValueError):
                return None  # Another consumer won the claim.
            return (
                final
                if final.status is TaskStatus.FAILED and final.error == "cancelled before execution"
                else None
            )

        runner = self._in_flight.get(task_id)
        if runner is None or runner is asyncio.current_task() or runner.done():
            return None
        # Terminalize first from the claim snapshot: a worker waking from
        # cancellation must find an immutable terminal row so its late result
        # is refused instead of winning the race.
        try:
            final = await self._task_manager.update_status(
                task_id,
                TaskStatus.FAILED,
                error="cancelled during execution",
                expected_lease_owner=task.lease_owner,
                expected_lease_gen=task.lease_gen,
            )
        except (KeyError, ValueError):
            return None
        # Give a newly scheduled runner a chance to enter its cleanup block.
        await asyncio.sleep(0)
        if runner.done() or runner.cancelling() or not runner.cancel():
            return final if final.status is TaskStatus.FAILED else None
        await asyncio.gather(runner, return_exceptions=True)
        if not runner.cancelled():
            return None
        observed = await self._task_manager.get_task(task_id)
        if observed is None or observed.lease_gen != task.lease_gen:
            return None
        if observed.status is TaskStatus.FAILED and observed.error == "cancelled during execution":
            return observed
        return None

    # ------------------------------------------------------------------ #
    # Lease renewal
    # ------------------------------------------------------------------ #

    async def _heartbeat_loop(self) -> None:
        """Renew store leases for in-flight tasks so recovery sees us alive."""

        while self._running or self._in_flight:
            await asyncio.sleep(self._heartbeat_interval)
            task_ids = list(self._in_flight)
            if not task_ids:
                continue
            try:
                await self._task_manager.heartbeat_many(task_ids)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a heartbeat failure must not kill the loop
                log.warning("dispatcher.heartbeat_failed", task_ids=len(task_ids))

    # ------------------------------------------------------------------ #
    # Waiting for results
    # ------------------------------------------------------------------ #

    async def wait(self, task_id: str, *, timeout: float | None = None) -> Task:
        """Wait until ``task_id`` completes and return its final state.

        Safe to call before the task is claimed: the completion event is
        registered immediately and resolved by whichever dispatcher run
        executes the task — the returned state is whatever ``execute_fn``
        left behind (terminal or still RUNNING; execute_fn owns status).

        Completion events are process-local, so the shared store is also
        re-polled each slice: a task executed by *another* process's
        dispatcher (same SQLite file) resolves here once it turns terminal.
        Raises ``TimeoutError`` on timeout and ``KeyError`` when the task
        never exists.
        """

        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        self._waiters[task_id] = self._waiters.get(task_id, 0) + 1
        try:
            while True:
                task = await self._task_manager.get_task(task_id)
                if task is not None and task.status in _TERMINAL:
                    return task
                store = self._task_manager.store
                if (
                    task is not None
                    and task.status is TaskStatus.PENDING
                    and store is not None
                    and task.lease_owner == store.owner_id
                ):
                    # A local reservation cannot be picked up by another worker.
                    # Wake this dispatcher immediately, retaining priority order.
                    await asyncio.shield(self._dispatch_next())
                done = self._done_events.get(task_id)
                if done is None:
                    done = asyncio.Event()
                    self._done_events[task_id] = done
                elif done.is_set():
                    # A run of THIS process's dispatcher finished; its status is
                    # authoritative for the local wait contract (may be RUNNING).
                    if task is None:
                        raise KeyError(f"unknown task {task_id!r}")
                    return task
                slice_s = self._wait_poll_interval
                if deadline is not None:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise TimeoutError(f"task {task_id!r} did not finish in time")
                    slice_s = min(slice_s, remaining)
                try:
                    await asyncio.wait_for(done.wait(), slice_s)
                except TimeoutError:  # asyncio.TimeoutError aliases TimeoutError
                    continue
        finally:
            remaining_waiters = self._waiters.get(task_id, 0) - 1
            if remaining_waiters > 0:
                self._waiters[task_id] = remaining_waiters
            else:
                self._waiters.pop(task_id, None)
                self._prune_event(task_id)

    def _prune_event(self, task_id: str) -> None:
        """Drop a completion event once no waiter/in-flight task needs it."""

        event = self._done_events.get(task_id)
        if event is None or task_id in self._in_flight:
            return
        if self._waiters.get(task_id, 0) > 0:
            return
        self._done_events.pop(task_id, None)

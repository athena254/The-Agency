"""Bounded async worker pool for Agency factory tasks.

Composes the existing atomic-claim ``TaskDispatcher`` with explicit worker and
pending-task ceilings, so a burst of requests cannot spawn unbounded work. An
optional file-scope lock serializes tasks that declare the same path, and an
optional ``WorktreePool``/``EvidenceStore`` gives each candidate its own
checkout and evidence ID - none of those is reimplemented here.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from agency.dispatch import TaskDispatcher
from agency.forge.evidence import EvidenceReport, EvidenceStore
from agency.forge.worktree_pool import SlotReport, WorktreePool
from agency.kernel.tasks import Task, TaskManager, TaskStatus

MAX_WORKERS = 64
DEFAULT_WORKERS = 8
DEFAULT_MAX_PENDING = 1000


class FactoryQueueFull(Exception):
    """Raised when the pending-task ceiling is reached."""


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return max(low, min(high, value))


def _normalize_path(raw: str) -> str:
    path = str(raw).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.strip("/")


class _PathScopes:
    """Async mutual exclusion keyed by normalized file path.

    A holder always owns a dispatcher slot, so waiting is never circular
    (nothing waits for work that has no slot). Paths are acquired in sorted
    order, which removes lock-order deadlocks between multi-path tasks.
    Locks are reference-counted and dropped when the last user leaves.
    """

    def __init__(self) -> None:
        self._entries: dict[str, tuple[asyncio.Lock, int]] = {}

    def _claim(self, key: str) -> asyncio.Lock:
        lock, count = self._entries.get(key, (asyncio.Lock(), 0))
        self._entries[key] = (lock, count + 1)
        return lock

    def _drop(self, key: str) -> None:
        lock, count = self._entries[key]
        if count <= 1:
            self._entries.pop(key, None)
        else:
            self._entries[key] = (lock, count - 1)

    @asynccontextmanager
    async def hold(self, paths: Sequence[str]) -> AsyncIterator[None]:
        keys = sorted({normalized for raw in paths if (normalized := _normalize_path(raw))})
        acquired: list[str] = []
        try:
            for key in keys:
                lock = self._claim(key)
                try:
                    await lock.acquire()
                except BaseException:
                    self._drop(key)
                    raise
                acquired.append(key)
            yield
        finally:
            for key in reversed(acquired):
                self._entries[key][0].release()
                self._drop(key)


class FactoryWorkerPool:
    """Owns a dispatcher with bounded workers and bounded pending depth."""

    def __init__(
        self,
        task_manager: TaskManager,
        execute: Callable[[Task], Awaitable[object]],
        *,
        max_workers: int | None = None,
        max_pending: int | None = None,
        poll_interval: float = 0.1,
        scope_of: Callable[[Task], Sequence[str]] | None = None,
        worktree_pool: WorktreePool | None = None,
        evidence_store: EvidenceStore | None = None,
    ) -> None:
        workers = (
            max_workers
            if max_workers is not None
            else _env_int("AGENCY_FORGE_MAX_WORKERS", DEFAULT_WORKERS, 1, MAX_WORKERS)
        )
        if not 1 <= workers <= MAX_WORKERS:
            raise ValueError(f"max_workers must be 1..{MAX_WORKERS}")
        pending = (
            max_pending
            if max_pending is not None
            else _env_int("AGENCY_FORGE_MAX_PENDING", DEFAULT_MAX_PENDING, 1, 100_000)
        )
        if pending < 1:
            raise ValueError("max_pending must be >= 1")
        self.max_workers = workers
        self.max_pending = pending
        self._manager = task_manager
        self._execute = execute
        self._scope_of = scope_of
        self._scopes = _PathScopes() if scope_of is not None else None
        # In-process serialization of the count-then-create check; the store is
        # still the cross-process authority.
        self._submit_lock = asyncio.Lock()
        self._worktree_pool = worktree_pool
        self._evidence_store = evidence_store
        self._dispatcher = TaskDispatcher(
            task_manager,
            self._scoped_execute(execute) if scope_of is not None else execute,
            max_concurrency=workers,
            poll_interval=poll_interval,
        )

    def _scoped_execute(
        self, execute: Callable[[Task], Awaitable[object]]
    ) -> Callable[[Task], Awaitable[object]]:
        async def scoped(task: Task) -> object:
            assert self._scopes is not None and self._scope_of is not None
            async with self._scopes.hold(self._scope_of(task)):
                return await execute(task)

        return scoped

    @property
    def running(self) -> bool:
        return self._dispatcher.running

    @property
    def in_flight_count(self) -> int:
        return self._dispatcher.in_flight_count

    def start(self) -> None:
        self._dispatcher.start()

    async def stop(self, *, drain_timeout: float = 30.0) -> None:
        await self._dispatcher.stop(drain_timeout=drain_timeout)

    async def pending_count(self) -> int:
        tasks = await self._manager.list_tasks(status=TaskStatus.PENDING)
        return len(tasks)

    async def submit(
        self, *, created_by: str, title: str = "", input: dict[str, Any] | None = None
    ) -> Task:
        async with self._submit_lock:
            if await self.pending_count() >= self.max_pending:
                raise FactoryQueueFull(f"pending ceiling reached: {self.max_pending}")
            return await self._manager.create_task(created_by=created_by, title=title, input=input)

    async def wait(self, task_id: str, *, timeout: float | None = None) -> Task:
        return await self._dispatcher.wait(task_id, timeout=timeout)

    # ------------------------------------------------------------------ #
    # Candidate workspaces: reuse WorktreePool and EvidenceStore
    # ------------------------------------------------------------------ #

    def open_candidate(self, task_id: str, changed_paths: Sequence[str] = ()) -> SlotReport:
        """Acquire this candidate's own checkout (WorktreePool path rule)."""
        if self._worktree_pool is None:
            raise RuntimeError("no worktree pool configured")
        return self._worktree_pool.acquire(task_id, changed_paths=tuple(changed_paths))

    def close_candidate(self, task_id: str) -> bool:
        if self._worktree_pool is None:
            raise RuntimeError("no worktree pool configured")
        return self._worktree_pool.release(task_id)

    def record_candidate_evidence(self, task_id: str, root: str, *, gate: str = "PASS") -> str:
        """Save this candidate's evidence and return its distinct report ID."""
        if self._evidence_store is None:
            raise RuntimeError("no evidence store configured")
        report = EvidenceReport(
            report_id=f"candidate-{task_id[:40]}-{uuid4().hex[:8]}",
            created_at=datetime.now(UTC),
            root=str(root),
            gate="PASS" if gate == "PASS" else "FAIL",
        )
        return self._evidence_store.save(report)

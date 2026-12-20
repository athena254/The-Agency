"""Periodic, bounded recovery sweep for abandoned bridge claim leases.

A bridge turn claims one gateway request under a lease; the lease is the only
evidence of a live owner once the process that held it is gone. Until now the
shared ledger was swept only as a side effect of a running channel consumer
(``ChannelJobConsumer.run_once``) or by replaying the same request, so a
bridge process with no channel consumer left a crashed claim ``running``
forever (``gaps.md``: recovery of a crashed bridge claim).

:class:`LeaseRecoverySweeper` is the smallest fix: a supervised asyncio task
in the bridge/Butler process that calls the store's existing
:meth:`~agency.gateway.contract.GatewayStore.recover_expired_requests` every
bounded interval. It is never a second recovery mechanism - the store's
conditional update decides exactly once - and it never steals a live lease:
only rows whose deadline has already passed are selected.
"""

from __future__ import annotations

import asyncio

import structlog

from agency.gateway.contract import GatewayStore

__all__ = ["LeaseRecoverySweeper"]

log = structlog.get_logger(__name__)


class LeaseRecoverySweeper:
    """One bounded recovery sweep per interval, owned by the process lifespan.

    ``start()`` launches the task; ``stop()`` cancels and awaits it, so no
    orphan survives shutdown. ``sweep_once()`` is the deterministic entry
    tests drive and returns the request IDs this call actually recovered.
    """

    def __init__(
        self,
        store: GatewayStore,
        *,
        interval: float = 30.0,
        batch: int = 20,
    ) -> None:
        if not isinstance(store, GatewayStore):
            raise TypeError("store must be a GatewayStore")
        if interval <= 0:
            raise ValueError("interval must be positive")
        if type(batch) is not int or not 1 <= batch <= 100:
            raise ValueError("batch out of range")
        self._store = store
        self._interval = interval
        self._batch = batch
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Launch the supervised sweep loop (idempotent)."""
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run_loop(), name="lease-recovery-sweeper")

    async def stop(self) -> None:
        """Cancel the loop and await it: no pending task survives shutdown."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def sweep_once(self) -> list[str]:
        """Recover at most ``batch`` expired claims; live leases are untouched."""
        return self._store.recover_expired_requests(limit=self._batch)

    async def _run_loop(self) -> None:
        while True:
            try:
                self.sweep_once()
            except Exception:  # a failed sweep must never kill the timer.
                log.exception("lease_recovery.sweep_failed")
            await asyncio.sleep(self._interval)

"""IDE session surface: durable sessions, scoped API, and adapter seams.

Submodules are imported explicitly by their consumers:

* :mod:`agency.ide.store` -- SQLite session/turn/event persistence with
  generation fencing and a bounded event log.
* :mod:`agency.ide.service` -- scoped, idempotent session orchestration and
  the worker/worktree seams.
* :mod:`agency.ide.adapters` -- provider-conversation and terminal
  process-state seams over a generation-bound bounded output sink.
* :mod:`agency.ide.api` -- the owner-only ``/api/pilot/ide`` router.
"""

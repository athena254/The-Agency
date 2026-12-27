"""Supervised consumer for the private channel inbox.

One consumer owns one inbox row at a time and runs it once through the
Butler dispatcher - never as a fire-and-forget HTTP background task:

    admitted (queued) -> claimed -> submitting -> submitted
                      -> completed | failed | uncertain | cancelled

* The claim is one atomic conditional update (``admitted`` -> ``claimed``)
  that also refuses a row whose request carries cancellation intent, so a
  cancel that lands first always wins and two consumers never take the same
  row.
* Before dispatch the resolved route is rechecked (installation, sender,
  original conversation) and the specialist must be in the profile's
  allowed list; both are enforced again by the Butler turn.
* The inbox row is durably marked ``submitting`` before the turn can submit.
  A restart looks the task up by its stable request key and never submits
  twice; a submission that cannot be reconciled is parked ``uncertain`` for
  operator review.
* The final request state and the pending delivery event commit in one
  transaction. Sending is an adapter concern: a failed send never re-runs
  the work.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from agency.butler.service import ButlerTurn, ChannelTurnScope
from agency.gateway.channel_ingress import recheck_channel_scope
from agency.gateway.contract import (
    AuthorizationError,
    EventKind,
    GatewayStore,
    RequestRecord,
)

__all__ = ["ChannelJobConsumer"]

log = structlog.get_logger(__name__)

# Inbox job states. ``admitted`` is the intake (queued) state; the request
# row carries the coarse lifecycle (admitted -> running -> terminal).
QUEUED = "admitted"
CLAIMED = "claimed"
SUBMITTING = "submitting"
SUBMITTED = "submitted"
FINAL_STATES = frozenset({"completed", "failed", "uncertain", "cancelled"})
_MAX_EVENT_TEXT = 2000


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _is_terminal(task: Any) -> bool:
    status = getattr(task, "status", None)
    return str(getattr(status, "value", status)) in {"completed", "failed", "blocked"}


class ChannelJobConsumer:
    """Runs one supervised consumer over the channel inbox.

    ``start()`` launches the loop task; ``run_once()`` processes at most one
    row and is the deterministic entry tests drive. ``butler`` is a
    :class:`~agency.butler.service.ButlerService` (or a compatible double
    exposing ``handle_message_turn`` and an ``orchestrator``).
    """

    def __init__(
        self,
        store: GatewayStore,
        butler: Any,
        *,
        poll_interval: float = 0.5,
        claim_lease_s: float = 120.0,
        resume_timeout_s: float = 30.0,
    ) -> None:
        if not isinstance(store, GatewayStore):
            raise TypeError("store must be a GatewayStore")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        if claim_lease_s < 0:
            raise ValueError("claim_lease_s must be non-negative")
        self._store = store
        self._butler = butler
        self._poll_interval = poll_interval
        self._claim_lease_s = claim_lease_s
        self._resume_timeout_s = resume_timeout_s
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ #
    # Supervised lifecycle
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        """Launch the supervised consumer loop (idempotent)."""
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run_loop(), name="channel-job-consumer")

    async def stop(self) -> None:
        """Stop the loop; an in-flight job is interrupted, never re-submitted."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _run_loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("channel_jobs.cycle_failed")
            await asyncio.sleep(self._poll_interval)

    # ------------------------------------------------------------------ #
    # One job
    # ------------------------------------------------------------------ #

    async def run_once(self) -> bool:
        """Claim and process at most one inbox row; True when one ran."""
        # Bounded crash recovery for the shared ledger before claiming: a row
        # whose claimer died is finalized (audited uncertain), never re-run.
        self._store.recover_expired_requests()
        self._finalize_pre_cancelled()
        if await self._reconcile_one():
            return True
        request_id = self._claim_next()
        if request_id is None:
            return False
        await self._process(request_id)
        return True

    def _finalize_pre_cancelled(self) -> None:
        """Close rows cancelled before any dispatch: no worker ever started."""
        placeholders = ", ".join("?" for _ in FINAL_STATES)
        rows = self._store.connection.execute(
            "SELECT i.request_id FROM channel_inbox i"
            " JOIN gateway_requests r ON r.request_id = i.request_id"
            " WHERE r.cancel_requested = 1 AND i.state IN (?, ?)"
            f" AND r.state NOT IN ({placeholders})",
            (QUEUED, CLAIMED, *FINAL_STATES),
        ).fetchall()
        for row in rows:
            self._finalize(
                str(row["request_id"]),
                request_state="cancelled",
                inbox_state="cancelled",
                kind=EventKind.PROGRESS,
                text="Cancelled before dispatch.",
            )

    def _claim_next(self) -> str | None:
        """Atomically claim the oldest queued (or lease-expired) row.

        The compare-and-set is on the observed ``(state, updated_at)``, so two
        consumers over separate connections cannot both win: the loser's
        update matches zero rows.
        """
        cutoff = (datetime.now(UTC) - timedelta(seconds=self._claim_lease_s)).isoformat()
        now = _now()
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT i.request_id, i.state, i.updated_at FROM channel_inbox i"
                " JOIN gateway_requests r ON r.request_id = i.request_id"
                " WHERE (i.state = ? OR (i.state = ? AND i.updated_at < ?))"
                " AND r.cancel_requested = 0"
                " AND r.state NOT IN ('completed', 'failed', 'uncertain', 'cancelled')"
                " ORDER BY i.created_at, i.request_id LIMIT 1",
                (QUEUED, CLAIMED, cutoff),
            ).fetchone()
            if row is None:
                return None
            cursor = conn.execute(
                "UPDATE channel_inbox SET state = ?, updated_at = ?"
                " WHERE request_id = ? AND state = ? AND updated_at = ?",
                (CLAIMED, now, row["request_id"], row["state"], row["updated_at"]),
            )
            return str(row["request_id"]) if cursor.rowcount == 1 else None

    async def _reconcile_one(self) -> bool:
        """Resume at most one orphaned possible-submission (lease expired).

        A row in ``submitting``/``submitted`` past its lease has no live owner.
        The task is looked up by its stable key: found -> adopt it exactly;
        missing or ambiguous -> park ``uncertain``. The dispatcher is never
        asked to submit again.
        """
        cutoff = (datetime.now(UTC) - timedelta(seconds=self._claim_lease_s)).isoformat()
        placeholders = ", ".join("?" for _ in FINAL_STATES)
        row = self._store.connection.execute(
            "SELECT i.request_id FROM channel_inbox i"
            " JOIN gateway_requests r ON r.request_id = i.request_id"
            " WHERE i.state IN (?, ?) AND i.updated_at < ?"
            f" AND r.state NOT IN ({placeholders})"
            " ORDER BY i.created_at, i.request_id LIMIT 1",
            (SUBMITTING, SUBMITTED, cutoff, *FINAL_STATES),
        ).fetchone()
        if row is None:
            return False
        return await self._resume(str(row["request_id"]))

    async def _resume(self, request_id: str) -> bool:
        record = self._store.get_request(request_id)
        if record is None:
            return False
        try:
            task = await self._lookup_task(request_id, record.task_id)
        except ValueError:
            task = None  # more than one task for one key: never guess
        if task is None:
            self._finalize(
                request_id,
                request_state="uncertain",
                inbox_state="uncertain",
                kind=EventKind.UNCERTAIN,
                text="Submission outcome could not be reconciled; operator review required.",
            )
            return True
        self._record_submission(request_id, task.task_id)
        if not _is_terminal(task):
            wait = getattr(getattr(self._butler, "orchestrator", None), "wait_task_result", None)
            if not callable(wait):
                return False
            try:
                task = await wait(task.task_id, timeout=self._resume_timeout_s)
            except (TimeoutError, RuntimeError, KeyError):
                return False
        self._finish_from_task(request_id, task)
        return True

    async def _lookup_task(self, request_id: str, task_id: str | None) -> Any | None:
        """Find the dispatched task by stored id, else by the stable key.

        The key is the request id carried in the submitted task context, so a
        restart can never submit the same channel request twice. Two tasks
        matching one key is ambiguous and raises instead of picking one.
        """
        manager = self._task_manager()
        if manager is None:
            return None
        if task_id:
            return await manager.get_task(task_id)
        matches = [
            task
            for task in await manager.list_tasks()
            if isinstance(task.input, dict)
            and isinstance(task.input.get("context"), dict)
            and task.input["context"].get("request_id") == request_id
        ]
        if len(matches) > 1:
            raise ValueError("ambiguous channel task key")
        return matches[0] if matches else None

    def _task_manager(self) -> Any | None:
        return getattr(getattr(self._butler, "orchestrator", None), "_task_manager", None)

    async def _task_is_live(self, task_id: str) -> bool:
        manager = self._task_manager()
        if manager is None:
            return False
        task = await manager.get_task(task_id)
        return task is not None and not _is_terminal(task)

    def _finish_from_task(self, request_id: str, task: Any) -> None:
        """Record a terminal task outcome, suppressing a cancelled result."""
        text = ""
        if isinstance(task.output, dict):
            text = str(task.output.get("summary") or task.output.get("partial_answer") or "")
        completed = task.status.value == "completed"
        if self._cancel_requested(request_id):
            if completed:
                # The worker finished before the cancel took effect: keep the
                # truthful state but never deliver the result.
                self._finalize(
                    request_id,
                    request_state="completed",
                    inbox_state="completed",
                    kind=EventKind.PROGRESS,
                    text="Result suppressed after cancellation request.",
                    task_id=task.task_id,
                )
            else:
                self._finalize(
                    request_id,
                    request_state="cancelled",
                    inbox_state="cancelled",
                    kind=EventKind.PROGRESS,
                    text="Cancellation confirmed by the worker.",
                    task_id=task.task_id,
                )
            return
        if completed:
            self._finalize(
                request_id,
                request_state="completed",
                inbox_state="completed",
                kind=EventKind.RESULT,
                text=text or "Channel job finished.",
                task_id=task.task_id,
            )
            return
        self._finalize(
            request_id,
            request_state="failed",
            inbox_state="failed",
            kind=EventKind.BLOCKED,
            text=text or f"Channel job ended {task.status.value}.",
            task_id=task.task_id,
        )

    async def _process(self, request_id: str) -> None:
        record = self._store.get_request(request_id)
        inbox = self._inbox(request_id)
        if record is None or inbox is None:
            return
        try:
            allowed, tone = self._recheck(record)
        except AuthorizationError:
            self._finalize(
                request_id,
                request_state="failed",
                inbox_state="failed",
                kind=EventKind.BLOCKED,
                text="Channel access is no longer authorized.",
            )
            return
        self._mark_submitting(request_id)
        scope = ChannelTurnScope(
            allowed_domains=allowed,
            tone=tone,
            cancel_check=lambda: self._cancel_requested(request_id),
            on_submitted=lambda task_id: self._record_submission(request_id, task_id),
        )
        try:
            turn = await self._butler.handle_message_turn(
                str(inbox["task_text"]),
                record.owner_id,
                {
                    "thread_id": record.thread_id,
                    "request_id": request_id,
                    "platform": record.platform,
                    "destination_id": record.destination,
                },
                commands_enabled=False,
                channel_scope=scope,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a possible submission is never retried blindly.
            log.warning("channel_jobs.turn_failed", request_id=request_id)
            await self._park_after_failure(request_id)
            return
        await self._settle(request_id, turn)

    async def _park_after_failure(self, request_id: str) -> None:
        """Close a raised turn honestly: failed only when no task can exist."""
        manager = self._task_manager()
        if manager is None:
            state = "uncertain"
        else:
            try:
                existing = await self._lookup_task(request_id, None)
            except ValueError:
                existing = "ambiguous"
            state = "failed" if existing is None else "uncertain"
        self._finalize(
            request_id,
            request_state=state,
            inbox_state=state,
            kind=EventKind.UNCERTAIN if state == "uncertain" else EventKind.BLOCKED,
            text=(
                "Channel execution outcome is uncertain; operator review required."
                if state == "uncertain"
                else "Channel execution failed before dispatch."
            ),
        )

    async def _settle(self, request_id: str, turn: ButlerTurn) -> None:
        if turn.status == "unavailable":
            self._finalize(
                request_id,
                request_state="failed",
                inbox_state="failed",
                kind=EventKind.BLOCKED,
                text="Channel execution is unavailable.",
            )
            return
        if turn.status == "cancelled":
            # Cancellation was confirmed either before submission or by the worker.
            self._finalize(
                request_id,
                request_state="cancelled",
                inbox_state="cancelled",
                kind=EventKind.PROGRESS,
                text=(
                    "Cancellation confirmed by the worker."
                    if turn.task_id
                    else "Cancelled before task submission."
                ),
                task_id=turn.task_id,
            )
            return
        if turn.status == "completed" and self._cancel_requested(request_id):
            # The worker finished before the cancel took effect: keep the
            # truthful state but never deliver the result.
            self._finalize(
                request_id,
                request_state="completed",
                inbox_state="completed",
                kind=EventKind.PROGRESS,
                text="Result suppressed after cancellation request.",
                task_id=turn.task_id,
            )
            return
        if turn.status == "completed":
            if not await self._verified_result(request_id, turn):
                # A result names its task and the agent that ran it; anything
                # else is not this request's evidence and is never delivered.
                self._finalize(
                    request_id,
                    request_state="uncertain",
                    inbox_state="uncertain",
                    kind=EventKind.UNCERTAIN,
                    text="The result could not be attributed to the assigned agent and task.",
                    task_id=turn.task_id,
                )
                return
            self._finalize(
                request_id,
                request_state="completed",
                inbox_state="completed",
                kind=EventKind.RESULT,
                text=turn.text,
                task_id=turn.task_id,
            )
            return
        if turn.status == "queued" or (
            turn.status == "failed" and turn.task_id and await self._task_is_live(turn.task_id)
        ):
            # Submitted but not (yet) resolved: it may still run, so this is
            # uncertain - never a claimed failure and never a retry.
            self._finalize(
                request_id,
                request_state="uncertain",
                inbox_state="uncertain",
                kind=EventKind.UNCERTAIN,
                text="Channel work is unresolved; operator review required.",
                task_id=turn.task_id,
            )
            return
        state = "uncertain" if turn.status == "timeout" else "failed"
        self._finalize(
            request_id,
            request_state=state,
            inbox_state=state,
            kind=EventKind.UNCERTAIN if state == "uncertain" else EventKind.BLOCKED,
            text=turn.text,
            task_id=turn.task_id,
        )

    async def _verified_result(self, request_id: str, turn: ButlerTurn) -> bool:
        """Accept a result only from the assigned agent and this request's task."""
        if turn.task_id is None or turn.agent is None:
            return False
        manager = self._task_manager()
        if manager is None:
            return False
        task = await manager.get_task(turn.task_id)
        if task is None or task.created_by != turn.agent.id:
            return False
        context = task.input.get("context") if isinstance(task.input, dict) else None
        return isinstance(context, dict) and context.get("request_id") == request_id

    # ------------------------------------------------------------------ #
    # Ledger helpers
    # ------------------------------------------------------------------ #

    def _inbox(self, request_id: str) -> Any:
        return self._store.connection.execute(
            "SELECT * FROM channel_inbox WHERE request_id = ?", (request_id,)
        ).fetchone()

    def _recheck(self, record: RequestRecord) -> tuple[frozenset[str], str | None]:
        """Re-resolve the route now; read the profile's allowed specialists and tone."""
        inbox = self._inbox(record.request_id)
        if inbox is None:
            raise AuthorizationError("not_found")
        conn = self._store.connection
        route = conn.execute(
            "SELECT org FROM channel_routes WHERE route_key = ?", (inbox["route_key"],)
        ).fetchone()
        if route is None:
            raise AuthorizationError("not_found")
        recheck_channel_scope(
            self._store,
            record,
            org=str(route["org"]),
            provider=record.platform,
            installation=record.installation_id,
            owner_id=record.owner_id,
        )
        profile = conn.execute(
            "SELECT p.agents_json, p.tone FROM channel_routes r JOIN channel_profiles p"
            " ON p.org = r.org AND p.id = r.profile_id AND p.version = r.version"
            " WHERE r.route_key = ?",
            (inbox["route_key"],),
        ).fetchone()
        if profile is None:
            raise AuthorizationError("thread_not_allowed")
        allowed = frozenset(
            str(agent).strip().lower()
            for agent in json.loads(profile["agents_json"])
            if str(agent).strip()
        )
        if not allowed:
            raise AuthorizationError("thread_not_allowed")
        stored_tone = profile["tone"]
        # Presentation only: an unknown stored value degrades to no style, and
        # the orchestrator maps the preset through its closed table anyway.
        tone = stored_tone if isinstance(stored_tone, str) else None
        return allowed, tone

    def _cancel_requested(self, request_id: str) -> bool:
        record = self._store.get_request(request_id)
        return bool(record is not None and record.cancel_requested)

    def _mark_submitting(self, request_id: str) -> None:
        """Durable marker written before the turn can reach the dispatcher."""
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE channel_inbox SET state = ?, updated_at = ?"
                " WHERE request_id = ? AND state = ?",
                (SUBMITTING, _now(), request_id, CLAIMED),
            )

    def _record_submission(self, request_id: str, task_id: str) -> None:
        """Persist the dispatched task id; a restart resumes exactly this task."""
        placeholders = ", ".join("?" for _ in FINAL_STATES)
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE channel_inbox SET state = ?, updated_at = ?"
                " WHERE request_id = ? AND state = ?",
                (SUBMITTED, _now(), request_id, SUBMITTING),
            )
            conn.execute(
                "UPDATE gateway_requests SET state = 'running', task_id = ?, updated_at = ?"
                f" WHERE request_id = ? AND state NOT IN ({placeholders})",
                (task_id, _now(), request_id, *FINAL_STATES),
            )

    def _finalize(
        self,
        request_id: str,
        *,
        request_state: str,
        inbox_state: str,
        kind: EventKind,
        text: str,
        task_id: str | None = None,
    ) -> bool:
        """Commit the final state and the pending delivery event together.

        The conditional inbox update makes exactly one consumer the
        finalizer: a late second consumer observes the terminal row and
        appends no duplicate event.
        """
        now = _now()
        body = text.strip()[:_MAX_EVENT_TEXT] or "Channel job finished."
        placeholders = ", ".join("?" for _ in FINAL_STATES)
        with self._store.transaction() as conn:
            cursor = conn.execute(
                "UPDATE channel_inbox SET state = ?, updated_at = ?"
                f" WHERE request_id = ? AND state NOT IN ({placeholders})",
                (inbox_state, now, request_id, *FINAL_STATES),
            )
            if cursor.rowcount != 1:
                return False
            conn.execute(
                "UPDATE gateway_requests SET state = ?,"
                " task_id = COALESCE(?, task_id), updated_at = ? WHERE request_id = ?",
                (request_state, task_id, now, request_id),
            )
            # Same rule as the bridge: a shared destination only ever receives
            # owner-approved (published) facts; private ones receive all.
            audience = conn.execute(
                "SELECT c.audience FROM channel_destination_coordinates c"
                " JOIN gateway_requests r ON r.destination = c.destination"
                " WHERE r.request_id = ?",
                (request_id,),
            ).fetchone()
            published = 0 if audience is not None and str(audience["audience"]) == "shared" else 1
            sequence = int(
                conn.execute(
                    "SELECT COALESCE(MAX(sequence), 0) + 1 FROM gateway_events"
                    " WHERE request_id = ?",
                    (request_id,),
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO gateway_events"
                " (request_id, sequence, kind, text, published, task_id, evidence_ids,"
                "  created_at) VALUES (?, ?, ?, ?, ?, ?, '[]', ?)",
                (request_id, sequence, kind.value, body, published, task_id, now),
            )
        return True

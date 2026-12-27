"""Runtime bridge: one authorized Butler turn over the shared contract.

Used by both the local owner pilot and private Telegram. The bridge verifies
the principal, checks the thread and destination *before* a classifier sees
any candidate, admits the request once, and persists typed progress. It has
no execution authority of its own and never dispatches or releases work.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agency.gateway.channel_ingress import recheck_channel_scope
from agency.gateway.contract import (
    DEFAULT_LEASE_SECONDS,
    AuthorizationError,
    EventKind,
    GatewayStore,
    PrincipalBinding,
    ProgressEvent,
    RequestRecord,
    render_events,
    status_link,
)

if TYPE_CHECKING:
    from agency.board_scope import WorkScope
    from agency.butler.board_context import ChannelBoardTurn
    from agency.butler.service import ButlerService
    from agency.butler.threads import ThreadStore


__all__ = [
    "AuthorizationError",
    "ButlerGateway",
    "ForgeDraft",
    "TurnReceipt",
    "project_forge_job",
]

_MAX_FORGE_TEXT = 8000
# Product nouns mirror the router's forge-draft intent (butler.router):
# a draft naming one is code work; anything else is a docs draft.
_CODE_PRODUCT_RE = re.compile(
    r"\b(?:tool|app|application|project|dashboard|website|service|cli)\b", re.IGNORECASE
)
_QUEUED_JOB_PREFIX = "Forge job queued: "
# What a requester may understand of one Forge job state. A gate pass is not
# a delivery: PASSED and AWAITING_HUMAN both wait on a separate human ship
# decision, and nothing on this surface ever reports it as shipped.
_FORGE_REQUESTER_STATES: dict[str, str] = {
    "QUEUED": "queued",
    "DISPATCHED": "running",
    "BLOCKED": "blocked",
    "FAILED": "failed",
    "UNCERTAIN": "uncertain",
    "PASSED": "passed",
    "AWAITING_HUMAN": "approval_pending",
}
# The coarse gateway request state that mirrors the Forge job. A settled gate
# is a decision for a human, never a completed request.
_FORGE_REQUEST_STATES: dict[str, str] = {
    "QUEUED": "queued",
    "DISPATCHED": "running",
    "BLOCKED": "blocked",
    "FAILED": "failed",
    "UNCERTAIN": "uncertain",
    "PASSED": "decision_needed",
    "AWAITING_HUMAN": "decision_needed",
}


def project_forge_job(job: Mapping[str, Any]) -> dict[str, Any]:
    """Requester view of one Forge job; an unknown state is never a pass."""
    state = str(job.get("state") or "").strip().upper()
    return {
        "job_id": str(job.get("job_id") or ""),
        "state": state or "UNKNOWN",
        "requester_state": _FORGE_REQUESTER_STATES.get(state, "uncertain"),
        "approval_pending": state == "AWAITING_HUMAN",
        "shipped": False,
    }


@dataclass(frozen=True)
class ForgeDraft:
    """An owner-facing work order; a suggestion until a human approves it."""

    request_id: str
    product: str
    user_goal: str
    assumptions: tuple[str, ...]
    acceptance: tuple[str, ...]
    decision: str

    def payload(self) -> dict[str, Any]:
        scope = (
            "code"
            if _CODE_PRODUCT_RE.search(self.product) or _CODE_PRODUCT_RE.search(self.user_goal)
            else "docs"
        )
        return {
            "request_id": self.request_id,
            "scope": scope,
            "title": self.product[:200],
            "task": (
                f"Product: {self.product}\nUser goal: {self.user_goal}\n"
                f"Assumptions: {'; '.join(self.assumptions)}\n"
                f"Acceptance criteria: {'; '.join(self.acceptance)}"
            )[:_MAX_FORGE_TEXT],
            "language": "",
            "acceptance": list(self.acceptance),
            "test_paths": [],
        }

    def fingerprint(self) -> str:
        body = json.dumps(self.payload(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TurnReceipt:
    """What a transport needs to render one admitted turn."""

    request_id: str
    status_link: str
    state: str
    reply_text: str
    agent_id: str | None
    task_id: str | None
    events: tuple[ProgressEvent, ...]
    replayed: bool


def _draft_from_text(request_id: str, message: str) -> ForgeDraft:
    """Deterministic, offline draft — no model and no permission grant."""
    text = message.strip()[:_MAX_FORGE_TEXT]
    lowered = text.lower()
    for prefix in ("build me a ", "build me an ", "build me the ", "build a ", "make me a "):
        if lowered.startswith(prefix):
            text = text[len(prefix) :].strip()
            break
    product = text[:120].rstrip(". ") or "requested work"
    return ForgeDraft(
        request_id=request_id,
        product=product,
        user_goal=message.strip()[:_MAX_FORGE_TEXT],
        assumptions=("local prototype only", "owner approval required before dispatch"),
        acceptance=(
            "work order approved by the owner",
            "focused tests pass locally",
            "no merge, release or external delivery",
        ),
        decision="Confirm scope and acceptance criteria before submission.",
    )


class ButlerGateway:
    """Shared Butler admission path for verified humans and service agents."""

    def __init__(
        self,
        store: GatewayStore,
        butler: ButlerService,
        thread_store: ThreadStore,
    ) -> None:
        if not isinstance(store, GatewayStore):
            raise TypeError("store must be a GatewayStore")
        self._store = store
        self._butler = butler
        self._threads = thread_store
        # The Forge job surface is bound by the same wiring that binds the
        # draft surface; without it a receipt simply stays at its last fact.
        self._forge_jobs: Any = None

    def enable_board(self, *, explicit_only: bool = False) -> None:
        from agency.board_scope import WorkBindingStore
        from agency.prototype.board import ensure_board_schema

        self._explicit_board = explicit_only
        self._board = WorkBindingStore(self._store.db_path)
        self._board.initialize()
        ensure_board_schema(self._store.db_path)
        with self._store.transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS board_pending("
                "request_id TEXT PRIMARY KEY, partition TEXT NOT NULL, task TEXT UNIQUE NOT NULL, "
                "agent TEXT NOT NULL)"
            )

    def _board_turn(
        self,
        binding: PrincipalBinding,
        thread_id: str,
        destination_id: str,
        request_id: str,
        message: str,
        parent_request_id: str | None,
    ) -> ChannelBoardTurn:
        from agency.board_scope import recheck_gateway_scope
        from agency.butler.board_context import BoardReader, ChannelBoardTurn

        def current(rid: str | None) -> WorkScope:
            return recheck_gateway_scope(
                self,
                binding,
                thread_id=thread_id,
                destination_id=destination_id,
                request_id=rid,
                write=True,
            )

        base = current(request_id)
        if parent_request_id:
            current(parent_request_id)
        admitted, _ = self._board.admit(
            base,
            request_id=request_id,
            thread_id=thread_id,
            message=message,
            parent_request_id=parent_request_id,
        )

        def verify(scope: WorkScope) -> None:
            stored = self._board.get(scope.partition, request_id)
            if (
                current(request_id).partition != scope.partition
                or stored is None
                or stored.scope() != scope
            ):
                raise AuthorizationError("not_found")
            if parent_request_id:
                current(parent_request_id)

        return ChannelBoardTurn(admitted.scope(), BoardReader(self._store.db_path, verify))

    def attach_forge_jobs(self, forge_gateway: Any) -> None:
        """Bind the Forge job read surface used to project live progress."""
        self._forge_jobs = forge_gateway

    # ------------------------------------------------------------------ #
    # Owner configuration (explicit; never derived from message content)
    # ------------------------------------------------------------------ #

    def configure_local_owner(self, owner_id: str, thread_id: str, destination_id: str) -> None:
        """Bind the loopback owner and authorize one thread/destination."""
        self._store.bind_account(owner_id, "local", owner_id, "local")
        self._store.grant_thread_access(owner_id, thread_id, owner_id, write=True)
        self._store.allow_destination(owner_id, thread_id, "local", destination_id)

    def configure_private_telegram(
        self, owner_id: str, telegram_user_id: int, thread_id: str
    ) -> None:
        """Bind a provider-verified Telegram ID to the owner and one thread."""
        account = str(telegram_user_id)
        self._store.bind_account(owner_id, "telegram", account, "private")
        self._store.grant_thread_access(owner_id, thread_id, account, write=True)
        self._store.allow_destination(owner_id, thread_id, "telegram", account)

    def resolve(self, platform: str, account_id: str, installation_id: str) -> PrincipalBinding:
        binding = self._store.resolve_principal(platform, account_id, installation_id)
        if binding is None:
            raise AuthorizationError("unbound_principal")
        return binding

    def _recheck_binding(self, binding: PrincipalBinding) -> PrincipalBinding:
        """Re-resolve the principal now: a cached object cannot outlive revocation."""
        current = self._store.resolve_principal(
            binding.platform, binding.account_id, binding.installation_id
        )
        if (
            current is None
            or current.owner_id != binding.owner_id
            or current.installation_id != binding.installation_id
        ):
            raise AuthorizationError("unbound_principal")
        return current

    def authorize_thread(
        self,
        binding: PrincipalBinding,
        *,
        thread_id: str,
        destination_id: str,
        write: bool = False,
    ) -> str:
        """Owner-check the real thread and destination before any model call."""
        self._recheck_binding(binding)
        # ThreadStore.get_thread is owner-scoped: unknown and wrong-owner IDs
        # both raise KeyError, so no existence oracle is exposed.
        self._threads.get_thread(binding.owner_id, thread_id)
        return self._store.authorize_thread(
            owner_id=binding.owner_id,
            thread_id=thread_id,
            principal_id=binding.account_id,
            platform=binding.platform,
            destination_id=destination_id,
            write=write,
        )

    # ------------------------------------------------------------------ #
    # One admitted turn
    # ------------------------------------------------------------------ #

    def _authorize_and_admit(
        self,
        binding: PrincipalBinding,
        *,
        request_id: str,
        thread_id: str,
        destination_id: str,
        conversation_id: str,
        fingerprint: str,
    ) -> tuple[RequestRecord, bool]:
        """Shared authorization and persistence for one turn.

        Verifies the principal and the thread/destination before anything is
        written, then admits exactly one durable request; a replay returns the
        original record instead of a second job.
        """
        self.authorize_thread(
            binding, thread_id=thread_id, destination_id=destination_id, write=True
        )
        # ThreadStore lookups are owner-scoped: the project label comes from
        # the stored thread, never from message text or model output.
        project_id = getattr(
            self._threads.get_thread(binding.owner_id, thread_id), "workspace_id", ""
        )
        return self._store.admit_request(
            request_id=request_id,
            fingerprint=fingerprint,
            owner_id=binding.owner_id,
            platform=binding.platform,
            sender_id=binding.account_id,
            conversation_id=conversation_id,
            thread_id=thread_id,
            destination_id=destination_id,
            project_id=project_id,
            installation_id=binding.installation_id,
        )

    def _recover_abandoned(self, record: RequestRecord) -> RequestRecord:
        """Settle a crashed turn only when its claim lease has expired.

        The retry path never re-executes: an abandoned ``running`` row becomes
        a terminal, audited ``uncertain`` (see
        :meth:`GatewayStore.recover_expired_lease`). A live claim is left
        untouched.
        """
        if record.state == "running" and self._store.recover_expired_lease(record.request_id):
            return self._store.get_request(record.request_id) or record
        return record

    async def admit_turn(
        self,
        *,
        binding: PrincipalBinding,
        message: str,
        request_id: str,
        thread_id: str,
        destination_id: str,
        conversation_id: str,
        fingerprint: str,
        audience: str = "private",
        commands_enabled: bool = False,
        parent_request_id: str | None = None,
        record_on_board: bool = False,
    ) -> TurnReceipt:
        """Admit and run one turn; a replay never creates a second job.

        The thread is mandatory and owner-authorized here: a channel
        conversation is scoped to exactly one thread, so its history and
        memory can never widen to the sender's global memory.
        """
        if not isinstance(thread_id, str) or not thread_id.strip():
            raise AuthorizationError("thread_not_allowed")
        if parent_request_id or record_on_board:
            if audience != "private" or not hasattr(self, "_board"):
                raise AuthorizationError("not_found")
            if parent_request_id:
                from agency.board_scope import recheck_gateway_scope

                parent = self.scoped_request(binding, parent_request_id)
                if parent.thread_id != thread_id or parent.destination != destination_id:
                    raise AuthorizationError("not_found")
                scope = recheck_gateway_scope(
                    self, binding, thread_id=thread_id, destination_id=destination_id, write=True
                )
                if self._board.get(scope.partition, parent_request_id) is None:
                    raise AuthorizationError("not_found")
                fingerprint = hashlib.sha256(
                    repr((fingerprint, parent_request_id)).encode()
                ).hexdigest()
            if record_on_board:
                fingerprint = hashlib.sha256(("board:" + fingerprint).encode()).hexdigest()
        started = time.monotonic()
        record, replayed = self._authorize_and_admit(
            binding,
            request_id=request_id,
            thread_id=thread_id,
            destination_id=destination_id,
            conversation_id=conversation_id,
            fingerprint=fingerprint,
        )
        if replayed:
            self._store.record_turn_metrics(request_id, repeated_submission=True)
            record = self._recover_abandoned(record)
            if record.cancel_requested and record.task_id is None and record.state == "admitted":
                # Nothing was ever submitted for this request, so the
                # cancellation is final: a retry must never execute it.
                record = self._store.update_request(request_id, state="cancelled")
            events = self._store.events_since(request_id, shared=audience == "shared")
            return TurnReceipt(
                request_id=request_id,
                status_link=status_link(request_id),
                state=record.state,
                reply_text=render_events(events),
                agent_id=None,
                task_id=record.task_id,
                events=tuple(events),
                replayed=True,
            )

        lease_owner = f"bridge:{uuid.uuid4().hex}"
        claim = self._store.claim_request(
            request_id, lease_owner=lease_owner, lease_seconds=DEFAULT_LEASE_SECONDS
        )
        if claim is None:
            # A cancellation (or another writer) won the claim: never execute.
            current = self._store.get_request(request_id)
            if current is None:
                raise AuthorizationError("not_found")
            record = self._recover_abandoned(current)
            if record.cancel_requested and record.state == "admitted":
                record = self._store.update_request(request_id, state="cancelled")
            events = self._store.events_since(request_id, shared=audience == "shared")
            return TurnReceipt(
                request_id=request_id,
                status_link=status_link(request_id),
                state=record.state,
                reply_text=render_events(events),
                agent_id=None,
                task_id=record.task_id,
                events=tuple(events),
                replayed=False,
            )

        self._store.append_event(
            request_id, kind=EventKind.ACKNOWLEDGED, text="Request admitted.", published=True
        )
        context = {
            "sender": binding.owner_id,
            "thread_id": thread_id,
            "platform": binding.platform,
            "destination_id": destination_id,
            "request_id": request_id,
        }
        # Exactly one route and one execute. Authorization already happened.
        try:
            options: dict[str, Any] = {}
            if (
                audience == "private"
                and hasattr(self, "_board")
                and (not self._explicit_board or parent_request_id or record_on_board)
            ):
                options["board_turn"] = self._board_turn(
                    binding, thread_id, destination_id, request_id, message, parent_request_id
                )
            turn = await self._butler.handle_message_turn(
                message,
                binding.owner_id,
                context,
                commands_enabled=commands_enabled,
                **options,
            )
            if options:
                verified = options["board_turn"]
                verified.reader.authorize(verified.scope)
        except BaseException:
            # The claim is over with no known outcome; keep the ledger honest.
            # Fenced: a sweep may have recovered the row already.
            self._store.settle_request(
                request_id,
                state="uncertain",
                lease_owner=lease_owner,
                attempt=claim.attempt,
            )
            raise
        state = {
            "completed": "completed",
            "timeout": "uncertain",  # the dispatcher may still be running
            "failed": "failed",
            "command": "completed",
            "queued": "queued",  # durable submission, still cancellable
            # 05: a channel turn that could not run anything, and one whose
            # worker confirmed cancellation, are not "uncertain".
            "unavailable": "failed",
            "cancelled": "cancelled",
        }.get(turn.status, "uncertain")
        kind = {
            "completed": EventKind.RESULT,
            "timeout": EventKind.UNCERTAIN,
            "failed": EventKind.BLOCKED,
            "command": EventKind.RESULT,
            "queued": EventKind.PROGRESS,
            "unavailable": EventKind.BLOCKED,
            "cancelled": EventKind.PROGRESS,
        }[
            turn.status
            if turn.status
            in {"completed", "timeout", "failed", "command", "queued", "unavailable", "cancelled"}
            else "failed"
        ]
        # Shared contexts receive only approved/published facts.
        published = audience != "shared"
        settled = self._store.settle_request(
            request_id,
            state=state,
            task_id=turn.task_id,
            lease_owner=lease_owner,
            attempt=claim.attempt,
        )
        # One route produced this turn, so a present agent is the executor the
        # response names. Kept as a cheap counter, never as a permission grant.
        self._store.record_turn_metrics(
            request_id,
            latency_s=max(0.0, time.monotonic() - started),
            route_agreement=turn.agent is not None,
        )
        if settled is None:
            # A sweep recovered this row while the turn ran: the late result is
            # fenced (audited) and never becomes the request's outcome.
            record = self._store.get_request(request_id) or claim
            events = self._store.events_since(request_id, shared=audience == "shared")
            return TurnReceipt(
                request_id=request_id,
                status_link=status_link(request_id),
                state=record.state,
                reply_text=render_events(events),
                agent_id=None,
                task_id=record.task_id,
                events=tuple(events),
                replayed=False,
            )
        event = self._store.append_event(
            request_id,
            kind=kind,
            text=turn.text if turn.text.strip() else "No worker output.",
            assessment_notice=getattr(turn, "assessment_notice", None),
            published=published,
            task_id=turn.task_id,
        )
        if (
            record_on_board
            and state == "completed"
            and turn.task_id
            and turn.agent
            and turn.status == "completed"
        ):
            from agency.butler.board_context import record_worker_result

            try:
                record_worker_result(
                    options["board_turn"],
                    request_id,
                    message,
                    turn.agent.id,
                    turn.task_id,
                    turn.text,
                )
            except Exception as exc:  # noqa: BLE001 - never repeat a settled turn on a board outage
                logging.getLogger(__name__).warning(
                    "Board projection failed for %s (%s)", request_id, type(exc).__name__
                )
        elif record_on_board and turn.task_id and turn.agent and state in ("queued", "uncertain"):
            scope = options["board_turn"].scope
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT INTO board_pending VALUES(?,?,?,?)",
                    (request_id, scope.partition, turn.task_id, turn.agent.id),
                )
                conn.execute(
                    "UPDATE work_bindings SET task_id=?,state=? WHERE partition=? "
                    "AND request_id=? AND operation='admit' AND thread_id=? AND work_id=?",
                    (
                        turn.task_id,
                        state,
                        scope.partition,
                        request_id,
                        scope.thread_id,
                        scope.work_id,
                    ),
                )
        elif options:
            from agency.admission.models import PilotError

            try:
                self._board.update_state(
                    options["board_turn"].scope.partition, request_id, state=state
                )
            except PilotError:
                logging.getLogger(__name__).warning("Board state update failed for %s", request_id)
        return TurnReceipt(
            request_id=request_id,
            status_link=status_link(request_id),
            state=settled.state,
            reply_text=turn.text,
            agent_id=turn.agent.id if turn.agent is not None else None,
            task_id=turn.task_id,
            events=(event,),
            replayed=False,
        )

    # ------------------------------------------------------------------ #
    # Reconnect, continuation and delivery resumption
    # ------------------------------------------------------------------ #

    def _scoped_record(
        self, binding: PrincipalBinding, request_id: str, destination_id: str | None = None
    ) -> RequestRecord:
        """Fetch a request only inside the caller's verified scope.

        Retrieval rechecks authorization at read time: the principal must
        still be bound, and the record must belong to this binding's owner,
        platform, account, installation (and, when given, destination),
        otherwise it is indistinguishable from an unknown request. A legacy
        record with no verified installation is never claimed by one.
        """
        self._recheck_binding(binding)
        record = self._store.get_request(request_id)
        if (
            record is None
            or record.owner_id != binding.owner_id
            or record.platform != binding.platform
            or record.sender_id != binding.account_id
            or record.installation_id != binding.installation_id
            or (destination_id is not None and record.destination != destination_id)
        ):
            raise AuthorizationError("not_found")
        if (
            self._store.connection.execute(
                "SELECT 1 FROM channel_destination_coordinates WHERE destination = ?",
                (record.destination,),
            ).fetchone()
            is not None
        ):
            # A channel-originated record re-resolves its installation,
            # sender and original conversation (topic) now, not only the
            # fields cached on the row. Local/legacy records keep the scope
            # checks above.
            recheck_channel_scope(
                self._store,
                record,
                org=None,
                provider=binding.platform,
                installation=binding.installation_id,
                owner_id=binding.owner_id,
            )
        return record

    def scoped_request(self, binding: PrincipalBinding, request_id: str) -> RequestRecord:
        """The caller's own request; a foreign or unknown ID is the same not_found."""
        return self._scoped_record(binding, request_id)

    def _queued_forge_job_id(self, request_id: str) -> str | None:
        """The latest Forge job this request queued, from the durable ledger."""
        for event in reversed(self._store.events_since(request_id)):
            if event.kind is EventKind.PROGRESS and event.text.startswith(_QUEUED_JOB_PREFIX):
                return event.evidence_ids[0] if event.evidence_ids else None
        return None

    def _live_forge_job(self, job_id: str) -> dict[str, Any] | None:
        forge = self._forge_jobs
        if forge is None:
            return None
        try:
            live: dict[str, Any] = forge.get(job_id)
        except KeyError:
            # The job row is gone; the stored gateway receipt is the record.
            return None
        return live

    def _reconcile_forge(
        self, request_id: str, job: Mapping[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Read the linked Forge job live and record each state change once.

        The gateway request is the requester's receipt for work Forge owns, so
        a read projects the real job state instead of a permanently queued
        one. One transaction makes the check-then-record idempotent: a
        concurrent read observes the recorded state and appends nothing.
        """
        job_id = self._queued_forge_job_id(request_id)
        if job_id is None:
            return None
        if job is None:
            job = self._live_forge_job(job_id)
        if job is None:
            return None
        projected = project_forge_job(job)
        target = _FORGE_REQUEST_STATES.get(projected["state"])
        if target is None:
            return projected
        with self._store.transaction():
            record = self._store.get_request(request_id)
            if record is None or record.state == target:
                return projected
            self._store.append_event(
                request_id,
                kind=EventKind.PROGRESS,
                text=f"Forge job {projected['job_id']}: {projected['state']}.",
                published=False,
                evidence_ids=(projected["job_id"],) if projected["job_id"] else (),
            )
            self._store.update_request(request_id, state=target)
        return projected

    async def refresh_board(self, binding: PrincipalBinding, request_id: str) -> None:
        """Reconcile a delayed private turn from the linked worker ledger on authorized reads."""
        if not hasattr(self, "_board"):
            return
        record = self.scoped_request(binding, request_id)
        if (
            record.state not in ("queued", "uncertain")
            or not record.task_id
            or record.cancel_requested
        ):
            return
        pending = self._store.connection.execute(
            "SELECT partition,agent FROM board_pending WHERE request_id=? AND task=?",
            (request_id, record.task_id),
        ).fetchone()
        if not pending:
            return
        partition, agent = pending
        work = self._board.get(partition, request_id)
        if not work or work.task_id != record.task_id or work.thread_id != record.thread_id:
            return
        if (
            self.authorize_thread(
                binding, thread_id=record.thread_id, destination_id=record.destination, write=True
            )
            != "private"
        ):
            raise AuthorizationError("not_found")
        manager = getattr(getattr(self._butler, "_orchestrator", None), "_task_manager", None)
        if manager is None:
            return
        task = await manager.get_task(record.task_id)
        if not task or task.task_id != record.task_id or task.created_by != agent or task.parent_id:
            return
        context = task.input.get("context")
        expected = {
            "sender": binding.owner_id,
            "request_id": request_id,
            "thread_id": record.thread_id,
            "destination_id": record.destination,
            "platform": binding.platform,
        }
        if not isinstance(context, dict) or any(context.get(k) != v for k, v in expected.items()):
            return
        from agency.agents.assessment import render_output
        from agency.butler.board_context import record_worker_result

        state = task.status.value
        if state not in ("completed", "failed", "blocked", "cancelled"):
            return
        summary = (
            task.output.get("summary")
            if state == "completed"
            else task.output.get("partial_answer")
        )
        answer = render_output(summary) if isinstance(summary, str) and summary.strip() else ""
        if state == "completed" and not answer:
            state = "blocked"
        kind = (
            EventKind.RESULT
            if state == "completed"
            else EventKind.PARTIAL
            if answer
            else EventKind.BLOCKED
        )
        turn = self._board_turn(
            binding,
            record.thread_id,
            record.destination,
            request_id,
            work.message,
            work.parent_request_id,
        )
        if turn.scope != work.scope():
            raise AuthorizationError("not_found")
        with self._store.transaction() as conn:
            if (
                self.authorize_thread(
                    binding,
                    thread_id=record.thread_id,
                    destination_id=record.destination,
                    write=True,
                )
                != "private"
            ):
                raise AuthorizationError("not_found")
            if not conn.execute(
                "UPDATE gateway_requests SET state=?,updated_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now') "
                "WHERE request_id=? AND task_id=? AND state IN ('queued','uncertain') AND cancel_requested=0 "
                "AND NOT EXISTS (SELECT 1 FROM gateway_events WHERE request_id=? AND kind IN ('result','partial')) "
                "AND EXISTS (SELECT 1 FROM work_bindings WHERE partition=? AND request_id=? AND task_id=? "
                "AND state IN ('queued','uncertain') AND operation='admit')",
                (
                    state,
                    request_id,
                    record.task_id,
                    request_id,
                    partition,
                    request_id,
                    record.task_id,
                ),
            ).rowcount:
                return
            if state == "completed":
                record_worker_result(
                    turn, request_id, work.message, agent, record.task_id, answer, transaction=conn
                )
            else:
                conn.execute(
                    "UPDATE work_bindings SET state=? WHERE partition=? AND request_id=? AND operation='admit'",
                    (state, partition, request_id),
                )
            conn.execute(
                "UPDATE channel_inbox SET state=?,updated_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now') "
                "WHERE request_id=?",
                (state, request_id),
            )
            self._store._insert_event(
                conn,
                request_id,
                kind=kind,
                text=answer or "No verified result.",
                published=False,
                task_id=record.task_id,
                evidence_ids=("private-board-result",),
            )
            conn.execute("DELETE FROM board_pending WHERE request_id=?", (request_id,))

    def status(self, binding: PrincipalBinding, request_id: str) -> dict[str, Any]:
        record = self._scoped_record(binding, request_id)
        # Recheck thread/destination authorization now, not only at
        # admission: a revoked grant must stop retrieval immediately.
        audience = self.authorize_thread(
            binding, thread_id=record.thread_id, destination_id=record.destination
        )
        projected = self._reconcile_forge(request_id)
        status = self._store.status(request_id)
        if audience == "private" and not record.cancel_requested and record.task_id:
            private = [
                event
                for event in self._store.events_since(request_id)
                if event.kind in (EventKind.PARTIAL, EventKind.RESULT)
                and not event.published
                and event.task_id == record.task_id
                and event.evidence_ids == ("private-board-result",)
            ]
            if len(private) == 1 and hasattr(self, "_board"):
                from agency.board_scope import recheck_gateway_scope

                scope = recheck_gateway_scope(
                    self,
                    binding,
                    thread_id=record.thread_id,
                    destination_id=record.destination,
                    request_id=request_id,
                )
                link = self._board.get(scope.partition, request_id)
                if link and link.task_id == record.task_id and link.thread_id == record.thread_id:
                    status["private_result"] = {
                        "kind": private[0].kind.value,
                        "text": private[0].text,
                    }
        if projected is not None:
            status["forge"] = projected
        if not status["project_id"]:
            # Older requests predate the project column: resolve the stored
            # thread (owner-scoped) rather than trusting any caller input.
            try:
                thread = self._threads.get_thread(binding.owner_id, record.thread_id)
                status["project_id"] = getattr(thread, "workspace_id", "")
            except KeyError:
                pass
        return status

    def cancel(self, binding: PrincipalBinding, request_id: str) -> dict[str, Any]:
        """Record cancellation intent for one caller-scoped request.

        The same scope and authorization recheck as :meth:`status`: a foreign
        request is indistinguishable from an unknown one. Terminal work is
        reported, never rewritten. This is durable intent (future delivery or
        workers honour it); a synchronous in-flight HTTP turn is not killed.
        """
        record = self._scoped_record(binding, request_id)
        self.authorize_thread(
            binding, thread_id=record.thread_id, destination_id=record.destination
        )
        record = self._store.request_cancel(request_id)
        return {
            "request_id": record.request_id,
            "status_link": status_link(record.request_id),
            "state": record.state,
            "task_id": record.task_id,
            "cancel_requested": record.cancel_requested,
        }

    def pending_events(
        self, binding: PrincipalBinding, request_id: str, destination_id: str
    ) -> list[ProgressEvent]:
        """Unacknowledged events for an authorized destination, bounded by adapter.

        A cancelled request never delivers an outcome: a result recorded after
        (or left unacknowledged when) the cancel landed stays in the ledger for
        the owner but is not sent. Progress and decision events still are.
        """
        record = self._scoped_record(binding, request_id, destination_id)
        audience = self.authorize_thread(
            binding,
            thread_id=record.thread_id,
            destination_id=destination_id,
        )
        after = self._store.last_acknowledged(request_id, destination_id)
        events = self._store.events_since(request_id, after, shared=audience == "shared")
        if record.cancel_requested:
            events = [
                event for event in events if event.kind not in (EventKind.RESULT, EventKind.PARTIAL)
            ]
        return events

    def acknowledge_delivery(
        self, binding: PrincipalBinding, request_id: str, destination_id: str, sequence: int
    ) -> None:
        # Recheck the destination grant even for duplicate acknowledgements.
        # A future or invisible sequence must never suppress a later result.
        available = self.pending_events(binding, request_id, destination_id)
        if type(sequence) is not int or sequence < 0:
            raise ValueError("sequence must be a non-negative int")
        if sequence <= self._store.last_acknowledged(request_id, destination_id):
            return
        if not any(event.sequence == sequence for event in available):
            raise AuthorizationError("not_found")
        self._store.ack_delivery(request_id, destination_id, sequence)

    def continuation_thread(
        self,
        binding: PrincipalBinding,
        *,
        native_reply_thread_id: str | None = None,
        explicit_thread_id: str | None = None,
        destination_id: str,
        use_active: bool = False,
    ) -> str:
        """Deterministic authorized continuation: native reply, explicit, active."""
        self._recheck_binding(binding)
        candidates = [value for value in (native_reply_thread_id, explicit_thread_id) if value]
        if not candidates and use_active:
            active = self._threads.get_active_thread(binding.owner_id)
            candidates = [active.id] if active is not None else []
        if not candidates:
            raise AuthorizationError("thread_not_allowed")
        for thread_id in candidates:
            try:
                audience = self.authorize_thread(
                    binding, thread_id=thread_id, destination_id=destination_id
                )
            except AuthorizationError:
                continue
            except KeyError:
                # An unknown or wrong-owner thread is indistinguishable here.
                continue
            _ = audience
            return thread_id
        raise AuthorizationError("thread_not_allowed")

    # ------------------------------------------------------------------ #
    # Owner-approved Forge draft (no implicit submission, dispatch or release)
    # ------------------------------------------------------------------ #

    def draft_forge_work(self, request_id: str, message: str, thread_id: str) -> ForgeDraft:
        """Draft a work order in the authorized thread; it grants no scopes."""
        self._store.get_request(request_id)
        draft = _draft_from_text(request_id, message)
        self._store.append_event(
            request_id,
            kind=EventKind.DECISION_NEEDED,
            text=f"Draft: {draft.product}. {draft.decision}",
            published=False,
        )
        _ = thread_id
        return draft

    def approve_draft(self, binding: PrincipalBinding, request_id: str, sequence: int) -> None:
        """Explicit owner decision publishes one draft for submission."""
        self._scoped_record(binding, request_id)
        self._store.publish_event(request_id, sequence)

    def submit_approved_draft(
        self,
        binding: PrincipalBinding,
        draft: ForgeDraft,
        forge_gateway: Any,
        *,
        request_id: str,
    ) -> dict[str, Any]:
        """Queue exactly one Forge job under the approved request ID.

        The existing Forge receipt makes a bounced connection replay-safe.
        This method never calls dispatch and never signals release.
        """
        self._scoped_record(binding, request_id)
        self.attach_forge_jobs(forge_gateway)
        events = self._store.events_since(request_id)
        if not any(event.kind is EventKind.DECISION_NEEDED and event.published for event in events):
            raise AuthorizationError("thread_not_allowed")
        # A queued job is remembered in the same durable ledger: a bounced
        # connection never calls Forge submit a second time.
        queued = next(
            (
                event
                for event in events
                if event.kind is EventKind.PROGRESS and event.text.startswith(_QUEUED_JOB_PREFIX)
            ),
            None,
        )
        if queued is not None:
            job_id = queued.evidence_ids[0] if queued.evidence_ids else ""
            # Replay reports the live job state, never a permanently queued
            # receipt: the Forge ledger is the source of truth.
            job = self._live_forge_job(job_id) or {"job_id": job_id, "state": "QUEUED"}
            requester = self._reconcile_forge(request_id, job) or project_forge_job(job)
            return {
                "job": job,
                "requester": requester,
                "replayed": True,
                "status_link": status_link(request_id),
            }
        record = self._store.get_request(request_id)
        if record is not None and record.cancel_requested:
            # A cancel that landed before Forge was asked always wins.
            raise ValueError("request was cancelled; nothing was queued")
        from agency.prototype.forge_api import ForgeJobRequest

        payload = ForgeJobRequest.model_validate(draft.payload())
        job, replayed = forge_gateway.submit(
            request_id=request_id,
            fingerprint=draft.fingerprint(),
            payload=payload,
            scope=payload.scope,
            approving_owner=binding.owner_id,
        )
        # One transaction: two racing submissions of the same request share
        # Forge's submit-once job, and the queued receipt is recorded once.
        with self._store.transaction():
            if not any(
                event.kind is EventKind.PROGRESS and event.text.startswith(_QUEUED_JOB_PREFIX)
                for event in self._store.events_since(request_id)
            ):
                self._store.append_event(
                    request_id,
                    kind=EventKind.PROGRESS,
                    text=f"{_QUEUED_JOB_PREFIX}{job['job_id']}",
                    published=False,
                    evidence_ids=(str(job["job_id"]),),
                )
            # Forge owns the work now: the request is not terminal, so a
            # cancellation request can still be recorded while it is queued.
            self._store.update_request(request_id, state="queued")
        return {
            "job": job,
            "requester": project_forge_job(job),
            "replayed": replayed,
            "status_link": status_link(request_id),
        }

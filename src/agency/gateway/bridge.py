"""Runtime bridge: one authorized Butler turn over the shared contract.

Used by both the local owner pilot and private Telegram. The bridge verifies
the principal, checks the thread and destination *before* a classifier sees
any candidate, admits the request once, and persists typed progress. It has
no execution authority of its own and never dispatches or releases work.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agency.gateway.contract import (
    AuthorizationError,
    EventKind,
    GatewayStore,
    PrincipalBinding,
    ProgressEvent,
    render_events,
    status_link,
)

if TYPE_CHECKING:
    from agency.butler.service import ButlerService
    from agency.butler.threads import ThreadStore


__all__ = [
    "AuthorizationError",
    "ButlerGateway",
    "ForgeDraft",
    "TurnReceipt",
]

_MAX_FORGE_TEXT = 8000
# Product nouns mirror the router's forge-draft intent (butler.router):
# a draft naming one is code work; anything else is a docs draft.
_CODE_PRODUCT_RE = re.compile(
    r"\b(?:tool|app|application|project|dashboard|website|service|cli)\b", re.IGNORECASE
)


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

    def authorize_thread(
        self,
        binding: PrincipalBinding,
        *,
        thread_id: str,
        destination_id: str,
        write: bool = False,
    ) -> str:
        """Owner-check the real thread and destination before any model call."""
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
    ) -> TurnReceipt:
        """Admit and run one turn; a replay never creates a second job."""
        self.authorize_thread(
            binding, thread_id=thread_id, destination_id=destination_id, write=True
        )
        # ThreadStore lookups are owner-scoped: the project label comes from
        # the stored thread, never from message text or model output.
        project_id = getattr(
            self._threads.get_thread(binding.owner_id, thread_id), "workspace_id", ""
        )
        started = time.monotonic()
        record, replayed = self._store.admit_request(
            request_id=request_id,
            fingerprint=fingerprint,
            owner_id=binding.owner_id,
            platform=binding.platform,
            sender_id=binding.account_id,
            conversation_id=conversation_id,
            thread_id=thread_id,
            destination_id=destination_id,
            project_id=project_id,
        )
        if replayed:
            self._store.record_turn_metrics(request_id, repeated_submission=True)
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
        turn = await self._butler.handle_message_turn(
            message,
            binding.owner_id,
            context,
            commands_enabled=commands_enabled,
        )
        state = {
            "completed": "completed",
            "timeout": "uncertain",  # the dispatcher may still be running
            "failed": "failed",
            "command": "completed",
        }.get(turn.status, "uncertain")
        kind = {
            "completed": EventKind.RESULT,
            "timeout": EventKind.UNCERTAIN,
            "failed": EventKind.BLOCKED,
            "command": EventKind.RESULT,
        }[turn.status if turn.status in {"completed", "timeout", "failed", "command"} else "failed"]
        # Shared contexts receive only approved/published facts.
        published = audience != "shared"
        event = self._store.append_event(
            request_id,
            kind=kind,
            text=turn.text,
            published=published,
            task_id=turn.task_id,
        )
        record = self._store.update_request(request_id, state=state, task_id=turn.task_id)
        # One route produced this turn, so a present agent is the executor the
        # response names. Kept as a cheap counter, never as a permission grant.
        self._store.record_turn_metrics(
            request_id,
            latency_s=max(0.0, time.monotonic() - started),
            route_agreement=turn.agent is not None,
        )
        return TurnReceipt(
            request_id=request_id,
            status_link=status_link(request_id),
            state=record.state,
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
    ) -> Any:
        """Fetch a request only inside the caller's verified scope.

        Retrieval rechecks authorization at read time: the record must
        belong to this binding's owner, platform and account (and, when
        given, destination), otherwise it is indistinguishable from an
        unknown request.
        """
        record = self._store.get_request(request_id)
        if (
            record is None
            or record.owner_id != binding.owner_id
            or record.platform != binding.platform
            or record.sender_id != binding.account_id
            or (destination_id is not None and record.destination != destination_id)
        ):
            raise AuthorizationError("not_found")
        return record

    def status(self, binding: PrincipalBinding, request_id: str) -> dict[str, Any]:
        record = self._scoped_record(binding, request_id)
        # Recheck thread/destination authorization now, not only at
        # admission: a revoked grant must stop retrieval immediately.
        self.authorize_thread(
            binding, thread_id=record.thread_id, destination_id=record.destination
        )
        status = self._store.status(request_id)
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
        """Unacknowledged events for an authorized destination, bounded by adapter."""
        record = self._scoped_record(binding, request_id, destination_id)
        audience = self.authorize_thread(
            binding,
            thread_id=record.thread_id,
            destination_id=destination_id,
        )
        after = self._store.last_acknowledged(request_id, destination_id)
        return self._store.events_since(request_id, after, shared=audience == "shared")

    def acknowledge_delivery(
        self, binding: PrincipalBinding, request_id: str, destination_id: str, sequence: int
    ) -> None:
        self._scoped_record(binding, request_id, destination_id)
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
        record = self._store.get_request(request_id)
        if record is None or record.owner_id != binding.owner_id:
            raise AuthorizationError("not_found")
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
        record = self._store.get_request(request_id)
        if record is None or record.owner_id != binding.owner_id:
            raise AuthorizationError("not_found")
        events = self._store.events_since(request_id)
        if not any(event.kind is EventKind.DECISION_NEEDED and event.published for event in events):
            raise AuthorizationError("thread_not_allowed")
        # A queued job is remembered in the same durable ledger: a bounced
        # connection never calls Forge submit a second time.
        queued = next(
            (
                event
                for event in events
                if event.kind is EventKind.PROGRESS and event.text.startswith("Forge job queued:")
            ),
            None,
        )
        if queued is not None:
            job_id = queued.evidence_ids[0] if queued.evidence_ids else ""
            return {
                "job": {"job_id": job_id, "state": "QUEUED"},
                "replayed": True,
                "status_link": status_link(request_id),
            }
        from agency.prototype.forge_api import ForgeJobRequest

        payload = ForgeJobRequest.model_validate(draft.payload())
        job, replayed = forge_gateway.submit(
            request_id=request_id,
            fingerprint=draft.fingerprint(),
            payload=payload,
            scope=payload.scope,
            approving_owner=binding.owner_id,
        )
        self._store.append_event(
            request_id,
            kind=EventKind.PROGRESS,
            text=f"Forge job queued: {job['job_id']}",
            published=False,
            evidence_ids=(str(job["job_id"]),),
        )
        return {"job": job, "replayed": replayed, "status_link": status_link(request_id)}

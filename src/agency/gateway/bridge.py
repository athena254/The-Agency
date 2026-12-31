"""Runtime bridge: one authorized Butler turn over the shared contract.

Used by both the local owner pilot and private Telegram. The bridge verifies
the principal, checks the thread and destination *before* a classifier sees
any candidate, admits the request once, and persists typed progress. It has
no execution authority of its own and never dispatches or releases work.
"""

from __future__ import annotations

import asyncio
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
        from agency.butler.intake import ChatIntake

        self._chat_intake = ChatIntake.configured()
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

            conn.execute(
                "CREATE TABLE IF NOT EXISTS board_steps(request_id TEXT PRIMARY KEY, task TEXT NOT NULL, step TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS board_notifications("
                "request_id TEXT PRIMARY KEY, agent TEXT NOT NULL)"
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
        factory_enabled: bool = False,
        parent_request_id: str | None = None,
        record_on_board: bool = False,
        bridge_chat: bool = False,
    ) -> TurnReceipt:
        """Admit and run one turn; a replay never creates a second job.

        The thread is mandatory and owner-authorized here: a channel
        conversation is scoped to exactly one thread, so its history and
        memory can never widen to the sender's global memory.
        """
        if not isinstance(thread_id, str) or not thread_id.strip():
            raise AuthorizationError("thread_not_allowed")
        # Only the private server composition can opt into conversational intake.
        # Exact matches keep mixed requests ("Hi, research ...") on the agent path.
        local = None
        defer = False
        classify_chat = False
        if bridge_chat and audience == "private" and binding.platform == "local":
            from agency.agents.staffing import is_staffing_request
            from agency.orchestrator import _deterministic_arithmetic_output
            from agency.system_knowledge import (
                BUTLER_ONLY,
                NO_HANDOFF,
                butler_answer,
                butler_intent,
                roster_question,
            )

            specialist = factory_enabled and is_staffing_request(message)
            if not record_on_board and not parent_request_id:
                direct = BUTLER_ONLY.match(message)
                question_text = message[direct.end() :] if direct else message
                intent = butler_intent(question_text)
                arithmetic = (
                    intent.replace(" times ", " * ")
                    .replace(" minus ", " - ")
                    .replace(" plus ", " + ")
                )
                local = butler_answer(intent) or _deterministic_arithmetic_output(arithmetic)
                if intent in {
                    "what did i just ask",
                    "what did i just ask you",
                    "what did i just ask you to summarize",
                }:
                    local = "previous_message"
                if not local and re.fullmatch(
                    r"(?:(?:what is|calculate|compute) )?-?\d+(?:\.\d+)?\s*/\s*0+(?:\.0+)?", intent
                ):
                    local = "Division by zero is undefined."
                if intent in {
                    "status",
                    "progress",
                    "any updates",
                    "any update",
                    "update me",
                    "how far are they",
                    "how is it going",
                    "how's it going",
                    "what's the status",
                    "what is the status",
                    "show progress",
                    "progress report",
                    "what are they working on",
                    "what are the agents doing",
                    "how far have they gotten",
                    "any progress",
                    "are they done",
                    "is it done",
                    "check progress",
                    "can you check progress",
                    "what is happening",
                    "what is going on",
                    "how far",
                    "who handled that",
                    "who answered that",
                    "who is working on it",
                    "who is handling this",
                    "who did you assign it to",
                    "who did you send it to",
                    "did you send it",
                    "did you pass it on",
                    "did you delegate it",
                    "did you assign it",
                    "did they finish",
                    "are we done",
                    "show my tasks",
                    "what are you working on",
                    "are you working on anything",
                    "what are my agents working on",
                    "who is working on my tasks",
                    "what tasks are running",
                    "any active tasks",
                    "can you give me an update",
                    "give me an update",
                }:
                    local = (
                        "progress"
                        if hasattr(self, "_board")
                        else "Workboard status is unavailable."
                    )
                elif roster_question(intent):
                    local = "roster"
                elif direct and local is None:
                    local = (
                        "I can't answer that myself. I can explain The Agency, check progress "
                        "or do simple arithmetic. If you want a specialist, ask again without "
                        "‘Butler only’."
                    )
                elif local is None and not intent.startswith("/") and NO_HANDOFF.search(intent):
                    local = (
                        "I'll keep this with Butler. Existing work is unchanged. "
                        "If you want to stop an active task, use /cancel <reference>."
                    )
                elif (
                    local is None
                    and hasattr(self, "_board")
                    and not specialist
                    and not intent.startswith("/")
                    and not re.fullmatch(r"(?:what is |what's )?[0-9 .+*/()-]+", intent)
                ):
                    # Keep simple informational questions synchronous. All other
                    # turns go through the existing authorized agent dispatcher.
                    question = re.match(r"^(what|who|where|when|why|how|which|is|are)\b", intent)
                    work = re.search(
                        r"\b(research|write|build|implement|create|fix|review|analy[sz]e|compare|draft|design|test|deploy|search|find)\b",
                        intent,
                    )
                    classify_chat = not intent.startswith(("@", "for ")) and (
                        not work or work.start() != 0
                    )
                    if not question or work or intent.startswith("how about "):
                        record_on_board = defer = True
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
            if record_on_board and not defer:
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
            reply = render_events(events)
            worker_id = None
            if bridge_chat and audience == "private" and binding.platform == "local":
                if (
                    events
                    and events[-1].published
                    and events[-1].kind
                    in (
                        EventKind.RESULT,
                        EventKind.PROGRESS,
                        EventKind.BLOCKED,
                        EventKind.UNCERTAIN,
                    )
                ):
                    reply = events[-1].text
                if record.task_id and hasattr(self, "_board"):
                    from agency.board_scope import recheck_gateway_scope

                    scope = recheck_gateway_scope(
                        self,
                        binding,
                        thread_id=thread_id,
                        destination_id=destination_id,
                        request_id=request_id,
                    )
                    worker_id = self._board_worker(scope, record)
            return TurnReceipt(
                request_id=request_id,
                status_link=status_link(request_id),
                state=record.state,
                reply_text=reply,
                agent_id=worker_id,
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
        # Local answers share the same authorized, replay-safe admission as agent work.
        try:
            # Resolve after claiming the request. Replays must keep their original
            # parent even when the thread has moved on to a different project.
            replacement = None
            if defer:
                explicit = re.fullmatch(
                    r"(?is)for ([a-z0-9][a-z0-9._:-]{0,127}),\s*(.+)", message.strip()
                )
                followup = re.match(
                    r"(?i)^(?:(?:please|also|can you|could you)\s+)*(?:(?:make|change|update|revise|expand|shorten|simplify|rewrite|continue|improve|redo)\s+(?:it|that|this|the same)\b|add .+ (?:too|to it|to that)$|continue$|keep going$|how about .+)",
                    message.strip().rstrip("!?."),
                )
                stop = re.fullmatch(
                    r"(?i)(?:please )?(?:stop|cancel)(?: (?:it|that|the task|the job|this task))?[.!]?",
                    message.strip(),
                )
                if explicit or followup or stop:
                    recent = self._recent_work(binding, thread_id, destination_id)
                    if explicit:
                        recent = [item for item in recent if item[0] == explicit[1]]
                    if len(recent) == 1:
                        parent_request_id, previous_agent = recent[0]
                        await self.refresh_board(binding, parent_request_id)
                        if explicit:
                            message = explicit[2]
                        if stop or message.casefold().strip(".! ") in {
                            "stop",
                            "cancel",
                            "cancel it",
                            "stop it",
                        }:
                            outcome = await self.cancel_work(binding, parent_request_id)
                            state = outcome["state"]
                            if state in {"queued", "uncertain"}:
                                state = "cancellation requested"
                            local = f"{parent_request_id} — {state}"
                        elif (
                            previous_agent
                            and self.scoped_request(binding, parent_request_id).state == "queued"
                        ):
                            if re.match(
                                r"(?i)^(?:(?:please|can you|could you)\s+)*(?:continue|keep going|how about|status|progress|any updates?|how far|what.s the status|is it done)\b",
                                message,
                            ):
                                local = await self._progress(binding, thread_id, destination_id)
                            else:
                                replacement, message, local = await self._replace_active(
                                    binding, parent_request_id, previous_agent, message
                                )

                    elif recent:
                        local = (
                            "Which request should I update? "
                            + ", ".join(r[0] for r in recent)
                            + ". Reply with ‘For <reference>, <change>’."
                        )
                    else:
                        local = "Which task do you mean? I couldn't find a matching Workboard item here."
                    if local:
                        parent_request_id = None
                        record_on_board = defer = False
            pair = None
            if defer and hasattr(self._butler, "router"):
                from agency.butler.router import requested_pair

                try:
                    pair = requested_pair(message, self._butler.router.list_agents())
                except ValueError:
                    local = "Which two agents should collaborate? Please use their exact names."
                    parent_request_id = None
                    record_on_board = defer = False
            if (
                classify_chat
                and local is None
                and not parent_request_id
                and not replacement
                and not pair
                and self._chat_intake is not None
            ):
                local = await self._chat_intake.answer(message)
                if local is not None:
                    record_on_board = defer = False
            options: dict[str, Any] = {}
            if (
                audience == "private"
                and hasattr(self, "_board")
                and (not self._explicit_board or parent_request_id or record_on_board)
            ):
                options["board_turn"] = self._board_turn(
                    binding, thread_id, destination_id, request_id, message, parent_request_id
                )
            if local is not None:
                if (
                    self.authorize_thread(
                        binding, thread_id=thread_id, destination_id=destination_id, write=True
                    )
                    != "private"
                ):
                    raise AuthorizationError("not_found")
                from agency.butler.service import ButlerTurn

                if local == "previous_message":
                    messages = self._threads.list_messages(binding.owner_id, thread_id)
                    previous = next(
                        (m.content for m in reversed(messages) if m.role == "user"), None
                    )
                    local = (
                        f"Your previous message here was “{previous[:500]}”"
                        if previous
                        else "There are no earlier messages from you in this thread."
                    )
                elif local == "roster":
                    local = await self._roster(binding, thread_id, destination_id, intent)
                elif local == "progress":
                    local = await self._progress(binding, thread_id, destination_id)
                local = "Butler · No new assignment\n\n" + local
                self._threads.append_message(binding.owner_id, thread_id, "user", message)
                self._threads.append_message(binding.owner_id, thread_id, "assistant", local)
                turn = ButlerTurn(text=local, status="command", thread_id=thread_id)
            else:
                if defer:
                    options["board_turn"].defer_result = True
                    options["board_turn"].replacement_agent = replacement
                    options["board_turn"].pair = pair
                turn_options: dict[str, Any] = dict(options)
                if factory_enabled and audience == "private" and not options:
                    turn_options["factory_enabled"] = True
                turn = await self._butler.handle_message_turn(
                    message,
                    binding.owner_id,
                    context,
                    commands_enabled=commands_enabled,
                    **turn_options,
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
            "blocked": "blocked",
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
        board_turn = options.get("board_turn") if options else None
        contributor_evidence = await self._contributor_evidence(
            turn.task_id, getattr(board_turn, "pair", None)
        )
        event = self._store.append_event(
            request_id,
            kind=kind,
            text=turn.text if turn.text.strip() else "No worker output.",
            assessment_notice=getattr(turn, "assessment_notice", None),
            published=published,
            task_id=turn.task_id,
            evidence_ids=(
                ("private-board-result", *contributor_evidence) if record_on_board else ()
            ),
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
                if defer:
                    conn.execute(
                        "INSERT INTO board_notifications VALUES(?,?)", (request_id, turn.agent.id)
                    )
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
            if turn.task_id:
                self._board.link_task(
                    options["board_turn"].scope.partition, request_id, turn.task_id
                )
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

    async def _replace_active(
        self, binding: PrincipalBinding, key: str, agent_id: str, change: str
    ) -> tuple[Any, str, str | None]:
        """Restart an active brief only after its verified worker has stopped."""
        from agency.butler.router import agent_exclusion_reason

        record = self.scoped_request(binding, key)
        row = self._store.connection.execute(
            "SELECT w.message FROM board_pending p JOIN work_bindings w ON w.partition=p.partition "
            "AND w.request_id=p.request_id AND w.task_id=p.task WHERE p.request_id=? AND p.task=? "
            "AND p.agent=? AND w.operation='admit' AND w.thread_id=?",
            (key, record.task_id, agent_id, record.thread_id),
        ).fetchone()
        if not row:
            return None, change, "The task changed. Please check its status before revising it."
        agent = next(
            (
                a
                for a in self._butler.router.list_agents()
                if a.id == agent_id and not agent_exclusion_reason(a)
            ),
            None,
        )
        if not agent:
            return None, change, "The original agent is unavailable. No revision submitted."
        revised = f"{row[0]}\n\nLatest user revision (takes precedence):\n{change}"
        if len(revised) > self._butler.config.max_message_length:
            return None, change, "The revised request is too long. Please send a shorter brief."
        if record.cancel_requested:
            return None, change, "Cancellation is pending. No revision submitted."
        outcome = await self.cancel_work(binding, key)
        if outcome["state"] not in {"cancelled", "completed"}:
            return None, change, f"Stop unconfirmed for {key}. No revision submitted."
        return agent, revised, None

    async def notify_pending(self, after: int = 0) -> int:
        """Resume local private notifications after restart. Never submit or rerun a task."""
        rows = self._store.connection.execute(
            "SELECT n.rowid,n.request_id,n.agent,g.sender_id,g.installation_id FROM board_notifications n "
            "JOIN gateway_requests g ON g.request_id=n.request_id "
            "WHERE g.platform='local' AND n.rowid>? ORDER BY n.rowid LIMIT 32",
            (after,),
        ).fetchall()
        for _, key, agent, sender, installation in rows:
            try:
                binding = self.resolve("local", sender, installation)
                await self.refresh_board(binding, key)
                record = self._scoped_record(binding, key, sender)
                step = None
                if record.state == "cancelled":
                    text = "Cancelled."
                elif record.cancel_requested:
                    if record.state not in {"completed", "failed", "blocked"}:
                        continue
                    text = f"Cancellation was too late. Work {record.state}."
                elif record.state in {"blocked", "failed", "completed"}:
                    result = self.status(binding, key).get("private_result")
                    if record.state == "completed":
                        if not result or result["kind"] != "result":
                            continue
                        text = "Agent response (delivery unverified)\n" + result["text"]
                    else:
                        text = f"Work {record.state}."
                        if result and result["kind"] == "partial":
                            text += "\nPartial response\n" + result["text"]
                else:
                    step = self.status(binding, key).get("workboard_step")
                    if not step:
                        continue
                    text = step
                if (
                    self.authorize_thread(
                        binding, thread_id=record.thread_id, destination_id=sender, write=True
                    )
                    != "private"
                ):
                    continue
                self._threads.append_message(
                    binding.owner_id,
                    record.thread_id,
                    "assistant",
                    f"{agent} · {key}\n{text}",
                    notification_key=f"step/{key}/{step}" if step else key,
                )
                if step:
                    continue
                with self._store.transaction() as conn:
                    conn.execute("DELETE FROM board_notifications WHERE request_id=?", (key,))
            except (AuthorizationError, KeyError):
                continue
            except Exception as exc:  # noqa: BLE001 - isolate retries from other conversations
                logging.getLogger(__name__).warning(
                    "Workboard notice unavailable (%s)", type(exc).__name__
                )
        return rows[-1][0] if len(rows) == 32 else 0

    async def _roster(
        self, binding: PrincipalBinding, thread: str, destination: str, intent: str
    ) -> str:
        from collections import Counter

        from agency.board_scope import recheck_gateway_scope
        from agency.butler.router import partition_eligible_agents
        from agency.system_knowledge import roster_domain

        agents = self._butler.router.list_agents()
        eligible, _ = partition_eligible_agents(agents)
        domain = roster_domain(intent)
        if domain:
            matches = [a for a in eligible if a.domain.casefold() == domain]
            names = ", ".join(a.name for a in matches[:4])
            return (
                f"Eligible for routing in {domain}: {len(matches)}. "
                + (f"Examples include {names}. " if names else "")
                + "Use /agents for the full roster. Availability is unverified."
            )
        lines = [f"{len(agents)} registered agents. {len(eligible)} eligible for routing."]
        lines.append("I can't verify who is online or idle across the agency.")
        if hasattr(self, "_board"):
            scope = recheck_gateway_scope(
                self, binding, thread_id=thread, destination_id=destination
            )
            assigned = set()
            running = set()
            for key, agent in self._recent_work(binding, thread, destination, open_only=True):
                await self.refresh_board(binding, key)
                record = self._scoped_record(binding, key, destination)
                if (
                    record.state in ("queued", "uncertain")
                    and agent
                    and self._board_worker(scope, record) == agent
                ):
                    assigned.add(agent)
                    link = self._board.get(scope.partition, key)
                    if link and link.state == "running":
                        running.add(agent)
            noun = "agent" if len(assigned) == 1 else "agents"
            lines.append(
                f"In this chat, {len(assigned)} {noun} assigned and {len(running)} confirmed working."
            )
            if assigned and intent.startswith(("which", "who")) and "idle" not in intent:
                lines.append(
                    "Assigned here: "
                    + ", ".join(agent.name for agent in agents if agent.id in assigned)[:500]
                )
        else:
            lines.append("Assignment status is unavailable.")
        domains = Counter(a.domain for a in eligible)
        if domains:
            lines.append(
                "Domains include "
                + ", ".join(f"{name} ({count})" for name, count in domains.most_common(5))
                + ". Use /agents for the full list."
            )
        return "\n".join(lines)

    def _recent_work(
        self, binding: PrincipalBinding, thread: str, destination: str, *, open_only: bool = False
    ) -> list[tuple[str, str | None]]:
        """One latest request per work item, limited to the same private conversation."""
        from agency.board_scope import recheck_gateway_scope

        scope = recheck_gateway_scope(self, binding, thread_id=thread, destination_id=destination)
        if (
            self.authorize_thread(binding, thread_id=thread, destination_id=destination)
            != "private"
        ):
            raise AuthorizationError("not_found")
        rows = self._store.connection.execute(
            "WITH recent AS (SELECT w.request_id,p.agent,w.created_at,g.state, "
            "ROW_NUMBER() OVER (PARTITION BY w.work_id ORDER BY w.created_at DESC,w.rowid DESC) AS pos "
            "FROM work_bindings w JOIN gateway_requests g "
            "ON g.request_id=w.request_id AND g.task_id=w.task_id AND g.thread_id=w.thread_id "
            "LEFT JOIN board_pending p ON p.request_id=w.request_id AND p.task=w.task_id AND p.partition=w.partition "
            "WHERE w.partition=? AND w.thread_id=? AND w.operation='admit' AND g.destination=? "
            "AND g.owner_id=? AND g.sender_id=? AND g.platform=? AND g.installation_id=?) "
            "SELECT request_id,agent FROM recent WHERE pos=1 "
            + (
                "AND state IN ('queued','uncertain') AND agent IS NOT NULL"
                if open_only
                else "ORDER BY created_at DESC LIMIT 3"
            ),
            (
                scope.partition,
                thread,
                destination,
                binding.owner_id,
                binding.account_id,
                binding.platform,
                binding.installation_id,
            ),
        ).fetchall()
        return [(row[0], row[1]) for row in rows]

    def _board_worker(self, scope: WorkScope, record: RequestRecord) -> str | None:
        """Identify an assignment only within an already authorized private work item."""
        from agency.butler.board_context import worker_result_source

        key = record.request_id
        link = self._board.get(scope.partition, key)
        if (
            not record.task_id
            or not link
            or link.task_id != record.task_id
            or link.thread_id != scope.thread_id
            or record.thread_id != scope.thread_id
        ):
            return None
        if record.state in ("queued", "uncertain"):
            pending = self._store.connection.execute(
                "SELECT agent FROM board_pending WHERE partition=? AND request_id=? AND task=?",
                (scope.partition, key, record.task_id),
            ).fetchone()
            return pending[0] if pending else None
        workers = self._store.connection.execute(
            "SELECT p.actor_id FROM board_posts p JOIN board_topics t "
            "ON t.owner=p.owner AND t.id=p.topic WHERE p.owner=? AND t.work=? "
            "AND t.thread=? AND p.source=? AND p.actor_kind='worker' LIMIT 2",
            (scope.partition, link.work_id, record.thread_id, worker_result_source(key)),
        ).fetchall()
        return workers[0][0] if len(workers) == 1 else None

    async def _progress(self, binding: PrincipalBinding, thread: str, destination: str) -> str:
        """Report only work in this verified private conversation, without an agent turn."""
        from agency.board_scope import recheck_gateway_scope

        scope = recheck_gateway_scope(self, binding, thread_id=thread, destination_id=destination)
        rows = self._recent_work(binding, thread, destination)
        updates = []
        for row in rows:
            key = row[0]
            await self.refresh_board(binding, key)
            record = self._scoped_record(binding, key, destination)
            if (
                self.authorize_thread(binding, thread_id=thread, destination_id=destination)
                != "private"
            ):
                raise AuthorizationError("not_found")
            link = self._board.get(scope.partition, key)
            if not link or link.thread_id != thread or record.thread_id != thread:
                continue
            state = link.state
            if record.cancel_requested:
                state = (
                    "cancellation requested"
                    if record.state in ("queued", "uncertain")
                    else record.state
                )
            elif state == "running" and record.state in ("queued", "uncertain"):
                state = "running"
            elif state != record.state:
                state = "awaiting confirmation"
            elif state == "completed":
                state = "agent responded, delivery unverified"
            worker = self._board_worker(scope, record)
            label = f"{worker} ({key})" if worker else key
            updates.append(f"{label} — {state}")
        return "\n".join(updates) or "No tracked work in this conversation yet."

    async def refresh_board(self, binding: PrincipalBinding, request_id: str) -> None:
        """Reconcile a delayed private turn from the linked worker ledger on authorized reads."""
        if not hasattr(self, "_board"):
            return
        record = self.scoped_request(binding, request_id)
        if record.state not in ("queued", "uncertain") or not record.task_id:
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

        # Only a verified private board binding can stop its exact worker.
        # Retry durable intent after restart. A remote lease may still be active.
        if record.cancel_requested:
            cancel = getattr(self._butler._orchestrator, "cancel_task", None)
            if callable(cancel):
                self.authorize_thread(
                    binding,
                    thread_id=record.thread_id,
                    destination_id=record.destination,
                    write=True,
                )

                async def stop_worker(worker: Any) -> bool:
                    if worker.status.value not in {"pending", "running"}:
                        return True
                    if await cancel(worker.task_id):
                        return True
                    shared = getattr(manager, "store", None)
                    if shared is not None:
                        await shared.request_stop(worker.task_id)
                        for _ in range(10):
                            await asyncio.sleep(0.1)
                            observed = await manager.get_task(worker.task_id)
                            if observed and observed.status.value not in {"pending", "running"}:
                                return True
                    return False

                # Stop the waiting lead first so a failed peer cannot race cancellation.
                await stop_worker(task)
                if peer_id := task.input.get("_peer_task"):
                    peer = await manager.get_task(peer_id)
                    if (
                        not peer
                        or peer.task_id != peer_id
                        or peer.parent_id
                        or peer.input.get("context") != context
                        or peer.input.get("_butler_memory") != task.input.get("_butler_memory")
                    ):
                        return
                    self.authorize_thread(
                        binding,
                        thread_id=record.thread_id,
                        destination_id=record.destination,
                        write=True,
                    )
                    if not await stop_worker(peer):
                        return
                task = await manager.get_task(record.task_id)
                if (
                    not task
                    or task.task_id != record.task_id
                    or task.created_by != agent
                    or task.parent_id
                    or task.input.get("context") != context
                ):
                    return
        state = task.status.value
        if state == "failed" and task.error in {
            "cancelled before execution",
            "cancelled during execution",
        }:
            state = "cancelled"
        if state == "running" and work.state in ("queued", "uncertain", "running"):
            step = "Work started."
            peer_id = task.input.get("_peer_task")
            if peer_id:
                peer = await manager.get_task(peer_id)
                if (
                    peer
                    and peer.input.get("context") == context
                    and peer.status.value == "completed"
                    and peer.output.get("summary")
                ):
                    step = f"Contribution received from {peer.created_by}. Lead agent is working."
                else:
                    step = "Waiting for the specialist contribution."
            # The gateway receipt remains queued until terminal settlement. Only
            # project the worker's observed progress onto this exact board task.
            with self._store.transaction() as conn:
                conn.execute(
                    "UPDATE work_bindings SET state='running',updated_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now') "
                    "WHERE partition=? AND request_id=? AND task_id=? AND operation='admit' "
                    "AND state IN ('queued','uncertain')",
                    (partition, request_id, record.task_id),
                )
                conn.execute(
                    "INSERT INTO board_steps SELECT request_id,task,? FROM board_pending "
                    "WHERE request_id=? AND task=? AND partition=? "
                    "ON CONFLICT(request_id) DO UPDATE SET step=excluded.step WHERE step!=excluded.step",
                    (step, request_id, record.task_id, partition),
                )
            return
        if state not in ("completed", "failed", "blocked", "cancelled"):
            return
        summary = (
            task.output.get("summary")
            if state == "completed"
            else task.output.get("partial_answer")
        )
        answer = render_output(summary) if isinstance(summary, str) and summary.strip() else ""
        if record.cancel_requested or state == "cancelled":
            answer = ""
        elif state == "completed" and not answer:
            state = "blocked"
        kind = (
            EventKind.PROGRESS
            if record.cancel_requested or state == "cancelled"
            else EventKind.RESULT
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
        contributor_evidence = await self._contributor_evidence(record.task_id, None)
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
                "WHERE request_id=? AND task_id=? AND state IN ('queued','uncertain') AND cancel_requested=? "
                "AND NOT EXISTS (SELECT 1 FROM gateway_events WHERE request_id=? AND kind IN ('result','partial')) "
                "AND EXISTS (SELECT 1 FROM work_bindings WHERE partition=? AND request_id=? AND task_id=? "
                "AND state IN ('queued','uncertain','running') AND operation='admit')",
                (
                    state,
                    request_id,
                    record.task_id,
                    record.cancel_requested,
                    request_id,
                    partition,
                    request_id,
                    record.task_id,
                ),
            ).rowcount:
                return
            if state == "completed" and not record.cancel_requested:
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
                text=answer
                or (
                    f"Worker state: {state}."
                    if kind == EventKind.PROGRESS
                    else "No verified result."
                ),
                published=False,
                task_id=record.task_id,
                evidence_ids=("private-board-result", *contributor_evidence),
            )
            conn.execute("DELETE FROM board_steps WHERE request_id=?", (request_id,))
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
            if hasattr(self, "_board") and record.state in {"queued", "uncertain"}:
                step = self._store.connection.execute(
                    "SELECT s.step FROM board_steps s JOIN board_pending p ON s.request_id=p.request_id AND s.task=p.task "
                    "JOIN work_bindings w ON w.request_id=p.request_id AND w.partition=p.partition AND w.task_id=p.task "
                    "WHERE s.request_id=? AND s.task=? AND w.thread_id=? AND w.state='running' AND w.operation='admit'",
                    (request_id, record.task_id, record.thread_id),
                ).fetchone()
                if step:
                    status["workboard_step"] = step[0]
                    status["state"] = "running"
            private = [
                event
                for event in self._store.events_since(request_id)
                if event.kind in (EventKind.PARTIAL, EventKind.RESULT)
                and not event.published
                and event.task_id == record.task_id
                and event.evidence_ids
                and event.evidence_ids[0] == "private-board-result"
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
                    contributors = []
                    for value in private[0].evidence_ids[1:]:
                        if value.startswith("contributor:"):
                            agent_id, contributor_state = value[len("contributor:") :].rsplit(
                                ":", 1
                            )
                            contributors.append({"agent_id": agent_id, "state": contributor_state})
                    if contributors:
                        status["private_result"]["contributors"] = contributors
                    if private[0].kind == EventKind.RESULT:
                        worker_id = self._board_worker(scope, record)
                        if worker_id:
                            status["private_result"]["agent_id"] = worker_id
                            router = getattr(self._butler, "router", None)
                            worker = router.get_agent(worker_id) if router else None
                            if worker:
                                status["private_result"]["agent_name"] = worker.name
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

    async def _contributor_evidence(
        self, task_id: str | None, pair: tuple[Any, Any] | None
    ) -> tuple[str, ...]:
        """Describe the explicitly assigned peer from durable task state."""

        if not task_id:
            return ()
        contributor = pair[1].id if pair else ""
        state = "unknown"
        peer_task_id = ""
        try:
            manager = self._butler._orchestrator._task_manager
            lead = await manager.get_task(task_id)
            peer_task_id = str(lead.input.get("_peer_task") or "") if lead else ""
            if peer_task_id:
                peer = await manager.get_task(peer_task_id)
                if peer:
                    contributor = contributor or peer.created_by
                    state = peer.status.value
        except Exception:  # noqa: BLE001, S110 - attribution must not change the result
            pass
        if not contributor and not peer_task_id:
            return ()
        evidence = [f"contributor:{contributor or 'unknown'}:{state}"]
        if peer_task_id:
            evidence.append(f"contributor-task:{peer_task_id}")
        return tuple(evidence)

    async def cancel_work(self, binding: PrincipalBinding, request_id: str) -> dict[str, Any]:
        """Reconcile first so completed work keeps its result, then forward intent."""
        await self.refresh_board(binding, request_id)
        receipt = self.cancel(binding, request_id)
        if receipt["cancel_requested"] and receipt["state"] in ("queued", "uncertain"):
            await self.refresh_board(binding, request_id)
            receipt["state"] = self.scoped_request(binding, request_id).state
        return receipt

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

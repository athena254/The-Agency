"""Butler gateway — receive messages, route to agents, return responses.

:class:`ButlerService` is the single entry point for conversational traffic:

1. Validate + truncate the inbound message.
2. Route to an :class:`Agent` (Jev decision model when configured, else
   LLM decision, else keyword).
3. Submit via :class:`AgencyOrchestrator`; the dispatcher/worker executes
   the task. A turn with no worker is reported queued, never executed
   inline.
4. Return the assigned agent's output verbatim — Butler does protocol
   work only. Typed turns carry the assessment notice separately.
5. Audit-log every step and persist the turn in memory.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agency.agents.assessment import (
    ExecutionAssessment,
    assessment_notice,
    bound_assessment,
    render_output,
)
from agency.agents.executor import ExecutionStatus
from agency.butler.commands import CommandError, CommandResult, ThreadCommands
from agency.butler.config import ButlerConfig, resolve_butler_llm_config
from agency.butler.context import ThreadContextEngine
from agency.butler.decision import JevDecisionModel, RoutingDecision, TypeSafeJevClient
from agency.butler.documents import DocumentError, load_base
from agency.butler.knowledge import augment_description, select_knowledge
from agency.butler.persona import PersonaFraming
from agency.butler.router import (
    FORGE_DRAFT_DOMAIN,
    FORGE_RELEASE_DOMAIN,
    ROUTING_REASON_CONTEXT_KEY,
    MessageRouter,
    NoEligibleAgentError,
    SelectionReason,
    agent_exclusion_reason,
    is_followup_message,
    partition_eligible_agents,
    pick_domain_agent,
    prior_domain_from_context,
)
from agency.butler.threads import Thread, ThreadMessage, ThreadStore, Workspace
from agency.factory.default_agents import DEFAULT_AGENT_DOMAINS, seed_default_agent_blueprints
from agency.gateway.profiles import CHANNEL_TONE_CONTEXT_KEY
from agency.kernel.audit import AuditEntry, AuditLog
from agency.kernel.identity import Agent, Capability, IdentitySource, Role
from agency.kernel.tasks import TaskStatus
from agency.llm.metered import MeteredDenied, MeteredError
from agency.memory.service.interfaces import MemoryBackend
from agency.memory.service.retrieval import RetrievalEngine
from agency.memory.service.scope import PrincipalScope
from agency.memory.service.types import MemoryItem, MemoryTier
from agency.orchestrator import (
    AgencyOrchestrator,
    ButlerTaskContext,
    _deterministic_arithmetic_output,
)
from agency.tools.base import BetaPrincipal

if TYPE_CHECKING:
    from agency.admission.models import OwnerExecutionGrant
    from agency.agents.factory_coding import (
        NativeCodingExecutor,
        NativeCodingHooks,
        NativeCodingOutcome,
        NativeCodingRequest,
    )
    from agency.board_scope import WorkBinding
    from agency.butler.board_context import BoardReader
    from agency.factory.prompts import PromptRegistry
    from agency.factory.service import AgentFactory
    from agency.gateway.bridge import ButlerGateway, ForgeDraft
    from agency.gateway.contract import PrincipalBinding
    from agency.lattice.api import Lattice
    from agency.llm.metered import MeteredModel
    from agency.prototype.forge_api import ForgeGateway
    from agency.tools.registry import ToolRegistry

log = structlog.get_logger(__name__)

LLMCallable = Callable[[str, dict[str, Any]], Any | Awaitable[Any]]

_DEFAULT_DOMAINS: tuple[str, ...] = DEFAULT_AGENT_DOMAINS

# --------------------------------------------------------------------------- #
# Fast path (LT-15/16): trivial direct-answer turns skip LLM routing,
# planner decomposition and persona re-voicing — one bound executor call.
#
# Eligibility is deliberately narrow and purely textual:
# * greeting: the whole message is a greeting;
# * exact reply: "Reply with exactly: X" (the requester pins the output);
# * deterministic arithmetic: a single binary expression (see
#   ``agency.orchestrator._deterministic_arithmetic_output``) — answered
#   locally with zero model calls (LT-16: the executor call alone took
#   24-34s live on provider queueing);
# * short factual ask: <=120 chars, a question (question word, trailing
#   "?", or an arithmetic expression) in a single short message.
# Anything multi-line, over 200 chars, or carrying multi-step / build /
# implement / fix markers is never eligible. Eligibility alone is not
# enough: :meth:`ButlerService._fast_direct_agent` additionally requires a
# confident keyword domain (or, for greeting/exact-reply patterns only, the
# pure keyword router). Everything else falls through untouched.
# --------------------------------------------------------------------------- #

_FAST_MAX_LEN = 200
_FAST_SHORT_LEN = 120
_FAST_GREETING_RE = re.compile(
    r"^(hi|hello|hey|greetings|good morning|good afternoon|good evening)\b[!. ]*$", re.IGNORECASE
)
_FAST_EXACT_REPLY_RE = re.compile(r"^reply\s+with\s+exactly\s*:?\s*\S", re.IGNORECASE)
_FAST_QUESTION_RE = re.compile(
    r"^(what|who|when|where|why|how|which|can you|could you|is|are|do|does)\b", re.IGNORECASE
)
_FAST_ARITHMETIC_RE = re.compile(r"\d\s*[-+*/x]\s*\d")
_FAST_MULTI_STEP_RE = re.compile(
    r"\b(first|then|steps?|multi[- ]step|implement|refactor|build|create|deploy|fix|debug"
    r"|write code|todo)\b",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- #
# Whole-turn deadline allocation (LE-8): ``ButlerConfig.timeout`` bounds the
# whole reply — context assembly, routing, the execution wait and persona
# framing — not just the execution wait. Context gets at most 20% of the
# budget, routing one cumulative 25% sub-deadline shared by the decision and
# LLM layers, execution the remainder, and persona whatever remains after
# execution. The monotonic deadline travels in the turn context under the
# reserved ``_turn_deadline`` key (callers may never supply it — it is popped
# at the turn boundary like ``_fast_direct``/``beta_principal``) so layers
# that only receive a context dict (``route()``, ``_execute_result()``) can
# clamp their waits without a signature change. Audit appends stay outside
# every slice: fail-closed audit must never be timed out silently.
# --------------------------------------------------------------------------- #

_TURN_CONTEXT_FRACTION = 0.20
_TURN_ROUTING_FRACTION = 0.25
_MIN_TURN_SLICE_S = 0.001
_TURN_DEADLINE_KEY = "_turn_deadline"

# A bare assent never approves anything: with an open draft it is ambiguous.
_BARE_AFFIRMATIONS = frozenset(
    {"yes", "y", "ok", "okay", "sure", "approve", "approved", "confirm", "do it", "go ahead"}
)


def is_bare_affirmation(text: str) -> bool:
    """True for a message that is only an assent - never an instruction."""
    stripped = text.strip().lower().rstrip("!.")
    while stripped.endswith(" please"):
        stripped = stripped[: -len(" please")].rstrip()
    return stripped in _BARE_AFFIRMATIONS


def _turn_deadline_from(context: Any) -> float | None:
    """Extract a validated monotonic turn deadline from a context dict."""
    if not isinstance(context, dict):
        return None
    value = context.get(_TURN_DEADLINE_KEY)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    deadline = float(value)
    return deadline if math.isfinite(deadline) else None


def _remaining_until(deadline: float) -> float:
    """Seconds left until ``deadline``, guarded so waits never go non-positive."""
    return max(_MIN_TURN_SLICE_S, deadline - time.monotonic())


def _fast_direct_eligible(message: str) -> bool:
    """Whether ``message`` matches a conservative simple-answer pattern."""
    text = message.strip()
    if not text or len(text) > _FAST_MAX_LEN:
        return False
    if "\n" in text or "```" in text or _FAST_MULTI_STEP_RE.search(text):
        return False
    if _FAST_GREETING_RE.match(text) or _FAST_EXACT_REPLY_RE.match(text):
        return True
    if len(text) > _FAST_SHORT_LEN:
        return False
    sentence_ends = len(re.findall(r"[.!?](?:\s|$)", text))
    if sentence_ends > 2:
        return False
    return bool(
        _FAST_QUESTION_RE.match(text) or text.endswith("?") or _FAST_ARITHMETIC_RE.search(text)
    )


@dataclass(frozen=True)
class ButlerReply:
    """A read-only conversational turn with an explicit execution status."""

    text: str
    status: str
    assessment: ExecutionAssessment | None = None
    task_id: str | None = None


@dataclass(frozen=True)
class _RememberedForgeDraft:
    """One owner's draft snapshot plus the facts a decision must check.

    ``thread_id`` is the thread the draft was created in and ``expires_at``
    its optional UTC expiry; both survive a restart in the durable mirror.
    """

    draft: ForgeDraft
    sequence: int
    thread_id: str = ""
    expires_at: datetime | None = None


def _as_utc(value: datetime) -> datetime:
    """Normalize a datetime; a naive value is UTC by contract."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _parse_expires_at(value: Any) -> datetime | None:
    """Parse a snapshot's optional ISO expiry (an invalid one is an unknown draft)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("expires_at must be an ISO timestamp")
    return _as_utc(datetime.fromisoformat(value))


@dataclass(frozen=True)
class ChannelTurnScope:
    """Server-only execution scope for one channel job.

    Built by the channel job consumer from the resolved route, profile and
    gateway ledger - never from message text or connector payload. It is not
    an identity grant: it narrows what this turn may do and lets the consumer
    persist dispatch state and observe cancellation.

    A scoped turn is bound to one thread: context assembles local-only
    (committed thread history and its rolling summary), shared-memory
    topical recall is skipped, and memory is never written outside the
    thread namespace.
    """

    allowed_domains: frozenset[str]
    cancel_check: Callable[[], bool] | None = None
    on_submitted: Callable[[str], None] | None = None
    # Presentation preset from the route profile (closed set); it is stamped
    # into the task context for the orchestrator and never grants anything.
    tone: str | None = None


@dataclass(frozen=True)
class ButlerTurn:
    """One routed turn with the agent that actually executed it.

    Transport adapters build their payloads from this single result. The
    agent is ``None`` only for deterministic thread commands, which never
    route or execute a task. ``task_id`` is present when execution created
    one. No adapter may route again to fill response metadata.
    """

    text: str
    status: str
    agent: Agent | None = None
    task_id: str | None = None
    thread_id: str | None = None
    # LE-7 turn receipt: caller-supplied request id from merged context,
    # and the thread's workspace (project label) when threaded.
    request_id: str | None = None
    project_id: str | None = None
    # Stable state a transport can render/reconnect on: completed, running,
    # uncertain, failed, queued. Set even when the reply deadline expires first.
    receipt_state: str = ""
    # Typed Forge draft when this turn created one (B-3); submission still
    # needs the separate explicit confirm action, never this turn.
    forge_draft: ForgeDraft | None = None
    # LE-11a failure receipt: sanitized error class/status on failed turns
    # only. Never exception text or provider bodies; ``None`` otherwise
    # (completed and timeout receipts carry no error fields).
    error_class: str | None = None
    error_status: int | None = None
    # Plan 1B: structured selection reason stamped during routing
    # (source/domain/chosen agent/eligible+excluded counts); ``None`` for
    # non-routed turns (commands/forge). Additive only.
    routing_reason: dict[str, Any] | None = None
    assessment_notice: str | None = None


class ButlerExecutionError(RuntimeError):
    """Non-completed orchestrator execution without raw output or secrets.

    Carries the durable receipt fields (``task_id``/``status``/
    ``error_class``/``error_status``) so a failed turn can name the task
    and transport adapters can surface class/status only — never the
    exception message or a provider body.
    """

    def __init__(
        self,
        message: str = "",
        *,
        task_id: str | None = None,
        status: str | None = None,
        error_class: str | None = None,
        error_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.status = status
        self.error_class = error_class
        self.error_status = error_status


class ButlerAuditError(RuntimeError):
    """A required audit acknowledgement is unavailable; effects may be uncertain."""

    def __init__(self) -> None:
        super().__init__("butler audit unavailable")


class ButlerService:
    """Conversational gateway over the orchestrator."""

    def __init__(
        self,
        config: ButlerConfig | None = None,
        orchestrator: AgencyOrchestrator | None = None,
        router: MessageRouter | None = None,
        audit_log: AuditLog | None = None,
        memory_store: MemoryBackend | None = None,
        llm: LLMCallable | None = None,
        thread_store: ThreadStore | None = None,
        factory: AgentFactory | None = None,
        prompt_registry: PromptRegistry | None = None,
        seed_authorizer: Callable[[str, str], bool] | None = None,
        seed_approver: str = "",
        task_cancel_authorizer: Callable[[str, str], bool] | None = None,
        forge_gateway: ButlerGateway | None = None,
        forge_job_gateway: ForgeGateway | None = None,
    ) -> None:
        self._config = config or ButlerConfig()
        # Optional human-board surface; app wiring opts in explicitly.
        self.board_enabled = False
        self._orchestrator = orchestrator or AgencyOrchestrator()
        self._router = router or MessageRouter()
        self._owns_audit = audit_log is None
        self._audit = audit_log if audit_log is not None else AuditLog(":memory:")
        # Share the orchestrator's memory store — one store, one truth.
        # (A standalone MemoryStore here was a second, separate DB.)
        self._memory = memory_store or self._orchestrator._memory_store
        self._memory_retrieval = RetrievalEngine(self._memory)
        self._threads = thread_store
        self._owns_threads = thread_store is None
        self._engine: ThreadContextEngine | None = None
        self._commands: ThreadCommands | None = None
        self._lattice: Lattice | None = None  # Will be set from orchestrator
        self._llm = llm
        self._decision_model: JevDecisionModel | None = None
        self._persona: PersonaFraming | None = None
        self._persona_disabled = False
        # Optional governed-seeding wiring: when a factory + prompt registry
        # are provided, default agents are factory-issued identities (see
        # ``agency.factory.default_agents``); the authorizer/approver pair is
        # mandatory then (fail closed). The caller owns the factory and must
        # wire its kernel/runtime registries to the orchestrator's registries
        # so issued identities are resolvable during execution.
        self._factory = factory
        self._prompt_registry = prompt_registry
        self._seed_authorizer = seed_authorizer
        self._seed_approver = seed_approver
        self._task_cancel_authorizer = task_cancel_authorizer
        self._log = structlog.get_logger(__name__)
        # Optional B-3 Forge handoff: the bridge gateway (drafter/approver)
        # and the Forge job gateway (submitter) are injected, never built
        # here — no second draft store. Drafts are remembered by
        # (owner_id, request_id) together with the DECISION_NEEDED sequence
        # they were drafted under, so a later explicit confirm approves and
        # submits that exact snapshot — never another owner's draft, and
        # never a snapshot bound to a different decision event.
        self._forge_gateway = forge_gateway
        self._forge_job_gateway = forge_job_gateway
        self._forge_drafts: dict[tuple[str, str], _RememberedForgeDraft] = {}
        self._started = False
        self._seeded = False
        self._orchestrator_active = False
        self._manifest_ids: set[str] = set()
        self._manifest_stamp: tuple[float, int] | None = None

    @property
    def lattice(self) -> Lattice | None:
        """Reference to the orchestrator's Lattice instance, if available."""
        if self._lattice is not None:
            return self._lattice
        if hasattr(self._orchestrator, "_lattice"):
            return self._orchestrator._lattice
        return None

    # ------------------------------------------------------------------ #
    # Properties
    # ------------------------------------------------------------------ #

    @property
    def config(self) -> ButlerConfig:
        """Active runtime configuration."""
        return self._config

    @property
    def router(self) -> MessageRouter:
        """Underlying message router."""
        return self._router

    @property
    def orchestrator(self) -> AgencyOrchestrator:
        """Underlying agency orchestrator."""
        return self._orchestrator

    @property
    def thread_store(self) -> ThreadStore:
        """Lazy persistent store; an injected store retains caller ownership."""
        if self._threads is None:
            memory_path = self._memory.db_path
            if memory_path == ":memory:":
                thread_path = ":memory:"
            else:
                path = Path(memory_path).with_name("threads.db")
                path.parent.mkdir(parents=True, exist_ok=True)
                thread_path = str(path)
            self._threads = ThreadStore(thread_path)
        return self._threads

    @property
    def thread_context_engine(self) -> ThreadContextEngine:
        """Layered per-thread context engine over the shared stores."""
        if self._engine is None:
            self._engine = ThreadContextEngine(self.thread_store, self._memory)
        return self._engine

    @property
    def commands(self) -> ThreadCommands:
        """Deterministic thread-command executor."""
        if self._commands is None:
            self._commands = ThreadCommands(self.thread_store, self.thread_context_engine)
        return self._commands

    def create_workspace(self, owner: str, title: str) -> Workspace:
        """Create a persistent workspace for a trusted caller identity."""
        return self.thread_store.create_workspace(owner, title)

    def create_thread(
        self, owner: str, workspace_id: str, title: str, parent_thread_id: str | None = None
    ) -> Thread:
        """Create an isolated thread (or provenance-only branch)."""
        return self.thread_store.create_thread(owner, workspace_id, title, parent_thread_id)

    def list_thread_messages(self, owner: str, thread_id: str) -> list[ThreadMessage]:
        """Read only the specified owner's thread history."""
        return self.thread_store.list_messages(owner, thread_id)

    def attach_forge_gateway(
        self, forge_gateway: ButlerGateway, forge_job_gateway: ForgeGateway | None = None
    ) -> None:
        """Wire the bridge gateway after construction (it wraps this service)."""
        self._forge_gateway = forge_gateway
        if forge_job_gateway is not None:
            self._forge_job_gateway = forge_job_gateway
            # Status reads project the live job state through the same surface.
            forge_gateway.attach_forge_jobs(forge_job_gateway)

    def _forge_draft_entry(
        self, binding: PrincipalBinding, request_id: str
    ) -> _RememberedForgeDraft | None:
        """The remembered draft, or its durable restart mirror (or None)."""
        entry = self._forge_drafts.get((binding.owner_id, request_id))
        if entry is not None:
            return entry
        store = getattr(self._forge_gateway, "_store", None)
        loaded = store.load_forge_draft(request_id, binding.owner_id) if store is not None else None
        if loaded is None:
            return None
        try:
            from agency.gateway.bridge import ForgeDraft

            raw, sequence = loaded
            data = json.loads(raw)
            draft = ForgeDraft(
                request_id=str(data["request_id"]),
                product=str(data["product"]),
                user_goal=str(data["user_goal"]),
                assumptions=tuple(str(v) for v in data["assumptions"]),
                acceptance=tuple(str(v) for v in data["acceptance"]),
                decision=str(data["decision"]),
            )
            thread_id = data.get("thread_id")
            entry = _RememberedForgeDraft(
                draft=draft,
                sequence=int(sequence),
                thread_id=thread_id if isinstance(thread_id, str) else "",
                expires_at=_parse_expires_at(data.get("expires_at")),
            )
        except Exception:  # noqa: BLE001 - a corrupt row is an unknown draft.
            return None
        self._forge_drafts[(binding.owner_id, request_id)] = entry
        return entry

    def reject_forge_draft(
        self, binding: PrincipalBinding, request_id: str, *, revision: int
    ) -> dict[str, Any]:
        """Explicit human rejection of one draft revision: nothing is queued.

        A rejected revision is spent: a fresh revision (a new draft turn) is
        required before any approval can submit.
        """
        if self._forge_gateway is None:
            raise RuntimeError("forge gateway not configured")
        entry = self._forge_draft_entry(binding, request_id)
        if entry is None:
            raise ValueError(f"unknown forge draft for request {request_id!r}")
        sequence = entry.sequence
        if int(revision) != sequence:
            raise ValueError(f"revision {revision} is not the current draft revision {sequence}")
        from agency.gateway.contract import EventKind

        store = getattr(self._forge_gateway, "_store", None)
        if store is not None:
            store.append_event(
                request_id,
                kind=EventKind.PROGRESS,
                text=f"Draft rejected at revision {sequence}.",
                published=False,
            )
        # The durable snapshot stays as history; readers derive the
        # effective (rejected) decision from the event log, and confirm
        # refuses this revision. Only the in-memory entry is spent here.
        self._forge_drafts.pop((binding.owner_id, request_id), None)
        return {"request_id": request_id, "rejected": True, "revision": sequence}

    def begin_forge_draft(
        self,
        binding: PrincipalBinding,
        request_id: str,
        message: str,
        thread_id: str = "",
        *,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Draft a work order through the gateway and remember it durably.

        The draft grants no scope and queues nothing; it only opens a
        revision for the owner to inspect and decide. ``thread_id`` and the
        optional ``expires_at`` (UTC, normalized) are recorded in the
        durable snapshot so a later decision from another thread or after
        expiry is refused.
        """
        if self._forge_gateway is None:
            raise RuntimeError("forge gateway not configured")
        from agency.gateway.contract import EventKind

        # A draft revision belongs to the request's owner: a foreign request ID
        # is the same not_found as an unknown one, before anything is written.
        self._forge_gateway.scoped_request(binding, request_id)
        draft = self._forge_gateway.draft_forge_work(request_id, message, thread_id)
        expiry = _as_utc(expires_at) if expires_at is not None else None
        store = getattr(self._forge_gateway, "_store", None)
        sequence = 1
        if store is not None:
            decisions = [
                e for e in store.events_since(request_id) if e.kind is EventKind.DECISION_NEEDED
            ]
            sequence = decisions[-1].sequence if decisions else 1
            store.save_forge_draft(
                request_id,
                binding.owner_id,
                json.dumps(
                    {
                        "request_id": draft.request_id,
                        "product": draft.product,
                        "user_goal": draft.user_goal,
                        "assumptions": list(draft.assumptions),
                        "acceptance": list(draft.acceptance),
                        "decision": draft.decision,
                        "thread_id": thread_id,
                        "expires_at": expiry.isoformat() if expiry is not None else None,
                    }
                ),
                sequence,
            )
        self._forge_drafts[(binding.owner_id, request_id)] = _RememberedForgeDraft(
            draft=draft, sequence=sequence, thread_id=thread_id, expires_at=expiry
        )
        return {
            "request_id": request_id,
            "revision": sequence,
            "digest": draft.fingerprint(),
            "product": draft.product,
            "decision": draft.decision,
            "user_goal": draft.user_goal,
            "assumptions": draft.assumptions,
            "acceptance": draft.acceptance,
        }

    def forge_draft_state(
        self, binding: PrincipalBinding, request_id: str
    ) -> dict[str, Any] | None:
        """Current revision, digest and summary of the caller's own draft.

        The decision is the *effective* one for this revision: a later
        rejection (or a published, i.e. approved, decision event) resolves
        the prompt instead of re-asking for confirmation.
        """
        entry = self._forge_draft_entry(binding, request_id)
        if entry is None:
            return None
        draft, sequence = entry.draft, entry.sequence
        decision = draft.decision
        store = getattr(self._forge_gateway, "_store", None) if self._forge_gateway else None
        if store is not None:
            try:
                events = store.events_since(request_id)
            except Exception:  # noqa: BLE001 - a read failure keeps the snapshot decision.
                events = []
            from agency.gateway.contract import EventKind

            if f"Draft rejected at revision {sequence}." in {e.text for e in events}:
                decision = "rejected"
            else:
                latest = next(
                    (e for e in reversed(events) if e.kind is EventKind.DECISION_NEEDED),
                    None,
                )
                if latest is not None and latest.published:
                    decision = "approved"
        return {
            "request_id": request_id,
            "revision": sequence,
            "digest": draft.fingerprint(),
            "product": draft.product,
            "decision": decision,
            "user_goal": draft.user_goal,
            "assumptions": draft.assumptions,
            "acceptance": draft.acceptance,
        }

    def decide_forge_draft(
        self,
        binding: PrincipalBinding,
        request_id: str,
        *,
        decision: str,
        revision: int,
        expected_digest: str,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        """Authenticated decision on one exact draft revision.

        Only the owner principal that created the draft can load it, and the
        binding is re-resolved and the request scoped before anything is
        recorded (a revoked binding cannot even reject). A decision made
        after the snapshot's expiry, or naming a different thread than the
        one the draft was created in, is refused. The revision and
        fingerprint must match the current draft, so an altered or
        cross-revision decision is refused too. Approving queues at most one
        job; a build approval never authorizes publication.
        """
        import hmac

        if decision not in ("approve", "reject"):
            raise ValueError("decision must be approve or reject")
        entry = self._forge_draft_entry(binding, request_id)
        if entry is None:
            raise KeyError(request_id)
        if self._forge_gateway is None:
            raise RuntimeError("forge gateway not configured")
        # Resolve the binding and scope the request now (the same
        # _scoped_record path approve_draft uses): a revoked or foreign
        # binding is refused before any decision - rejection included - is
        # recorded.
        self._forge_gateway._scoped_record(binding, request_id)
        if entry.expires_at is not None and datetime.now(UTC) >= entry.expires_at:
            raise ValueError("draft has expired; create a fresh revision")
        if thread_id is not None and thread_id != entry.thread_id:
            raise ValueError("decision thread does not match the draft thread")
        draft, sequence = entry.draft, entry.sequence
        if int(revision) != sequence:
            raise ValueError(f"revision {revision} is not the current draft revision {sequence}")
        if not hmac.compare_digest(str(expected_digest), draft.fingerprint()):
            raise ValueError("expected digest does not match the current draft")
        if decision == "reject":
            result = self.reject_forge_draft(binding, request_id, revision=sequence)
            return {**result, "decision": "reject"}
        return {**self.confirm_forge_draft(binding, request_id), "decision": "approve"}

    def confirm_forge_draft(self, binding: PrincipalBinding, request_id: str) -> dict[str, Any]:
        """Explicit human confirm: approve then submit the remembered draft.

        This is the *only* Butler-seam submission path and is separate from
        any chat turn. ``binding`` must be the caller/transport-verified
        principal (never derived from message text). The bridge's queued-job
        ledger plus Forge's submit-once receipt make a repeated confirm
        return the same job without queueing a second one. Fail closed when
        either gateway is unwired or the draft is unknown to this process.

        Kept deliberately: this is the submission primitive that
        :meth:`decide_forge_draft` (the HTTP decision surface) delegates to,
        and the durable replay tests exercise it directly. It performs no
        revision, digest, thread or expiry validation of its own, so every
        transport-facing caller must go through :meth:`decide_forge_draft`
        instead of calling this method.
        """
        if self._forge_gateway is None or self._forge_job_gateway is None:
            raise RuntimeError("forge gateway not configured")
        entry = self._forge_draft_entry(binding, request_id)
        if entry is None:
            raise ValueError(f"unknown forge draft for request {request_id!r}")
        draft, sequence = entry.draft, entry.sequence
        from agency.gateway.contract import EventKind

        store = getattr(self._forge_gateway, "_store", None)
        if store is not None:
            events = store.events_since(request_id)
            latest = max(
                (e.sequence for e in events if e.kind is EventKind.DECISION_NEEDED), default=0
            )
            if latest > sequence:
                # A newer revision exists; a review never transfers to it.
                self._forge_drafts.pop((binding.owner_id, request_id), None)
                raise ValueError("draft revision is stale; inspect the newest revision")
            if f"Draft rejected at revision {sequence}." in {e.text for e in events}:
                raise ValueError("draft revision was rejected; create a fresh revision")
        self._forge_gateway.approve_draft(binding, request_id, sequence)
        return self._forge_gateway.submit_approved_draft(
            binding, draft, self._forge_job_gateway, request_id=request_id
        )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        """Initialise stores and services, rolling back failed startup."""
        if self._started:
            return
        try:
            await self._audit.initialize()
            # The orchestrator alone initializes/closes its shared memory.
            self._orchestrator_active = True
            await self._orchestrator.start()
            if self._memory is not self._orchestrator._memory_store:
                await self._memory.initialize()
            self._lattice = self._orchestrator._lattice
            await self._ensure_default_agents()
            self.sync_manifest_agents()
            await self._startup_llm_check()
        except BaseException:
            try:
                await self.stop()
            except BaseException as exc:  # noqa: BLE001 — finish cleanup before re-raising.
                self._log.warning("butler.rollback_failed", error_type=type(exc).__name__)
            raise
        self._started = True
        self._log.info("butler.started")

    async def stop(self) -> None:
        """Stop the orchestrator; close only Butler-owned audit/thread stores."""
        self._started = False
        self._lattice = None
        self._engine = None
        self._commands = None
        error: BaseException | None = None
        if self._orchestrator_active:
            try:
                await self._orchestrator.stop()
            except BaseException as exc:  # noqa: BLE001 — finish cleanup before re-raising.
                error = exc
            else:
                self._orchestrator_active = False
        if self._owns_threads and self._threads is not None:
            try:
                self._threads.close()
            except BaseException as exc:  # noqa: BLE001 — finish cleanup before re-raising.
                if error is None:
                    error = exc
            else:
                self._threads = None
        if self._owns_audit:
            try:
                await self._audit.close()
            except BaseException as exc:  # noqa: BLE001 — finish cleanup before re-raising.
                if error is None:
                    error = exc
        if error is not None:
            raise error
        self._log.info("butler.stopped")

    async def _startup_llm_check(self) -> None:
        """Probe the resolved Butler LLM once at startup (Wave 4 item 3).

        Mode from ``BUTLER_LLM_STARTUP_CHECK``: ``fail`` | ``warn`` (default)
        | ``off``. A 401/403 in fail mode aborts startup naming the source
        var + provider (never key material); in warn mode it boots loudly.
        5xx/timeout/connect failures warn in every mode. Echo/none skip.
        """
        mode = os.environ.get("BUTLER_LLM_STARTUP_CHECK", "warn").strip().lower() or "warn"
        if mode not in ("fail", "warn", "off"):
            self._log.warning(
                "butler.llm_startup_check_invalid_mode", mode=mode, effective_mode="warn"
            )
            mode = "warn"
        if mode == "off" or not self._config.llm_enabled:
            return
        resolved = resolve_butler_llm_config(self._config)
        provider = resolved.provider
        if provider in ("", "none", "disabled", "off", "echo"):
            return
        http_providers = {"openai", "anthropic", "custom", "openrouter", "google", "gemini"}
        if provider not in http_providers and not resolved.base_url:
            self._log.debug("butler.llm_startup_check_skipped", provider=provider)
            return
        self._log.info(
            "butler.llm_resolved",
            provider=provider,
            model=resolved.model,
            source_var_name=resolved.source_var_name,
        )
        if not resolved.api_key:
            message = (
                "butler LLM startup check failed: no API key resolved "
                f"(source var {resolved.source_var_name!r}) for provider {provider!r}"
            )
            if mode == "fail":
                raise RuntimeError(message)
            self._log.warning(
                "butler.llm_startup_check",
                provider=provider,
                model=resolved.model,
                source_var_name=resolved.source_var_name,
                status="missing_key",
            )
            return
        try:
            import httpx
        except ImportError:
            self._log.warning("butler.llm_startup_check", provider=provider, status="no_httpx")
            return
        try:
            url, headers, payload = resolved.http_request("hi", 1)
        except ValueError:
            if mode == "fail":
                raise
            self._log.warning(
                "butler.llm_startup_check", provider=provider, status="invalid_endpoint"
            )
            return
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.post(url, headers=headers, json=payload)
        except Exception as exc:  # noqa: BLE001 — probe transport failures warn only.
            self._log.warning(
                "butler.llm_startup_check",
                provider=provider,
                model=resolved.model,
                source_var_name=resolved.source_var_name,
                status="probe_error",
                error_type=type(exc).__name__,
            )
            return
        status_code = int(getattr(response, "status_code", 0) or 0)
        if 200 <= status_code < 300:
            self._log.info(
                "butler.llm_startup_check",
                provider=provider,
                model=resolved.model,
                source_var_name=resolved.source_var_name,
                status="ok",
            )
            return
        if status_code in (401, 403):
            if mode == "fail":
                raise RuntimeError(
                    "butler LLM startup check failed: provider "
                    f"{provider!r} rejected the key from source var "
                    f"{resolved.source_var_name!r} (HTTP {status_code}); "
                    "fix that credential — no silent fallback is attempted"
                )
            self._log.warning(
                "butler.llm_startup_check",
                provider=provider,
                model=resolved.model,
                source_var_name=resolved.source_var_name,
                status=status_code,
            )
            return
        # 5xx and anything else: warn only, in every mode.
        self._log.warning(
            "butler.llm_startup_check",
            provider=provider,
            model=resolved.model,
            source_var_name=resolved.source_var_name,
            status=status_code or "probe_error",
        )

    async def _ensure_started(self) -> None:
        if not self._started:
            await self.start()

    async def _ensure_default_agents(self) -> None:
        """Seed one agent per default domain if the router/orchestrator is empty.

        Factory mode (a factory and prompt registry are wired): default agents
        are governed, factory-issued identities — an explicit seed authorizer
        and approver are mandatory (fail closed, no ungoverned fallback), so a
        seeding failure is loud and aborts startup. Legacy mode (no factory):
        plain ``register_agent`` agents as before.
        """
        if self._seeded:
            return
        existing = {a.domain.strip().lower() for a in self._router.list_agents()}
        try:
            orch_agents = await self._orchestrator.list_agents()
            existing |= {a.domain.strip().lower() for a in orch_agents}
        except Exception:  # noqa: BLE001 — optional seeding must not break startup.
            self._log.warning("butler.seed_list_failed")
        if self._factory is not None or self._prompt_registry is not None:
            self._seed_factory_agents(existing)
        else:
            await self._seed_legacy_agents(existing)
        self._seeded = True

    def _seed_factory_agents(self, existing: set[str]) -> None:
        """Register factory-issued default agents into the router."""
        if self._factory is None or self._prompt_registry is None:
            raise ValueError(
                "butler factory seeding requires both factory and prompt_registry (fail closed)."
            )
        if self._seed_authorizer is None or not self._seed_approver.strip():
            raise ValueError(
                "butler factory seeding requires an explicit seed_authorizer and "
                "seed_approver (fail closed; no self-approval)."
            )
        issued = seed_default_agent_blueprints(
            self._factory,
            self._prompt_registry,
            self._seed_authorizer,
            approver=self._seed_approver,
        )
        for domain, agent in issued.items():
            if domain in existing:
                continue
            self._router.register_agent(agent)
            self._log.info("butler.factory_agent_seeded", domain=domain, agent_id=agent.id)

    async def _seed_legacy_agents(self, existing: set[str]) -> None:
        """Seed the same approved roster through the typed internal adapter.

        There is no second, ungoverned creator here: every seeded identity
        carries the canonical Domain role and Factory-style source, so the
        shared admission gate can audit it in the kernel, runtime and router.
        """
        from agency.factory.default_agents import DEFAULT_AGENT_OWNER, default_agent_blueprint_id

        for domain in _DEFAULT_DOMAINS:
            if domain in existing:
                continue
            try:
                agent = await self._orchestrator.register_agent(
                    # Restart-stable canonical id (mirrors the factory path):
                    # without it every Butler start minted a fresh UUID and
                    # the Lattice agent mirror grew by one node per domain.
                    agent_id=default_agent_blueprint_id(domain),
                    name=f"{domain}-agent",
                    domain=domain,
                    capabilities=[domain, "respond"],
                    role=Role.DOMAIN,
                    owner_id=DEFAULT_AGENT_OWNER,
                    identity_source=IdentitySource.FACTORY_BLUEPRINT,
                )
                self._router.register_agent(agent)
                self._log.info("butler.agent_seeded", domain=domain, agent_id=agent.id)
            except Exception:  # noqa: BLE001 — continue seeding other domains.
                self._log.exception("butler.seed_failed", domain=domain)

    def sync_manifest_agents(self) -> int:
        """Register every installed-manifest agent with the router.

        The manifest (``data/agents/agents.yaml``) is the durable registry, so
        agents an operator adds or removes are picked up when the file changes
        (mtime + size), without a Butler restart. Returns the manifest count.
        """
        from agency.factory.manager import AGENTS_FILE, AgentManager
        from agency.kernel.policies import ActionClass

        path = Path(AGENTS_FILE)
        try:
            stat = path.stat()
        except OSError:
            stamp: tuple[float, int] | None = None
        else:
            stamp = (stat.st_mtime, stat.st_size)
        if stamp == self._manifest_stamp:
            return len(self._manifest_ids)
        rows = AgentManager(path=path).load() if stamp is not None else []
        wanted = {row.id for row in rows}
        removed = self._manifest_ids - wanted
        for agent_id in sorted(removed):
            self._router.unregister_agent(agent_id)
        for row in rows:
            self._router.register_agent(
                Agent(
                    id=row.id,
                    name=row.name,
                    domain=row.domain,
                    capabilities=[Capability(name=row.id, max_level=ActionClass.L0_OBSERVATION)],
                    metadata={"prompt_id": row.prompt_id, "manifest_role": row.role.value},
                    role=row.role,
                    owner_id=row.owner_id,
                    parent_id=row.parent_id,
                    identity_source=row.identity_source,
                )
            )
        self._manifest_ids = wanted
        self._manifest_stamp = stamp
        self._log.info("butler.manifest_synced", agents=len(wanted), removed=len(removed))
        return len(wanted)

    # ------------------------------------------------------------------ #
    # Core API
    # ------------------------------------------------------------------ #

    async def handle_message(
        self,
        message: str,
        sender: str,
        context: dict[str, Any],
        *,
        memory_enabled: bool = True,
        beta_principal: BetaPrincipal | None = None,
        commands_enabled: bool = False,
    ) -> str:
        """String compatibility API: return the reply text of one turn.

        Transports that need response metadata must call
        :meth:`handle_message_turn` instead so they report the agent that
        actually ran, from the same single routing decision.
        """
        turn = await self.handle_message_turn(
            message,
            sender,
            context,
            memory_enabled=memory_enabled,
            beta_principal=beta_principal,
            commands_enabled=commands_enabled,
        )
        # Text-only consumers (including Telegram) still need runtime warnings.
        if turn.assessment_notice:
            return turn.text + "\n\n" + turn.assessment_notice
        return turn.text

    async def handle_message_turn(
        self,
        message: str,
        sender: str,
        context: dict[str, Any],
        *,
        memory_enabled: bool = True,
        beta_principal: BetaPrincipal | None = None,
        commands_enabled: bool = False,
        factory_enabled: bool = False,
        channel_scope: ChannelTurnScope | None = None,
        board_turn: Any = None,
    ) -> ButlerTurn:
        """Validate and execute one turn; return typed, honest metadata.

        Anonymous channels disable memory. Only trusted in-process admission
        may supply ``beta_principal``; beta execution is dormant and rejected
        before startup, routing or persistence.

        ``commands_enabled`` opts a trusted channel into deterministic thread
        commands and the persisted active-thread fallback. Unauthenticated
        channels must leave it off: commands create and mutate owner state.
        """
        if beta_principal is not None and not isinstance(beta_principal, BetaPrincipal):
            raise TypeError("beta_principal must be a BetaPrincipal")
        if beta_principal is not None:
            raise RuntimeError("beta execution disabled: policy, budget and audit gates missing")
        if channel_scope is not None:
            if not isinstance(channel_scope, ChannelTurnScope):
                raise TypeError("channel_scope must be a ChannelTurnScope")
            # A channel turn never runs thread commands (they create and
            # mutate owner state) whatever the transport asked for.
            commands_enabled = False
        await self._ensure_started()
        # LE-8: the whole-turn reply deadline clock starts here, right
        # after startup. Audit appends below stay outside every slice.
        turn_budget = float(self._config.timeout)
        turn_deadline = time.monotonic() + turn_budget
        # Pick up manifest changes (agents added/removed) before routing.
        self.sync_manifest_agents()
        if not message or not message.strip():
            raise ValueError("message must not be empty.")
        text = message.strip()
        if len(text) > self._config.max_message_length:
            self._log.warning(
                "butler.message_truncated",
                length=len(text),
                max_length=self._config.max_message_length,
            )
            text = text[: self._config.max_message_length]

        merged: dict[str, Any] = {**context, "sender": sender}
        merged.pop("beta_principal", None)  # Context is data, never an identity channel.
        for field in (
            "board",
            "board_context",
            "board_scope",
            "work_scope",
            "board_evidence",
            "board_turn",
        ):
            merged.pop(field, None)
        merged.pop("memory_context", None)  # Recalled memory is never caller-supplied.
        # LE-18: the prior-turn domain is stamped server-side from thread
        # history below; caller-supplied copies are never trusted.
        merged.pop("_prior_domain", None)
        merged.pop("prior_domain", None)
        merged.pop(ROUTING_REASON_CONTEXT_KEY, None)  # Stamped server-side during routing.
        merged.pop(_TURN_DEADLINE_KEY, None)  # The turn deadline is never caller-supplied.
        merged[_TURN_DEADLINE_KEY] = turn_deadline
        # Channel presentation style is server-stamped from the route profile:
        # a caller copy is always dropped, and only a channel scope may set it.
        merged.pop(CHANNEL_TONE_CONTEXT_KEY, None)
        if channel_scope is not None and channel_scope.tone is not None:
            merged[CHANNEL_TONE_CONTEXT_KEY] = channel_scope.tone
        thread_id = merged.get("thread_id")
        if thread_id is not None:
            # Authorize before routing, recalling, executing, or writing anything.
            self.thread_store.get_thread(sender, thread_id)
        # LE-7 receipt id for every turn kind (command, routed, forge).
        raw_request_id = merged.get("request_id")
        request_id = (
            raw_request_id if isinstance(raw_request_id, str) and raw_request_id.strip() else None
        )
        if (
            # Conversational draft controls are enabled only on channels
            # with verified bindings: channel_scope is built by the channel
            # consumer after the route, principal and thread are rechecked.
            # Every other channel uses the authenticated HTTP draft and
            # decision surface, so the chat shortcut is retired there.
            channel_scope is not None
            and self._forge_gateway is not None
            and is_bare_affirmation(text)
        ):
            open_drafts = sorted(rid for (owner, rid) in self._forge_drafts if owner == sender)
            if open_drafts:
                # Never approve from a bare assent: an exact revision + digest
                # decision is required on the decision surface.
                return ButlerTurn(
                    text=(
                        "I won't treat 'yes' as an approval. Open drafts: "
                        + ", ".join(open_drafts)
                        + ". Decide an exact draft on the decision surface, where "
                        "the revision and digest are checked."
                    ),
                    status="clarification",
                    thread_id=thread_id,
                    request_id=request_id,
                    receipt_state="clarification",
                )
        started = datetime.now(UTC)

        # Deterministic conversation commands run before any routing. They are
        # opt-in per call so unauthenticated channels (public HTTP) can never
        # create or mutate thread state.
        await self._audit_append(
            agent=None,
            action="butler.request",
            result="received",
            target="converse",
            evidence={"message_length": len(text)},
        )
        context_workspace = merged.get("workspace_id")
        context_workspace = (
            context_workspace
            if isinstance(context_workspace, str) and context_workspace.strip()
            else None
        )
        # The private bridge consumes direct chat before dispatch. A deployment
        # without that bridge must never send an opt-out to a specialist.
        from agency.system_knowledge import BUTLER_ONLY

        if BUTLER_ONLY.match(text):
            return ButlerTurn(
                text="Butler only is unavailable in this mode. No task submitted.",
                status="command",
                thread_id=thread_id,
                request_id=request_id,
            )
        parsed = ThreadCommands.parse(text) if commands_enabled else None
        if parsed is not None:
            command, args = parsed
            command_result = await self._run_command(
                sender, command, args, started, workspace_id=context_workspace
            )
            command_thread_id = command_result.thread_id or thread_id
            return ButlerTurn(
                text=command_result.text,
                status="command",
                thread_id=command_thread_id,
                receipt_state="completed",
                request_id=request_id,
                project_id=self._thread_project_id(sender, command_thread_id),
            )

        # Effective thread: an explicit authorized thread_id wins; otherwise a
        # persisted active thread applies only when the caller opted into
        # conversational commands (trusted channels).
        if thread_id is None and commands_enabled:
            active = self.thread_store.get_active_thread(sender, context_workspace)
            if active is not None:
                thread_id = active.id

        if channel_scope is not None and thread_id is None:
            # A channel turn is server-only scoped to one bound thread: with
            # no thread there is no demonstrable memory isolation (sender-
            # global recall and writes would leak across conversations), so
            # the turn is refused before routing or any memory access.
            await self._audit_append(
                agent=None,
                action="butler.channel_scope",
                result="thread_required",
                target=None,
                evidence={"message_length": len(text)},
            )
            return self._unavailable_turn(
                sender,
                None,
                request_id,
                "This channel request is not bound to a conversation thread.",
            )

        # Explicit staffing requests take precedence over Forge keywords in the job.
        if channel_scope is None and board_turn is None:
            from agency.agents.staffing import is_staffing_request

            if is_staffing_request(text):
                if not factory_enabled or len(message.strip()) > len(text):
                    return self._unavailable_turn(
                        sender,
                        thread_id,
                        request_id,
                        "A complete request in authenticated owner chat is required.",
                    )
                try:
                    child = await self._orchestrator.submit_staffing_request(text, actor=sender)
                except PermissionError:
                    return self._unavailable_turn(
                        sender,
                        thread_id,
                        request_id,
                        "This caller or domain is not authorized for staffing.",
                    )
                except (ValueError, KeyError, RuntimeError) as exc:
                    self._log.warning("butler.staffing_rejected", reason=type(exc).__name__)
                    return self._unavailable_turn(
                        sender,
                        thread_id,
                        request_id,
                        "The system could not assign this job. Check the domain, profile and worker availability.",
                    )
                child_id = child.task_id
                agent = self._orchestrator._identity_registry.get_required(child.created_by)
                output = (child.output or {}).get("summary")
                ok = (
                    child.status.value == "completed"
                    and isinstance(output, str)
                    and bool(output.strip())
                )
                reply = str(output) if ok else "The specialist did not return a completed result."
                if thread_id:
                    self.thread_store.append_message(sender, thread_id, "user", text)
                    self.thread_store.append_message(sender, thread_id, "assistant", reply)
                state = "completed" if ok else "failed"
                return ButlerTurn(
                    text=reply,
                    status=state,
                    receipt_state=state,
                    agent=agent,
                    task_id=child_id,
                    thread_id=thread_id,
                    request_id=request_id,
                    project_id=self._thread_project_id(sender, thread_id),
                )

        # B-3 Forge intents are deterministic and pre-empt routing/execution.
        # Butler performs no Forge work itself (plan §1B row 2): drafting,
        # approval and release live on the gateway surface, so the turn only
        # states that and points the requester there.
        forge_domain = self._router.detect_domain(text)
        if forge_domain in (FORGE_DRAFT_DOMAIN, FORGE_RELEASE_DOMAIN):
            if channel_scope is not None:
                # Inline Forge is disabled for channel turns: the gateway
                # surface owns drafting, approval and release.
                await self._audit_append(
                    agent=None,
                    action="butler.forge_draft"
                    if forge_domain == FORGE_DRAFT_DOMAIN
                    else "butler.forge_release",
                    result="channel_unavailable",
                    target=thread_id,
                    evidence={
                        "message_length": len(text),
                        "duration_s": (datetime.now(UTC) - started).total_seconds(),
                    },
                )
                return self._unavailable_turn(
                    sender,
                    thread_id,
                    request_id,
                    "Forge is not available on this channel: use the Forge gateway surface.",
                )
            forge_turn = await self._forge_gateway_directive(
                sender, text, thread_id, forge_domain, started
            )
            return replace(
                forge_turn,
                request_id=request_id,
                project_id=self._thread_project_id(sender, forge_turn.thread_id),
            )

        engine = self.thread_context_engine if thread_id is not None else None

        # Recall earlier conversation with this sender so the agent has
        # continuity (parity with OpenClaw/Hermes). Best-effort — never
        # blocks the turn.
        # Context slice (LE-8): at most 20% of the turn budget; on expiry
        # the turn continues with empty context.
        context_deadline = min(
            turn_deadline,
            time.monotonic() + _TURN_CONTEXT_FRACTION * turn_budget,
        )
        if engine is not None:
            # One source per turn: layered thread context only — sender-global
            # memory is never blended into a thread's prompt. A channel turn is
            # server-only scoped: it assembles local-only (committed thread
            # history and its rolling summary), so shared-memory topical recall
            # can never reach another thread's or the sender's global memory.
            assert thread_id is not None  # engine is non-None only with a thread.
            try:
                assembled = await asyncio.wait_for(
                    engine.assemble(sender, thread_id, text, local_only=channel_scope is not None),
                    timeout=_remaining_until(context_deadline),
                )
                memory_context = assembled.render()
            except TimeoutError:
                self._log.warning("butler.context_timeout", layer="thread")
                memory_context = ""
            except Exception as exc:
                if channel_scope is None:
                    raise
                # A channel turn degrades to empty history: an unavailable
                # engine never reopens a broader recall path.
                self._log.warning(
                    "butler.context_unavailable",
                    layer="thread",
                    error_type=type(exc).__name__,
                )
                memory_context = ""
        elif memory_enabled:
            try:
                memory_context = await asyncio.wait_for(
                    self._recall_history(sender, text),
                    timeout=_remaining_until(context_deadline),
                )
            except TimeoutError:
                self._log.warning("butler.context_timeout", layer="recall")
                memory_context = ""
        else:
            memory_context = ""
        if board_turn is not None:
            from agency.butler.board_context import ChannelBoardTurn

            if type(board_turn) is not ChannelBoardTurn or board_turn.scope.thread_id != thread_id:
                raise ValueError("Unverified board scope")
            evidence = await board_turn.context(text, max(0, turn_deadline - time.monotonic()))
            if evidence:
                memory_context = "\n".join(filter(None, [memory_context, evidence]))
        if memory_context:
            merged["memory_context"] = memory_context

        # LE-18: stamp the prior turn's domain (from the last user message
        # already in this thread) so a signal-free follow-up can inherit it
        # in route() instead of defaulting to a specialist. The current
        # message is not persisted yet, so thread history is exactly the
        # prior turns. Best-effort: never blocks the turn.
        if thread_id is not None:
            self._stamp_prior_domain(merged, sender, thread_id)

        # Fast path (LT-15/16): an eligible trivial turn is routed by the
        # keyword router alone and stamped server-side on the stored task
        # context so the orchestrator executes one direct subtask instead
        # of planner decomposition. Caller-supplied copies of the marker
        # are always stripped first. Everything else uses the public
        # routing seam below, unchanged.
        merged.pop("_fast_direct", None)
        try:
            replacement = (
                board_turn.replacement_agent if board_turn and board_turn.defer_result else None
            )
            pair = board_turn.pair if board_turn and board_turn.defer_result else None
            if pair:
                replacement = pair[0]
            fast_agent, fast_reason = (
                (None, None) if replacement else await self._fast_direct_agent(text)
            )
            fast_direct = fast_agent is not None
            if fast_direct:
                merged["_fast_direct"] = True

            # Public routing seam: embedders and tests may monkeypatch route().
            # Decision-model metadata is audited by the decision path itself as a
            # dedicated ``butler.decision`` entry (metadata only — spec §21).
            agent = replacement or fast_agent or await self.route(text, merged)
        except NoEligibleAgentError as exc:
            # Plan 1B: no eligible worker -- explicit no-agent outcome on the
            # existing failed-turn path, never a fallback to an ineligible agent.
            reason = exc.reason.to_dict()
            await self._audit_append(
                agent=None,
                action="butler.route",
                result="no_eligible_agent",
                target=None,
                evidence={"message_length": len(text), "routing_reason": reason},
            )
            self._log.warning("butler.no_eligible_agent", excluded=len(exc.reason.excluded))
            response = "Sorry, no eligible agent is available to handle that request right now."
            if channel_scope is not None:
                return self._unavailable_turn(
                    sender,
                    thread_id,
                    request_id,
                    "No eligible specialist is available on this channel.",
                )
            self._persist_forge_turn(sender, thread_id, text, response)
            return ButlerTurn(
                text=response,
                status="failed",
                agent=None,
                thread_id=thread_id,
                receipt_state="failed",
                request_id=request_id,
                project_id=self._thread_project_id(sender, thread_id),
                routing_reason=reason,
            )
        # Plan 1B: lift the stamped selection reason off the context before
        # execution so it never persists into the durable task context.
        # Fast-direct turns stamp no context reason; synthesize the keyword
        # reason for the turn receipt instead.
        routing_reason_obj = merged.pop(ROUTING_REASON_CONTEXT_KEY, None)
        routing_reason: dict[str, Any] | None = (
            routing_reason_obj
            if isinstance(routing_reason_obj, dict)
            else self._stamp_routing_reason(
                merged, source="keyword", domain=agent.domain.strip().lower(), chosen=agent
            )
        )
        if not isinstance(routing_reason_obj, dict):
            merged.pop(ROUTING_REASON_CONTEXT_KEY, None)
        await self._audit_append(
            agent=agent.id,
            action="butler.route",
            result="routed",
            target=agent.id,
            # Non-fast evidence stays byte-identical to the pre-fast-path
            # shape (pinned by test_default_config_audit_evidence_unchanged);
            # only the fast path additionally records ``fast_reason``.
            evidence=(
                {
                    "message_length": len(text),
                    "fast_direct": True,
                    "fast_reason": fast_reason,
                }
                if fast_direct
                else {"message_length": len(text)}
            ),
        )

        if channel_scope is not None:
            # Recheck the route's specialist list before anything is
            # dispatched: the profile is the channel's authority, the router
            # roster is not.
            if agent.domain.strip().lower() not in channel_scope.allowed_domains:
                await self._audit_append(
                    agent=agent.id,
                    action="butler.channel_scope",
                    result="specialist_not_allowed",
                    target=agent.id,
                    evidence={"message_length": len(text)},
                )
                return self._unavailable_turn(
                    sender,
                    thread_id,
                    request_id,
                    "The assigned specialist is not allowed on this channel.",
                )
            if not getattr(self._orchestrator, "has_dispatcher", False):
                await self._audit_append(
                    agent=agent.id,
                    action="butler.channel_scope",
                    result="dispatcher_unavailable",
                    target=agent.id,
                    evidence={"message_length": len(text)},
                )
                return self._unavailable_turn(
                    sender,
                    thread_id,
                    request_id,
                    "Channel execution is unavailable: no dispatcher is running.",
                )

        # Execution slice (LE-8): the remainder of the whole-turn budget
        # after context and routing. The deadline governs waiting only.
        # The durable task keeps running after a timeout, so the receipt
        # below can name its ID.
        task_holder: dict[str, str] = {}
        task_id: str | None = None
        receipt_state = "failed"
        error_class: str | None = None
        error_status: int | None = None
        notice: str | None = None
        exec_kwargs: dict[str, Any] = {"task_holder": task_holder}
        if board_turn is not None and board_turn.defer_result and channel_scope is None:
            exec_kwargs["defer_result"] = True
        if channel_scope is not None:
            # Only a channel turn gets the scope: legacy doubles and embedders
            # that override _execute_result with the old signature stay valid.
            exec_kwargs["channel_scope"] = channel_scope
        # Resolve the workspace from the authorized thread, never the request body.
        # Every memory-enabled thread turn is principal-stamped (thread
        # ownership was authorized above), not only gateway/channel turns:
        # otherwise the unwired HTTP path silently loses scoped tool memory
        # and its completed-task summary instead of binding them per owner.
        turn_context = ButlerTaskContext(merged)
        if pair:
            turn_context.peer = pair[1].id
        if memory_enabled and thread_id:
            thread = self.thread_store.get_thread(sender, thread_id)
            key = json.dumps(["butler", sender, thread.workspace_id, thread_id]).encode()
            turn_context.principal = PrincipalScope(
                sender, "local", hashlib.sha256(key).hexdigest()
            )
        execution = asyncio.create_task(
            self._execute_result(agent, text, turn_context, **exec_kwargs)
        )
        execution.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
        try:
            # LE-13b (fix-2): ``_execute_result`` returns the execution status
            # alongside the body. A non-completed execution keeps its partial
            # body but must stamp a failed turn/receipt — never "completed".
            # Older double/stub ``_execute_result`` implementations return a
            # bare ``(output, task_id)`` pair; those default to completed so
            # their contract is unchanged.
            exec_result = await asyncio.wait_for(
                asyncio.shield(execution), timeout=_remaining_until(turn_deadline)
            )
            response, task_id, *exec_tail = exec_result
            if len(exec_tail) > 3 and isinstance(exec_tail[3], str):
                notice = exec_tail[3]
            task_id = task_id or task_holder.get("task_id") or None
            exec_status = exec_tail[0] if exec_tail else "completed"
            if exec_status == "completed":
                result = "completed"
                receipt_state = "completed"
            elif exec_status == "queued":
                # No worker/dispatcher claimed the persisted task: keep the
                # submission, report the durable queue link explicitly.
                result = "queued"
                receipt_state = "queued"
            elif exec_status == "blocked":
                result = receipt_state = "blocked"
            elif exec_status == "cancelled":
                result = "cancelled"
                receipt_state = "cancelled"
            else:
                result = "failed"
                receipt_state = "failed"
                raw_error_class = exec_tail[1] if len(exec_tail) > 1 else None
                error_class = (
                    raw_error_class
                    if isinstance(raw_error_class, str) and raw_error_class
                    else "ButlerExecutionError"
                )
                raw_error_status = exec_tail[2] if len(exec_tail) > 2 else None
                error_status = raw_error_status if type(raw_error_status) is int else None
                self._log.warning(
                    "butler.execute_failed_status", task_id=task_id, status=exec_status
                )
        except (ButlerAuditError, MeteredDenied, MeteredError):
            raise
        except TimeoutError as exc:
            task_id = task_holder.get("task_id") or None
            receipt_state = "running" if task_id else "uncertain"
            reference = f" (task {task_id}, still running)" if task_id else ""
            response = (
                f"Still working; the {self._config.timeout:g}s reply deadline was reached"
                f"{reference}. Check by task ID; do not resend."
            )
            result = "timeout"
            self._log.warning(
                "butler.execute_timeout", error_type=type(exc).__name__, task_id=task_id
            )
        except Exception as exc:  # noqa: BLE001 — execution errors become a failed turn.
            # LE-11a failure receipt: keep the durable task link published
            # at submit time, and surface only the sanitized error
            # class/status — never ``str(exc)`` or a provider body.
            task_id = task_holder.get("task_id") or getattr(exc, "task_id", None) or None
            error_class = getattr(exc, "error_class", None) or type(exc).__name__
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            if type(status_code) is int:
                error_status = status_code
            elif isinstance(exc, ButlerExecutionError) and type(exc.error_status) is int:
                error_status = exc.error_status
            reference = f" (task {task_id})" if task_id else ""
            response = f"Sorry, I could not process that request.{reference}"
            result = "failed"
            self._log.warning("butler.execute_failed", error_type=type(exc).__name__)

        # Preserve the worker body verbatim in the turn, thread and memory.
        framing = "disabled"

        await self._audit_append(
            agent=agent.id,
            action="butler.handle_message",
            result=result,
            target=agent.id,
            evidence={
                "message_length": len(text),
                # Count the complete text reply, including the separator and
                # runtime warning that handle_message adds for text channels.
                "response_length": len(response) + (2 + len(notice) if notice else 0),
                "duration_s": (datetime.now(UTC) - started).total_seconds(),
                "framing": framing,
            },
        )
        if thread_id is not None and engine is not None:
            # Persist the conversation only after required gateway acknowledgement.
            # These stores are still independent, not a cross-store transaction.
            self.thread_store.append_message(sender, thread_id, "user", text)
            self.thread_store.append_message(sender, thread_id, "assistant", response)
            await engine.record_turn(sender, thread_id, text, response)
            await self._maybe_summarize(sender, thread_id)
        elif thread_id is not None:
            self.thread_store.append_message(sender, thread_id, "user", text)
            self.thread_store.append_message(sender, thread_id, "assistant", response)
        elif memory_enabled and (channel_scope is None or thread_id is not None):
            await self._store_turn(sender, agent, text, response)
        return ButlerTurn(
            text=response,
            status=result,
            agent=agent,
            task_id=task_id,
            thread_id=thread_id,
            receipt_state=receipt_state,
            request_id=request_id,
            project_id=self._thread_project_id(sender, thread_id),
            error_class=error_class,
            error_status=error_status,
            routing_reason=routing_reason,
            assessment_notice=notice,
        )

    async def cancel_task(self, task_id: str, *, principal: str) -> bool:
        """Cancel durable work only with an explicit authorizer.

        This is deliberately separate from the reply deadline: a timeout
        detaches the waiter and never calls this method. Without a configured
        authorizer (or an orchestrator that exposes cancel) the answer is no.
        """
        if not task_id.strip() or not principal.strip() or self._task_cancel_authorizer is None:
            return False
        if self._task_cancel_authorizer(principal, task_id) is not True:
            return False
        cancel = getattr(self._orchestrator, "cancel_task", None)
        if not callable(cancel):
            return False
        result = cancel(task_id)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

    async def handle_owner_coding(
        self,
        request: NativeCodingRequest,
        *,
        grant: OwnerExecutionGrant,
        model: MeteredModel,
        executor: NativeCodingExecutor,
        hooks: NativeCodingHooks,
    ) -> NativeCodingOutcome:
        """Forward only the complete admitted native sidecar; no legacy context/tools."""
        from pathlib import Path

        from agency.admission.models import OwnerExecutionGrant, PilotError
        from agency.agents.factory_coding import NativeCodingExecutor, NativeCodingRequest
        from agency.butler.threads import ThreadStore

        if (
            type(grant) is not OwnerExecutionGrant
            or type(request) is not NativeCodingRequest
            or type(executor) is not NativeCodingExecutor
            or type(self._threads) is not ThreadStore
            or self._owns_threads
        ):
            raise PilotError("forbidden")
        grant.__post_init__()
        lease = grant.lease
        if Path(self._threads.db_path).resolve() != Path(grant.budget._store._db_path).resolve():
            raise PilotError("forbidden")
        saved = await grant.budget._store.get_coding_record(
            lease.principal, lease.task_id, request.binding.workspace_id
        )
        grant.__post_init__()
        if (
            saved is None
            or saved.request != request.request
            or saved.binding != request.binding
            or saved.admission.state != "RUNNING"
            or saved.admission.request_id != lease.request_id
            or saved.binding.owner_id != lease.principal.owner_id
        ):
            raise PilotError("forbidden")
        try:
            self._threads.get_thread(lease.principal.owner_id, saved.binding.thread_id)
        except KeyError:
            raise PilotError("not_found") from None
        return await executor.execute(request, grant=grant, model=model, hooks=hooks)

    @staticmethod
    async def handle_workspace_message(
        binding: WorkBinding,
        reader: BoardReader,
        model: Callable[[str, str], Awaitable[str]],
    ) -> str:
        """Only the scoped dispatcher supplies a metered model and verified reader."""
        from agency.work_coordinator import classify_request

        scope = binding.scope()
        purpose = "how_to" if binding.message.lower().startswith("how ") else "status"
        evidence = await reader.context(scope, binding.message, purpose=purpose)
        if classify_request(binding.message) == "retrieval" and (
            not evidence or evidence == "Board status unavailable."
        ):
            return "Board status unavailable."
        answer = await model(binding.message, evidence)
        reader.authorize(scope)
        return answer

    async def handle_owner_message(
        self,
        message: str,
        thread_id: str,
        *,
        grant: OwnerExecutionGrant,
        model: MeteredModel,
        registry: ToolRegistry,
    ) -> ButlerReply:
        """Carry an admitted turn with thread-local context; never start legacy services."""
        import json

        from agency.admission.models import OwnerExecutionGrant, PilotError

        if type(grant) is not OwnerExecutionGrant or self._threads is None or self._owns_threads:
            raise PilotError("forbidden")
        grant.__post_init__()
        row = await grant.budget._store.get_request(grant.lease.principal, grant.lease.request_id)
        grant.__post_init__()
        if row.task_id != grant.lease.task_id or row.thread_id != thread_id:
            raise PilotError("forbidden")
        owner = grant.lease.principal.owner_id
        try:
            self._threads.get_thread(owner, thread_id)
            context = await self.thread_context_engine.assemble(
                owner, thread_id, message, local_only=True
            )
        except KeyError:
            raise PilotError("not_found") from None
        memory = json.dumps(context.render(), ensure_ascii=False)
        if getattr(self, "board_enabled", False):
            from agency.butler.board_context import owner_context

            evidence = await owner_context(grant.budget._store._db_path, owner, thread_id)
            grant.__post_init__()
            if evidence:
                memory += "\n" + evidence
        result = await self._orchestrator.execute_owner_request(
            message,
            grant=grant,
            model=model,
            registry=registry,
            memory_context=memory,
        )
        if result.task_id != row.task_id or result.status is not ExecutionStatus.COMPLETED:
            raise PilotError("conflict")
        text = render_output(result.output)
        assessment = bound_assessment(
            result.assessment,
            task_id=row.task_id or "",
            execution_status=result.status.value,
            output=text,
        )
        if assessment is None:
            raise PilotError("conflict")
        return ButlerReply(text, result.status.value, assessment, result.task_id)

    async def handle_isolated_message(
        self,
        message: str,
        sender: str,
        *,
        history: list[dict[str, str]] | None = None,
    ) -> ButlerReply:
        """Run a read-only, tool-free, memory-free turn for a local caller.

        Unlike :meth:`handle_message`, this path deliberately does **not**:

        * recall or persist memory (``memory_enabled=False`` alone is not
          enough — the tool driver could still reach ``memory_query`` /
          ``memory_write``),
        * run the tool driver, so no tool is reachable even if the model asks,
        * mirror the private text to the Lattice,
        * read or write per-owner threads,
        * accept caller-supplied context, scope or privilege.

        ``history`` — when the local adapter passes it — is the adapter's own
        in-memory record of earlier turns of the same local chat session. It
        is embedded in the model prompt for continuity only and is never
        written anywhere.

        Only the fixed ``sender`` chosen by the local adapter is forwarded. A
        :class:`ButlerReply` carries the real execution status so the caller
        can fail closed instead of showing a failed turn as success.
        """
        await self._ensure_started()
        # LE-8 (shared helper, trivial here): the isolated path shares the
        # whole-turn deadline — routing reads it from the context and the
        # execution wait below clamps to what remains. There is no context
        # assembly or persona slice on this path.
        turn_deadline = time.monotonic() + float(self._config.timeout)
        if not message or not message.strip():
            raise ValueError("message must not be empty.")
        text = message.strip()
        if len(text) > self._config.max_message_length:
            self._log.warning(
                "butler.message_truncated",
                length=len(text),
                max_length=self._config.max_message_length,
            )
            text = text[: self._config.max_message_length]

        # No caller-supplied context is trusted; only the fixed sender.
        merged: dict[str, Any] = {"sender": sender, _TURN_DEADLINE_KEY: turn_deadline}
        started = datetime.now(UTC)
        await self._audit_append(
            agent=None,
            action="butler.isolated_request",
            result="received",
            target="isolated",
            evidence={"message_length": len(text)},
        )
        try:
            agent = await self.route(text, merged)
        except NoEligibleAgentError as exc:
            await self._audit_append(
                agent=None,
                action="butler.route_isolated",
                result="no_eligible_agent",
                target=None,
                evidence={"message_length": len(text), "routing_reason": exc.reason.to_dict()},
            )
            return ButlerReply(
                text="Sorry, no eligible agent is available to handle that request right now.",
                status="failed",
            )
        await self._audit_append(
            agent=agent.id,
            action="butler.route_isolated",
            result="routed",
            target=agent.id,
            evidence={"message_length": len(text)},
        )

        status = "failed"
        reply_text = "Sorry, I could not process that request."
        assessment = None
        task_id = None
        # The reserved deadline is consumed by routing above; never hand
        # it to the isolated execution context.
        merged.pop(_TURN_DEADLINE_KEY, None)
        try:
            result = await asyncio.wait_for(
                self._orchestrator.converse_isolated(
                    text, agent.id, context=merged, history=history
                ),
                timeout=_remaining_until(turn_deadline),
            )
            status = str(result.status.value)
            output = result.output
            reply_text = render_output(output)
            task_id = getattr(result, "task_id", None)
            assessment = bound_assessment(
                getattr(result, "assessment", None),
                task_id=task_id or "",
                execution_status=status,
                output=output,
            )
        except (ButlerAuditError, MeteredDenied, MeteredError):
            raise
        except TimeoutError as exc:
            status = "timeout"
            reply_text = f"Request timed out after {self._config.timeout:g}s. Please try again."
            self._log.warning("butler.isolated_timeout", error_type=type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 — never surface raw exception text or stack.
            status = "failed"
            self._log.warning("butler.isolated_failed", error_type=type(exc).__name__)

        # Sanitized audit: message/response bodies are never persisted here.
        await self._audit_append(
            agent=agent.id,
            action="butler.handle_isolated_message",
            result=status,
            target=agent.id,
            evidence={
                "message_length": len(text),
                "response_length": len(reply_text),
                "duration_s": (datetime.now(UTC) - started).total_seconds(),
            },
        )
        return ButlerReply(text=reply_text, status=status, assessment=assessment, task_id=task_id)

    def _persist_forge_turn(
        self, sender: str, thread_id: str | None, user_text: str, response: str
    ) -> None:
        if thread_id is not None:
            self.thread_store.append_message(sender, thread_id, "user", user_text)
            self.thread_store.append_message(sender, thread_id, "assistant", response)

    async def _forge_gateway_directive(
        self,
        sender: str,
        user_text: str,
        thread_id: str | None,
        domain: str,
        started: datetime,
    ) -> ButlerTurn:
        """Point a Forge intent at the gateway; do no Forge work in this turn.

        Drafting, owner approval and release are gateway-surface actions
        (``ButlerGateway``/Forge), not chat-turn work: this turn only returns
        the explicit directive and persists it in the thread (plan §1B row 2).

        Kept as an intent guard, not a draft control: it creates, approves
        and submits nothing, and it stops a Forge intent from executing as an
        ordinary task. Channel turns never reach it - inline Forge stays
        disabled for channel turns (the channel job plan), so they keep the
        caller's explicit unavailable refusal.
        """
        draft = domain == FORGE_DRAFT_DOMAIN
        response = (
            "Forge drafting is handled by the gateway, not by this chat turn: "
            "no draft was created and no job was submitted. Next action: "
            "POST /v1/forge/drafts with {request_id, message, thread_id} to create "
            "the draft, then POST /v1/forge/drafts/{request_id}/decision with "
            "{decision, revision, expected_digest} to approve or reject it. "
            "Approval queues at most one job; it never authorizes release."
            if draft
            else (
                "Release is handled by the gateway, not by this chat turn: "
                "nothing was shipped, deployed, or submitted. Decision required: "
                "use the Forge gateway release surface and make an explicit owner "
                "release decision before anything is released."
            )
        )
        await self._audit_append(
            agent=None,
            action="butler.forge_draft" if draft else "butler.forge_release",
            result="gateway_directed",
            target=thread_id,
            evidence={
                "message_length": len(user_text),
                "duration_s": (datetime.now(UTC) - started).total_seconds(),
            },
        )
        self._persist_forge_turn(sender, thread_id, user_text, response)
        # "command" is the existing deterministic-turn semantic that permits
        # agent=None at the HTTP boundary (the gateway maps it to a completed
        # RESULT receipt). This turn routes and executes nothing.
        return ButlerTurn(
            text=response,
            status="command",
            agent=None,
            task_id=None,
            thread_id=thread_id,
            receipt_state="completed",
        )

    def _unavailable_turn(
        self, sender: str, thread_id: str | None, request_id: str | None, text: str
    ) -> ButlerTurn:
        """A truthful "nothing ran" receipt: no agent, no task, no fallback."""
        return ButlerTurn(
            text=text,
            status="unavailable",
            agent=None,
            task_id=None,
            thread_id=thread_id,
            receipt_state="failed",
            request_id=request_id,
            project_id=self._thread_project_id(sender, thread_id),
        )

    def _thread_project_id(self, sender: str, thread_id: str | None) -> str | None:
        """Project label for a receipt: the thread's workspace, owner-scoped.

        Mirrors the gateway bridge (``gateway/bridge.py``): the label comes
        from the stored thread, never from caller input. ``None`` when the
        turn is unthreaded or the thread cannot be resolved for this sender.
        """
        if thread_id is None:
            return None
        try:
            return self.thread_store.get_thread(sender, thread_id).workspace_id or None
        except (KeyError, ValueError):
            return None

    async def _run_command(
        self,
        sender: str,
        command: str,
        args: str,
        started: datetime,
        workspace_id: str | None = None,
    ) -> CommandResult:
        """Execute a parsed command; errors become user-visible replies."""
        outcome = "ok"
        try:
            command_result = self.commands.execute(sender, command, args, workspace_id=workspace_id)
        except CommandError as exc:
            command_result = CommandResult(handled=False, text=str(exc))
            outcome = "error"
        command_code = command if command in {"new", "threads", "switch", "current"} else "unknown"
        await self._audit_append(
            agent=None,
            action="butler.command",
            result=outcome,
            target=f"/{command_code}",
            evidence={
                "command": command_code,
                "duration_s": (datetime.now(UTC) - started).total_seconds(),
            },
        )
        return command_result

    async def _maybe_summarize(self, owner: str, thread_id: str) -> None:
        """Compress older turns into the rolling summary (deterministic).

        Runs once a thread holds at least two full windows of messages;
        the newest window stays verbatim. Best-effort: summary failures
        never fail the turn.
        """
        try:
            engine = self.thread_context_engine
            count = self.thread_store.count_messages(owner, thread_id)
            if count >= engine.window * 2:
                engine.summarize_prefix(owner, thread_id)
        except Exception:  # noqa: BLE001 — summarization must not block turns.
            self._log.debug("butler.summarize_failed", thread_id=thread_id)

    def _stamp_prior_domain(self, merged: dict[str, Any], sender: str, thread_id: str) -> None:
        """Stamp ``_prior_domain`` from the last user turn in ``thread_id``.

        The domain is recomputed with the deterministic keyword router over
        the prior user text (thread messages record no agent/domain). Forge
        pseudo-domains are not stamped: they are handled pre-routing and
        have no domain agent to inherit to. Failures only lose inheritance;
        they never block or fail the turn.
        """
        try:
            messages = self.thread_store.list_messages(sender, thread_id)
        except Exception:  # noqa: BLE001 — inheritance is best-effort context.
            self._log.debug("butler.prior_domain_failed", thread_id=thread_id)
            return
        prior_users = [m.content for m in messages if m.role == "user"]
        if not prior_users:
            return
        domain = self._router.detect_domain(prior_users[-1])
        if domain is None or domain in (FORGE_DRAFT_DOMAIN, FORGE_RELEASE_DOMAIN):
            return
        merged["_prior_domain"] = domain

    async def _fast_direct_agent(self, text: str) -> tuple[Agent | None, str | None]:
        """Return the keyword-routed agent for an eligible simple turn.

        Eligibility is a function of ``(text, decision_enabled, roster)``
        only — :func:`_fast_direct_eligible` on the text, the config flag,
        and the router roster — and is history-independent by construction:
        no thread or memory context is consulted, so variance across
        restarts comes from roster composition, never from prior turns.

        ``(None, None)`` means "not fast": the caller must use the full
        :meth:`route` chain (decision model / LLM router / keyword).
        A keyword-detected domain with no owning agent also falls through,
        as does any eligible text when a decision model is configured.
        Only greeting/exact-reply/deterministic-arithmetic patterns may
        fast-path without an owning keyword domain, and they use the pure
        keyword router — never an LLM call. (Arithmetic matters here:
        "what is" detects the research domain, so an arithmetic ask on a
        roster without a research agent would otherwise miss the fast
        path entirely.)

        The second element is the audit ``fast_reason`` for the branch
        taken: ``domain:<d>``, ``greeting``, ``exact``, or ``arithmetic``.
        """
        if self._config.decision_enabled or not _fast_direct_eligible(text):
            return None, None
        domain = self._router.detect_domain(text)
        if domain is not None:
            picked = pick_domain_agent(self._router.list_agents(), domain, text)
            if picked is not None:
                return picked, f"domain:{domain}"
        if _FAST_GREETING_RE.match(text):
            return await self._router.route(text, {}), "greeting"
        if _FAST_EXACT_REPLY_RE.match(text):
            return await self._router.route(text, {}), "exact"
        if _deterministic_arithmetic_output(text) is not None:
            return await self._router.route(text, {}), "arithmetic"
        return None, None

    def _stamp_routing_reason(
        self,
        context: dict[str, Any],
        *,
        source: str,
        domain: str | None,
        chosen: Agent | None,
    ) -> dict[str, Any]:
        """Stamp the structured selection reason into ``context``; return it."""
        eligible, excluded = partition_eligible_agents(self._router.list_agents())
        reason = SelectionReason(
            source=source,
            domain=domain,
            chosen_agent_id=chosen.id if chosen is not None else None,
            eligible_count=len(eligible),
            excluded=excluded,
        ).to_dict()
        if isinstance(context, dict):
            context[ROUTING_REASON_CONTEXT_KEY] = reason
        return reason

    async def route(self, message: str, context: dict[str, Any]) -> Agent:
        """Select the handling agent, preferring the decision model when configured."""
        agent, _decision = await self._route_with_decision(message, context)
        return agent

    async def _route_with_decision(
        self, message: str, context: dict[str, Any]
    ) -> tuple[Agent, RoutingDecision | None]:
        """Route and return the agent plus any decision-model outcome.

        Order: decision model (when ``decision_enabled``) → LE-18
        deterministic intents/follow-up inheritance → naive LLM →
        keyword router. The decision model never raises into the turn; any
        failure defers to the existing chain, which stays untouched.
        """
        # Direct HTTP callers may route without handle_message; audit needs
        # the stores initialized exactly like any other entry point.
        await self._ensure_started()
        await self._audit_append(
            agent=None,
            action="butler.route_intent",
            result="pending",
            target="routing",
            evidence={"message_length": len(message)},
        )
        # Routing slice (LE-8): ONE cumulative sub-deadline shared by the
        # decision and LLM layers — at most ``routing_timeout``, and at
        # most 25% of the whole-turn budget when a turn deadline is
        # threaded through the context. Each layer waits only for what
        # remains of the shared sub-deadline; expiry falls back to the
        # keyword router. Direct ``route()`` callers without a deadline
        # keep the plain ``routing_timeout`` sub-budget.
        routing_slice = float(self._config.routing_timeout)
        turn_deadline = _turn_deadline_from(context)
        if turn_deadline is not None:
            routing_slice = min(
                routing_slice,
                _TURN_ROUTING_FRACTION * float(self._config.timeout),
            )
        routing_deadline = time.monotonic() + routing_slice
        if turn_deadline is not None:
            routing_deadline = min(routing_deadline, turn_deadline)
        # Explicit leading @handle wins before any model fallback: the
        # operator named a target, so resolution is a registry lookup
        # (agent id, canonical "<handle>-agent", name slug, or domain),
        # never a classifier guess. An unmatched handle is reported and
        # the ordinary chain decides.
        stripped = message.lstrip()
        if stripped.startswith("@"):
            first_token = stripped.split(maxsplit=1)[0]
            handle = first_token[1:].strip(",.;:!?").lower()
            if handle:
                registered = self._router.list_agents()
                eligible, _excluded = partition_eligible_agents(registered)

                def _name_slug(agent: Agent) -> str:
                    return re.sub(r"[^a-z0-9]+", "-", agent.name.lower()).strip("-")

                matched = next(
                    (
                        agent
                        for agent in eligible
                        if agent.id.strip().lower() in (handle, f"{handle}-agent")
                        or _name_slug(agent) == handle
                    ),
                    None,
                )
                if matched is None:
                    matched = pick_domain_agent(registered, handle, message)
                if matched is not None:
                    self._log.info("butler.explicit_handle_routed", handle=handle)
                    self._stamp_routing_reason(
                        context, source="explicit-handle", domain=matched.domain, chosen=matched
                    )
                    return matched, None
                self._log.warning("butler.explicit_handle_unresolved", handle=handle)
        if self._config.decision_enabled:
            try:
                decision = await asyncio.wait_for(
                    self._decide(message, context),
                    timeout=_remaining_until(routing_deadline),
                )
            except TimeoutError:
                self._log.warning("butler.routing_timeout", layer="decision")
                decision = None
            if decision is not None:
                # Dedicated decision audit entry: metadata only, never message
                # content (spec §21). Fired exactly when a decision resolves.
                await self._audit_append(
                    agent=None,
                    action="butler.decision",
                    result=decision.source,
                    target=decision.domain,
                    evidence={
                        "decision_source": decision.source,
                        "confidence": decision.confidence,
                        "judgments": dict(decision.judgments),
                    },
                )
                picked = pick_domain_agent(self._router.list_agents(), decision.domain, message)
                if picked is not None:
                    self._log.info(
                        "butler.decision_routed",
                        source=decision.source,
                        domain=decision.domain,
                        confidence=decision.confidence,
                    )
                    self._stamp_routing_reason(
                        context, source="decision", domain=decision.domain, chosen=picked
                    )
                    return picked, decision
                self._log.warning("butler.decision_unresolved", domain=decision.domain)
        # LE-18 deterministic intents pre-empt the naive LLM router: the
        # live classifier chose research for a python-function ask and coding
        # for an explanation/follow-up, so prompt-only fixes are not enough
        # for these request shapes. The guard sits after the decision model
        # (whose wiring/audit semantics are pinned by its own suite) and
        # before the LLM layer. A leading @mention keeps its explicit
        # semantics and is never pre-empted. A follow-up with no domain
        # signal of its own inherits the server-stamped prior domain (see
        # _stamp_prior_domain); otherwise the chain is untouched
        # (decision -> deterministic -> LLM router -> keyword router).
        if not message.lstrip().startswith("@"):
            det_domain = self._router.deterministic_domain(message)
            det_source = "deterministic"
            if det_domain is None:
                prior_domain = prior_domain_from_context(context)
                if (
                    prior_domain is not None
                    and is_followup_message(message)
                    and self._router.detect_domain(message) is None
                ):
                    det_domain = prior_domain
                    det_source = "follow-up-inherit"
            if det_domain is not None:
                picked = pick_domain_agent(self._router.list_agents(), det_domain, message)
                if picked is not None:
                    self._log.info("butler.deterministic_routed", domain=det_domain)
                    self._stamp_routing_reason(
                        context, source=det_source, domain=det_domain, chosen=picked
                    )
                    return picked, None
        llm = self._llm or self._build_llm_from_config()
        if llm is not None:
            try:
                domain = await asyncio.wait_for(
                    self._llm_route(llm, message, context),
                    timeout=_remaining_until(routing_deadline),
                )
                if domain:
                    picked = pick_domain_agent(self._router.list_agents(), domain, message)
                    if picked is not None:
                        self._log.info("butler.llm_routed", domain=domain)
                        self._stamp_routing_reason(
                            context, source="llm", domain=domain, chosen=picked
                        )
                        return picked, None
                    self._log.warning("butler.llm_unknown_domain", domain=domain)
            except TimeoutError:
                self._log.warning("butler.routing_timeout", layer="llm")
            except (ButlerAuditError, MeteredDenied, MeteredError):
                raise
            except Exception as exc:  # noqa: BLE001 — ordinary legacy failures may fall back.
                self._log.warning("butler.llm_route_failed", error_type=type(exc).__name__)
        agent = await self._router.route(message, context)
        return agent, None

    # ------------------------------------------------------------------ #
    # Decision-model routing (Jev System 1)
    # ------------------------------------------------------------------ #

    def _build_decision_model(self) -> JevDecisionModel | None:
        """Construct the configured decision model lazily, exactly once."""
        if self._decision_model is not None:
            return self._decision_model
        if not self._config.decision_enabled:
            return None
        self._decision_model = JevDecisionModel(
            TypeSafeJevClient(model=self._config.jev_model),
            self._router,
            signal_threshold=self._config.jev_signal_threshold,
            uncertain_low=self._config.jev_uncertain_low,
        )
        return self._decision_model

    async def _decide(self, message: str, context: dict[str, Any]) -> RoutingDecision | None:
        """Run the decision model; any failure defers (never raises into the turn)."""
        try:
            model = self._build_decision_model()
            if model is None:
                return None
            return await model.decide(message, context, self._router.list_agents())
        except Exception as exc:  # noqa: BLE001 — decision failures fall back, never fail the turn.
            self._log.warning("butler.decision_failed", error_type=type(exc).__name__)
            return None

    # ------------------------------------------------------------------ #
    # Persona framing (presentation-only)
    # ------------------------------------------------------------------ #

    def _ensure_persona(self) -> PersonaFraming | None:
        """Build the persona framer lazily, exactly once.

        Retained after §1A.3 removed framing from the turn path: the
        turn path no longer calls this (agent output is delivered
        verbatim), but the lazily built framer backs the ``_persona``
        attribute other surfaces read (persona-document inventory).
        Unusable documents disable it permanently. A missing SOUL.md,
        the persona contract, is a deployment problem and is logged loudly.
        """
        if self._persona_disabled:
            return None
        if self._persona is None:
            try:
                documents = load_base()
            except DocumentError as exc:
                self._persona_disabled = True
                detail = str(exc)
                if "SOUL.md" in detail and "missing" in detail:
                    self._log.warning("butler.persona_soul_missing", error_type=type(exc).__name__)
                else:
                    self._log.warning("butler.persona_docs_unusable", error_type=type(exc).__name__)
                return None
            self._persona = PersonaFraming(
                self._llm or self._build_llm_from_config(),
                documents,
                max_output=self._config.persona_max_output,
            )
        return self._persona

    async def execute(
        self,
        agent: Agent,
        message: str,
        context: dict[str, Any],
        *,
        beta_principal: BetaPrincipal | None = None,
    ) -> str:
        """Run a turn; the string API stays compatible with existing callers.

        LE-13b: this string-only surface has no status channel, so a
        non-completed execution raises :class:`ButlerExecutionError`
        (fail-fast, as before for empty outputs) instead of returning a
        success-looking partial body. Typed callers that want the partial
        body use :meth:`handle_message_turn`, which reports ``failed``.
        """
        exec_result = await self._execute_result(
            agent, message, context, beta_principal=beta_principal
        )
        output, task_id, *exec_tail = exec_result
        exec_status = exec_tail[0] if exec_tail else "completed"
        if exec_status != "completed":
            raw_error_class = exec_tail[1] if len(exec_tail) > 1 else None
            raw_error_status = exec_tail[2] if len(exec_tail) > 2 else None
            raise ButlerExecutionError(
                f"Task execution failed with status: {exec_status}",
                task_id=task_id,
                # Receipt status is a string field; coerce only a present
                # value so None stays None (never "None").
                status=str(exec_status) if exec_status is not None else None,
                error_class=raw_error_class
                if isinstance(raw_error_class, str) and raw_error_class
                else "ButlerExecutionError",
                error_status=raw_error_status if type(raw_error_status) is int else None,
            )
        # The legacy string API has no separate metadata channel.
        if len(exec_tail) > 3 and isinstance(exec_tail[3], str):
            return output + "\n\n" + exec_tail[3]
        return output

    async def _execute_result(
        self,
        agent: Agent,
        message: str,
        context: dict[str, Any],
        beta_principal: BetaPrincipal | None = None,
        *,
        task_holder: dict[str, str] | None = None,
        defer_result: bool = False,
        channel_scope: ChannelTurnScope | None = None,
    ) -> tuple[str, str | None, str, str | None, int | None, str | None]:
        """Run a turn and return output, durable task ID and execution status.

        LE-13b (fix-2): the returned tuple is ``(output, task_id, status,
        error_class, error_status, notice)``. A non-completed execution no longer
        raises here merely for having a body — callers decide: the typed
        turn path preserves the partial body under a ``failed`` receipt,
        while the string ``execute()`` API re-raises as
        :class:`ButlerExecutionError`. ``error_class``/``error_status`` are
        ``None`` on completion and the structured fields otherwise.

        Refuse beta before creating a task on the legacy registry. Context and
        sender are never identity grants.
        """
        if beta_principal is not None and not isinstance(beta_principal, BetaPrincipal):
            raise TypeError("beta_principal must be a BetaPrincipal")
        if beta_principal is not None:
            raise RuntimeError("beta execution disabled: policy, budget and audit gates missing")
        if agent_exclusion_reason(agent):
            raise ValueError("The selected identity cannot perform Agency work.")
        # LE-8: consume the reserved turn deadline here (popped like the
        # other server-stamped context keys) so it never persists into the
        # durable task context; the dispatcher wait below clamps to it.
        turn_deadline = _turn_deadline_from(context)
        if isinstance(context, dict):
            context.pop(_TURN_DEADLINE_KEY, None)
        await self._audit_append(
            agent=agent.id,
            action="butler.execute_intent",
            result="pending",
            target=agent.id,
            evidence={"message_length": len(message)},
        )
        # Agency knowledge rides in the task description: the orchestrator's
        # strict execution context drops caller-supplied prompt-side keys, so
        # the description is the only channel into the agent's prompt. The
        # block is labelled context-only and bounded (see butler.knowledge).
        knowledge_block = select_knowledge(message)
        if channel_scope and channel_scope.cancel_check and channel_scope.cancel_check():
            await self._audit_append(
                agent=agent.id,
                action="butler.execute",
                result="cancelled",
                target=agent.id,
                evidence={"phase": "before_submission"},
            )
            return "Cancelled.", None, "cancelled", None, None, None
        task = await self._orchestrator.submit_task(
            title=f"Butler message from {context.get('sender', 'unknown')}",
            description=augment_description(message, knowledge_block),
            agent_id=agent.id,
            context=context
            if isinstance(context, ButlerTaskContext)
            else ButlerTaskContext(context),
        )
        if task_holder is not None:
            # Publish the link before waiting so a reply-deadline timeout can
            # still return a stable receipt.
            task_holder["task_id"] = task.task_id
        if channel_scope is not None and channel_scope.on_submitted is not None:
            # Durable dispatch state (submitted + task key) before any wait:
            # a restart reconciles this task instead of submitting again.
            channel_scope.on_submitted(task.task_id)
        # ``has_dispatcher`` is looked up defensively: test double orchestrators
        # (and older embedders) predate the queue consumer.
        if getattr(self._orchestrator, "has_dispatcher", False):
            if defer_result:
                await self._audit_append(
                    agent=agent.id,
                    action="butler.execute",
                    result="queued",
                    target=task.task_id,
                    evidence={"task_id": task.task_id},
                )
                return (
                    (
                        f"Submitted to {agent.name} with {context.peer}."
                        if isinstance(context, ButlerTaskContext) and context.peer
                        else f"Submitted to {agent.name}. Ask for an update here anytime."
                    ),
                    task.task_id,
                    "queued",
                    None,
                    None,
                    None,
                )
            # One execution authority: the dispatcher claims and runs the task
            # (bounded by the caller's turn timeout); this coroutine just
            # awaits the terminal state and reads the stored result payload.
            cancelled = False
            if channel_scope is not None:
                final, cancelled = await self._await_channel_task(
                    task.task_id, turn_deadline, channel_scope
                )
            elif turn_deadline is not None:
                final = await self._orchestrator.wait_task_result(
                    task.task_id, timeout=_remaining_until(turn_deadline)
                )
            else:
                final = await self._orchestrator.wait_task_result(task.task_id)
            raw_assessment = final.output.get("assessment")
            assessment = None
            if isinstance(raw_assessment, dict):
                try:
                    assessment = ExecutionAssessment.model_validate(raw_assessment)
                except (ValueError, TypeError):
                    assessment = None
            output_text = str(
                final.output.get("summary", "") or final.output.get("partial_answer", "") or ""
            )
            output = render_output(output_text)
            notice: str | None = assessment_notice(
                bound_assessment(
                    assessment,
                    task_id=task.task_id,
                    execution_status=final.status.value,
                    output=output_text,
                )
            )
            status_value = final.status.value
            error_class: str | None = None
            error_status: int | None = None
            if final.status is not TaskStatus.COMPLETED:
                await self._audit_append(
                    agent=agent.id,
                    action="butler.execute",
                    result=final.status.value,
                    target=task.task_id,
                    evidence={"task_id": task.task_id},
                )
                self._log.warning(
                    "butler.execute_failed_status",
                    agent_id=agent.id,
                    task_id=task.task_id,
                    status=final.status.value,
                )
                # LE-11b + LE-13b: structured facts from the terminal output
                # dict (never parsed out of the string ``error`` field),
                # extracted whether or not a partial body survives. Status
                # propagates to the caller instead of raising here.
                raw_error_class = (
                    final.output.get("error_class") if isinstance(final.output, dict) else None
                )
                raw_error_status = (
                    final.output.get("error_status") if isinstance(final.output, dict) else None
                )
                error_class = (
                    raw_error_class
                    if isinstance(raw_error_class, str) and raw_error_class
                    else "ButlerExecutionError"
                )
                error_status = raw_error_status if type(raw_error_status) is int else None
            if cancelled:
                # The worker confirmed the stop: report cancellation rather
                # than the failure status the cancelled runner left behind.
                status_value = "cancelled"
                output = "Cancelled."
                notice = None
                error_class = None
                error_status = None
        else:
            # No worker/dispatcher is running: the task was persisted above
            # but this gateway turn never executes it (plan §1B row 2). Keep
            # the submission and report the durable queue link explicitly.
            status_value = "queued"
            notice = None
            output = (
                f"Worker unavailable: your request was queued as task {task.task_id} "
                "and has not been executed. It will run when a worker is available."
            )
            error_class = None
            error_status = None
            self._log.warning("butler.worker_unavailable", task_id=task.task_id)
        await self._audit_append(
            agent=agent.id,
            action="butler.execute",
            result=status_value,
            target=task.task_id,
            evidence={"task_id": task.task_id, "output_length": len(output)},
        )
        self._log.info(
            "butler.executed", agent_id=agent.id, task_id=task.task_id, status=status_value
        )
        return output, task.task_id, status_value, error_class, error_status, notice

    async def _await_channel_task(
        self, task_id: str, turn_deadline: float | None, channel_scope: ChannelTurnScope
    ) -> tuple[Any, bool]:
        """Wait for one dispatched channel task, honouring cancellation.

        Returns ``(final_task, cancelled)``. ``cancelled`` is True only when
        the worker was actually stopped (never merely because a cancel was
        requested): a late completion keeps its truthful status.
        """
        while True:
            if channel_scope.cancel_check is not None and channel_scope.cancel_check():
                stopped = await self._stop_channel_task(task_id)
                final = await self._observe_terminal(task_id, turn_deadline)
                if final is None:
                    raise RuntimeError("channel task outcome unavailable")
                cancelled = bool(
                    stopped and final is not None and final.status is not TaskStatus.COMPLETED
                )
                return final, cancelled
            slice_s = 0.25 if turn_deadline is None else min(0.25, _remaining_until(turn_deadline))
            try:
                return await asyncio.wait_for(
                    self._orchestrator.wait_task_result(task_id), timeout=slice_s
                ), False
            except TimeoutError:
                if turn_deadline is not None and time.monotonic() >= turn_deadline:
                    raise

    async def _stop_channel_task(self, task_id: str) -> bool:
        """Stop a dispatched channel task; True only when it cannot produce a result.

        A live runner owned by this process's dispatcher is cancelled (the
        executor fences its own terminal write); a still-pending task is
        terminalized so no worker can claim it later. A task owned by another
        process, or one already finished, returns False: its outcome is
        observed, never claimed.
        """
        cancel = getattr(self._orchestrator, "cancel_task", None)
        if callable(cancel):
            return bool(await cancel(task_id))
        # Compatibility with injected channel adapters lacking the public API.
        dispatcher = getattr(self._orchestrator, "_dispatcher", None)
        in_flight = getattr(dispatcher, "_in_flight", None)
        running = in_flight.get(task_id) if isinstance(in_flight, dict) else None
        if running is not None and not running.done():
            running.cancel()
            return True
        manager = getattr(self._orchestrator, "_task_manager", None)
        task = await manager.get_task(task_id) if manager is not None else None
        if manager is not None and task is not None and task.status is TaskStatus.PENDING:
            await manager.update_status(
                task_id, TaskStatus.FAILED, error="cancelled before execution"
            )
            return True
        return False

    async def _observe_terminal(self, task_id: str, turn_deadline: float | None) -> Any:
        """Read the task until it is terminal (bounded by the turn deadline)."""
        manager = getattr(self._orchestrator, "_task_manager", None)
        if manager is None:
            return None
        while True:
            task = await manager.get_task(task_id)
            if task is None or task.status in (
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.BLOCKED,
            ):
                return task
            if turn_deadline is not None and time.monotonic() >= turn_deadline:
                return task
            await asyncio.sleep(0.05)

    # ------------------------------------------------------------------ #
    # LLM routing
    # ------------------------------------------------------------------ #

    def _build_llm_from_config(self) -> LLMCallable | None:
        if not self._config.llm_enabled:
            return None
        provider = self._config.llm_provider.strip().lower()
        if provider == "codex":
            return self._codex_llm
        if provider == "ollama":
            return self._ollama_llm
        if provider in ("openai", "anthropic", "custom"):
            return self._http_llm
        self._log.warning("butler.unknown_llm_provider", provider=provider)
        return None

    @staticmethod
    def _reject_unmetered_model_dispatch(context: dict[str, Any]) -> None:
        """Refuse a raw model dispatch when the caller carries a real principal.

        Butler's classification/research LLM seams have no budget store and
        cannot reserve. A trusted beta principal or owner grant must use the
        metered dispatch path instead; no identity is synthesized here.
        """
        if context.get("beta_principal") is not None or context.get("owner_grant") is not None:
            raise MeteredDenied("metered: budget unavailable")

    async def _llm_route(
        self, llm: LLMCallable, message: str, context: dict[str, Any]
    ) -> str | None:
        self._reject_unmetered_model_dispatch(context)
        # Plan 1B: only domains with an eligible agent are offered to the
        # classifier (the existing internal LLM routing path; no new
        # specialist agent is created for ambiguity).
        eligible_agents, _excluded = partition_eligible_agents(self._router.list_agents())
        domains = sorted(
            {a.domain.strip().lower() for a in eligible_agents}
            or (
                {d.strip().lower() for d in _DEFAULT_DOMAINS}
                if not self._router.list_agents()
                else set()
            )
        )
        # "general" is always an allowed answer (no roster need own it); it
        # maps explicitly to the seeded research domain, whose canonical
        # research-agent the routing loops then prefer.
        allowed = sorted(set(domains) | {"general"})
        # LE-18: guidance for the live misclassifications (the bare prompt
        # let the classifier pick research for code asks and coding for
        # explanations). Deterministic intents in MessageRouter already
        # pre-empt these shapes in _route_with_decision; this covers the
        # phrasings the regexes miss. Only the prior-domain label (never
        # message/thread content) rides along as context.
        prior_domain = prior_domain_from_context(context)
        prompt = (
            "Classify the user message into exactly one of these domains: "
            + ", ".join(allowed)
            + ". Coding/programming requests (code, functions, scripts) are coding. "
            "Explanations and general-knowledge questions are general, not coding, "
            "unless code is requested. Drafting emails or letters is general. "
            "A short follow-up about the previous topic keeps the previous domain."
            + (f" Previous turn domain: {prior_domain}." if prior_domain else "")
            + f" Eligible domains (agents currently available): {', '.join(allowed)}. "
            + "Reply with only the domain name.\nMessage: "
            + message[:2000]
        )
        raw = llm(prompt, dict(context))
        if asyncio.iscoroutine(raw) or isinstance(raw, Awaitable):
            raw = await raw
        text = str(raw).strip().lower()
        if text in allowed:
            return "research" if text == "general" else text
        # Otherwise the earliest non-negated word-boundary domain mention
        # wins ("not coding, research" -> research; "researcher" -> none).
        best: tuple[int, int, str] | None = None
        for domain in allowed:
            for match in re.finditer(rf"\b{re.escape(domain)}\b", text):
                if re.search(r"\b(?:not|no|never)\s+$", text[: match.start()]):
                    continue
                candidate = (match.start(), -len(domain), domain)
                if best is None or candidate < best:
                    best = candidate
        if best is None:
            return None
        return "research" if best[2] == "general" else best[2]

    async def _codex_llm(self, prompt: str, context: dict[str, Any]) -> str:
        from agency.llm.codex_cli import DEFAULT_CODEX_MODEL, generate_with_codex

        self._reject_unmetered_model_dispatch(context)
        return await generate_with_codex(
            prompt,
            self._config.llm_model or DEFAULT_CODEX_MODEL,
            min(self._config.timeout, self._config.routing_timeout),
        )

    async def _ollama_llm(self, prompt: str, context: dict[str, Any]) -> str:
        """Route via a local Ollama server (lazy import so core stays light)."""
        self._reject_unmetered_model_dispatch(context)
        _ = context
        try:
            import ollama  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "ollama package not installed (pip install theagency[ollama])."
            ) from exc
        model = self._config.llm_model or "llama3.1"
        client = ollama.AsyncClient()
        response = await client.generate(model=model, prompt=prompt)
        if isinstance(response, dict):
            return str(response.get("response", ""))
        return str(getattr(response, "response", response))

    async def _http_llm(self, prompt: str, context: dict[str, Any]) -> str:
        """Route with the same provider transport as the startup check."""
        self._reject_unmetered_model_dispatch(context)
        _ = context
        # Unified resolver (shared with the server routing adapter): the
        # pointer target wins even when wrong — no silent fallback.
        resolved = resolve_butler_llm_config(self._config)
        self._log.info(
            "butler.llm_resolved",
            provider=resolved.provider,
            model=resolved.model,
            source_var_name=resolved.source_var_name,
        )
        api_key = resolved.api_key or ""
        if not api_key:
            source = resolved.source_var_name or self._config.api_key_env_var
            raise RuntimeError(f"API key env var {source!r} is not set.")
        try:
            import httpx
        except ImportError as exc:
            raise RuntimeError("httpx is required for HTTP LLM routing.") from exc
        url, headers, payload = resolved.http_request(prompt, 512)
        # Routing-adapter provider clamp (LE-8): the HTTP routing call
        # never outlives the routing slice. Executor provider timeouts
        # are a separate follow-up (LE-11b) and stay untouched here.
        async with httpx.AsyncClient(
            timeout=min(30.0, float(self._config.routing_timeout))
        ) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        if resolved.provider == "anthropic":
            return str(data["content"][0]["text"])
        if resolved.provider in ("google", "gemini"):
            return str(data["candidates"][0]["content"]["parts"][0]["text"])
        return str(data["choices"][0]["message"]["content"])

    # ------------------------------------------------------------------ #
    # Persistence helpers
    # ------------------------------------------------------------------ #

    async def _audit_append(
        self,
        *,
        agent: str | None,
        action: str,
        result: str,
        target: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> None:
        try:
            entry = AuditEntry(
                timestamp=datetime.now(UTC),
                agent=agent,
                target=target,
                authorization="butler",
                capability="converse",
                action=action,
                result=result,
                evidence=evidence,
                model=self._config.llm_model or None,
                model_version=self._config.llm_provider,
                tool_version="butler-0.1.0",
                environment={"name": "butler"},
            )
            acknowledgement = await self._audit.append(entry)
            if type(acknowledgement) is not str or acknowledgement != entry.entry_id:
                raise ValueError("audit acknowledgement mismatch")
        except Exception as exc:  # noqa: BLE001 — no private storage bodies or tracebacks.
            self._log.warning("butler.audit_failed", error_type=type(exc).__name__)
            raise ButlerAuditError from None

    async def _recall_history(self, sender: str, message: str) -> str:
        """Retrieve earlier turns with ``sender`` relevant to ``message``.

        Returns a formatted context block, or "" when nothing relevant
        is found. Best-effort: any failure returns "".
        """
        try:
            items = await self._memory_retrieval.semantic_search(
                message, agent_id=f"chat-{sender}", limit=5
            )
        except Exception:  # noqa: BLE001 — optional recall cannot block a turn.
            self._log.debug("butler.history_recall_failed")
            return ""
        if not items:
            return ""
        lines = [f"- {item.content[:300]}" for item in items]
        return "Earlier conversation:\n" + "\n".join(lines)

    async def _store_turn(self, sender: str, agent: Agent, message: str, response: str) -> None:
        try:
            await self._memory.store(
                MemoryItem(
                    agent_id=f"chat-{sender}",
                    content=f"[{sender}] {message}\n[{agent.name}] {response}",
                    tier=MemoryTier.NORMAL,
                    importance=0.6,
                    tags=["butler", "conversation", agent.domain, f"chat-{sender}"],
                )
            )
        except Exception as exc:  # noqa: BLE001 — optional transcript remains best effort.
            self._log.warning("butler.memory_store_failed", error_type=type(exc).__name__)


__all__ = [
    "ButlerAuditError",
    "ButlerExecutionError",
    "ButlerReply",
    "ButlerService",
    "ButlerTurn",
    "ChannelTurnScope",
    "LLMCallable",
]

"""Durable single-owner gateway. No legacy lifecycle or provider fallback."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar, cast
from uuid import uuid4

from pydantic import SecretStr

from agency.admission.budget import OwnerBudgetAdapter
from agency.admission.calculator_verification import (
    admitted_expression,
    make_receipt,
    validate_receipt,
)
from agency.admission.coding_store import CodingEvidence, CodingRecord
from agency.admission.coding_store import model_snapshot as _model_snapshot
from agency.admission.models import (
    OWNER_EXTERNAL_TOOL_NAMES,
    AdmissionRecord,
    MessageView,
    OwnerExecutionGrant,
    OwnerMeteredBinding,
    OwnerPrincipal,
    OwnerTaskRequest,
    OwnerTaskView,
    PilotCapabilities,
    PilotError,
    PilotLimits,
    PilotUsage,
    RequestLease,
    RequestReceipt,
    ThreadView,
)
from agency.admission.owner_recovery import OwnerRecovery
from agency.admission.policy import OwnerToolPolicy
from agency.admission.spending import SpendingError, SpendingLedger
from agency.admission.store import OwnerPilotStore
from agency.agents.assessment import ExecutionAssessment, bound_assessment, output_digest
from agency.agents.factory_coding import (
    NativeCodingDenied,
    NativeCodingExecutor,
    NativeCodingHooks,
    NativeCodingOutcome,
    NativeCodingRequest,
    NativeCodingUncertain,
)
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.factory.coding_models import CodingBinding, CodingEdit, FactoryCodingRequest
from agency.gateway.contract import (
    DEFAULT_LEASE_SECONDS,
    AuthorizationError,
    EventKind,
    GatewayStore,
    RequestRecord,
    turn_fingerprint,
)
from agency.kernel.audit import AuditEntry, BetaAuditLog
from agency.llm.adapter import LLMAdapter
from agency.llm.config import LLMConfig
from agency.llm.metered import MeteredDenied, MeteredError, MeteredModel
from agency.memory.factory import build_memory_backend
from agency.memory.service.embedder import default_embedder
from agency.memory.service.scope import PrincipalMemoryScope, PrincipalScope
from agency.telegram.budget_store import BudgetUnavailable
from agency.tools.builtin.calculator import CalculatorTool
from agency.tools.builtin.memory import MemoryQueryTool, MemoryWriteTool
from agency.tools.builtin.utc_time import UtcTimeTool
from agency.tools.builtin.web import WebFetchTool, WebSearchTool
from agency.tools.registry import ToolRegistry

_T = TypeVar("_T")
_State = Literal["ADMITTED", "RUNNING", "COMPLETED", "FAILED", "DENIED", "CANCELLED", "UNCERTAIN"]
_snapshot_model = cast(Callable[[type[_T], object], _T], _model_snapshot)

# Admission is durable and queueing (LE-15a); execution stays serialized
# because the beta audit log admits only one pending provider/tool intent
# at a time and the native coding executor is a singleton claim. The bound
# keeps queued work from piling past the durable per-turn deadline.
_MAX_INFLIGHT_TURNS = 8

_GENERIC_DENIAL_RESPONSE = "This request could not be completed. Please try again."
_DENIAL_RESPONSES = {
    "quota": (
        "The model provider's quota is exhausted. Wait for it to reset, or switch "
        "the pilot provider in its config, then send your message again."
    ),
    "timeout": "This request took too long and was not completed. Please try again.",
    "deadline": "This request took too long and was not completed. Please try again.",
    "disabled": (
        "This request could not be completed because the pilot is unavailable "
        "or stopping. Please try again later."
    ),
    "coding_failed": (
        "The coding task ran but did not pass its checks. "
        "Open the Coding page receipt for its objective result."
    ),
    "uncertainty": (
        "The outcome of this request is uncertain, so nothing was published from "
        "it. Check the thread before sending again."
    ),
    "forbidden": "This request was refused and was not run.",
    "unauthorized": "This request was not run because the caller is not the signed in owner.",
    "conflict": (
        "This request conflicts with a request already stored and was not run "
        "again. Send a new request if you still want it run."
    ),
    "invalid_request": "This request was not valid and was not run.",
    "not_found": "The requested thread or task could not be found, so this request was not run.",
    "too_large": "This request is too large and was not run.",
    "media": "This request uses a format that is not supported and was not run.",
    "audit": "A required record could not be saved, so this request was not completed.",
    "store": "The pilot store is unavailable, so this request was not completed.",
}

# Owner admission state -> shared gateway request state (and back for replay).
_GATEWAY_STATE = {
    "ADMITTED": "admitted",
    "RUNNING": "running",
    "COMPLETED": "completed",
    "FAILED": "failed",
    "DENIED": "failed",
    "CANCELLED": "cancelled",
    "UNCERTAIN": "uncertain",
}
_GATEWAY_VIEW_STATE = {
    "admitted": "ADMITTED",
    "queued": "ADMITTED",
    "running": "RUNNING",
    "blocked": "FAILED",
    "decision_needed": "RUNNING",
    "completed": "COMPLETED",
    "failed": "FAILED",
    "uncertain": "UNCERTAIN",
    "cancelled": "CANCELLED",
}
# The event kind a settled owner outcome publishes on the shared ledger.
_GATEWAY_EVENT = {
    "completed": EventKind.RESULT,
    "failed": EventKind.BLOCKED,
    "uncertain": EventKind.UNCERTAIN,
    "cancelled": EventKind.UNCERTAIN,
}


class OwnerPilotService:
    def __init__(
        self,
        *,
        butler: ButlerService,
        store: OwnerPilotStore,
        budget: OwnerBudgetAdapter,
        audit: BetaAuditLog,
        provider_config: LLMConfig,
        butler_config: LLMConfig | None = None,
        agent_fallback: LLMConfig | None = None,
        owner_id: str,
        workspace_id: str = "",
        spending: SpendingLedger | None = None,
        coding: NativeCodingExecutor | None = None,
        memory_db_path: str | None = None,
        enable_memory_tools: bool = False,
        enable_web_fetch: bool = False,
        enable_external_tools: bool = False,
        recovery_key: SecretStr | None = None,
    ) -> None:
        if (
            type(butler) is not ButlerService
            or type(store) is not OwnerPilotStore
            or type(budget) is not OwnerBudgetAdapter
            or type(audit) is not BetaAuditLog
            or type(provider_config) is not LLMConfig
            or budget._store is not store
        ):
            raise PilotError("invalid_request")
        if type(owner_id) is not str or not owner_id.strip() or len(owner_id) > 128:
            raise PilotError("invalid_request")
        if type(workspace_id) is not str or len(workspace_id) > 128:
            raise PilotError("invalid_request")
        threads = butler._threads
        if (
            type(threads) is not ThreadStore
            or butler._owns_threads
            or Path(threads.db_path).resolve() != Path(store._db_path).resolve()
        ):
            raise PilotError("invalid_request")
        try:
            self._dispatch = LLMAdapter(
                config=provider_config.model_copy(deep=True)
            ).freeze_dispatch()
        except (ValueError, TypeError):
            raise PilotError("invalid_request") from None
        if spending is not None and (butler_config or agent_fallback):
            raise PilotError("invalid_request")
        self._butler_dispatch = (
            LLMAdapter(config=butler_config).freeze_dispatch() if butler_config else None
        )
        self._agent_fallback = (
            LLMAdapter(config=agent_fallback).freeze_dispatch() if agent_fallback else None
        )
        if self._butler_dispatch and any(
            route and route.api_key == self._butler_dispatch.api_key
            for route in (self._dispatch, self._agent_fallback)
        ):
            raise PilotError("invalid_request")
        if spending is not None and type(spending) is not SpendingLedger:
            raise PilotError("invalid_request")
        if coding is not None:
            if type(coding) is not NativeCodingExecutor:
                raise PilotError("invalid_request")
            try:
                profile = coding.profile
                profile.__post_init__()
                facts = {
                    k: getattr(self._dispatch, k)
                    for k in (
                        "provider",
                        "model",
                        "base_url",
                        "max_tokens",
                        "temperature",
                        "timeout",
                    )
                }
                if (
                    not workspace_id
                    or (owner_id, workspace_id) != (profile.owner_id, profile.workspace_id)
                    or (profile.provider, profile.model)
                    != (self._dispatch.provider, self._dispatch.model)
                    or json.loads(profile.dispatch_json) != facts
                    or not profile.provider_config_id.strip()
                ):
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                raise PilotError("invalid_request") from None
        if (
            type(enable_memory_tools) is not bool
            or type(enable_web_fetch) is not bool
            or type(enable_external_tools) is not bool
        ):
            raise PilotError("invalid_request")
        if type(memory_db_path) is not str and memory_db_path is not None:
            raise PilotError("invalid_request")
        if enable_memory_tools and (memory_db_path is None or not memory_db_path.strip()):
            raise PilotError("invalid_request")
        if memory_db_path is not None and not enable_memory_tools:
            raise PilotError("invalid_request")
        self._enable_memory_tools = enable_memory_tools
        self._enable_web_fetch = enable_web_fetch
        self._enable_external_tools = enable_external_tools
        self._memory_store = (
            build_memory_backend(memory_db_path, embedder=default_embedder())
            if enable_memory_tools and memory_db_path
            else None
        )
        self._coding = coding
        self._coding_profile = coding.profile if coding is not None else None
        self._coding_sha = coding.profile.sha256 if coding is not None else None
        self._coding_uncertain: asyncio.Task[None] | None = None
        self._spending = spending
        if recovery_key is not None and (
            type(recovery_key) is not SecretStr or spending is not None
        ):
            raise PilotError("invalid_request")
        self._recovery_key = recovery_key
        self._recovery: OwnerRecovery | None = None
        self._butler, self._store, self._budget, self._audit = butler, store, budget, audit
        self._owner_id, self._workspace_id = owner_id, workspace_id
        self._config_id = uuid4().hex
        self._butler_config_id = uuid4().hex
        self._ready = False
        self._closed = False
        self._stopping = False
        self._blocked = False
        self._gate = asyncio.Lock()
        self._execution_lock = asyncio.Lock()
        self._thread_locks: dict[str, asyncio.Lock] = {}
        self._executions: dict[str, asyncio.Task[BaseException | None]] = {}
        self._leases: dict[str, RequestLease] = {}
        self._coding_tasks: set[str] = set()
        self._coding_uncertain_task_id: str | None = None
        self._last_execution_task: asyncio.Task[BaseException | None] | None = None
        self._last_lease: RequestLease | None = None
        self._operations: set[asyncio.Task[Any]] = set()
        # Optional shared admission ledger (gateway.db). When attached, every
        # owner turn is admitted there first, so Pilot and the authenticated
        # HTTP/Telegram entries dedupe on one request record.
        self._gateway_store: GatewayStore | None = None
        self._gateway_turns: dict[str, str] = {}

    # Compatibility views for existing callers/tests that read the most
    # recent execution/lease; the service itself tracks them per task.
    @property
    def _execution(self) -> asyncio.Task[BaseException | None] | None:
        return self._last_execution_task

    @property
    def _lease(self) -> RequestLease | None:
        return self._last_lease

    def _active_executions(self) -> list[asyncio.Task[BaseException | None]]:
        return [task for task in self._executions.values() if not task.done()]

    def _has_active_execution(self) -> bool:
        return any(not task.done() for task in self._executions.values())

    def _register_lease(self, lease: RequestLease) -> None:
        self._leases[lease.task_id] = lease
        self._last_lease = lease

    def _spawn_execution(
        self,
        principal: OwnerPrincipal,
        row: AdmissionRecord,
        *,
        coding: bool = False,
        butler_turn: bool = False,
    ) -> asyncio.Task[BaseException | None]:
        task = asyncio.create_task(self._execute(principal, row, butler_turn=butler_turn))
        task_id = row.task_id or ""
        self._executions[task_id] = task
        self._last_execution_task = task
        if coding:
            self._coding_tasks.add(task_id)

        def settled(_done: asyncio.Task[BaseException | None], tid: str = task_id) -> None:
            self._executions.pop(tid, None)
            self._coding_tasks.discard(tid)

        task.add_done_callback(settled)
        return task

    async def _admission_uncertain(self, principal: OwnerPrincipal) -> bool:
        if self._blocked or self._stopping:
            return True
        if self._has_active_execution():
            # A pending provider/tool intent at admission belongs to the turn
            # already executing; this turn queues behind it and the full
            # uncertainty check runs again when its execution starts.
            return await self._store.has_uncertainty(principal)
        return await self._uncertainty(principal)

    async def _retain(self, operation: Coroutine[Any, Any, _T]) -> _T:
        task = asyncio.create_task(operation)
        self._operations.add(task)
        cancelled: asyncio.CancelledError | None = None
        try:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError as exc:
                    cancelled = exc
                except Exception:  # noqa: BLE001 -- storage/child failures must fail closed
                    break
            if cancelled is not None:
                if not task.cancelled():
                    task.exception()
                raise cancelled
            return task.result()
        finally:
            self._operations.discard(task)

    def _owner(self, principal: OwnerPrincipal) -> None:
        if type(principal) is not OwnerPrincipal or principal.owner_id != self._owner_id:
            raise PilotError("unauthorized")
        principal.__post_init__()
        if not self._ready:
            raise PilotError("disabled")

    async def _scope(self, principal: OwnerPrincipal) -> None:
        self._owner(principal)
        workspace = await self._store.ensure_workspace(principal)
        self._owner(principal)
        if self._workspace_id and self._workspace_id != workspace:
            raise PilotError("forbidden")
        self._workspace_id = workspace

    def attach_gateway(self, store: GatewayStore) -> None:
        """Admit owner turns through the one shared gateway ledger.

        The gateway ledger (``gateway.db``) is the admission authority shared
        with the authenticated HTTP and Telegram entries; the owner store
        keeps the execution record (budget lease, grant, verification). Must
        be attached before the service starts.
        """
        if type(store) is not GatewayStore:
            raise PilotError("invalid_request")
        if self._ready or self._closed:
            raise PilotError("disabled")
        self._gateway_store = store

    def _gateway_admit(
        self, principal: OwnerPrincipal, values: dict[str, Any]
    ) -> tuple[RequestRecord | None, bool]:
        """Admit and claim one turn in the shared ledger.

        Returns the gateway record (or ``None`` when no ledger is attached)
        and whether this entry owns the execution. The local owner binding is
        provisioned exactly as the authenticated HTTP entry does it
        (platform/account/installation/destination = the verified owner), so
        both entries resolve the same request record for the same ID.
        """
        store = self._gateway_store
        if store is None:
            return None, True
        owner, thread_id = principal.owner_id, values["thread_id"]
        try:
            self._butler.thread_store.get_thread(owner, thread_id)
        except KeyError:
            raise PilotError("not_found") from None
        if store.get_request(values["request_id"]) is None:
            store.bind_account(owner, "local", owner, owner)
            store.grant_thread_access(owner, thread_id, owner, write=True)
            store.allow_destination(owner, thread_id, "local", owner)
        else:
            self._require_gateway_access(store, owner, thread_id)
        store.authorize_thread(
            owner_id=owner,
            thread_id=thread_id,
            principal_id=owner,
            platform="local",
            destination_id=owner,
            write=True,
        )
        try:
            record, replayed = store.admit_request(
                request_id=values["request_id"],
                fingerprint=turn_fingerprint(owner, thread_id, values["message"]),
                owner_id=owner,
                platform="local",
                sender_id=owner,
                conversation_id=owner,
                thread_id=thread_id,
                destination_id=owner,
                installation_id=owner,
            )
        except AuthorizationError as exc:
            raise PilotError("conflict" if exc.code == "conflict" else "not_found") from None
        if replayed:
            return record, False
        claimed = store.claim_request(
            record.request_id,
            lease_owner=f"admission:{uuid4().hex}",
            lease_seconds=DEFAULT_LEASE_SECONDS,
        )
        if claimed is None:
            # A cancellation (or another writer) won the claim: never execute.
            current = store.get_request(record.request_id)
            assert current is not None
            if current.cancel_requested and current.state == "admitted":
                current = store.update_request(record.request_id, state="cancelled")
            return current, False
        store.append_event(
            record.request_id,
            kind=EventKind.ACKNOWLEDGED,
            text="Request admitted.",
            published=True,
        )
        return claimed, True

    @staticmethod
    def _require_gateway_access(store: GatewayStore, owner: str, thread: str) -> None:
        bound = store.resolve_principal("local", owner, owner)
        if not bound or bound.owner_id != owner:
            raise PilotError("not_found")
        try:
            audience = store.authorize_thread(
                owner_id=owner,
                thread_id=thread,
                principal_id=owner,
                platform="local",
                destination_id=owner,
                write=True,
            )
        except AuthorizationError:
            raise PilotError("not_found") from None
        if audience != "private":
            raise PilotError("not_found")

    def _linked_view(self, row: AdmissionRecord) -> OwnerTaskView:
        """Repair only the exact pilot-to-gateway link created at dispatch."""
        store = self._gateway_store
        view = self._view(row)
        if store is None or row.operation != "turn" or not row.task_id or not row.thread_id:
            return view
        record = store.get_request(row.request_id)
        if not record:
            return view
        owner = row.owner_id
        self._require_gateway_access(store, owner, row.thread_id)
        values = json.loads(row.input_json)
        if (
            record.owner_id != owner
            or record.sender_id != owner
            or record.installation_id != owner
            or record.destination != owner
            or record.platform != "local"
            or record.thread_id != row.thread_id
            or record.task_id != row.task_id
            or record.fingerprint != turn_fingerprint(owner, row.thread_id, values["message"])
        ):
            raise PilotError("conflict")
        state = _GATEWAY_STATE.get(row.state)
        if (
            state in ("completed", "failed")
            and not record.cancel_requested
            and not row.cancel_requested
        ):
            if (
                record.state == "running"
                and record.lease_owner
                and record.lease_owner.startswith("admission:")
            ):
                self._record_gateway_outcome(
                    row.request_id, task_id=row.task_id, state=state, text=view.response
                )
            if (
                state == "completed"
                and getattr(self._butler, "board_enabled", False)
                and view.response
            ):
                from agency.board_scope import WorkBindingStore, WorkScope
                from agency.butler.board_context import (
                    BoardReader,
                    ChannelBoardTurn,
                    record_worker_result,
                )

                def check(scope: WorkScope) -> None:
                    self._require_gateway_access(store, owner, scope.thread_id)
                    current = store.get_request(row.request_id)
                    if (
                        not current
                        or current.state != "completed"
                        or current.cancel_requested
                        or current.task_id != row.task_id
                    ):
                        raise PilotError("conflict")
                    outcomes = [
                        (e.task_id, e.text)
                        for e in store.events_since(row.request_id)
                        if e.kind in (EventKind.RESULT, EventKind.PARTIAL)
                    ]
                    if outcomes != [(row.task_id, (view.response or "").strip())]:
                        raise PilotError("conflict")

                base = WorkScope.base(realm="channel", workspace_id=owner, human_id=owner)
                check(base.with_work(thread_id=row.thread_id, work_id=row.request_id))
                links = WorkBindingStore(store.db_path)
                links.initialize()
                link, _ = links.admit(
                    base,
                    request_id=row.request_id,
                    thread_id=row.thread_id,
                    message=values["message"],
                )
                if link.task_id not in (None, row.task_id):
                    raise PilotError("conflict")
                if link.state != "completed":
                    from agency.prototype.board import ensure_board_schema

                    ensure_board_schema(store.db_path)
                    turn = ChannelBoardTurn(link.scope(), BoardReader(store.db_path, check))
                    record_worker_result(
                        turn,
                        row.request_id,
                        link.message,
                        "owner-pilot",
                        row.task_id,
                        view.response,
                    )
        return view

    def _gateway_view(self, record: RequestRecord) -> OwnerTaskView:
        """A replay receipt for a request admitted by another private entry."""
        store = self._gateway_store
        # A crashed owner leaves the shared row running past its lease:
        # finalize it honestly (audited uncertain) instead of reporting a
        # forever-running receipt. A live claim is left untouched.
        if (
            store is not None
            and record.state == "running"
            and store.recover_expired_lease(record.request_id)
        ):
            record = store.get_request(record.request_id) or record
        if record.task_id is None:
            if record.state == "uncertain":
                raise PilotError("uncertainty", uncertain=True)
            # Still owned elsewhere with no settled owner task: nothing to
            # report on this surface, and never a second execution.
            raise PilotError("conflict")
        events = store.events_since(record.request_id) if store is not None else []
        outcomes = [
            event for event in events if event.kind in (EventKind.RESULT, EventKind.PARTIAL)
        ]
        if len(outcomes) > 1 or any(event.task_id != record.task_id for event in outcomes):
            raise PilotError("conflict")
        response = outcomes[0].text if outcomes and not record.cancel_requested else None
        return OwnerTaskView(
            request_id=record.request_id,
            task_id=record.task_id,
            thread_id=record.thread_id,
            state=cast(_State, _GATEWAY_VIEW_STATE[record.state]),
            replayed=True,
            cancel_requested=record.cancel_requested,
            response=response,
            assessment=None,
            error_code=None,
            uncertain=record.state == "uncertain",
            usage=PilotUsage(model_attempts=0, tool_attempts=0),
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def _record_gateway_outcome(
        self,
        request_id: str,
        *,
        task_id: str | None,
        state: str,
        text: str | None,
    ) -> None:
        """Write one settled owner outcome to the shared ledger.

        Best effort: the owner store already holds the durable outcome, so a
        ledger write failure blocks further admission instead of masking the
        turn's real result.
        """
        store = self._gateway_store
        if store is None:
            return
        try:
            with store.transaction():
                current = store.get_request(request_id)
                if (
                    not current
                    or current.state != "running"
                    or current.task_id != task_id
                    or not current.lease_owner
                    or not current.lease_owner.startswith("admission:")
                ):
                    return
                if current.cancel_requested and state == "completed":
                    return
                if any(
                    e.kind in (EventKind.RESULT, EventKind.PARTIAL)
                    for e in store.events_since(request_id)
                ):
                    return
                settled = store.settle_request(
                    request_id,
                    state=state,
                    task_id=task_id,
                    lease_owner=current.lease_owner,
                    attempt=current.attempt,
                )
                kind = _GATEWAY_EVENT.get(state)
                if settled is not None and kind is not None and text:
                    store.append_event(
                        request_id, kind=kind, text=text, published=True, task_id=task_id
                    )
        except (AuthorizationError, ValueError):
            # The record is gone or terminal already: the admission stands.
            return
        except Exception:  # noqa: BLE001 -- never reopen dispatch on a ledger fault
            self._blocked = True

    def _settle_gateway(self, row: Any, state: str, text: str | None) -> None:
        request_id = self._gateway_turns.pop(row.task_id or "", None)
        if request_id is not None:
            self._record_gateway_outcome(request_id, task_id=row.task_id, state=state, text=text)

    async def start(self) -> None:
        await self._retain(self._start())

    async def _abandon_stranded_quota(self) -> int:
        """Terminalize quota rows stranded by a previous process, exactly once.

        Runs at startup right after recovery: every interrupted turn is
        UNCERTAIN now and this process owns no lease, so a RESERVED/RUNNING
        row in the owner namespace can never execute again. The backend marks
        rows FAILED (never deletes them), so quota and attempt accounting are
        unchanged, a restart replay is a no-op, and a crash mid-reconcile
        simply retries on the next startup.
        """
        budget = self._budget
        if budget._closed:
            raise PilotError("disabled")
        if budget._owned:
            raise PilotError("conflict")
        try:
            # The lease adapter exposes no quota-backend handle; startup
            # reconciliation is the one place that needs the raw ledger.
            count = await budget._backend.abandon_stranded(budget._namespace)
        except (BudgetUnavailable, OSError, ValueError, TypeError):
            raise PilotError("store", uncertain=True) from None
        if type(count) is not int or count < 0:
            raise PilotError("store", uncertain=True)
        return count

    async def _start(self) -> None:
        async with self._gate:
            if self._closed or self._stopping:
                raise PilotError("disabled")
            if self._ready:
                return
            phase = "store"
            try:
                await self._store.initialize()
                if self._memory_store is not None:
                    await self._memory_store.initialize()
                await self._budget.initialize()
                phase = "audit"
                await self._audit.initialize()
                await self._audit.has_pending_calls()
                phase = "store"
                await self._store.recover_interrupted()
                await self._abandon_stranded_quota()
            except (Exception, asyncio.CancelledError) as exc:
                try:
                    await self._close_owned()
                except PilotError:
                    self._blocked = True
                if isinstance(exc, (PilotError, asyncio.CancelledError)):
                    raise
                raise PilotError(phase) from None
            self._ready = True

    async def _close_owned(self) -> None:
        # A cancelled waiter is not a stopped host thread/model/hook. Keep this
        # creating loop and all owned stores alive until actual settlement.
        if self._coding is not None:
            while not await self._coding.stop(drain_timeout_s=0.05):
                await asyncio.sleep(0.01)
        if self._coding_uncertain is not None:
            await asyncio.gather(self._coding_uncertain, return_exceptions=True)
        self._ready = False
        self._closed = True
        error: Exception | None = None
        closers: list[Any] = [self._audit.close, self._budget.close, self._store.close]
        if self._memory_store is not None:
            closers.append(self._memory_store.close)
        for close in closers:
            try:
                await close()
            except Exception as exc:  # noqa: BLE001 -- finish all owned cleanup
                error = error or exc
        if error is not None:
            raise PilotError("store", uncertain=True) from None

    async def stop(self) -> None:
        self._stopping = True  # Synchronous fence before any lifecycle await.
        for lease in tuple(self._leases.values()):
            self._budget.revoke(lease)
        self._store.fence_publication()
        await self._retain(self._stop())

    async def _stop(self) -> None:
        async with self._gate:
            if self._closed:
                return
            executions = list(self._executions.values())
            if executions:
                for lease in tuple(self._leases.values()):
                    self._budget.revoke(lease)
                for execution in executions:
                    if not execution.done() and not execution.cancelling():
                        execution.cancel()
                await asyncio.gather(*executions, return_exceptions=True)
                # Drain the actual tasks and inspect their typed results, not
                # an outer cancelled waiter. No pending audit is ever cleared.
                for execution in executions:
                    if not execution.cancelled():
                        execution.result()
            audit_failed = False
            if self._ready:
                try:
                    await self._audit.has_pending_calls()
                except Exception:  # noqa: BLE001 -- audit outage must not abandon cleanup
                    audit_failed = True
                    self._blocked = True
            await self._close_owned()
            if audit_failed:
                raise PilotError("audit", uncertain=True) from None

    @staticmethod
    def _view(row: AdmissionRecord) -> OwnerTaskView:
        result = json.loads(row.result_json) if row.state == "COMPLETED" and row.result_json else {}
        response = result.get("response")
        if response is None and row.state in {"DENIED", "FAILED"}:
            # LE-15c: terminal denials/failures carry a plain-English reason;
            # error_code stays unchanged for API compatibility.
            response = _DENIAL_RESPONSES.get(row.error_code or "", _GENERIC_DENIAL_RESPONSE)
        return OwnerTaskView(
            request_id=row.request_id,
            task_id=row.task_id or "",
            thread_id=row.thread_id or "",
            state=cast(_State, row.state),
            replayed=row.replayed,
            cancel_requested=row.cancel_requested,
            response=response,
            assessment=ExecutionAssessment.model_validate(result["assessment"])
            if result.get("assessment")
            else None,
            error_code=row.error_code,
            uncertain=row.state == "UNCERTAIN",
            usage=PilotUsage(model_attempts=row.model_attempts, tool_attempts=row.tool_attempts),
            created_at=datetime.fromtimestamp(row.created_at, UTC).isoformat(),
            updated_at=datetime.fromtimestamp(row.updated_at, UTC).isoformat(),
        )

    async def _uncertainty(self, principal: OwnerPrincipal) -> bool:
        if self._recovery_key is not None:
            recovery = self._owner_recovery(principal)
            assert recovery is not None
            return await recovery.blocked() or self._blocked or self._stopping
        durable = await self._store.has_uncertainty(principal)
        try:
            pending = await self._audit.has_pending_calls()
        except Exception:  # noqa: BLE001 -- storage/child failures must fail closed
            raise PilotError("audit", uncertain=True) from None
        return durable or pending or self._blocked or self._stopping

    def _owner_recovery(self, principal: OwnerPrincipal) -> OwnerRecovery | None:
        if self._recovery_key is None:
            return None
        self._owner(principal)
        if self._recovery is None:
            self._recovery = OwnerRecovery(
                store=self._store,
                budget=self._budget,
                audit=self._audit,
                principal=principal,
                key=self._recovery_key,
                workspace_id=self._workspace_id,
                spending=self._spending,
            )
        if self._recovery._principal != principal:
            raise PilotError("forbidden")
        self._recovery._validate()
        return self._recovery

    async def spending(self, principal: OwnerPrincipal) -> dict[str, Any]:
        await self._scope(principal)
        if self._spending is not None:
            try:
                return self._spending.snapshot()
            except SpendingError:
                raise PilotError("store", uncertain=True) from None
        return {
            "enabled": False,
            "currency": "USD",
            "limit_usd": None,
            "reserved_usd": "0",
            "reported_cost_usd": "0",
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "unresolved_calls": 0,
            "pricing_source": None,
        }

    async def capabilities(self, principal: OwnerPrincipal) -> PilotCapabilities:
        await self._scope(principal)
        from dataclasses import asdict

        tools = ["calculator", "utc_time", "web_search"]
        disabled = ["shell", "files", "web_fetch", "memory", "governance", "bridges", "agents"]
        if self._enable_web_fetch:
            tools.append("web_fetch")
            disabled.remove("web_fetch")
        if self._enable_memory_tools:
            tools.extend(["memory_query", "memory_write"])
            disabled.remove("memory")
        if self._enable_external_tools:
            tools.extend(["web_scrape", "last30days"])
        limits = asdict(self._budget.limits)
        if self._budget.unlimited_windows:
            for key in limits:
                if key.endswith(("_per_hour", "_per_day")):
                    limits[key] = 0
        return PilotCapabilities(
            enabled=True,
            ready=True,
            mode="single_owner_pilot",
            tools=tools,
            disabled=disabled,
            limits=PilotLimits(**limits, tool_calls_per_request=4),
            provider_ready=True,
            uncertainty_blocked=await self._uncertainty(principal),
        )

    async def tool_status(self, principal: OwnerPrincipal) -> dict[str, Any]:
        """Honest per-tool availability and the reason a guard is off."""
        self._owner(principal)
        return {
            "memory_tools": {
                "enabled": self._enable_memory_tools,
                "guard": "R-04",
                "reason": "configured" if self._enable_memory_tools else "opt_in_disabled",
            },
            "web_fetch": {
                "enabled": self._enable_web_fetch,
                "guard": "B-05",
                "reason": "configured" if self._enable_web_fetch else "opt_in_disabled",
            },
            "external_tools": {
                "enabled": self._enable_external_tools,
                "guard": "TOOLS-IMPORT",
                "reason": "configured" if self._enable_external_tools else "opt_in_disabled",
                "tools": ["web_scrape", "last30days"],
            },
        }

    async def list_tasks(
        self, principal: OwnerPrincipal, *, limit: int = 50
    ) -> list[OwnerTaskView]:
        await self._scope(principal)
        return [self._view(row) for row in await self._store.list_tasks(principal, limit=limit)]

    async def list_threads(self, principal: OwnerPrincipal) -> list[ThreadView]:
        await self._scope(principal)
        return await self._store.list_threads(principal)

    async def create_thread(
        self,
        principal: OwnerPrincipal,
        request_id: str,
        title: str,
        parent_thread_id: str | None = None,
    ) -> tuple[RequestReceipt, ThreadView]:
        await self._scope(principal)
        return await self._store.create_thread(principal, request_id, title, parent_thread_id)

    async def list_messages(self, principal: OwnerPrincipal, thread_id: str) -> list[MessageView]:
        await self._scope(principal)
        return await self._store.list_messages(principal, thread_id)

    async def get_task(self, principal: OwnerPrincipal, task_id: str) -> OwnerTaskView:
        await self._scope(principal)
        return self._linked_view(await self._store.get(principal, task_id))

    async def get_verification(self, principal: OwnerPrincipal, task_id: str) -> dict[str, Any]:
        # Unlike _scope, this path never provisions a workspace or writes rows.
        self._owner(principal)
        row = await self._store.verification_record(principal, task_id, self._workspace_id)
        self._owner(principal)
        try:
            expression = admitted_expression(row.input_json, row.input_digest, row.thread_id or "")
            receipt = None
            if row.result_json is not None:
                if (
                    type(row.result_json) is not str
                    or len(row.result_json) > 524288
                    or hashlib.sha256(row.result_json.encode("utf-8")).hexdigest()
                    != row.result_digest
                ):
                    raise ValueError("result digest")
                result = json.loads(row.result_json)
                if (
                    type(result) is not dict
                    or set(result)
                    not in (
                        {"task_id", "response", "assessment"},
                        {"task_id", "response", "assessment", "verification"},
                    )
                    or result["task_id"] != row.task_id
                ):
                    raise ValueError("result identity")
                if type(result["response"]) is not str or not result["response"].strip():
                    raise ValueError("result response")
                if result["assessment"] is not None:
                    report = ExecutionAssessment.model_validate(result["assessment"])
                    if (
                        report.task_id != row.task_id
                        or report.execution_status != "completed"
                        or report.output_sha256 != output_digest(result["response"])
                    ):
                        raise ValueError("assessment binding")
                if "verification" in result:
                    validate_receipt(
                        result["verification"],
                        task_id=row.task_id or "",
                        request_id=row.request_id,
                        thread_id=row.thread_id or "",
                        expression=expression,
                        response=result["response"],
                    )
                    # Return the historical object, not a replacement checker issuance.
                    receipt = result["verification"]
            elif row.result_digest is not None or row.state == "COMPLETED":
                raise ValueError("missing result")
            if expression is None:
                reason = "not_requested"
            elif row.state != "COMPLETED":
                reason, receipt = "not_completed", None
            else:
                reason = "available" if receipt is not None else "legacy_result"
        except (ValueError, UnicodeError, RecursionError):
            raise PilotError("store") from None
        return {
            "task_id": row.task_id,
            "request_id": row.request_id,
            "thread_id": row.thread_id,
            "execution_state": row.state,
            "receipt": receipt,
            "reason": reason,
        }

    async def cancel(
        self, principal: OwnerPrincipal, task_id: str, request_id: str
    ) -> OwnerTaskView:
        await self._scope(principal)
        principal = OwnerPrincipal(principal.owner_id, principal.transport, principal.subject_id)
        return await self._retain(self._cancel(principal, task_id, request_id))

    async def _cancel(
        self, principal: OwnerPrincipal, task_id: str, request_id: str
    ) -> OwnerTaskView:
        async with self._gate:
            await self._scope(principal)
            row = await self._store.request_cancel(principal, task_id, request_id)
            if self._gateway_store is not None:
                try:
                    self._gateway_store.request_cancel(row.request_id)
                except AuthorizationError:
                    # A pre-gateway owner request has no shared ledger row.
                    pass
            execution = self._executions.get(task_id)
            if execution is not None:
                lease = self._leases.get(task_id)
                if lease is not None:
                    self._budget.revoke(lease)
                if not execution.done():
                    execution.cancel()
                await asyncio.shield(execution)
            from dataclasses import replace

            return self._view(
                replace(await self._store.get(principal, task_id), replayed=row.replayed)
            )

    async def submit_coding(
        self, principal: OwnerPrincipal, payload: FactoryCodingRequest
    ) -> OwnerTaskView:
        if type(principal) is not OwnerPrincipal:
            raise PilotError("invalid_request")
        principal.__post_init__()
        self._owner(principal)
        snapshot = _snapshot_model(FactoryCodingRequest, payload)
        principal = OwnerPrincipal(principal.owner_id, principal.transport, principal.subject_id)
        return await self._retain(self._submit_coding(principal, snapshot))

    async def _submit_coding(
        self, principal: OwnerPrincipal, payload: FactoryCodingRequest
    ) -> OwnerTaskView:
        from dataclasses import replace

        async with self._gate:
            self._owner(principal)
            try:
                existing = await self._store.get_request(principal, payload.request_id)
            except PilotError as exc:
                if exc.code != "not_found":
                    raise
            else:
                if existing.operation != "turn" or existing.task_id is None:
                    raise PilotError("conflict")
                saved = await self._store.get_coding_record(
                    principal, existing.task_id or "", self._workspace_id
                )
                if saved is None or saved.request != payload:
                    raise PilotError("conflict")
                return self._view(replace(saved.admission, replayed=True))
            if self._coding is None or self._stopping:
                raise PilotError("disabled")
            # The coding executor is a singleton claim: a second coding turn
            # cannot queue behind another coding turn. A normal turn running
            # only queues this one (LE-15a).
            if any(
                not self._executions[tid].done()
                for tid in self._coding_tasks
                if tid in self._executions
            ):
                raise PilotError("conflict")
            if len(self._active_executions()) >= _MAX_INFLIGHT_TURNS:
                raise PilotError("conflict")
            if await self._admission_uncertain(principal):
                raise PilotError("uncertainty", uncertain=True)
            profile = self._coding_profile
            assert profile is not None and self._coding_sha is not None
            if (
                self._coding.profile is not profile
                or profile.sha256 != self._coding_sha
                or self._coding._claimed
                or self._coding._latched
                or self._coding._stopping
            ):
                raise PilotError("disabled")
            binding = CodingBinding(
                **{
                    k: getattr(profile, k)
                    for k in (
                        "owner_id",
                        "workspace_id",
                        "profile_id",
                        "blueprint_id",
                        "blueprint_version",
                        "runtime_agent_id",
                        "base_commit",
                        "checker_id",
                        "checker_version",
                        "checker_sha256",
                        "criteria_sha256",
                    )
                },
                profile_sha256=self._coding_sha,
                task_id=uuid4().hex,
                request_id=payload.request_id,
                thread_id=payload.thread_id,
            )
            try:
                self._coding._affinity()
                self._coding._live(binding)
            except NativeCodingDenied:
                raise PilotError("disabled") from None
            try:
                row = await self._store.admit_coding(
                    principal, payload, binding, profile_snapshot=profile.snapshot()
                )
            except PilotError as exc:
                if exc.uncertain:
                    self._blocked = True
                raise
            if not row.replayed:
                self._coding_uncertain = None
                self._coding_uncertain_task_id = None
                self._spawn_execution(principal, row, coding=True)
            return self._view(row)

    async def get_coding_receipt(self, principal: OwnerPrincipal, task_id: str) -> dict[str, Any]:
        self._owner(principal)
        principal = OwnerPrincipal(principal.owner_id, principal.transport, principal.subject_id)
        row = await self._store.verification_record(principal, task_id, self._workspace_id)
        saved = await self._store.get_coding_record(principal, task_id, self._workspace_id)
        self._owner(principal)
        receipt = None
        outcome_fields: dict[str, Any] = {}
        if saved is None:
            reason = "not_requested"
        elif row.state != "COMPLETED":
            reason = "not_completed"
            # A staged coding task that failed its objective/forge checks
            # still has validated nonsecret outcome facts; surface them so
            # the caller can see why it failed. The approved read boundary
            # above still conceals the full staged evidence (patch/artifact).
            outcome = await self._store.coding_failure_outcome(
                principal, task_id, self._workspace_id
            )
            if outcome is not None:
                receipt = outcome["receipt"]
                outcome_fields = {
                    "objective_status": outcome["objective_status"],
                    "forge_gate": outcome["forge_gate"],
                    "evidence_phase": outcome["evidence_phase"],
                }
        elif saved.evidence_phase != "published" or saved.evidence is None:
            raise PilotError("store")
        else:
            reason = "available"
            receipt = saved.evidence.receipt.model_dump(mode="json")
        return {
            "task_id": row.task_id,
            "request_id": row.request_id,
            "thread_id": row.thread_id,
            "execution_state": row.state,
            "receipt": receipt,
            "reason": reason,
            **outcome_fields,
        }

    async def submit(
        self, principal: OwnerPrincipal, payload: OwnerTaskRequest, *, butler_turn: bool = False
    ) -> OwnerTaskView:
        self._owner(principal)
        if type(payload) is not OwnerTaskRequest:
            raise PilotError("invalid_request")
        snapshot = OwnerTaskRequest.model_validate(payload.model_dump())
        principal = OwnerPrincipal(principal.owner_id, principal.transport, principal.subject_id)
        return await self._retain(self._submit(principal, snapshot, butler_turn=butler_turn))

    async def _submit(
        self, principal: OwnerPrincipal, payload: OwnerTaskRequest, *, butler_turn: bool
    ) -> OwnerTaskView:
        values = payload.model_dump()
        async with self._gate:
            await self._scope(principal)
            if self._stopping:
                raise PilotError("disabled")
            try:
                existing = await self._store.get_request(principal, values["request_id"])
            except PilotError as exc:
                if exc.code != "not_found":
                    raise
            else:
                if existing.operation != "turn":
                    raise PilotError("conflict")
                if (
                    await self._store.get_coding_record(
                        principal, existing.task_id or "", self._workspace_id
                    )
                    is not None
                ):
                    raise PilotError("conflict")
                if json.loads(existing.input_json) != {
                    "thread_id": values["thread_id"],
                    "message": values["message"],
                }:
                    raise PilotError("conflict")
                from dataclasses import replace

                return self._linked_view(replace(existing, replayed=True))
            if len(self._active_executions()) >= _MAX_INFLIGHT_TURNS:
                raise PilotError("conflict")
            if await self._admission_uncertain(principal):
                raise PilotError("uncertainty", uncertain=True)
            record, execute = self._gateway_admit(principal, values)
            if record is not None and not execute:
                # Admitted by another private entry (or cancelled before the
                # claim): return its receipt, never a second turn.
                return self._gateway_view(record)
            try:
                row = await self._store.admit(
                    principal,
                    values["request_id"],
                    operation="turn",
                    payload={"thread_id": values["thread_id"], "message": values["message"]},
                )
            except PilotError as exc:
                if record is not None:
                    self._record_gateway_outcome(
                        record.request_id,
                        task_id=None,
                        state="uncertain" if exc.uncertain else "failed",
                        text=_DENIAL_RESPONSES.get(exc.code, _GENERIC_DENIAL_RESPONSE),
                    )
                raise
            if record is not None:
                if row.replayed:
                    # A pre-gateway owner record: the ledger adopts its receipt.
                    self._record_gateway_outcome(
                        record.request_id,
                        task_id=row.task_id,
                        state=_GATEWAY_STATE.get(row.state, "uncertain"),
                        text=None,
                    )
                else:
                    self._gateway_turns[row.task_id or ""] = record.request_id
                    gateway_store = self._gateway_store
                    if gateway_store is not None:
                        gateway_store.update_request(
                            record.request_id, state="running", task_id=row.task_id
                        )
            if not row.replayed:
                self._spawn_execution(principal, row, butler_turn=butler_turn)
            return self._view(row)

    async def _execute(
        self, principal: OwnerPrincipal, row: AdmissionRecord, *, butler_turn: bool = False
    ) -> BaseException | None:
        gateway_outcome: tuple[str, str | None] | None = None
        try:
            async with asyncio.timeout(max(0.0, row.created_at + 120.0 - time.time())):
                # Per-thread lock first (same-thread turns run in submission
                # order and see committed context), then the global execution
                # lock: the audit log admits one pending intent at a time, so
                # execution itself stays serialized while admission queues.
                thread_lock = self._thread_locks.setdefault(row.thread_id or "", asyncio.Lock())
                async with thread_lock, self._execution_lock:
                    text = await self._perform(principal, row, butler_turn=butler_turn)
            if text is not None:
                gateway_outcome = ("completed", text)
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 -- retain real outcome
            if isinstance(exc, NativeCodingUncertain):
                self._blocked = True
            # Native gives its retained uncertainty callback one turn before
            # surfacing cancellation. Observe that exact ACK, not a racing root
            # transition, and never wait here for actual Git/model drain.
            native = self._coding
            if (
                native is not None
                and native._binding is not None
                and native._binding.task_id == row.task_id
                and native._uncertain_task is not None
            ):
                await asyncio.gather(native._uncertain_task, return_exceptions=True)
            if self._coding_uncertain is not None and self._coding_uncertain_task_id == row.task_id:
                await asyncio.gather(self._coding_uncertain, return_exceptions=True)
            try:
                # Always inspect durable audit even for forbidden/denied errors.
                try:
                    pending = (
                        await self._recovery.blocked()
                        if self._recovery is not None
                        else await self._audit.has_pending_calls()
                    )
                except Exception:  # noqa: BLE001 -- storage/child failures must fail closed
                    pending = True
                    self._blocked = True
                current = await self._store.get(principal, row.task_id or "")
                if current.state in {"ADMITTED", "RUNNING"}:
                    lease = self._leases.get(row.task_id or "")
                    uncertain = (
                        pending
                        or current.result_json is not None
                        or isinstance(
                            exc, (MeteredError, asyncio.CancelledError, NativeCodingUncertain)
                        )
                        or isinstance(exc, PilotError)
                        and exc.uncertain
                    )
                    if (
                        isinstance(exc, TimeoutError)
                        and lease is None
                        and current.result_json is None
                    ):
                        # Expired while queued before any reservation/dispatch:
                        # no provider effect exists to be uncertain about.
                        uncertain = False
                    if not uncertain and lease is not None and self._budget.owns(lease):
                        try:
                            await self._budget.finish_request(lease, success=False)
                        except Exception:  # noqa: BLE001 -- storage/child failures must fail closed
                            uncertain = True
                    code = (
                        "uncertainty"
                        if uncertain
                        else exc.code
                        if isinstance(exc, PilotError)
                        else "quota"
                        if isinstance(exc, MeteredDenied)
                        else "disabled"
                    )
                    state = (
                        "UNCERTAIN"
                        if uncertain
                        else "DENIED"
                        if current.state == "ADMITTED"
                        else "FAILED"
                    )
                    await self._store.transition(
                        row.sequence,
                        expected=current.state,
                        state=state,
                        phase="uncertain" if uncertain else "failed",
                        error_code=code,
                    )
                    gateway_outcome = (
                        _GATEWAY_STATE.get(state, "uncertain"),
                        _DENIAL_RESPONSES.get(code, _GENERIC_DENIAL_RESPONSE),
                    )
            except (Exception, asyncio.CancelledError):  # noqa: BLE001 -- uncertainty cannot reopen dispatch
                # A failed disposition must block dispatch until explicit recovery.
                self._blocked = True
            return exc
        finally:
            lease = self._leases.pop(row.task_id or "", None)
            if lease is not None:
                self._budget.revoke(lease)
            if gateway_outcome is not None:
                self._settle_gateway(row, *gateway_outcome)
        return None

    async def _perform_coding(self, principal: OwnerPrincipal, saved: CodingRecord) -> None:
        from types import SimpleNamespace

        row, binding = saved.admission, saved.binding
        task_id = cast(str, row.task_id)
        executor = self._coding
        if executor is None:
            raise PilotError("disabled")
        if await self._uncertainty(principal):
            raise PilotError("uncertainty", uncertain=True)
        lease = await self._budget.reserve_request(principal, row.request_id, task_id)
        self._register_lease(lease)
        await self._budget.mark_running(lease)
        grant = OwnerExecutionGrant(
            lease, self._budget, allowed_tools=frozenset(), max_tool_calls=1, max_model_calls=1
        )
        config = self._dispatch
        assert self._coding_profile is not None
        model = MeteredModel(
            LLMAdapter(
                provider=config.provider,
                model=config.model,
                api_key=config.api_key,
                base_url=config.base_url,
                max_tokens=config.max_tokens,
                temperature=config.temperature,
                timeout=config.timeout,
                proxy=config.proxy,
            ),
            OwnerMeteredBinding(
                grant, config.provider, config.model, self._coding_profile.provider_config_id
            ),
            self._budget,
            self._audit,
            timeout_s=config.timeout,
            spending=self._spending,
        )

        async def checkpoint(
            current_binding: CodingBinding,
            phase: Literal["planning", "mutation", "publication"],
            *,
            finalized: bool = False,
        ) -> None:
            current = await self._store.get_coding_record(principal, task_id, self._workspace_id)
            if (
                current is None
                or current.binding != binding
                or current.request != saved.request
                or current_binding != binding
            ):
                raise PilotError("conflict")
            live = current.admission
            if (
                self._stopping
                or live.cancel_requested
                or live.state != "RUNNING"
                or time.time() >= lease.deadline_at
                or not finalized
                and not self._budget.owns(lease)
            ):
                raise PilotError("uncertainty", uncertain=True)

        async def record_intent(
            current_binding: CodingBinding,
            edits: tuple[CodingEdit, ...],
            plan_sha256: str,
            branch: str,
        ) -> None:
            await checkpoint(current_binding, "mutation")
            await self._store.record_coding_intent(
                row.sequence, binding=binding, edits=edits, plan_sha256=plan_sha256, branch=branch
            )

        async def uncertain(
            current_binding: CodingBinding,
            phase: Literal["preflight", "planning", "mutation", "verification", "publication"],
            reason: Literal[
                "cancelled",
                "deadline",
                "stopping",
                "identity_changed",
                "model_unknown",
                "native_unknown",
                "evidence_invalid",
                "hook_unknown",
            ],
        ) -> None:
            self._blocked = True
            if current_binding != binding:
                raise PilotError("conflict", uncertain=True)
            if self._coding_uncertain is None:
                self._coding_uncertain_task_id = task_id
                self._coding_uncertain = asyncio.create_task(
                    self._store.mark_coding_uncertain(
                        row.sequence, binding=binding, phase=phase, reason=reason
                    )
                )
            await asyncio.shield(self._coding_uncertain)

        async def publish(outcome: NativeCodingOutcome) -> None:
            await checkpoint(outcome.binding, "publication")
            evidence = CodingEvidence(
                edits=outcome.edits,
                forge_report=outcome.forge_report,
                artifact_text=outcome.artifact_text,
                patch=outcome.patch,
                receipt=outcome.receipt,
            )
            await self._store.stage_coding_result(row.sequence, binding=binding, evidence=evidence)
            passed = (
                evidence.receipt.objective_status == "passed"
                and evidence.forge_report.gate == "PASS"
            )
            entry = AuditEntry(
                agent="owner-gateway",
                task="owner-pilot",
                action="owner.gateway_result",
                result="completed" if passed else "failed",
                evidence={
                    "phase": "coding_result",
                    "objective_status": evidence.receipt.objective_status,
                },
            )
            if await self._audit.append_beta(entry) != entry.entry_id:
                raise PilotError("audit", uncertain=True)
            if await self._uncertainty(principal):
                raise PilotError("uncertainty", uncertain=True)
            await self._budget.finish_request(lease, success=passed)
            await checkpoint(binding, "publication", finalized=True)
            if await self._uncertainty(principal):
                raise PilotError("uncertainty", uncertain=True)
            if passed:
                await self._store.commit_coding_turn(row.sequence, binding=binding)
            else:
                await self._store.transition(
                    row.sequence,
                    expected="RUNNING",
                    state="FAILED",
                    phase="failed",
                    error_code="coding_failed",
                )

        hooks = SimpleNamespace(
            checkpoint=checkpoint, record_intent=record_intent, publish=publish, uncertain=uncertain
        )
        await self._butler.handle_owner_coding(
            NativeCodingRequest(saved.request, binding),
            grant=grant,
            model=model,
            executor=executor,
            hooks=cast(NativeCodingHooks, hooks),
        )

    async def _perform(
        self, principal: OwnerPrincipal, row: AdmissionRecord, *, butler_turn: bool = False
    ) -> str | None:
        assert row.task_id is not None and row.thread_id is not None
        coding = await self._store.get_coding_record(principal, row.task_id, self._workspace_id)
        if coding is not None:
            await self._perform_coding(principal, coding)
            return None
        try:
            expression = admitted_expression(row.input_json, row.input_digest, row.thread_id)
        except (ValueError, UnicodeError, RecursionError):
            raise PilotError("store") from None
        if self._stopping or await self._uncertainty(principal):
            raise PilotError("uncertainty", uncertain=True)
        lease = await self._budget.reserve_request(principal, row.request_id, row.task_id)
        self._register_lease(lease)
        await self._budget.mark_running(lease)
        if await self._uncertainty(principal):
            raise PilotError("uncertainty", uncertain=True)
        payload = json.loads(row.input_json)
        # A split installation assigns private memory only to the owner Butler.
        memory_enabled = self._enable_memory_tools and (
            butler_turn or self._butler_dispatch is None
        )
        allowed_tools = (
            frozenset({"calculator"})
            if expression is not None
            else frozenset({"calculator", "utc_time", "web_search"})
        )
        if expression is None:
            if self._enable_web_fetch:
                allowed_tools = allowed_tools | {"web_fetch"}
            if memory_enabled:
                allowed_tools = allowed_tools | {"memory_query"}
                # Only the current owner's explicit request can authorize a write.
                if re.match(
                    r"^\s*(?:please\s+)?(?:remember\b(?!\s+(?:when|what|how|where|who|why)\b)|save (?:this|to memory)\b|memorize\b)",
                    payload["message"],
                    re.IGNORECASE,
                ) and not payload["message"].rstrip().endswith("?"):
                    allowed_tools = allowed_tools | {"memory_write"}
            if self._enable_external_tools:
                allowed_tools = allowed_tools | OWNER_EXTERNAL_TOOL_NAMES
        grant = OwnerExecutionGrant(
            lease,
            self._budget,
            max_model_calls=self._budget.limits.model_calls_per_request,
            allowed_tools=allowed_tools,
        )
        config = self._butler_dispatch if butler_turn and self._butler_dispatch else self._dispatch
        recovery = self._owner_recovery(principal)
        if recovery is not None:
            recovery = recovery.for_grant(grant)
        inner = LLMAdapter(
            provider=config.provider,
            model=config.model,
            api_key=config.api_key,
            base_url=config.base_url,
            max_tokens=config.max_tokens,
            temperature=config.temperature,
            timeout=config.timeout,
            proxy=config.proxy,
            reasoning_effort=config.reasoning_effort,
        )
        model = MeteredModel(
            inner,
            OwnerMeteredBinding(
                grant,
                config.provider,
                config.model,
                self._butler_config_id if config is self._butler_dispatch else self._config_id,
            ),
            self._budget,
            self._audit,
            timeout_s=config.timeout,
            spending=self._spending,
            owner_recovery=recovery,
            fallback=None if butler_turn else self._agent_fallback,
        )
        memory_scope = None
        if "memory_query" in allowed_tools:
            if self._memory_store is None:
                raise PilotError("disabled")
            principal_scope = PrincipalScope(
                owner_id=principal.owner_id,
                transport=principal.transport,
                subject_id=principal.subject_id,
            )
            memory_scope = PrincipalMemoryScope(self._memory_store, principal_scope)
        registry = ToolRegistry(
            owner_policy=OwnerToolPolicy(enable_external_tools=self._enable_external_tools),
            audit=self._audit,
            owner_memory_scope=memory_scope,
            owner_recovery=recovery,
        )
        registry.register(CalculatorTool())
        registry.register(UtcTimeTool())
        registry.register(WebSearchTool())
        if self._enable_web_fetch:
            registry.register(WebFetchTool())
        if memory_scope is not None:
            registry.register(MemoryQueryTool(scoped=True))
        if "memory_write" in allowed_tools:
            registry.register(MemoryWriteTool(scoped=True))
        if self._enable_external_tools:
            from agency.tools.external import (
                Last30DaysTool,
                WebScrapeTool,
            )

            for tool in (WebScrapeTool(), Last30DaysTool()):
                registry.register(tool)
        reply = await self._butler.handle_owner_message(
            payload["message"], row.thread_id, grant=grant, model=model, registry=registry
        )
        report = bound_assessment(
            reply.assessment, task_id=row.task_id, execution_status=reply.status, output=reply.text
        )
        if reply.task_id != row.task_id or reply.status != "completed" or report is None:
            raise PilotError("conflict")
        verification = (
            None
            if expression is None
            else make_receipt(
                task_id=row.task_id,
                request_id=row.request_id,
                thread_id=row.thread_id,
                expression=expression,
                response=reply.text,
            ).model_dump(mode="json")
        )
        await self._store.stage_result(
            row.sequence,
            {
                "task_id": row.task_id,
                "response": reply.text,
                "assessment": report.model_dump(mode="json"),
                **({} if verification is None else {"verification": verification}),
            },
        )
        entry = AuditEntry(
            agent="owner-gateway",
            task="owner-pilot",
            action="owner.gateway_result",
            result="completed",
            evidence={"phase": "gateway_result"},
        )
        if await self._audit.append_beta(entry) != entry.entry_id:
            raise PilotError("audit", uncertain=True)
        if await self._uncertainty(principal):
            raise PilotError("uncertainty", uncertain=True)
        await self._budget.finish_request(lease, success=True)
        if await self._uncertainty(principal):
            raise PilotError("uncertainty", uncertain=True)
        if verification is None:
            await self._store.commit_turn(row.sequence, text=reply.text, assessment=report)
        else:
            await self._store.commit_turn(
                row.sequence, text=reply.text, assessment=report, verification=verification
            )
        return reply.text

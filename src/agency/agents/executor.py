"""Single-task execution with retry, timeout, and error recovery.

:class:`AgentExecutor` wraps an LLM (or any async/sync callable) with
production hardening:

* per-attempt timeouts via :func:`asyncio.timeout`,
* bounded retries with exponential backoff on transient failures,
* cancellation through :meth:`AgentExecutor.cancel`,
* observable per-task status via :meth:`AgentExecutor.get_status`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from enum import Enum
from threading import RLock
from typing import Any
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.agents.assessment import ExecutionAssessment
from agency.agents.intelligence import ProfileError, load_agent_profile, profile_prompt_block
from agency.llm.adapter import LLMAdapter

logger = structlog.get_logger(__name__)

# Callable invoked as ``llm(prompt, context)``; may be sync or async and may
# return a plain string or a structured payload.
LLMCallable = Callable[[str, dict[str, Any]], Any | Awaitable[Any]]

_NON_RETRYABLE = (ValueError, TypeError, KeyError, AttributeError)


class ExecutionStatus(str, Enum):
    """Lifecycle state of one executed task."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"

    def __str__(self) -> str:
        return self.value


class ExecutionContext(BaseModel):
    """Knobs carried alongside a single execution."""

    model_config = ConfigDict(frozen=False, extra="forbid")

    timeout_s: float = Field(default=60.0, gt=0, description="Per-attempt timeout in seconds.")
    max_retries: int = Field(default=2, ge=0, description="Retries after the initial attempt.")
    backoff_base_s: float = Field(default=0.5, ge=0, description="Base backoff between retries.")
    model: str = Field(default="", description="Preferred model name, if any.")
    agent_id: str | None = Field(default=None, description="Agent executing this task.")
    subtask_id: str | None = Field(
        default=None, description="Subtask identifier, if part of a plan."
    )
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExecutionResult(BaseModel):
    """Outcome of :meth:`AgentExecutor.execute`."""

    model_config = ConfigDict(frozen=False, extra="forbid")

    task_id: str
    status: ExecutionStatus
    output: Any = None
    assessment: ExecutionAssessment | None = None
    error: str | None = None
    # LE-11b structured failure facts (never parsed back out of ``error``):
    # provider HTTP status only when the exception carried an int status.
    error_class: str | None = None
    error_status: int | None = None
    attempts: int = Field(default=1, ge=0)
    duration_s: float = Field(default=0.0, ge=0.0)
    model: str = Field(default="")


async def _maybe_await(value: Any | Awaitable[Any]) -> Any:
    if asyncio.iscoroutine(value) or isinstance(value, Awaitable):
        return await value
    return value


class AgentExecutor:
    """Runs a single agent task against an LLM backend with hardening.

    Parameters
    ----------
    llm:
        Either a callable ``(prompt, context_dict) -> output`` (sync or
        async) or an :class:`~agency.llm.adapter.LLMAdapter` instance (in
        which case ``llm.generate`` is used). When omitted a default
        ``LLMAdapter`` is created — it serves real LLM calls when API keys
        are configured and falls back to deterministic echo mode otherwise.
    default_timeout_s / default_max_retries / default_backoff_base_s:
        Defaults applied when :class:`ExecutionContext` leaves them unset.
    """

    def __init__(
        self,
        llm: LLMCallable | LLMAdapter | None = None,
        *,
        default_timeout_s: float = 60.0,
        default_max_retries: int = 2,
        default_backoff_base_s: float = 0.5,
    ) -> None:
        self._adapter: LLMAdapter | None
        if llm is None:
            self._adapter = LLMAdapter()
            self._llm: LLMCallable = self._adapter.generate
        elif isinstance(llm, LLMAdapter):
            self._adapter = llm
            self._llm = llm.generate
        elif hasattr(llm, "generate"):
            # Duck-typed LLM adapter (e.g. test doubles exposing generate()).
            self._adapter = None
            self._llm = llm.generate
        else:
            self._adapter = None
            self._llm = llm
        self._default_timeout_s = default_timeout_s
        self._default_max_retries = default_max_retries
        self._default_backoff_base_s = default_backoff_base_s
        self._statuses: dict[str, ExecutionStatus] = {}
        self._running: dict[str, asyncio.Task[Any]] = {}
        self._cancelled: set[str] = set()
        self._lock = RLock()
        self._log = structlog.get_logger(__name__)

    @property
    def adapter(self) -> LLMAdapter | None:
        """The backing :class:`LLMAdapter`, if this executor uses one."""
        return self._adapter

    @property
    def llm(self) -> LLMCallable:
        """The underlying LLM callable invoked as ``llm(prompt, context)``."""
        return self._llm

    # ------------------------------------------------------------------ #
    # Execution
    # ------------------------------------------------------------------ #

    async def execute(
        self,
        task: str | dict[str, Any],
        context: ExecutionContext | dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> ExecutionResult:
        """Run ``task`` to completion (or terminal failure).

        Retries transient errors up to ``max_retries`` with exponential
        backoff; non-retryable programmer errors (``ValueError``,
        ``TypeError``, ``KeyError``, ``AttributeError``) fail fast. Metered
        policy denials and unknown outcomes set FAILED and propagate unchanged
        to the gateway; they must never become retryable/result-only failures.
        """
        # Deferred to keep cold imports independent of Telegram's package exports.
        from agency.llm.metered import MeteredDenied, MeteredError

        ctx = self._coerce_context(context)
        prompt, payload = self._coerce_task(task)
        prompt = self._with_profile_prompt(prompt, ctx.agent_id)
        tid = task_id or payload.get("task_id", str(uuid4()))
        timeout = ctx.timeout_s or self._default_timeout_s
        max_retries = ctx.max_retries if context is not None else self._default_max_retries
        backoff = ctx.backoff_base_s or self._default_backoff_base_s

        self._set_status(tid, ExecutionStatus.RUNNING)
        with self._lock:
            current = asyncio.current_task()
            if current is not None:
                self._running[tid] = current

        started = time.perf_counter()
        attempts = 0
        last_error: str | None = None
        last_error_class: str | None = None
        last_error_status: int | None = None
        try:
            for attempt in range(max_retries + 1):
                attempts = attempt + 1
                with self._lock:
                    if tid in self._cancelled:
                        self._set_status(tid, ExecutionStatus.CANCELLED)
                        return self._result(
                            tid,
                            ExecutionStatus.CANCELLED,
                            None,
                            "cancelled",
                            attempts,
                            started,
                            ctx,
                        )
                try:
                    # Keep cancellation in this task: wait_for can discard a
                    # child's typed unknown outcome on caller cancellation.
                    async with asyncio.timeout(timeout):
                        llm_context: dict[str, Any] = {"task_id": tid, **ctx.metadata}
                        if ctx.model:
                            llm_context["model"] = ctx.model
                        output = await self._invoke_llm(prompt, llm_context)
                    self._set_status(tid, ExecutionStatus.COMPLETED)
                    self._log.info("executor.completed", task_id=tid, attempts=attempts)
                    return self._result(
                        tid, ExecutionStatus.COMPLETED, output, None, attempts, started, ctx
                    )
                except (MeteredDenied, MeteredError) as exc:
                    self._set_status(tid, ExecutionStatus.FAILED)
                    self._log.warning(
                        "executor.metered_blocked",
                        task_id=tid,
                        attempt=attempts,
                        error_class=type(exc).__name__,
                    )
                    raise
                except asyncio.CancelledError:
                    self._set_status(tid, ExecutionStatus.CANCELLED)
                    self._log.warning("executor.cancelled", task_id=tid, attempts=attempts)
                    raise
                except TimeoutError as exc:
                    last_error = f"timed out after {timeout}s: {exc}"
                    last_error_class, last_error_status = self._structured_error(exc)
                    self._log.warning("executor.timeout", task_id=tid, attempt=attempts)
                    if attempt >= max_retries:
                        self._set_status(tid, ExecutionStatus.TIMEOUT)
                        return self._result(
                            tid,
                            ExecutionStatus.TIMEOUT,
                            None,
                            last_error,
                            attempts,
                            started,
                            ctx,
                            error_class=last_error_class,
                            error_status=last_error_status,
                        )
                except _NON_RETRYABLE as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    last_error_class, last_error_status = self._structured_error(exc)
                    # Never dump the exception body/traceback: a model failure can
                    # echo the private prompt. Class + attempt + task id suffice.
                    self._log.error(
                        "executor.non_retryable",
                        task_id=tid,
                        attempt=attempts,
                        error_class=type(exc).__name__,
                    )
                    self._set_status(tid, ExecutionStatus.FAILED)
                    return self._result(
                        tid,
                        ExecutionStatus.FAILED,
                        None,
                        last_error,
                        attempts,
                        started,
                        ctx,
                        error_class=last_error_class,
                        error_status=last_error_status,
                    )
                except Exception as exc:  # noqa: BLE001 — transient by definition here
                    last_error = f"{type(exc).__name__}: {exc}"
                    last_error_class, last_error_status = self._structured_error(exc)
                    self._log.warning(
                        "executor.retry",
                        task_id=tid,
                        attempt=attempts,
                        error_class=type(exc).__name__,
                    )
                    if attempt >= max_retries:
                        self._set_status(tid, ExecutionStatus.FAILED)
                        return self._result(
                            tid,
                            ExecutionStatus.FAILED,
                            None,
                            last_error,
                            attempts,
                            started,
                            ctx,
                            error_class=last_error_class,
                            error_status=last_error_status,
                        )
                await asyncio.sleep(backoff * (2**attempt))
            self._set_status(tid, ExecutionStatus.FAILED)
            return self._result(
                tid,
                ExecutionStatus.FAILED,
                None,
                last_error,
                attempts,
                started,
                ctx,
                error_class=last_error_class,
                error_status=last_error_status,
            )
        finally:
            with self._lock:
                self._running.pop(tid, None)

    async def _invoke_llm(self, prompt: str, context: dict[str, Any]) -> Any:
        # Audit acknowledgement can fail after the concrete wrapper dispatched.
        # Classify raw/interrupted acknowledgement before retry/timeout handling.
        from agency.llm.metered import MeteredDenied, MeteredError, MeteredModel

        try:
            return await _maybe_await(self._llm(prompt, context))
        except (MeteredDenied, MeteredError):
            raise
        except (Exception, asyncio.CancelledError) as exc:
            if type(getattr(self._llm, "__self__", None)) is MeteredModel:
                raise MeteredError("metered: model unavailable") from exc
            raise

    def cancel(self, task_id: str) -> bool:
        """Request cancellation of a running task.

        Returns ``True`` if the task was running (or queued) and is now
        marked cancelled; ``False`` if the id is unknown or terminal.
        """
        with self._lock:
            status = self._statuses.get(task_id)
            if status not in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING):
                return False
            self._cancelled.add(task_id)
            self._statuses[task_id] = ExecutionStatus.CANCELLED
            running = self._running.get(task_id)
        if running is not None and not running.done():
            running.cancel()
        self._log.warning("executor.cancel", task_id=task_id)
        return True

    def get_status(self, task_id: str) -> ExecutionStatus | None:
        """Return the last known status, or ``None`` if never seen."""
        with self._lock:
            return self._statuses.get(task_id)

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _set_status(self, task_id: str, status: ExecutionStatus) -> None:
        with self._lock:
            self._statuses[task_id] = status

    @staticmethod
    def _structured_error(exc: BaseException) -> tuple[str, int | None]:
        """Class name + int HTTP status from ``exc.response`` (LE-11b)."""
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        return type(exc).__name__, status_code if type(status_code) is int else None

    @staticmethod
    def _result(
        task_id: str,
        status: ExecutionStatus,
        output: Any,
        error: str | None,
        attempts: int,
        started: float,
        ctx: ExecutionContext,
        *,
        error_class: str | None = None,
        error_status: int | None = None,
    ) -> ExecutionResult:
        return ExecutionResult(
            task_id=task_id,
            status=status,
            output=output,
            error=error,
            error_class=error_class,
            error_status=error_status if type(error_status) is int else None,
            attempts=attempts,
            duration_s=max(0.0, time.perf_counter() - started),
            model=ctx.model,
        )

    @staticmethod
    def _coerce_task(task: str | dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if isinstance(task, str):
            if not task.strip():
                raise ValueError("task must not be empty.")
            return task, {}
        # Handle TaskMessage dataclass (from kernel.tasks)
        if hasattr(task, "content") and hasattr(task, "task_id"):
            prompt = str(getattr(task, "content", ""))
            if not prompt.strip():
                raise ValueError("task must not be empty.")
            return prompt, {"task_id": task.task_id, "type": getattr(task, "type", "")}
        prompt = str(task.get("prompt", task.get("description", "")))
        if not prompt.strip():
            raise ValueError("task dict must carry a 'prompt' or 'description'.")
        return prompt, dict(task)

    def _coerce_context(
        self, context: ExecutionContext | dict[str, Any] | None
    ) -> ExecutionContext:
        if context is None:
            return ExecutionContext(
                timeout_s=self._default_timeout_s,
                max_retries=self._default_max_retries,
                backoff_base_s=self._default_backoff_base_s,
            )
        if isinstance(context, ExecutionContext):
            return context
        merged: dict[str, Any] = {
            "timeout_s": self._default_timeout_s,
            "max_retries": self._default_max_retries,
            "backoff_base_s": self._default_backoff_base_s,
            **context,
        }
        return ExecutionContext.model_validate(merged)

    def _with_profile_prompt(self, prompt: str, agent_id: str | None) -> str:
        """Append the agent's private intelligence profile when one exists.

        Appended — never prepended — so system/factory prompt prefix
        contracts (runtime prompt consumption, autonomy context propagation)
        stay byte-identical. Only a private per-agent profile is injected:
        the committed template alone carries no agent-specific information,
        and template-only agents keep their exact historical prompts.
        Fail-open (AIS spec §10): a missing or invalid profile never breaks a
        task — the profile is descriptive context, so execution continues
        unprofiled and the gap is logged.
        """
        if not agent_id:
            return prompt
        try:
            profile = load_agent_profile(agent_id)
        except ProfileError as exc:
            self._log.warning("executor.profile_unavailable", agent_id=agent_id, error=str(exc))
            return prompt
        if profile.source != "private":
            return prompt
        return prompt + "\n\n" + profile_prompt_block(profile)

    @staticmethod
    async def _echo_backend(prompt: str, context: dict[str, Any]) -> dict[str, Any]:
        """Deprecated legacy echo backend.

        Kept for backwards compatibility only. New code paths use
        :class:`~agency.llm.adapter.LLMAdapter` (which itself falls back
        to echo mode when no credentials are configured).
        """
        return {"echo": prompt, "task_id": context.get("task_id")}


__all__ = ["AgentExecutor", "ExecutionContext", "ExecutionResult", "ExecutionStatus"]

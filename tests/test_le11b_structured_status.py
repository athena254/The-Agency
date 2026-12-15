"""LE-11b structured provider status: executor -> orchestrator -> Butler.

No string parsing anywhere: ``error_status`` is an ``int`` field carried
structurally, ``error_class`` a string field, and the legacy string
``error`` field stays for compatibility.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agency.agents.executor import (
    AgentExecutor,
    ExecutionContext,
    ExecutionResult,
    ExecutionStatus,
)
from agency.butler.config import ButlerConfig
from agency.butler.service import ButlerService
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.invalid/v1/chat")
    response = httpx.Response(status_code, content=b"provider body", request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


# ------------------------------------------------------------------ #
# Executor
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_executor_http_503_populates_structured_status() -> None:
    async def bad(_prompt: str, _ctx: dict[str, Any]) -> str:
        raise _http_status_error(503)

    ex = AgentExecutor(llm=bad)
    result = await ex.execute("t", ExecutionContext(max_retries=0, backoff_base_s=0.0))
    assert result.status is ExecutionStatus.FAILED
    assert result.error_status == 503
    assert result.error_class == "HTTPStatusError"
    assert result.error is not None and "HTTPStatusError" in result.error


@pytest.mark.asyncio
async def test_executor_non_int_status_stays_none() -> None:
    class WeirdError(RuntimeError):
        pass

    async def bad(_prompt: str, _ctx: dict[str, Any]) -> str:
        exc = WeirdError("boom")
        exc.response = SimpleNamespace(status_code="503")  # type: ignore[attr-defined]
        raise exc

    ex = AgentExecutor(llm=bad)
    result = await ex.execute("t", ExecutionContext(max_retries=0, backoff_base_s=0.0))
    assert result.status is ExecutionStatus.FAILED
    assert result.error_status is None
    assert result.error_class == "WeirdError"


@pytest.mark.asyncio
async def test_executor_non_retryable_populates_structured_status() -> None:
    class BadInput(ValueError):
        pass

    async def bad(_prompt: str, _ctx: dict[str, Any]) -> str:
        exc = BadInput("boom")
        exc.response = SimpleNamespace(status_code=429)  # type: ignore[attr-defined]
        raise exc

    ex = AgentExecutor(llm=bad)
    result = await ex.execute("t", ExecutionContext(max_retries=3, backoff_base_s=0.0))
    assert result.status is ExecutionStatus.FAILED
    assert result.attempts == 1
    assert result.error_status == 429
    assert result.error_class == "BadInput"


@pytest.mark.asyncio
async def test_executor_success_has_no_error_fields() -> None:
    ex = AgentExecutor(llm=lambda prompt, ctx: f"echo:{prompt}")
    result = await ex.execute("hello")
    assert result.status is ExecutionStatus.COMPLETED
    assert result.error_status is None
    assert result.error_class is None


# ------------------------------------------------------------------ #
# Orchestrator terminal output
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_orchestrator_terminal_output_carries_first_failure_status() -> None:
    orch = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    await orch.start()
    try:
        agent = await orch.register_agent(
            name="clinician", domain="healthcare", capabilities=["analyze"]
        )

        async def failing_execute(**_kwargs: Any) -> ExecutionResult:
            return ExecutionResult(
                task_id="t",
                status=ExecutionStatus.FAILED,
                output="",
                error="HTTPStatusError: boom",
                error_class="HTTPStatusError",
                error_status=503,
            )

        orch._executor = SimpleNamespace(execute=failing_execute)  # type: ignore[attr-defined]
        task = await orch.submit_task(
            title="Lookup", description="Summarize the evidence", agent_id=agent.id
        )
        result = await orch.execute_task(task.task_id)
        assert result.status is ExecutionStatus.FAILED
        assert result.error_status == 503
        assert result.error_class == "HTTPStatusError"
        stored = await orch.get_task(task.task_id)
        assert stored.output["error_class"] == "HTTPStatusError"
        assert stored.output["error_status"] == 503
    finally:
        await orch.stop()


# ------------------------------------------------------------------ #
# Butler _execute_result branches
# ------------------------------------------------------------------ #


def _butler_service() -> ButlerService:
    return ButlerService(
        config=ButlerConfig(timeout=2.0, persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )


@pytest.mark.asyncio
async def test_butler_dispatcher_branch_surfaces_output_error_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _butler_service()
    await service.start()

    async def fake_submit(**_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(task_id="task-d503")

    async def fake_wait(task_id: str, *, timeout: float | None = None) -> SimpleNamespace:
        _ = (task_id, timeout)
        return SimpleNamespace(
            status=TaskStatus.FAILED,
            output={
                "summary": "",
                "partial_answer": "",
                "assessment": None,
                "error_class": "HTTPStatusError",
                "error_status": 503,
            },
        )

    real = service._orchestrator
    monkeypatch.setattr(
        service,
        "_orchestrator",
        SimpleNamespace(
            has_dispatcher=True,
            submit_task=fake_submit,
            wait_task_result=fake_wait,
            stop=real.stop,
        ),
    )
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
    finally:
        await service.stop()
    assert turn.status == "failed"
    assert turn.task_id == "task-d503"
    assert turn.error_class == "HTTPStatusError"
    assert turn.error_status == 503


@pytest.mark.asyncio
async def test_butler_inline_branch_surfaces_result_error_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _butler_service()
    await service.start()

    async def fake_submit(**_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(task_id="task-i503")

    async def fake_execute(task_id: str, *, context: Any = None) -> ExecutionResult:
        _ = context
        return ExecutionResult(
            task_id=task_id,
            status=ExecutionStatus.FAILED,
            output="",
            error="HTTPStatusError: boom",
            error_class="HTTPStatusError",
            error_status=503,
        )

    real = service._orchestrator
    monkeypatch.setattr(
        service,
        "_orchestrator",
        SimpleNamespace(
            has_dispatcher=False,
            submit_task=fake_submit,
            execute_task=fake_execute,
            stop=real.stop,
        ),
    )
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
    finally:
        await service.stop()
    assert turn.status == "failed"
    assert turn.task_id == "task-i503"
    assert turn.error_class == "HTTPStatusError"
    assert turn.error_status == 503

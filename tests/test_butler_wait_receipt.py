"""Wait-timeout receipts: the reply deadline never cancels durable work."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agency.butler.config import ButlerConfig
from agency.butler.service import ButlerService
from agency.orchestrator import AgencyOrchestrator


async def _drain_until(event: asyncio.Event, timeout_s: float = 3.0) -> None:
    for _ in range(int(timeout_s / 0.01)):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("detached execution did not progress")


@pytest.mark.asyncio
async def test_timeout_keeps_task_receipt_and_detaches_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ButlerService(
        config=ButlerConfig(timeout=0.05),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )
    await service.start()
    release = asyncio.Event()
    entered = asyncio.Event()
    finished = asyncio.Event()

    async def fake_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-123"
        entered.set()
        await release.wait()
        finished.set()
        return "done after deadline", "task-123"

    monkeypatch.setattr(service, "_execute_result", fake_execute)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
        assert turn.status == "timeout"
        assert turn.task_id == "task-123"
        assert turn.receipt_state == "running"
        assert "task-123" in turn.text, "reply lost the durable task link"
        assert entered.is_set()
        release.set()
        await _drain_until(finished)
    finally:
        release.set()
        await service.stop()


@pytest.mark.asyncio
async def test_cancel_is_an_explicit_authorized_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CancellingOrchestrator(AgencyOrchestrator):
        def __init__(self) -> None:
            super().__init__(memory_db_path=":memory:", skill_db_path=":memory:")
            self.cancelled: list[str] = []

        def cancel_task(self, task_id: str) -> bool:
            self.cancelled.append(task_id)
            return True

    orchestrator = CancellingOrchestrator()
    service = ButlerService(
        config=ButlerConfig(timeout=0.05),
        orchestrator=orchestrator,
        task_cancel_authorizer=lambda principal, _task_id: principal == "owner",
    )
    await service.start()
    try:
        assert await service.cancel_task("task-123", principal="someone-else") is False
        assert orchestrator.cancelled == []
        assert await service.cancel_task("task-123", principal="owner") is True
        assert orchestrator.cancelled == ["task-123"]
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_persona_framing_keeps_structured_timeout_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ButlerService(
        config=ButlerConfig(timeout=0.05, persona_enabled=True),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )
    await service.start()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-456"
        entered.set()
        await release.wait()
        return "completed", "task-456"

    class Framer:
        async def frame(self, text: str, **_kwargs: Any) -> str:
            return f"framed: {text}"

    monkeypatch.setattr(service, "_execute_result", fake_execute)
    monkeypatch.setattr(service, "_ensure_persona", lambda: Framer())
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
        assert turn.status == "timeout"  # framing never runs on timeout replies
        assert turn.task_id == "task-456"
        assert turn.receipt_state == "running"
    finally:
        release.set()
        await service.stop()
    _ = entered


@pytest.mark.asyncio
async def test_turn_path_delivers_verbatim_preserving_structured_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ButlerService(
        config=ButlerConfig(timeout=1.0, persona_enabled=True),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )
    await service.start()

    async def complete(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-789"
        return "raw answer", "task-789"

    framed: list[str] = []

    class Framer:
        async def frame(self, text: str, **_kwargs: Any) -> str:
            framed.append(text)
            return f"framed: {text}"

    monkeypatch.setattr(service, "_execute_result", complete)
    monkeypatch.setattr(service, "_ensure_persona", lambda: Framer())
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
        # §1A.3: no re-voicing in the turn path — the agent's raw answer is
        # delivered verbatim and the structured link is untouched.
        assert framed == []
        assert turn.text == "raw answer"
        assert turn.task_id == "task-789"
        assert turn.receipt_state == "completed"
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_timeout_receipt_error_fields_are_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeout receipts are running receipts, never failure receipts."""
    service = ButlerService(
        config=ButlerConfig(timeout=0.2, persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )
    await service.start()
    release = asyncio.Event()

    async def fake_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-timeout-fields"
        await release.wait()
        return "done", "task-timeout-fields"

    monkeypatch.setattr(service, "_execute_result", fake_execute)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
        assert turn.status == "timeout"
        assert turn.task_id == "task-timeout-fields"
        assert turn.error_class is None
        assert turn.error_status is None
    finally:
        release.set()
        await service.stop()


@pytest.mark.asyncio
async def test_failure_receipt_preserves_holder_task_id_without_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LE-11a: a failed turn keeps the holder task link; secrets never surface."""
    canary = "CANARY-SECRET-DO-NOT-LEAK"
    service = ButlerService(
        config=ButlerConfig(timeout=1.0, persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )
    await service.start()

    async def fake_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-failed-1"
        raise RuntimeError(f"provider exploded: {canary}")

    monkeypatch.setattr(service, "_execute_result", fake_execute)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
        assert turn.status == "failed"
        assert turn.receipt_state == "failed"
        assert turn.task_id == "task-failed-1"
        assert turn.error_class == "RuntimeError"
        assert turn.error_status is None
        assert "(task task-failed-1)" in turn.text
        assert canary not in turn.text
        assert canary not in str(turn.error_class)
    finally:
        await service.stop()

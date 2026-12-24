"""LE-8 single turn deadline + LE-11a failure receipts.

The whole-turn budget (``ButlerConfig.timeout``) must bound context
assembly, routing and execution wait combined — not just the execution
wait. (Persona framing was removed from the turn path by §1A.3; the
budget test below pins that it is never invoked.) Failure turns must preserve the durable task
link and carry sanitized error class/status only (never exception text
or provider bodies).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from agency.butler.config import ButlerConfig
from agency.butler.decision import JevDecisionModel
from agency.butler.server import _build_llm_callable, create_app
from agency.butler.service import ButlerExecutionError, ButlerService
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator

CANARY = "CANARY-SECRET-DO-NOT-LEAK"
OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"


def _service(**config_overrides: Any) -> ButlerService:
    config_overrides.setdefault("persona_enabled", False)
    return ButlerService(
        config=ButlerConfig(**config_overrides),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )


def _fake_execute_returning(text: str, task_id: str, seen: dict[str, Any] | None = None) -> Any:
    async def fake_execute(
        _agent: Any,
        _message: str,
        context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if seen is not None:
            seen["context"] = dict(context)
        if task_holder is not None:
            task_holder["task_id"] = task_id
        return text, task_id

    return fake_execute


# ------------------------------------------------------------------ #
# Whole-turn budget: routing + context slices
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_slow_routing_llm_counts_against_turn_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Routing gets at most 25% of the turn budget, not a fresh slice."""

    async def slow_llm(_prompt: str, _context: dict[str, Any]) -> str:
        await asyncio.sleep(3)
        return "security"

    service = ButlerService(
        config=ButlerConfig(timeout=0.30, routing_timeout=0.25, persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        llm=slow_llm,
    )
    await service.start()
    monkeypatch.setattr(service, "_execute_result", _fake_execute_returning("done", "task-r1"))
    try:
        started = time.monotonic()
        turn = await service.handle_message_turn("hello there", "owner", {})
        elapsed = time.monotonic() - started
    finally:
        await service.stop()
    # 25% of 0.30s = 0.075s routing slice; a fresh routing_timeout slice
    # alone would hold the turn for ~0.25s.
    assert elapsed < 0.20, f"routing escaped the turn budget: {elapsed:.2f}s"
    assert turn.status == "completed"
    assert turn.text == "done"


@pytest.mark.asyncio
async def test_slow_context_recall_is_bounded_and_turn_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Context recall gets at most 20% of the budget, then empty-continue."""

    async def slow_recall(_sender: str, _message: str) -> str:
        await asyncio.sleep(2)
        return "stale context"

    service = _service(timeout=0.50)
    await service.start()
    monkeypatch.setattr(service, "_recall_history", slow_recall)
    monkeypatch.setattr(service, "_execute_result", _fake_execute_returning("done", "task-c1"))
    try:
        started = time.monotonic()
        turn = await service.handle_message_turn("hello there", "owner", {})
        elapsed = time.monotonic() - started
    finally:
        await service.stop()
    # 20% of 0.50s = 0.10s context slice.
    assert elapsed < 0.35, f"context recall escaped its slice: {elapsed:.2f}s"
    assert turn.status == "completed"
    assert turn.text == "done"


@pytest.mark.asyncio
async def test_routing_layers_share_one_cumulative_sub_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision + LLM layers share one routing sub-deadline, not two slices."""

    class SlowJevClient:
        async def judge(
            self, _state: dict[str, Any], _questions: dict[str, dict[str, str]]
        ) -> dict[str, float]:
            await asyncio.sleep(3)
            return {"routes_to_security": 0.9}

    async def slow_llm(_prompt: str, _context: dict[str, Any]) -> str:
        await asyncio.sleep(3)
        return "security"

    service = ButlerService(
        config=ButlerConfig(
            decision_provider="jev",
            timeout=2.0,
            routing_timeout=0.4,
            persona_enabled=False,
        ),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        llm=slow_llm,
    )
    service._decision_model = JevDecisionModel(SlowJevClient(), service.router)  # type: ignore[arg-type]
    await service.start()
    monkeypatch.setattr(service, "_execute_result", _fake_execute_returning("done", "task-r2"))
    try:
        started = time.monotonic()
        turn = await service.handle_message_turn("hello there", "owner", {})
        elapsed = time.monotonic() - started
    finally:
        await service.stop()
    # One shared 0.4s sub-budget: two fresh 0.4s slices would take ~0.8s.
    assert elapsed < 0.65, f"routing layers did not share a sub-budget: {elapsed:.2f}s"
    assert turn.status == "completed"


# ------------------------------------------------------------------ #
# Whole-turn budget: execution + persona
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_deadline_expiry_returns_running_receipt_and_detached_work_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(timeout=0.30)
    await service.start()
    release = asyncio.Event()
    finished = asyncio.Event()
    seen: dict[str, Any] = {}

    async def slow_execute(
        _agent: Any,
        _message: str,
        context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        seen["context"] = dict(context)
        if task_holder is not None:
            task_holder["task_id"] = "task-d1"
        await release.wait()
        finished.set()
        return "done after deadline", "task-d1"

    monkeypatch.setattr(service, "_execute_result", slow_execute)
    try:
        started = time.monotonic()
        # A caller-supplied deadline must be stripped, never trusted.
        turn = await service.handle_message_turn(
            "hello there", "owner", {"_turn_deadline": time.monotonic() + 999}
        )
        elapsed = time.monotonic() - started
        assert elapsed < 0.55
        assert turn.status == "timeout"
        assert turn.task_id == "task-d1"
        assert turn.receipt_state == "running"
        assert "(task task-d1" in turn.text
        # Timeout receipts carry no failure error fields.
        assert turn.error_class is None
        assert turn.error_status is None
        # The server-stamped deadline threaded through context is the
        # real whole-turn deadline (~now + budget), not the caller's.
        stamped = seen["context"].get("_turn_deadline")
        assert isinstance(stamped, float)
        assert started + 0.15 < stamped < started + 0.45
        release.set()
        for _ in range(300):
            if finished.is_set():
                break
            await asyncio.sleep(0.01)
        assert finished.is_set(), "detached execution never completed after release"
    finally:
        release.set()
        await service.stop()


@pytest.mark.asyncio
async def test_turn_path_never_invokes_persona_framing_within_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§1A.3: framing left the turn path, so a would-be slow framer is
    never invoked — the verbatim reply returns inside the budget."""
    framed: list[str] = []

    class SlowFramer:
        async def frame(self, text: str, **_kwargs: Any) -> str:
            framed.append(text)
            await asyncio.sleep(2)
            return f"framed: {text}"

    service = _service(timeout=0.60, persona_enabled=True)
    await service.start()
    monkeypatch.setattr(
        service, "_execute_result", _fake_execute_returning("raw answer", "task-p1")
    )
    monkeypatch.setattr(service, "_ensure_persona", lambda: SlowFramer())
    try:
        started = time.monotonic()
        turn = await service.handle_message_turn("hello there", "owner", {})
        elapsed = time.monotonic() - started
        entries = await service._audit.query()
    finally:
        await service.stop()
    assert elapsed < 1.2, f"persona framing escaped the turn budget: {elapsed:.2f}s"
    assert framed == []  # the framer was never consulted
    assert turn.status == "completed"
    assert turn.text == "raw answer", "agent output must be delivered verbatim"
    handle_entries = [e for e in entries if e.action == "butler.handle_message"]
    assert handle_entries
    assert (handle_entries[-1].evidence or {})["framing"] == "disabled"


@pytest.mark.asyncio
async def test_wait_task_result_receives_remaining_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dispatcher wait is clamped to the remaining turn budget."""
    service = _service(timeout=2.0)
    await service.start()
    captured: dict[str, Any] = {}

    async def fake_submit(**_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(task_id="task-w1")

    async def fake_wait(task_id: str, *, timeout: float | None = None) -> SimpleNamespace:
        captured["task_id"] = task_id
        captured["timeout"] = timeout
        return SimpleNamespace(
            status=TaskStatus.COMPLETED, output={"summary": "done", "assessment": None}
        )

    real_orchestrator = service._orchestrator
    fake_orchestrator = SimpleNamespace(
        has_dispatcher=True,
        submit_task=fake_submit,
        wait_task_result=fake_wait,
        stop=real_orchestrator.stop,
    )
    monkeypatch.setattr(service, "_orchestrator", fake_orchestrator)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
    finally:
        await service.stop()
    assert turn.status == "completed"
    assert captured["task_id"] == "task-w1"
    assert captured["timeout"] is not None, "wait_task_result got no timeout clamp"
    assert 0.5 < captured["timeout"] <= 2.0


# ------------------------------------------------------------------ #
# Config validator
# ------------------------------------------------------------------ #


def test_routing_timeout_above_turn_timeout_is_rejected() -> None:
    with pytest.raises((ValueError, ValidationError)):
        ButlerConfig(timeout=1.0, routing_timeout=2.0)
    # Defaults stay valid (10s routing within the 60s turn budget).
    config = ButlerConfig()
    assert config.routing_timeout <= config.timeout


# ------------------------------------------------------------------ #
# LE-11a failure receipts
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_provider_503_surfaces_class_and_status_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = httpx.Request("POST", "https://example.invalid/v1/chat")
    response = httpx.Response(503, content=CANARY.encode(), request=request)

    async def failing_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-503"
        raise httpx.HTTPStatusError(f"boom {CANARY}", request=request, response=response)

    service = _service(timeout=1.0)
    await service.start()
    monkeypatch.setattr(service, "_execute_result", failing_execute)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
    finally:
        await service.stop()
    assert turn.status == "failed"
    assert turn.receipt_state == "failed"
    assert turn.task_id == "task-503"
    assert turn.error_class == "HTTPStatusError"
    assert turn.error_status == 503
    assert "(task task-503)" in turn.text
    assert CANARY not in turn.text
    assert CANARY not in str(turn.error_class)


@pytest.mark.asyncio
async def test_execution_error_receipt_fields_reach_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-e1"
        raise ButlerExecutionError(
            "Task execution failed with status: failed",
            task_id="task-e1",
            status="failed",
            error_class="ButlerExecutionError",
            error_status=None,
        )

    service = _service(timeout=1.0)
    await service.start()
    monkeypatch.setattr(service, "_execute_result", failing_execute)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
    finally:
        await service.stop()
    assert turn.status == "failed"
    assert turn.task_id == "task-e1"
    assert turn.error_class == "ButlerExecutionError"
    assert turn.error_status is None


def test_butler_execution_error_carries_receipt_attrs() -> None:
    bare = ButlerExecutionError("nope")
    assert bare.task_id is None
    assert bare.status is None
    assert bare.error_class is None
    assert bare.error_status is None
    rich = ButlerExecutionError(
        "nope", task_id="t-1", status="failed", error_class="X", error_status=502
    )
    assert rich.task_id == "t-1"
    assert rich.status == "failed"
    assert rich.error_class == "X"
    assert rich.error_status == 502


# ------------------------------------------------------------------ #
# Provider clamps (routing adapter only)
# ------------------------------------------------------------------ #


def test_server_llm_adapter_timeout_clamped_to_routing_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key-for-clamp")
    config = ButlerConfig(
        llm_provider="openai",
        llm_model="gpt-4o-mini",
        timeout=60.0,
        routing_timeout=7.0,
        persona_enabled=False,
    )
    generate = _build_llm_callable(config)
    assert generate is not None
    adapter = generate.__self__  # bound LLMAdapter.generate
    assert adapter._timeout == pytest.approx(7.0)


@pytest.mark.asyncio
async def test_http_llm_timeout_clamped_to_routing_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"choices": [{"message": {"content": "general"}}]}

    class FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured["timeout"] = kwargs.get("timeout")

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def post(self, *_args: Any, **_kwargs: Any) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setenv("LLM_API_KEY", "sk-test-key-for-clamp")
    # Repo .env may point api_key_env_var at AGENCY_LLM_API_KEY; set both names.
    monkeypatch.setenv("AGENCY_LLM_API_KEY", "sk-test-key-for-clamp")
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    service = ButlerService(
        config=ButlerConfig(
            timeout=60.0,
            routing_timeout=3.0,
            persona_enabled=False,
            llm_provider="openai",
            llm_base_url="",
        ),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
    )
    result = await service._http_llm("classify this", {})
    assert result == "general"
    assert captured["timeout"] == pytest.approx(3.0)


# ------------------------------------------------------------------ #
# MessageResponse forwarding (failure only)
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_message_response_forwards_failure_error_fields_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    app = create_app()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    app.state.orchestrator = orchestrator
    service = ButlerService(
        config=ButlerConfig(persona_enabled=False),
        orchestrator=orchestrator,
        llm=None,
    )
    app.state.butler = service

    async def failing_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        if task_holder is not None:
            task_holder["task_id"] = "task-http-1"
        raise RuntimeError(f"boom {CANARY}")

    monkeypatch.setattr(service, "_execute_result", failing_execute)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            failed = await client.post(
                "/v1/message",
                json={"message": "hello there"},
                headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
            )
            assert failed.status_code == 200, failed.text
            body = failed.json()
            assert body["error_class"] == "RuntimeError"
            assert body["error_status"] is None
            assert body["task_id"] == "task-http-1"
            assert CANARY not in failed.text

            monkeypatch.setattr(
                service, "_execute_result", _fake_execute_returning("fine", "task-http-2")
            )
            ok = await client.post(
                "/v1/message",
                json={"message": "hello there"},
                headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
            )
            assert ok.status_code == 200, ok.text
            ok_body = ok.json()
            assert ok_body["error_class"] is None
            assert ok_body["error_status"] is None
    finally:
        try:
            await service.stop()
        except Exception:  # noqa: S110, BLE001 — teardown best effort
            pass

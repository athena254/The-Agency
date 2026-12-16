"""LE-13 regressions: dispatcher/fast-direct recall and failure-status masking.

LE-13a: the dispatcher path called ``execute_task`` with no context, so recall
rendered from the caller's context was empty and the stored context fallback
was never re-rendered — the agent saw a bare question.
LE-13b: a non-completed execution with a non-empty (partial/fallback) body
fell through Butler's empty-output guard and was stamped ``completed``.

Fix-2 semantics pinned here: the typed turn preserves the partial body but
reports ``failed`` status/receipt; the string ``execute()`` API keeps its
fail-fast contract and raises instead of returning success-looking text.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from agency.agents.executor import ExecutionResult, ExecutionStatus
from agency.agents.planner import Subtask
from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.orchestrator import AgencyOrchestrator

_RECALL_MARKER = "SYNTHETIC_LE13_RECALL_MARKER"
_OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
_LONG_ASK = "Assess the evidence pipeline in detail and then verify each stage systematically"


class RecordingModel:
    def __init__(self, reply: str = '{"final": "Synthetic fixture answer."}') -> None:
        self.prompts: list[str] = []
        self._reply = reply

    async def generate(self, prompt: str, context: dict[str, Any] | None = None) -> str:
        _ = context
        self.prompts.append(prompt)
        return self._reply


@pytest_asyncio.fixture
async def dispatcher_runtime(
    tmp_path, monkeypatch
) -> AsyncIterator[tuple[AgencyOrchestrator, RecordingModel]]:
    monkeypatch.setenv("LATTICE_SQLITE_PATH", str(tmp_path / "lattice.db"))
    model = RecordingModel()
    orch = AgencyOrchestrator(llm=model, memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    await orch.start_dispatcher()
    try:
        yield orch, model
    finally:
        await orch.stop()


# ------------------------------------------------------------------ #
# LE-13a: recall through the dispatcher / fast-direct paths
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_dispatcher_path_renders_stored_memory_context_exactly_once(
    dispatcher_runtime,
) -> None:
    orch, model = dispatcher_runtime
    agent = await orch.register_agent("fixture-le13-dispatch", "memory", ["respond"])
    task = await orch.submit_task(
        "Fixture",
        "Summarize this synthetic fixture.",
        agent.id,
        context={"memory_context": _RECALL_MARKER, "sender": "tester"},
    )

    final = await orch.wait_task_result(task.task_id, timeout=10.0)

    assert final.status.value == "completed"
    assert model.prompts, "dispatcher never reached the model"
    assert model.prompts[0].count(_RECALL_MARKER) == 1


@pytest.mark.asyncio
async def test_fast_direct_path_includes_recalled_context(dispatcher_runtime) -> None:
    orch, model = dispatcher_runtime
    agent = await orch.register_agent("fixture-le13-fast", "general", ["respond"])
    task = await orch.submit_task(
        "Fixture",
        "What colour did I say was my favourite?",
        agent.id,
        context={
            "_fast_direct": True,
            "memory_context": _RECALL_MARKER,
            "sender": "tester",
        },
    )

    final = await orch.wait_task_result(task.task_id, timeout=10.0)

    assert final.status.value == "completed"
    assert model.prompts, "fast-direct turn never reached the model"
    prompt = model.prompts[0]
    assert prompt.count(_RECALL_MARKER) == 1
    assert "What colour did I say was my favourite?" in prompt


# ------------------------------------------------------------------ #
# LE-13b: failed status must not be masked as completed
# ------------------------------------------------------------------ #


@pytest_asyncio.fixture
async def butler_runtime(
    tmp_path, monkeypatch
) -> AsyncIterator[tuple[AgencyOrchestrator, ButlerService, RecordingModel]]:
    monkeypatch.setenv("LATTICE_SQLITE_PATH", str(tmp_path / "lattice.db"))
    model = RecordingModel()
    orch = AgencyOrchestrator(llm=model, memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    service = ButlerService(
        config=ButlerConfig(
            _env_file=None, llm_provider="none", persona_enabled=False, timeout=10.0
        ),
        orchestrator=orch,
    )
    await service.start()
    # Butler submits only; the worker executes (§1B row 2).
    await orch.start_dispatcher()
    try:
        yield orch, service, model
    finally:
        await service.stop()
        await orch.stop()


@pytest.mark.asyncio
async def test_tool_parse_error_body_preserved_but_turn_failed(butler_runtime, monkeypatch) -> None:
    orch, service, model = butler_runtime
    model._reply = "garbage one"
    agent = await orch.register_agent("fixture-le13-tools", "general", ["respond"])

    async def _route(_message: str, _context: dict[str, Any]) -> Any:
        return agent

    monkeypatch.setattr(service, "route", _route)
    turn = await service.handle_message_turn(_LONG_ASK, "tester", {}, memory_enabled=False)

    assert turn.status == "failed"
    assert turn.receipt_state == "failed"
    assert turn.task_id
    assert "Could not produce a final answer." in turn.text


@pytest.mark.asyncio
async def test_classic_partial_timeout_preserves_body_but_turn_failed(
    butler_runtime, monkeypatch
) -> None:
    orch, service, _model = butler_runtime
    agent = await orch.register_agent("fixture-le13-classic", "memory", ["respond"])
    answer = "TSLA close 804.46 after applying the 5% discount and 16% VAT"

    class _FakePlanner:
        def plan(self, _description: str) -> SimpleNamespace:
            return SimpleNamespace(
                subtasks=[
                    Subtask(title="price", description="get price"),
                    Subtask(title="calc", description="compute"),
                ]
            )

    class _ScriptedExecutor:
        def __init__(self) -> None:
            self._behaviors = [
                ExecutionResult(
                    task_id="t",
                    status=ExecutionStatus.COMPLETED,
                    output=answer,
                    attempts=1,
                ),
                ExecutionResult(
                    task_id="t",
                    status=ExecutionStatus.TIMEOUT,
                    output="",
                    error="timeout",
                    attempts=1,
                ),
            ]

        async def execute(self, task: Any, context: Any = None, *, task_id: Any = None) -> Any:
            _ = (task, context, task_id)
            return self._behaviors.pop(0)

    orch._planner = _FakePlanner()  # type: ignore[attr-defined]
    orch._executor = _ScriptedExecutor()  # type: ignore[attr-defined]

    async def _route(_message: str, _context: dict[str, Any]) -> Any:
        return agent

    monkeypatch.setattr(service, "route", _route)
    turn = await service.handle_message_turn(_LONG_ASK, "tester", {}, memory_enabled=False)

    assert turn.status == "failed"
    assert turn.receipt_state == "failed"
    assert turn.task_id
    assert "804.46" in turn.text
    stored = await orch.get_task(turn.task_id)
    assert stored is not None
    assert stored.status.value == "failed"


@pytest.mark.asyncio
async def test_gateway_receipt_failed_with_partial_body_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": _OWNER_TOKEN, "caller_id": "owner", "role": "owner"}]),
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

    async def partial_execute(
        _agent: Any,
        _message: str,
        _context: dict[str, Any],
        *,
        beta_principal: Any = None,
        task_holder: dict[str, str] | None = None,
    ) -> tuple[str, str, str, str, int]:
        if task_holder is not None:
            task_holder["task_id"] = "task-le13-gw"
        return "partial gateway body", "task-le13-gw", "failed", "HTTPStatusError", 503

    monkeypatch.setattr(service, "_execute_result", partial_execute)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/v1/message",
                json={"message": _LONG_ASK},
                headers={"Authorization": f"Bearer {_OWNER_TOKEN}"},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["state"] == "failed"
            assert body["receipt_state"] == "failed"
            assert body["task_id"] == "task-le13-gw"
            assert "partial gateway body" in body["response"]
            assert body["error_class"] == "HTTPStatusError"
            assert body["error_status"] == 503
    finally:
        try:
            await service.stop()
        except Exception:  # noqa: BLE001, S110 — teardown best effort
            pass

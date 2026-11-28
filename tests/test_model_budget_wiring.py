"""Model budget wiring: reservation must precede every real model dispatch.

TDD slice for B-06/B-07. Uses real temporary quota/audit stores and fakes only
the provider below the metering boundary. No live network, no new budget system.
"""

from __future__ import annotations

from typing import Any

import pytest

from agency.butler.service import ButlerService
from agency.llm.adapter import LLMAdapter
from agency.llm.metered import MeteredDenied, reserve_model_call
from agency.tools.base import BetaPrincipal, ToolContext, ToolResult, ToolSpec
from agency.tools.driver import ToolDriver
from tests.test_model_metering import _close, _setup


def _attempts(store: Any) -> int:
    conn = store._connect()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM model_attempts").fetchone()[0])
    finally:
        conn.close()


# --- metered reservation primitive ---


async def test_reserve_helper_denies_exhausted_budget_without_provider_call(
    tmp_path, monkeypatch
) -> None:
    store, audit, _principal, _inner, _binding, metered = await _setup(
        tmp_path, model_calls_per_request=1
    )
    calls: list[str] = []

    async def provider(self: LLMAdapter, prompt: str, context=None) -> str:
        calls.append(prompt)
        return '{"final": "ok"}'

    monkeypatch.setattr(LLMAdapter, "generate", provider)
    try:
        await reserve_model_call(metered)
        assert _attempts(store) == 1
        with pytest.raises(MeteredDenied, match="^metered: quota denied$"):
            await reserve_model_call(metered)
        assert _attempts(store) == 1
        assert calls == []
    finally:
        await _close(store, audit)


@pytest.mark.parametrize("ack", [1, "yes", object()])
async def test_reserve_helper_requires_exact_bool_true(tmp_path, monkeypatch, ack) -> None:
    store, audit, _principal, _inner, _binding, metered = await _setup(tmp_path)

    async def truthy(*_args: Any, **_kwargs: Any) -> Any:
        return ack

    monkeypatch.setattr(store, "reserve_model_call", truthy)
    try:
        with pytest.raises(MeteredDenied, match="^metered: quota denied$"):
            await reserve_model_call(metered)
    finally:
        await _close(store, audit)


async def test_reserve_helper_never_exposes_storage_exception_text(tmp_path, monkeypatch) -> None:
    store, audit, _principal, _inner, _binding, metered = await _setup(tmp_path)

    async def boom(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("secret storage detail")

    monkeypatch.setattr(store, "reserve_model_call", boom)
    try:
        with pytest.raises(MeteredDenied) as caught:
            await reserve_model_call(metered)
        assert "secret" not in str(caught.value)
    finally:
        await _close(store, audit)


# --- tool driver: every metered generation reserves before dispatch ---


class _Registry:
    def __init__(self) -> None:
        self._specs = [ToolSpec(name="web_search", description="s")]
        self._beta_policy = object()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_specs(self) -> list[ToolSpec]:
        return list(self._specs)

    async def call(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append((name, args))
        return ToolResult(tool=name, ok=True, output={"r": 1}, evidence={})


def _beta_ctx(principal: BetaPrincipal, audit: Any) -> ToolContext:
    return ToolContext(agent_id="agent-1", task_id="task-1", audit=audit, beta_principal=principal)


async def test_driver_each_generation_reserves_once(tmp_path, monkeypatch) -> None:
    store, audit, principal, _inner, _binding, metered = await _setup(tmp_path)
    calls: list[str] = []

    async def provider(self: LLMAdapter, prompt: str, context=None) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return '{"action": {"name": "web_search", "args": {}}}'
        return '{"final": "done"}'

    monkeypatch.setattr(LLMAdapter, "generate", provider)
    try:
        result = await ToolDriver(_Registry(), metered, max_tool_iterations=1).run(
            "task", "sys", _beta_ctx(principal, audit)
        )
        assert result.status == "completed"
        assert result.llm_calls == 2
        assert len(calls) == 2
        assert _attempts(store) == 2
    finally:
        await _close(store, audit)


async def test_driver_exhausted_budget_never_dispatches_or_fabricates_principal(
    tmp_path, monkeypatch
) -> None:
    store, audit, principal, _inner, _binding, metered = await _setup(
        tmp_path, model_calls_per_request=1
    )
    calls: list[str] = []

    async def provider(self: LLMAdapter, prompt: str, context=None) -> str:
        calls.append(prompt)
        return '{"final": "done"}'

    monkeypatch.setattr(LLMAdapter, "generate", provider)
    ctx = _beta_ctx(principal, audit)
    try:
        first = await ToolDriver(_Registry(), metered).run("task", "sys", ctx)
        assert first.status == "completed"
        assert len(calls) == 1
        assert _attempts(store) == 1
        with pytest.raises(MeteredDenied, match="^metered: quota denied$"):
            await ToolDriver(_Registry(), metered).run("task", "sys", ctx)
        assert len(calls) == 1  # exhausted budget: zero provider calls
        assert _attempts(store) == 1
    finally:
        await _close(store, audit)


async def test_driver_missing_principal_never_reserves_or_dispatches(tmp_path, monkeypatch) -> None:
    store, audit, _principal, _inner, _binding, metered = await _setup(tmp_path)
    calls: list[str] = []

    async def provider(self: LLMAdapter, prompt: str, context=None) -> str:
        calls.append(prompt)
        return '{"final": "done"}'

    monkeypatch.setattr(LLMAdapter, "generate", provider)
    ctx = ToolContext(agent_id="agent-1", task_id="task-1", audit=audit)
    try:
        result = await ToolDriver(_Registry(), metered).run("task", "sys", ctx)
        assert result.status == "tool_error"
        assert calls == []
        assert _attempts(store) == 0
    finally:
        await _close(store, audit)


async def test_driver_wrong_principal_never_reserves_or_dispatches(tmp_path, monkeypatch) -> None:
    store, audit, _principal, _inner, _binding, metered = await _setup(tmp_path)
    calls: list[str] = []

    async def provider(self: LLMAdapter, prompt: str, context=None) -> str:
        calls.append(prompt)
        return '{"final": "done"}'

    monkeypatch.setattr(LLMAdapter, "generate", provider)
    forged = BetaPrincipal(telegram_user_id=999, private_chat=True)
    try:
        result = await ToolDriver(_Registry(), metered).run("task", "sys", _beta_ctx(forged, audit))
        assert result.status == "tool_error"
        assert calls == []
        assert _attempts(store) == 0
    finally:
        await _close(store, audit)


async def test_driver_nonbeta_echo_path_stays_unmetered() -> None:
    class FakeLLM:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any] | None] = []

        async def generate(self, prompt: str, context: dict[str, Any] | None = None) -> str:
            self.calls.append(context)
            return '{"final": "echo"}'

    class OpenRegistry:
        def list_specs(self) -> list[ToolSpec]:
            return []

    llm = FakeLLM()
    result = await ToolDriver(OpenRegistry(), llm).run(
        "task", "sys", ToolContext(agent_id="a", task_id="task-1")
    )
    assert result.status == "completed"
    assert result.final_answer == "echo"
    assert llm.calls == [{"task_id": "task-1", "strict": True}]


# --- Butler raw LLM seams must not dispatch a metered request unmetered ---


class _RecordingLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, prompt: str, context: dict[str, Any]) -> str:
        self.calls.append(dict(context))
        return "research"


async def test_butler_raw_llm_route_refuses_beta_principal() -> None:
    service = ButlerService()
    llm = _RecordingLLM()
    context = {
        "sender": "s",
        "beta_principal": BetaPrincipal(telegram_user_id=7, private_chat=True),
    }
    with pytest.raises(MeteredDenied, match="^metered: budget unavailable$"):
        await service._llm_route(llm, "research topic", context)
    assert llm.calls == []


async def test_butler_raw_llm_route_refuses_owner_grant() -> None:
    service = ButlerService()
    llm = _RecordingLLM()
    context = {"sender": "s", "owner_grant": object()}
    with pytest.raises(MeteredDenied, match="^metered: budget unavailable$"):
        await service._llm_route(llm, "research topic", context)
    assert llm.calls == []


async def test_butler_raw_llm_route_plain_context_unchanged() -> None:
    service = ButlerService()
    llm = _RecordingLLM()
    domain = await service._llm_route(llm, "research topic", {"sender": "s"})
    assert domain == "research"
    assert llm.calls == [{"sender": "s"}]


async def test_butler_raw_provider_seams_refuse_metered_context() -> None:
    service = ButlerService()
    context = {
        "sender": "s",
        "beta_principal": BetaPrincipal(telegram_user_id=7, private_chat=True),
    }
    with pytest.raises(MeteredDenied, match="^metered: budget unavailable$"):
        await service._ollama_llm("prompt", context)
    with pytest.raises(MeteredDenied, match="^metered: budget unavailable$"):
        await service._http_llm("prompt", context)

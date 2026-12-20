"""Hermetic tests for LLMAdapter failure diagnostics and log privacy.

Structlog bypasses pytest's ``caplog``, so these tests capture the adapter's
logger by swapping ``adapter._log`` for a small recording double. They assert
that a failing provider re-raises unchanged (status preserved) while the raw
exception body / prompt never reaches structured logs.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from agency.llm.adapter import LLMAdapter, _normalized_usage


class _LogCapture:
    """Capture structlog-style calls (structlog bypasses pytest caplog)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def debug(self, *args: Any, **kwargs: Any) -> None:
        self.events.append(("debug", args, kwargs))

    def info(self, *args: Any, **kwargs: Any) -> None:
        self.events.append(("info", args, kwargs))

    def warning(self, *args: Any, **kwargs: Any) -> None:
        self.events.append(("warning", args, kwargs))

    def error(self, *args: Any, **kwargs: Any) -> None:
        self.events.append(("error", args, kwargs))

    def exception(self, *args: Any, **kwargs: Any) -> None:
        self.events.append(("exception", args, kwargs))

    def text(self) -> str:
        return " ".join(
            " ".join([str(a) for a in args] + [f"{k}={v}" for k, v in kwargs.items()])
            for _, args, kwargs in self.events
        )


async def test_generate_failure_logs_class_not_private_exception_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider failure re-raises, but its private body never reaches logs."""
    phrase = "private-user-phrase"
    prompt = "private user prompt"
    adapter = LLMAdapter(provider="ollama", model="missing-model")

    async def fail(_prompt: str, _model: str) -> str:
        raise ConnectionError(phrase)

    monkeypatch.setattr(adapter, "_ollama_generate", fail)
    logs = _LogCapture()
    monkeypatch.setattr(adapter, "_log", logs)

    with pytest.raises(ConnectionError, match=phrase):
        await adapter.generate(prompt)

    logged = logs.text()
    assert phrase not in logged
    assert prompt not in logged
    assert "llm_error" in logged  # diagnostic event name preserved
    assert "ConnectionError" in logged  # class-level diagnostic preserved
    # No raw exception body or traceback dump is emitted.
    assert all(level != "exception" for level, _, _ in logs.events)
    assert all("error" not in kwargs and "exc_info" not in kwargs for _, _, kwargs in logs.events)


async def test_unknown_provider_failure_re_raises_and_logs_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unsupported provider still raises ValueError; only its class is logged."""
    prompt = "private user prompt"
    adapter = LLMAdapter(provider="not-a-provider", model="missing-model")
    logs = _LogCapture()
    monkeypatch.setattr(adapter, "_log", logs)

    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        await adapter.generate(prompt)

    logged = logs.text()
    assert prompt not in logged
    assert "llm_error" in logged
    assert "ValueError" in logged
    assert all("error" not in kwargs for _, _, kwargs in logs.events)


# --------------------------------------------------------------------------- #
# Usage sink: provider-reported usage only, normalized, never invented
# --------------------------------------------------------------------------- #


def _openai_adapter() -> LLMAdapter:
    return LLMAdapter(
        provider="openai",
        model="test-model",
        api_key="test-key",
        base_url="http://provider.test/v1",
    )


def _mock_http(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    real_client = httpx.AsyncClient

    def client_factory(**kwargs: object) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(handler), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)


async def test_generate_reports_openai_usage_to_the_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "pong"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
            },
            request=request,
        )

    _mock_http(monkeypatch, handler)
    seen: list[object] = []

    text = await _openai_adapter().generate("ping", usage_sink=seen.append)

    assert text == "pong"
    assert seen == [{"prompt_tokens": 7, "completion_tokens": 3}]


async def test_generate_reports_anthropic_usage_including_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [{"text": "ok"}],
                "usage": {
                    "input_tokens": 5,
                    "cache_creation_input_tokens": 2,
                    "cache_read_input_tokens": 3,
                    "output_tokens": 4,
                },
            },
            request=request,
        )

    _mock_http(monkeypatch, handler)
    seen: list[object] = []
    adapter = LLMAdapter(provider="anthropic", model="test-model", api_key="test-key")

    assert await adapter.generate("ping", usage_sink=seen.append) == "ok"
    assert seen == [{"prompt_tokens": 10, "completion_tokens": 4}]


async def test_generate_reports_google_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 6,
                    "candidatesTokenCount": 2,
                    "totalTokenCount": 8,
                },
            },
            request=request,
        )

    _mock_http(monkeypatch, handler)
    seen: list[object] = []
    adapter = LLMAdapter(provider="google", model="test-model", api_key="test-key")

    assert await adapter.generate("ping", usage_sink=seen.append) == "ok"
    assert seen == [{"prompt_tokens": 6, "completion_tokens": 2}]


async def test_generate_reports_ollama_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"response": "ok", "prompt_eval_count": 5, "eval_count": 2},
            request=request,
        )

    _mock_http(monkeypatch, handler)
    seen: list[object] = []
    adapter = LLMAdapter(provider="ollama", model="test-model")

    assert await adapter.generate("ping", usage_sink=seen.append) == "ok"
    assert seen == [{"prompt_tokens": 5, "completion_tokens": 2}]


async def test_generate_never_calls_the_sink_when_usage_is_unreported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}]}, request=request
        )

    _mock_http(monkeypatch, handler)
    seen: list[object] = []

    await _openai_adapter().generate("ping", usage_sink=seen.append)

    assert seen == []  # no fabricated zero


def test_normalized_usage_keeps_only_reported_parts() -> None:
    assert _normalized_usage({"prompt_tokens": 3, "completion_tokens": 0}) == {
        "prompt_tokens": 3,
        "completion_tokens": 0,
    }
    assert _normalized_usage({"output_tokens": 4}) == {"completion_tokens": 4}
    assert _normalized_usage({"prompt_tokens": "3", "completion_tokens": True}) is None
    assert _normalized_usage({}) is None
    assert _normalized_usage(None) is None

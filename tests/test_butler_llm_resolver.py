"""Butler LLM resolver unification + startup self-check (Wave 4 item 3).

One resolver feeds both the server routing adapter and the service HTTP
dispatch. Precedence: explicit override > ``api_key_env_var`` pointer target
> ``LLM_API_KEY`` > ``AGENCY_LLM_API_KEY`` > provider-specific. The pointer
target wins even when its value is wrong (fail visible at the startup probe,
never a silent fallback). Only the source NAME is ever logged.
"""

from __future__ import annotations

from typing import Any, ClassVar, Self

import httpx
import pytest
from structlog.testing import capture_logs

from agency.butler.config import ButlerConfig, resolve_butler_llm_config
from agency.butler.server import _build_llm_callable
from agency.butler.service import ButlerService
from agency.orchestrator import AgencyOrchestrator


def _config(**overrides: Any) -> ButlerConfig:
    base: dict[str, Any] = {
        "llm_provider": "openai",
        "llm_model": "gpt-4o-mini",
        "persona_enabled": False,
    }
    base.update(overrides)
    return ButlerConfig(**base)


# --------------------------------------------------------------------------- #
# Resolver precedence
# --------------------------------------------------------------------------- #


def test_pointer_target_wins_over_generic_keys() -> None:
    resolved = resolve_butler_llm_config(
        _config(api_key_env_var="MY_POINTER_KEY"),
        env={
            "MY_POINTER_KEY": "pointer-key",
            "LLM_API_KEY": "llm-key",
            "AGENCY_LLM_API_KEY": "agency-key",
        },
    )
    assert resolved.api_key == "pointer-key"
    assert resolved.source_var_name == "MY_POINTER_KEY"
    assert resolved.provider == "openai"
    assert resolved.model == "gpt-4o-mini"


def test_pointer_unset_falls_through_documented_precedence() -> None:
    resolved = resolve_butler_llm_config(
        _config(api_key_env_var="MY_POINTER_KEY"),
        env={"AGENCY_LLM_API_KEY": "agency-key"},
    )
    assert resolved.api_key == "agency-key"
    assert resolved.source_var_name == "AGENCY_LLM_API_KEY"


def test_llm_api_key_beats_agency_key() -> None:
    resolved = resolve_butler_llm_config(
        _config(api_key_env_var="MY_POINTER_KEY"),
        env={"LLM_API_KEY": "llm-key", "AGENCY_LLM_API_KEY": "agency-key"},
    )
    assert resolved.api_key == "llm-key"
    assert resolved.source_var_name == "LLM_API_KEY"


def test_provider_specific_key_is_last_resort() -> None:
    resolved = resolve_butler_llm_config(
        _config(api_key_env_var="MY_POINTER_KEY"),
        env={"OPENAI_API_KEY": "openai-key"},
    )
    assert resolved.api_key == "openai-key"
    assert resolved.source_var_name == "OPENAI_API_KEY"


def test_explicit_override_beats_everything() -> None:
    resolved = resolve_butler_llm_config(
        _config(api_key_env_var="MY_POINTER_KEY"),
        env={"MY_POINTER_KEY": "pointer-key"},
        explicit_api_key="explicit-key",
    )
    assert resolved.api_key == "explicit-key"
    assert resolved.source_var_name == "explicit"


def test_no_key_anywhere_resolves_none_with_pointer_source() -> None:
    resolved = resolve_butler_llm_config(_config(api_key_env_var="MY_POINTER_KEY"), env={})
    assert resolved.api_key is None


# --------------------------------------------------------------------------- #
# Parity: server adapter and service HTTP dispatch resolve identically
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": "general"}}]}


class _FakeAsyncClient:
    captured: ClassVar[dict[str, Any]] = {}
    status_code: ClassVar[int] = 200

    def __init__(self, **kwargs: Any) -> None:
        type(self).captured["timeout"] = kwargs.get("timeout")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def post(self, url: str, headers: Any = None, json: Any = None, **_kw: Any) -> Any:
        type(self).captured["url"] = url
        type(self).captured["headers"] = headers
        type(self).captured["json"] = json
        return _FakeResponse(type(self).status_code)


@pytest.mark.asyncio
async def test_both_butler_paths_resolve_same_key_and_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MY_POINTER_KEY", "pointer-key-value")
    monkeypatch.setenv("LLM_API_KEY", "llm-key-value")
    monkeypatch.setenv("AGENCY_LLM_API_KEY", "agency-key-value")
    config = _config(api_key_env_var="MY_POINTER_KEY", routing_timeout=7.0)

    with capture_logs() as logs:
        generate = _build_llm_callable(config)
    assert generate is not None
    adapter = generate.__self__
    assert adapter._api_key == "pointer-key-value"
    resolved_logs = [e for e in logs if e.get("source_var_name") == "MY_POINTER_KEY"]
    assert resolved_logs, logs
    assert all("pointer-key-value" not in str(e) for e in logs)

    _FakeAsyncClient.status_code = 200
    _FakeAsyncClient.captured = {}
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    service = ButlerService(
        config=config, orchestrator=AgencyOrchestrator(memory_db_path=":memory:")
    )
    result = await service._http_llm("classify this", {})
    assert result == "general"
    assert _FakeAsyncClient.captured["headers"]["Authorization"] == "Bearer pointer-key-value"


# --------------------------------------------------------------------------- #
# Startup self-check
# --------------------------------------------------------------------------- #


def _service(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> ButlerService:
    monkeypatch.setenv("MY_POINTER_KEY", "wrong-key-value")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("AGENCY_LLM_API_KEY", raising=False)
    config = _config(api_key_env_var="MY_POINTER_KEY", **overrides)
    return ButlerService(config=config, orchestrator=AgencyOrchestrator(memory_db_path=":memory:"))


@pytest.mark.asyncio
async def test_startup_fail_mode_raises_on_401_without_key_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "fail")
    _FakeAsyncClient.status_code = 401
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    service = _service(monkeypatch)
    with pytest.raises(RuntimeError) as excinfo:
        await service.start()
    message = str(excinfo.value)
    assert "MY_POINTER_KEY" in message
    assert "openai" in message
    assert "wrong-key-value" not in message


@pytest.mark.asyncio
async def test_startup_warn_mode_boots_on_401(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "warn")
    _FakeAsyncClient.status_code = 401
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    service = _service(monkeypatch)
    with capture_logs() as logs:
        await service.start()
    await service.stop()
    warnings = [e for e in logs if e.get("event") == "butler.llm_startup_check"]
    assert warnings
    assert warnings[0].get("source_var_name") == "MY_POINTER_KEY"
    assert all("wrong-key-value" not in str(e) for e in logs)


@pytest.mark.asyncio
async def test_startup_503_probe_warns_and_boots_even_in_fail_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "fail")
    _FakeAsyncClient.status_code = 503
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    service = _service(monkeypatch)
    await service.start()
    await service.stop()


@pytest.mark.asyncio
async def test_startup_probe_skipped_for_echo_and_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("echo/off startup must not probe")

    monkeypatch.setattr(httpx, "AsyncClient", _boom)
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "fail")
    echo_service = _service(monkeypatch, llm_provider="echo", llm_model="echo")
    await echo_service.start()
    await echo_service.stop()

    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "off")
    off_service = _service(monkeypatch)
    await off_service.start()
    await off_service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,url,header",
    [
        (
            "google",
            "https://generativelanguage.googleapis.com/v1beta/models/g:generateContent",
            "x-goog-api-key",
        ),
        (
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/models/g:generateContent",
            "x-goog-api-key",
        ),
        ("anthropic", "https://api.anthropic.com/v1/messages", "x-api-key"),
        ("openrouter", "https://openrouter.ai/api/v1/chat/completions", "Authorization"),
    ],
)
async def test_provider_destination(monkeypatch, provider, url, header):
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "fail")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    _FakeAsyncClient.captured = {}
    _FakeAsyncClient.status_code = 200
    service = _service(monkeypatch, llm_provider=provider, llm_model="g", llm_base_url="")
    await service._startup_llm_check()
    sent = _FakeAsyncClient.captured
    assert sent["url"] == url
    prefix = "Bearer " if header == "Authorization" else ""
    assert sent["headers"][header] == prefix + "wrong-key-value"
    assert ("Authorization" in sent["headers"]) == bool(prefix)
    generate = _build_llm_callable(service._config)
    assert generate is not None
    assert url.startswith(generate.__self__._base_url + "/")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,base",
    [
        ("google", "https://api.openai.com/v1"),
        ("gemini", "https://generativelanguage.googleapis.com.evil.test/v1beta"),
        ("anthropic", "https://api.anthropic.com@evil.test/v1"),
        ("custom", ""),
    ],
)
async def test_refuse_destination_before_post(monkeypatch, provider, base):
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "fail")
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    _FakeAsyncClient.captured = {}
    service = _service(monkeypatch, llm_provider=provider, llm_base_url=base)
    with pytest.raises(ValueError, match="endpoint"):
        await service._startup_llm_check()
    with pytest.raises(ValueError, match="endpoint"):
        await service._http_llm("test", {})
    assert not _FakeAsyncClient.captured


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/", "/chat/completions", "/chat/completions/"])
async def test_chat_endpoint_once(monkeypatch, suffix):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    base = "https://proxy.test/v1"
    service = _service(monkeypatch, llm_base_url=base + suffix)
    await service._http_llm("test", {})
    assert _FakeAsyncClient.captured["url"] == base + "/chat/completions"
    generate = _build_llm_callable(service._config)
    assert generate is not None
    await generate("test")
    assert _FakeAsyncClient.captured["url"] == base + "/chat/completions"

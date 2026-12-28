"""LLM adapter — multi-provider support with free-tier defaults."""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

import structlog
from dotenv import load_dotenv

from agency.llm.codex_cli import DEFAULT_CODEX_MODEL, generate_with_codex
from agency.llm.zenllm import free_rotation

load_dotenv()

logger = structlog.get_logger(__name__)

# Provider-side throttling (429) and free-tier quota windows (402) are
# transient at task timescales: a burst of parallel task executions must
# back off and retry instead of failing outright. 5xx gateway flaps get the
# same treatment. Non-transient statuses (401/403/404/422) surface untouched.
_PROVIDER_RETRY_STATUSES = frozenset({402, 429, 500, 502, 503, 504, 529})
_PROVIDER_MAX_ATTEMPTS = 3
_PROVIDER_BACKOFF_BASE_S = 1.0
_PROVIDER_BACKOFF_CAP_S = 15.0

_GOOGLE_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

# Optional multi-key ring (comma-separated). Free tiers meter per key, so a
# adapter holding several keys rotates one key per call and the group behaves
# as a single larger budget. Unset means the configured key is used alone.
RING_KEYS_ENV = "AGENCY_LLM_API_KEYS"


def api_key_ring() -> list[str]:
    """API keys for the shared per-call rotation, in configured order."""

    raw = os.environ.get(RING_KEYS_ENV, "")
    return [part.strip() for part in raw.split(",") if part.strip()]


def _provider_retry_delay(response: Any, attempt: int) -> float:
    """Seconds to wait before re-posting; a parseable Retry-After wins."""

    try:
        retry_after: float = float(response.headers.get("retry-after"))
        return max(0.0, min(retry_after, _PROVIDER_BACKOFF_CAP_S))
    except (TypeError, ValueError):
        backoff: float = _PROVIDER_BACKOFF_BASE_S * (2**attempt)
        return max(0.0, min(backoff, _PROVIDER_BACKOFF_CAP_S))


_INCEPTION_PROVIDERS = {
    "inception",
    "inceptionlabs",
    "inception-labs",
    "inception_labs",
    "mercury",
    "mercury3",
    "mercury-3",
}


def _reported_count(value: object) -> int | None:
    """A token count as the provider reported it; bools and negatives are not counts."""
    if type(value) is int and value >= 0:
        return value
    return None


def _usage_counts(usage: dict[str, Any], *keys: str) -> tuple[int, bool]:
    """Sum the reported counts among *keys*, and whether any was reported."""
    values = [_reported_count(usage.get(key)) for key in keys]
    return sum(value for value in values if value is not None), any(
        value is not None for value in values
    )


def _normalized_usage(usage: object) -> dict[str, int] | None:
    """Provider usage normalized to the parts it actually reported.

    Only keys the provider sent are included - an unreported side is omitted,
    never filled with a zero. Cache tokens are prompt-side and count once.
    """
    if not isinstance(usage, dict):
        return None
    prompt, prompt_reported = _usage_counts(
        usage,
        "prompt_tokens",
        "input_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    )
    completion, completion_reported = _usage_counts(usage, "completion_tokens", "output_tokens")
    normalized: dict[str, int] = {}
    if prompt_reported:
        normalized["prompt_tokens"] = prompt
    if completion_reported:
        normalized["completion_tokens"] = completion
    return normalized or None


def _openai_usage(data: object) -> dict[str, int] | None:
    usage = data.get("usage") if isinstance(data, dict) else None
    return _normalized_usage(usage)


def _google_usage(data: object) -> dict[str, int] | None:
    metadata = data.get("usageMetadata") if isinstance(data, dict) else None
    if not isinstance(metadata, dict):
        return None
    return _normalized_usage(
        {
            "prompt_tokens": metadata.get("promptTokenCount"),
            "completion_tokens": metadata.get("candidatesTokenCount"),
        }
    )


def _ollama_usage(data: object) -> dict[str, int] | None:
    if not isinstance(data, dict):
        return None
    return _normalized_usage(
        {
            "prompt_tokens": data.get("prompt_eval_count"),
            "completion_tokens": data.get("eval_count"),
        }
    )


def _report_usage(
    usage_sink: Callable[[object], None] | None, usage: dict[str, int] | None
) -> None:
    """Hand reported usage to the sink; unreported usage is simply not sent."""
    if usage_sink is not None and usage is not None:
        usage_sink(usage)


class EmptyLLMResponseError(ValueError):
    """Provider returned no visible text (e.g. reasoning-only completion).

    Reasoning models can spend the whole token budget on hidden reasoning and
    return ``content: None``/empty. That is transient -- retrying often
    succeeds -- so ``_generate_single`` retries it like a 429 instead of
    surfacing a bare ``TypeError``. Messages never echo prompt/response text.
    """


def _response_text(value: Any) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise EmptyLLMResponseError(
            "LLM response contained no visible text (reasoning-only completion?)"
        )
    if not isinstance(value, str):
        raise TypeError("LLM response content must be text")
    return value


def _choice_content(data: Any) -> str:
    """First OpenAI-compatible choice content, or a retryable empty error.

    Reasoning models (e.g. Felo Muse Ember) sometimes return the answer only
    in ``reasoning_content`` with ``content`` empty. Fall back to that text
    (the Pollinations path does the same) and let the caller's parser judge
    it; with neither field present, raise the retryable empty error.
    """
    try:
        message = data["choices"][0]["message"]
        value = message["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise EmptyLLMResponseError(
            "LLM response contained no visible text (reasoning-only completion?)"
        ) from exc
    try:
        return _response_text(value)
    except EmptyLLMResponseError:
        reasoning = message.get("reasoning_content") or message.get("reasoning")
        if isinstance(reasoning, str) and reasoning.strip():
            return reasoning
        raise


def _bounded_dispatch_text(value: object) -> str:
    """Owner prompt/output byte limit, without coercion or private error bodies."""
    if type(value) is not str:
        raise TypeError("Owner dispatch requires exact text")
    if len(value) > 65536:
        raise ValueError("Owner dispatch text exceeds 64 KiB")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("Owner dispatch text must be UTF-8") from None
    if size > 65536:
        raise ValueError("Owner dispatch text exceeds 64 KiB")
    return value


@dataclass(frozen=True)
class LLMDispatchSnapshot:
    """Independent effective owner configuration; never serialize credentials."""

    provider: str
    model: str
    base_url: str
    api_key: str = field(repr=False)
    max_tokens: int
    temperature: float
    timeout: float
    proxy: str = field(default="")
    reasoning_effort: str | None = None

    def __post_init__(self) -> None:
        if self.reasoning_effort is not None and (
            type(self.reasoning_effort) is not str
            or self.reasoning_effort not in ("instant", "low", "medium", "high")
        ):
            raise ValueError("Invalid owner dispatch reasoning effort")
        for name in ("provider", "model", "base_url", "api_key", "proxy"):
            if type(getattr(self, name)) is not str:
                raise TypeError("Owner dispatch requires exact text fields")
        if self.provider not in ("openai", "google", "echo"):
            raise ValueError("Unsupported owner dispatch provider")
        if not self.model or any(char.isspace() or ord(char) < 32 for char in self.model):
            raise ValueError("Invalid owner dispatch model")
        if type(self.max_tokens) is not int or self.max_tokens <= 0:
            raise ValueError("Invalid owner dispatch max_tokens")
        if (
            type(self.temperature) is not float
            or not math.isfinite(self.temperature)
            or not 0.0 <= self.temperature <= 2.0
        ):
            raise ValueError("Invalid owner dispatch temperature")
        if (
            type(self.timeout) is not float
            or not math.isfinite(self.timeout)
            or not 0.0 < self.timeout <= 45.0
        ):
            raise ValueError("Invalid owner dispatch timeout")
        if self.provider == "echo":
            # Echo is an explicit offline test provider, never an HTTP fallback.
            if self.base_url or self.api_key:
                raise ValueError("Echo dispatch cannot carry an endpoint or credentials")
            return
        if not self.api_key or any(not 33 <= ord(char) <= 126 for char in self.api_key):
            raise ValueError("Invalid owner dispatch credential")
        _validate_dispatch_endpoint(self.base_url)


def _validate_dispatch_endpoint(base_url: str) -> None:
    """Accept explicit HTTPS or literal loopback HTTP, without lossy cleanup."""
    invalid = ValueError("Invalid owner dispatch endpoint")
    if not base_url or any(char.isspace() or ord(char) < 32 for char in base_url):
        raise invalid
    if any(char in base_url for char in ("\\", "?", "#")):
        raise invalid
    try:
        endpoint = urlsplit(base_url)
        host = endpoint.hostname
        port = endpoint.port
    except ValueError:
        raise invalid from None
    if (
        not host
        or endpoint.username is not None
        or endpoint.password is not None
        or (port is not None and port <= 0)
    ):
        raise invalid
    if endpoint.scheme == "https":
        return
    if endpoint.scheme == "http":
        if host == "localhost":
            return
        try:
            if ip_address(host).is_loopback:
                return
        except ValueError:
            pass
    raise invalid


class LLMAdapter:
    """Async LLM adapter with multi-provider support.

    Free-tier defaults (no API key needed):
    - Nous Portal: meituan/longcat-2.0:free, qwen-3.5-plus, mistral-large
    - OpenRouter: Various free models
    - Ollama: Local models

    Priority:
    1. Explicit provider/model from config
    2. Provider from env vars (AGENCY_LLM_PROVIDER)
    3. Auto-detect from available API keys
    4. Fallback to Nous Portal free tier
    """

    def __init__(
        self,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.7,
        timeout: float = 60.0,
        config: Any = None,
        proxy: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        # Owner provenance is separate from legacy environment/default resolution.
        # Preserve the old constructor and generate path, but never admit values
        # that that path silently filled or coerced from invalid source types.
        from pydantic import SecretStr

        from agency.llm.config import LLMConfig, ProviderKind

        if config is not None:
            self._dispatch_explicit = (
                type(config) is LLMConfig
                and type(config.provider) is ProviderKind
                and type(config.model) is str
                and (config.base_url is None or type(config.base_url) is str)
                and (config.api_key is None or type(config.api_key) is SecretStr)
            )
        else:
            self._dispatch_explicit = (
                type(provider) is str
                and bool(provider)
                and type(model) is str
                and bool(model)
                and (
                    provider == "echo"
                    or (
                        type(base_url) is str
                        and bool(base_url)
                        and type(api_key) is str
                        and bool(api_key)
                    )
                )
            )
        # Compatibility: accept an LLMConfig instance (from agency.llm.config)
        if config is not None:
            self._provider = str(config.provider)
            self._model = config.model
            self._api_key = config.api_key.get_secret_value() if config.api_key else ""
            self._base_url = config.base_url or ""
            self._max_tokens = config.max_tokens
            self._temperature = config.temperature
            self._timeout = config.timeout
            self._proxy = getattr(config, "proxy", None) or ""
            self._reasoning_effort = getattr(config, "reasoning_effort", reasoning_effort)
        else:
            self._provider = provider or os.environ.get("AGENCY_LLM_PROVIDER", "")
            self._model = model or os.environ.get("AGENCY_LLM_MODEL", "")
            self._api_key = (
                api_key
                or os.environ.get("AGENCY_LLM_API_KEY", "")
                or os.environ.get("NVIDIA_API_KEY", "")
            )
            self._base_url = base_url or os.environ.get("AGENCY_LLM_BASE_URL", "")
            self._max_tokens = max_tokens
            # Reasoning models spend hidden tokens on reasoning_content before
            # any visible output; the 1024 default can be consumed entirely by
            # reasoning, leaving tool-loop replies empty. Allow an env override
            # (defensively parsed; invalid values keep the constructor default).
            _env_max_tokens = os.environ.get("AGENCY_LLM_MAX_TOKENS", "").strip()
            if _env_max_tokens.isdigit() and int(_env_max_tokens) > 0:
                self._max_tokens = int(_env_max_tokens)
            self._temperature = temperature
            self._timeout = timeout
            self._proxy = proxy or os.environ.get("AGENCY_LLM_PROXY", "")
            self._reasoning_effort = reasoning_effort

            # Auto-detect provider if not set
            if not self._provider:
                self._provider = self._detect_provider()

            # Auto-detect model if not set
            if not self._model:
                self._model = self._default_model()

            # Provider-native binding for Google (mirrors load_config and the
            # Butler resolver): the generic env key/base above describe the
            # primary OpenAI-compatible provider and must not be inherited by
            # Google requests. Explicit constructor args still win.
            if self._provider in ("google", "gemini"):
                if not api_key:
                    google_key = (
                        os.environ.get("GOOGLE_API_KEY")
                        or os.environ.get("GEMINI_API_KEY")
                        or os.environ.get("AGENCY_GOOGLE_API_KEY")
                        or os.environ.get("AGENCY_GEMINI_API_KEY")
                        or ""
                    )
                    if google_key:
                        self._api_key = google_key
                if not base_url:
                    self._base_url = (
                        os.environ.get("GOOGLE_BASE_URL")
                        or os.environ.get("GEMINI_BASE_URL")
                        or os.environ.get("AGENCY_GOOGLE_BASE_URL")
                        or os.environ.get("AGENCY_GEMINI_BASE_URL")
                        or ""
                    )

        # Echo is an offline test provider: it must never inherit endpoint
        # credentials from explicit args or the environment (.env is loaded
        # at import). The dispatch snapshot rejects echo adapters carrying
        # either, so normalize here for both construction paths.
        if self._provider == "echo":
            self._api_key = ""
            self._base_url = ""

        self._log = structlog.get_logger(__name__)
        self._log.info(
            "llm_adapter_initialized",
            provider=self._provider,
            model=self._model,
            has_api_key=bool(self._api_key),
        )

        # Multi-key ring: clones share this adapter's resolved dispatch but
        # carry one key each, so a call rotates across the group. Echo/offline
        # and keyless providers are excluded (nothing to rotate).
        self._free_rotation = free_rotation("adapter", self._base_url, self._model)
        self._key_ring: list[LLMAdapter] = []
        self._key_ring_next = 0
        self._key_ring_lock = threading.Lock()
        ring_keys = api_key_ring()
        if ring_keys and self._provider not in ("echo", "codex") and self._api_key:
            for key in ring_keys:
                clone = object.__new__(LLMAdapter)
                clone.__dict__.update(self.__dict__)
                clone._api_key = key
                clone._key_ring = []
                clone._key_ring_next = 0
                clone._key_ring_lock = threading.Lock()
                self._key_ring.append(clone)
            self._log.info("llm_key_ring", slots=len(self._key_ring))

    def freeze_dispatch(self) -> LLMDispatchSnapshot:
        """Freeze effective configuration for a separate owner-only dispatch."""
        if not self._dispatch_explicit:
            raise ValueError("Owner dispatch requires explicit configuration")
        base_url = self._base_url
        if self._provider == "google" and not base_url:
            # A google LLMConfig may omit base_url (None -> "" here); the
            # snapshot requires an explicit endpoint, so substitute the same
            # default _google_generate uses. Other providers are unchanged.
            base_url = _GOOGLE_DEFAULT_BASE_URL
        return LLMDispatchSnapshot(
            provider=self._provider,
            model=self._model,
            base_url=base_url,
            api_key=self._api_key,
            max_tokens=self._max_tokens,
            temperature=self._temperature,
            timeout=self._timeout,
            proxy=self._proxy,
            reasoning_effort=self._reasoning_effort,
        )

    async def generate_bound(
        self,
        prompt: str,
        snapshot: LLMDispatchSnapshot,
        *,
        usage_sink: Callable[[object], None] | None = None,
    ) -> str:
        """Dispatch exactly one owner call using pre-await snapshot-local values."""
        import httpx

        if type(snapshot) is not LLMDispatchSnapshot:
            raise TypeError("Owner dispatch requires an exact snapshot")
        # Reconstruct and validate a private copy before any suspension; never
        # read the supplied snapshot, adapter configuration or environment later.
        snapshot = replace(snapshot)
        prompt = _bounded_dispatch_text(prompt)
        provider = snapshot.provider
        model = snapshot.model
        base_url = snapshot.base_url
        api_key = snapshot.api_key
        max_tokens = snapshot.max_tokens
        temperature = snapshot.temperature
        timeout = snapshot.timeout
        if provider == "echo":
            if usage_sink is not None:
                usage_sink(None)  # Offline echo has no provider-reported usage.
            return _bounded_dispatch_text(_response_text(self._echo_generate(prompt)))
        url = f"{base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        # Mercury can exhaust a bounded completion on reasoning without answer text.
        # Explicit opt-in; other providers retain their unchanged request contract.
        # https://docs.inceptionlabs.ai/capabilities/reasoning-efforts
        if snapshot.reasoning_effort is not None:
            payload["reasoning_effort"] = snapshot.reasoning_effort
        async with httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            proxy=self._proxy or None,
        ) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = _bounded_dispatch_text(_choice_content(data))
        if usage_sink is not None:
            if not text.strip():
                raise ValueError("Owner dispatch returned empty text")
            usage_sink(data.get("usage") if type(data) is dict else None)
        return text

    def _detect_provider(self) -> str:
        """Auto-detect provider from available credentials."""
        if os.environ.get("OPENAI_API_KEY"):
            return "openai"
        if os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY"):
            return "google"
        if os.environ.get("ANTHROPIC_API_KEY"):
            return "anthropic"
        if os.environ.get("OPENROUTER_API_KEY"):
            return "openrouter"
        if os.environ.get("INCEPTION_API_KEY") or os.environ.get("INCEPTION_LABS_API_KEY"):
            return "inception"
        if os.environ.get("OLLAMA_HOST") or os.environ.get("OLLAMA_BASE_URL"):
            return "ollama"
        # Default to Pollinations — keyless and free
        return "pollinations"

    def _default_model(self) -> str:
        """Get default model for the detected provider."""
        defaults = {
            "nous": "meituan/longcat-2.0:free",
            "openai": "gpt-4o-mini",
            "codex": DEFAULT_CODEX_MODEL,
            "anthropic": "claude-3-5-haiku-20241022",
            "openrouter": "qwen/qwen3.8-27b:free",
            "pollinations": "openai-fast",
            "google": "gemini-3.5-flash-lite",
            "inception": "mercury-3",
            "inceptionlabs": "mercury-3",
            "inception-labs": "mercury-3",
            "inception_labs": "mercury-3",
            "mercury": "mercury-3",
            "mercury3": "mercury-3",
            "mercury-3": "mercury-3",
            "ollama": "llama3.1",
            "echo": "echo",
        }
        return defaults.get(self._provider, "openai-fast")

    async def generate(
        self,
        prompt: str,
        context: dict[str, Any] | None = None,
        *,
        usage_sink: Callable[[object], None] | None = None,
    ) -> str:
        """Generate a response, rotating across the configured key ring.

        ``usage_sink`` (same contract as :meth:`generate_bound`) receives the
        provider-reported usage of this call, normalized to the parts the
        provider actually reported. It is never called with a fabricated zero.
        """

        if self._key_ring:
            with self._key_ring_lock:
                adapter = self._key_ring[self._key_ring_next % len(self._key_ring)]
                self._key_ring_next += 1
            return await adapter._generate_single(prompt, context, usage_sink=usage_sink)
        return await self._generate_single(prompt, context, usage_sink=usage_sink)

    async def _generate_single(
        self,
        prompt: str,
        context: dict[str, Any] | None = None,
        *,
        usage_sink: Callable[[object], None] | None = None,
    ) -> str:
        """Generate a response from the LLM."""
        import httpx

        ctx = context or {}

        # Override model/provider from context if specified
        model = ctx.get("model", self._model)
        provider = ctx.get("provider", self._provider)

        self._log.debug("llm_generate", provider=provider, model=model)

        if provider == "codex":
            return await generate_with_codex(prompt, model, self._timeout)

        # Only hand the sink down when one was supplied: existing duck-typed
        # provider callables (tests, monkeypatched adapters) keep their shape.
        sink_kwargs: dict[str, Any] = {} if usage_sink is None else {"usage_sink": usage_sink}

        if (
            self._free_rotation is not None
            and provider == self._provider == "openai"
            and model == self._model
        ):
            data = await self._free_rotation.try_chat(
                [{"role": "user", "content": prompt}],
                timeout=min(35.0, self._timeout * 0.4),
                max_tokens=self._max_tokens,
            )
            if data is not None:
                _report_usage(usage_sink, _openai_usage(data))
                return _choice_content(data)

        attempt = 0
        while True:
            try:
                if provider == "nous":
                    return await self._nous_generate(prompt, model, **sink_kwargs)
                elif provider == "openai":
                    return await self._openai_generate(prompt, model, **sink_kwargs)
                elif provider == "anthropic":
                    return await self._anthropic_generate(prompt, model, **sink_kwargs)
                elif provider == "openrouter":
                    return await self._openrouter_generate(prompt, model, **sink_kwargs)
                elif provider == "google":
                    return await self._google_generate(prompt, model, **sink_kwargs)
                elif provider == "pollinations":
                    return await self._pollinations_generate(prompt, model, **sink_kwargs)
                elif provider in _INCEPTION_PROVIDERS:
                    return await self._inception_generate(prompt, model, **sink_kwargs)
                elif provider == "ollama":
                    return await self._ollama_generate(prompt, model, **sink_kwargs)
                elif provider == "echo":
                    return self._echo_generate(prompt)
                else:
                    raise ValueError(f"Unsupported LLM provider: {provider!r}")
            except httpx.HTTPStatusError as exc:
                # Provider throttling/quota windows are transient at task
                # timescales: back off and retry before surfacing the failure.
                response = getattr(exc, "response", None)
                status = response.status_code if response is not None else None
                if status not in _PROVIDER_RETRY_STATUSES or attempt + 1 >= _PROVIDER_MAX_ATTEMPTS:
                    # Never log the exception body: provider errors can echo the
                    # request payload (private prompt/chat content). The class
                    # name and status are enough to diagnose without leaking text.
                    self._log.error(
                        "llm_error",
                        provider=provider,
                        model=model,
                        error_class=type(exc).__name__,
                        status=status,
                    )
                    raise
                delay = _provider_retry_delay(response, attempt)
                self._log.warning(
                    "llm_provider_retry",
                    provider=provider,
                    model=model,
                    status=status,
                    attempt=attempt + 1,
                    delay_s=delay,
                )
                attempt += 1
                await asyncio.sleep(delay)
            except EmptyLLMResponseError as exc:
                # Reasoning-only completions (content None/empty) are transient:
                # retry with backoff like a throttle window before surfacing.
                if attempt + 1 >= _PROVIDER_MAX_ATTEMPTS:
                    self._log.error(
                        "llm_error",
                        provider=provider,
                        model=model,
                        error_class=type(exc).__name__,
                        status=None,
                    )
                    raise
                delay = min(_PROVIDER_BACKOFF_CAP_S, _PROVIDER_BACKOFF_BASE_S * (2**attempt))
                self._log.warning(
                    "llm_provider_retry",
                    provider=provider,
                    model=model,
                    status=None,
                    attempt=attempt + 1,
                    delay_s=delay,
                )
                attempt += 1
                await asyncio.sleep(delay)
            except Exception as e:
                # Never log the exception body: provider errors can echo the request
                # payload (private prompt/chat content). The class name is enough to
                # diagnose the failure without leaking user text.
                self._log.error(
                    "llm_error",
                    provider=provider,
                    model=model,
                    error_class=type(e).__name__,
                    status=getattr(getattr(e, "response", None), "status_code", None),
                )
                # A failed model call is never a successful echo reply, even when
                # the caller requests strict=False. Echo is an explicit provider.
                raise

    async def stream(
        self, prompt: str, context: dict[str, Any] | None = None
    ) -> AsyncIterator[str]:
        """Stream a response from the LLM."""
        response = await self.generate(prompt, context)
        yield response

    async def _nous_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via Nous Portal (free tier available)."""
        import httpx

        # Nous Portal uses OpenAI-compatible API
        base_url = self._base_url or "https://api.nousresearch.com/v1"
        api_key = self._api_key or os.environ.get("NOUS_API_KEY", "")

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": self._max_tokens,
                    "temperature": self._temperature,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _openai_usage(data))

        return _choice_content(data)

    async def _openai_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via OpenAI API."""
        import httpx

        base_url = self._base_url or "https://api.openai.com/v1"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": self._max_tokens,
                    "temperature": self._temperature,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _openai_usage(data))

        return _choice_content(data)

    async def _anthropic_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via Anthropic API."""
        import httpx

        base_url = self._base_url or "https://api.anthropic.com/v1"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url}/messages",
                headers={
                    "x-api-key": self._api_key,
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                },
                json={
                    "model": model,
                    "max_tokens": self._max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _openai_usage(data))

        return _response_text(data["content"][0]["text"])

    async def _openrouter_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via OpenRouter API."""
        import httpx

        base_url = self._base_url or "https://openrouter.ai/api/v1"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": self._max_tokens,
                    "temperature": self._temperature,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _openai_usage(data))

        return _choice_content(data)

    async def _google_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via Google Gemini (REST generateContent)."""
        import httpx

        base_url = self._base_url or _GOOGLE_DEFAULT_BASE_URL
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/models/{model}:generateContent",
                headers={
                    "x-goog-api-key": self._api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "maxOutputTokens": self._max_tokens,
                        "temperature": self._temperature,
                    },
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _google_usage(data))

        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Google response contained no candidates")
        first = candidates[0]
        content = first.get("content") if isinstance(first, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        texts = (
            [
                part["text"]
                for part in parts
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
            if isinstance(parts, list)
            else []
        )
        text = "".join(value for value in texts if value)
        if not text:
            raise ValueError("Google response contained no text")
        return text

    async def _pollinations_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via Pollinations — keyless and free."""
        import httpx

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                "https://text.pollinations.ai/openai",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _openai_usage(data))

        # Tolerate shape variations: some responses carry plain text,
        # some omit choices, some nest differently.
        if isinstance(data, str):
            return data
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                return content
            # Native function-calling models sometimes emit tool_calls
            # with empty content — translate to our JSON protocol so the
            # tool driver understands it.
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                first = tool_calls[0] or {}
                function = first.get("function", {}) if isinstance(first, dict) else {}
                name = function.get("name")
                if isinstance(name, str) and name.strip():
                    raw_args = function.get("arguments", "{}")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except (TypeError, ValueError):
                        args = {}
                    return json.dumps({"action": {"name": name.strip(), "args": args}})
            # Reasoning-only responses: the model thought but emitted no
            # content. Fall back to the reasoning text — the driver's JSON
            # extractor can usually pull an action/final out of it.
            reasoning = message.get("reasoning")
            if isinstance(reasoning, str) and reasoning.strip():
                return reasoning
        content = data.get("content")
        if isinstance(content, str) and content.strip():
            return content
        raise ValueError(f"unexpected Pollinations response shape: {str(data)[:200]}")

    async def _inception_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        """Generate via Inception Labs (OpenAI-compatible chat completions)."""
        import httpx

        base_url = self._base_url or "https://api.inceptionlabs.ai/v1"
        api_key = self._api_key or os.environ.get("INCEPTION_API_KEY", "")
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": self._max_tokens,
                    "temperature": self._temperature,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _openai_usage(data))

        return _choice_content(data)

    async def _ollama_generate(
        self, prompt: str, model: str, *, usage_sink: Callable[[object], None] | None = None
    ) -> str:
        import httpx

        base_url = self._base_url or os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        # Accept OpenAI-style base URLs (…/v1) by stripping the suffix.
        base_url = base_url.removesuffix("/v1")
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{base_url}/api/generate",
                json={
                    "model": model,
                    "prompt": prompt,
                    "stream": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _report_usage(usage_sink, _ollama_usage(data))

        return _response_text(data.get("response", ""))

    def _echo_generate(self, prompt: str) -> str:
        """Echo fallback — returns the prompt."""
        return f"Echo: {prompt}"

    @property
    def provider(self) -> str:
        return self._provider

    @property
    def model(self) -> str:
        return str(self._model)

    @property
    def echo_mode(self) -> bool:
        """True when running in offline echo fallback mode."""
        return self._provider in ("echo", "")

    @property
    def is_free_tier(self) -> bool:
        """Check if using a keyless/free provider."""
        return self._provider == "pollinations" or (
            self._provider in ("openrouter", "nous") and ":free" in self._model
        )

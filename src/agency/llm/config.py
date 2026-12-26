"""Validated LLM configuration loaded from ``.env`` / environment variables.

Supports multiple named providers (``claude``, ``gpt``, ``local``, ...)
via prefixed env vars, e.g. ``CLAUDE_MODEL`` / ``GPT_API_KEY``, as well as
the well-known provider keys (``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``,
``OPENROUTER_API_KEY``, ``GOOGLE_API_KEY``, ``OLLAMA_HOST``).
"""

from __future__ import annotations

import os
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from agency.llm.codex_cli import DEFAULT_CODEX_MODEL

logger = structlog.get_logger(__name__)


class ProviderKind(str, Enum):
    """Supported LLM provider backends."""

    OPENAI = "openai"
    CODEX = "codex"
    ANTHROPIC = "anthropic"
    OPENROUTER = "openrouter"
    GOOGLE = "google"
    OLLAMA = "ollama"
    LOCAL = "local"
    ECHO = "echo"
    POLLINATIONS = "pollinations"
    INCEPTION = "inception"
    INCEPTION_LABS = "inceptionlabs"
    MERCURY = "mercury"
    MERCURY3 = "mercury3"
    MERCURY_3 = "mercury-3"

    def __str__(self) -> str:
        return self.value


class LLMConfig(BaseModel):
    """Validated configuration for a single LLM provider.

    This is a Pydantic v2 model (frozen dataclass semantics with validation).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: ProviderKind = Field(description="Backend provider to use.")
    model: str = Field(description="Model identifier for the provider.")
    api_key: SecretStr | None = Field(default=None, repr=False, description="API key, if required.")
    base_url: str | None = Field(
        default=None, description="Custom endpoint (proxies, Ollama, local servers)."
    )
    max_tokens: int = Field(default=1024, gt=0, description="Max completion tokens.")
    temperature: float = Field(default=0.7, ge=0.0, le=2.0, description="Sampling temperature.")
    timeout: float = Field(default=60.0, gt=0, description="Per-request timeout in seconds.")
    reasoning_effort: Literal["instant", "low", "medium", "high"] | None = None
    proxy: str | None = Field(
        default=None,
        description=(
            "Explicit HTTP(S) proxy for provider calls (e.g. http://127.0.0.1:3128). "
            "Required in proxied deployments because owner dispatch pins trust_env=False."
        ),
    )

    def redacted(self) -> dict[str, Any]:
        """Return config as a dict with the API key masked."""
        data = self.model_dump()
        data["api_key"] = "***" if self.api_key is not None else None
        return data


# --------------------------------------------------------------------------- #
# Defaults per provider
# --------------------------------------------------------------------------- #

_DEFAULT_MODELS: dict[ProviderKind, str] = {
    ProviderKind.OPENAI: "gpt-4o-mini",
    ProviderKind.CODEX: DEFAULT_CODEX_MODEL,
    ProviderKind.ANTHROPIC: "claude-sonnet-4-20250514",
    ProviderKind.OPENROUTER: "openrouter/auto",
    ProviderKind.GOOGLE: "gemini-3.5-flash-lite",
    ProviderKind.OLLAMA: "llama3.1",
    ProviderKind.LOCAL: "local-model",
    ProviderKind.ECHO: "echo",
    ProviderKind.POLLINATIONS: "openai-fast",
    ProviderKind.INCEPTION: "mercury-3",
    ProviderKind.INCEPTION_LABS: "mercury-3",
    ProviderKind.MERCURY: "mercury-3",
    ProviderKind.MERCURY3: "mercury-3",
    ProviderKind.MERCURY_3: "mercury-3",
}

# Named presets: ``load_named_provider("claude")`` etc.
_NAMED_PRESETS: dict[str, tuple[ProviderKind, str]] = {
    "claude": (ProviderKind.ANTHROPIC, "claude-sonnet-4-20250514"),
    "claude-opus": (ProviderKind.ANTHROPIC, "claude-opus-4-20250514"),
    "claude-haiku": (ProviderKind.ANTHROPIC, "claude-haiku-3-5-20241022"),
    "gpt": (ProviderKind.OPENAI, "gpt-4o-mini"),
    "codex": (ProviderKind.CODEX, DEFAULT_CODEX_MODEL),
    "gpt4": (ProviderKind.OPENAI, "gpt-4o"),
    "gpt35": (ProviderKind.OPENAI, "gpt-3.5-turbo"),
    "openrouter": (ProviderKind.OPENROUTER, "openrouter/auto"),
    "google": (ProviderKind.GOOGLE, "gemini-3.5-flash-lite"),
    "gemini": (ProviderKind.GOOGLE, "gemini-3.5-flash-lite"),
    "local": (ProviderKind.OLLAMA, "llama3.1"),
    "ollama": (ProviderKind.OLLAMA, "llama3.1"),
    "echo": (ProviderKind.ECHO, "echo"),
    "inception": (ProviderKind.INCEPTION, "mercury-3"),
    "inceptionlabs": (ProviderKind.INCEPTION_LABS, "mercury-3"),
    "inception-labs": (ProviderKind.INCEPTION_LABS, "mercury-3"),
    "mercury": (ProviderKind.MERCURY, "mercury-3"),
    "mercury3": (ProviderKind.MERCURY3, "mercury-3"),
    "mercury-3": (ProviderKind.MERCURY_3, "mercury-3"),
}

# Generic variables that describe the *default* provider. They must not be
# inherited by a named preset: doing so lets an unconfigured preset look usable
# while actually carrying another provider's key and endpoint.
_GENERIC_LLM_KEYS = (
    "LLM_API_KEY",
    "AGENCY_LLM_API_KEY",
    "LLM_BASE_URL",
    "AGENCY_LLM_BASE_URL",
    "LLM_MODEL",
    "AGENCY_LLM_MODEL",
)


def _without_generic(env: dict[str, str]) -> dict[str, str]:
    """Copy ``env`` with the generic default-provider variables removed."""
    return {key: value for key, value in env.items() if key not in _GENERIC_LLM_KEYS}


def _load_dotenv(path: str | Path | None = None) -> None:
    """Minimal ``.env`` loader (no extra dependency).

    Only sets variables that are not already present in the environment.
    Existing env vars always win over the ``.env`` file.
    """
    candidates: list[Path]
    if path is not None:
        candidates = [Path(path)]
    else:
        candidates = [Path.cwd() / ".env", Path(__file__).resolve().parents[3] / ".env"]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            for raw_line in candidate.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip("'\"")
                if key and key not in os.environ:
                    os.environ[key] = value
        except OSError as exc:
            logger.warning("dotenv_read_failed", path=str(candidate), error=str(exc))
            continue
        else:
            logger.debug("dotenv_loaded", path=str(candidate))
            return


def _get(env: dict[str, str], *names: str, default: str | None = None) -> str | None:
    for name in names:
        if env.get(name):
            return env[name]
    return default


def _prefixed(name: str) -> str:
    """Return the ``AGENCY_``-prefixed spelling of an env var name.

    Only unprefixed names (``LLM_PROVIDER`` -> ``AGENCY_LLM_PROVIDER``) and
    provider-specific keys (``INCEPTION_API_KEY`` -> ``AGENCY_INCEPTION_API_KEY``)
    are rewritten, so already-prefixed names are returned unchanged. This
    mirrors the repository's ``AGENCY_`` settings prefix.
    """
    return f"AGENCY_{name}" if not name.startswith("AGENCY_") else name


def detect_provider(env: dict[str, str] | None = None) -> ProviderKind:
    """Auto-select a provider from available credentials.

    Credential keys are looked up with their unprefixed spelling first and the
    ``AGENCY_``-prefixed spelling second, so ``AGENCY_LLM_*`` configuration is
    honoured just like the equivalent bare keys.
    """
    env = dict(os.environ) if env is None else env
    if _get(env, "OPENAI_API_KEY", _prefixed("OPENAI_API_KEY")):
        return ProviderKind.OPENAI
    if _get(env, "ANTHROPIC_API_KEY", _prefixed("ANTHROPIC_API_KEY")):
        return ProviderKind.ANTHROPIC
    if _get(env, "OPENROUTER_API_KEY", _prefixed("OPENROUTER_API_KEY")):
        return ProviderKind.OPENROUTER
    if _get(env, "GOOGLE_API_KEY", _prefixed("GOOGLE_API_KEY")):
        return ProviderKind.GOOGLE
    if _get(
        env,
        "INCEPTION_API_KEY",
        "INCEPTION_LABS_API_KEY",
        _prefixed("INCEPTION_API_KEY"),
        _prefixed("INCEPTION_LABS_API_KEY"),
    ):
        return ProviderKind.INCEPTION
    if _get(env, "OLLAMA_HOST", "OLLAMA_BASE_URL"):
        return ProviderKind.OLLAMA
    if _get(env, "OPENAI_BASE_URL", "LLM_BASE_URL", "LOCAL_LLM_URL", _prefixed("OPENAI_BASE_URL")):
        return ProviderKind.LOCAL
    if _get(env, "LLM_API_KEY", _prefixed("LLM_API_KEY")):
        # A generic credential with no provider-specific key: treat it as an
        # OpenAI-compatible endpoint so the caller does not silently degrade to
        # echo. An explicit ``LLM_PROVIDER`` / ``AGENCY_LLM_PROVIDER`` still wins.
        return ProviderKind.LOCAL
    return ProviderKind.ECHO


def load_config(
    provider: ProviderKind | str | None = None,
    model: str | None = None,
    env_file: str | Path | None = None,
    load_dotenv: bool = True,
    env: dict[str, str] | None = None,
) -> LLMConfig:
    """Build an :class:`LLMConfig` from ``.env`` / environment variables.

    Resolution order: explicit args > generic ``LLM_*`` vars > ``AGENCY_LLM_*``
    vars > provider specific vars > built-in defaults. Falls back to ``echo``
    only when no provider credentials are configured at all.

    ``env`` overrides the environment mapping read by this call (tests and named
    presets use it to keep another provider's generic credentials out).
    """
    if load_dotenv:
        _load_dotenv(env_file)
    env = dict(os.environ if env is None else env)

    kind: ProviderKind
    if provider is None:
        raw = _get(env, "LLM_PROVIDER", "AGENCY_LLM_PROVIDER")
        if raw:
            name = str(raw).strip().lower()
            if name == "gemini":
                name = "google"
            kind = ProviderKind(name)
        else:
            kind = detect_provider(env)
    else:
        if isinstance(provider, ProviderKind):
            kind = provider
        else:
            name = str(provider).strip().lower()
            if name == "gemini":
                name = "google"
            kind = ProviderKind(name)

    # Generic values: the unprefixed spelling wins, the AGENCY_-prefixed one is
    # only a fallback. Explicit args still win (handled above / via ``model``).
    api_key = _get(env, "LLM_API_KEY", "AGENCY_LLM_API_KEY")
    base_url = _get(env, "LLM_BASE_URL", "AGENCY_LLM_BASE_URL")
    resolved_model = model or _get(env, "LLM_MODEL", "AGENCY_LLM_MODEL")

    if kind is ProviderKind.CODEX:
        api_key = None
        base_url = None
        resolved_model = resolved_model or DEFAULT_CODEX_MODEL
    elif kind is ProviderKind.OPENAI:
        api_key = (
            api_key
            or _get(env, "OPENAI_API_KEY", _prefixed("OPENAI_API_KEY"))
            or env.get("NVIDIA_API_KEY", "")
        )
        base_url = base_url or _get(env, "OPENAI_BASE_URL", _prefixed("OPENAI_BASE_URL"))
        resolved_model = (
            resolved_model
            or _get(env, "OPENAI_MODEL", _prefixed("OPENAI_MODEL"))
            or _DEFAULT_MODELS[kind]
        )
    elif kind is ProviderKind.ANTHROPIC:
        api_key = api_key or _get(env, "ANTHROPIC_API_KEY", _prefixed("ANTHROPIC_API_KEY"))
        base_url = base_url or _get(env, "ANTHROPIC_BASE_URL", _prefixed("ANTHROPIC_BASE_URL"))
        resolved_model = (
            resolved_model
            or _get(env, "ANTHROPIC_MODEL", _prefixed("ANTHROPIC_MODEL"))
            or _DEFAULT_MODELS[kind]
        )
    elif kind is ProviderKind.OPENROUTER:
        api_key = api_key or _get(env, "OPENROUTER_API_KEY", _prefixed("OPENROUTER_API_KEY"))
        base_url = base_url or _get(
            env,
            "OPENROUTER_BASE_URL",
            "OPENAI_BASE_URL",
            _prefixed("OPENROUTER_BASE_URL"),
            _prefixed("OPENAI_BASE_URL"),
        )
        resolved_model = (
            resolved_model
            or _get(env, "OPENROUTER_MODEL", _prefixed("OPENROUTER_MODEL"))
            or _DEFAULT_MODELS[kind]
        )
    elif kind is ProviderKind.GOOGLE:
        # Provider-native binding (mirrors the Butler resolver): the generic
        # LLM_*/AGENCY_LLM_* key and base describe the primary
        # OpenAI-compatible provider and must never be inherited by Google
        # requests. A Google-specific key wins when present; the generic
        # base is dropped so the adapter uses the native endpoint unless a
        # Google-specific base is explicitly configured.
        google_key = _get(
            env,
            "GOOGLE_API_KEY",
            "GEMINI_API_KEY",
            _prefixed("GOOGLE_API_KEY"),
            _prefixed("GEMINI_API_KEY"),
        )
        if google_key:
            api_key = google_key
        base_url = (
            _get(
                env,
                "GOOGLE_BASE_URL",
                "GEMINI_BASE_URL",
                _prefixed("GOOGLE_BASE_URL"),
                _prefixed("GEMINI_BASE_URL"),
            )
            or None
        )
        resolved_model = (
            resolved_model
            or _get(
                env,
                "GOOGLE_MODEL",
                "GEMINI_MODEL",
                _prefixed("GOOGLE_MODEL"),
                _prefixed("GEMINI_MODEL"),
            )
            or _DEFAULT_MODELS[kind]
        )
    elif kind in (ProviderKind.OLLAMA, ProviderKind.LOCAL):
        base_url = base_url or _get(
            env,
            "OLLAMA_HOST",
            "OLLAMA_BASE_URL",
            "LOCAL_LLM_URL",
            _prefixed("OLLAMA_HOST"),
            _prefixed("OLLAMA_BASE_URL"),
            _prefixed("LOCAL_LLM_URL"),
        )
        resolved_model = (
            resolved_model
            or _get(
                env,
                "OLLAMA_MODEL",
                "LOCAL_LLM_MODEL",
                _prefixed("OLLAMA_MODEL"),
                _prefixed("LOCAL_LLM_MODEL"),
            )
            or _DEFAULT_MODELS[kind]
        )
    elif kind in (
        ProviderKind.INCEPTION,
        ProviderKind.INCEPTION_LABS,
        ProviderKind.MERCURY,
        ProviderKind.MERCURY3,
        ProviderKind.MERCURY_3,
    ):
        api_key = api_key or _get(
            env,
            "INCEPTION_API_KEY",
            "INCEPTION_LABS_API_KEY",
            f"{str(kind).upper().replace('-', '_')}_API_KEY",
            _prefixed("INCEPTION_API_KEY"),
            _prefixed("INCEPTION_LABS_API_KEY"),
            _prefixed(f"{str(kind).upper().replace('-', '_')}_API_KEY"),
        )
        base_url = base_url or _get(
            env,
            "INCEPTION_BASE_URL",
            "INCEPTION_LABS_BASE_URL",
            "INCEPTION_API_BASE_URL",
            _prefixed("INCEPTION_BASE_URL"),
            _prefixed("INCEPTION_LABS_BASE_URL"),
            _prefixed("INCEPTION_API_BASE_URL"),
        )
        resolved_model = (
            resolved_model
            or _get(
                env,
                "INCEPTION_MODEL",
                "INCEPTION_LABS_MODEL",
                "MERCURY_MODEL",
                _prefixed("INCEPTION_MODEL"),
                _prefixed("INCEPTION_LABS_MODEL"),
                _prefixed("MERCURY_MODEL"),
            )
            or _DEFAULT_MODELS[kind]
        )
    else:  # echo
        resolved_model = resolved_model or _DEFAULT_MODELS[ProviderKind.ECHO]

    max_tokens = int(_get(env, "LLM_MAX_TOKENS", "AGENCY_LLM_MAX_TOKENS") or 1024)
    temperature = float(_get(env, "LLM_TEMPERATURE", "AGENCY_LLM_TEMPERATURE") or 0.7)
    timeout = float(_get(env, "LLM_TIMEOUT", "LLM_TIMEOUT_S", "AGENCY_LLM_TIMEOUT") or 60.0)

    config = LLMConfig(
        provider=kind,
        model=resolved_model or _DEFAULT_MODELS[ProviderKind.ECHO],
        api_key=SecretStr(api_key) if api_key else None,
        base_url=base_url,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=timeout,
        proxy=_get(env, "AGENCY_LLM_PROXY", "LLM_PROXY") or None,
    )
    logger.debug("llm_config_loaded", **config.redacted())
    return config


def load_named_provider(
    name: str,
    env_file: str | Path | None = None,
    load_dotenv: bool = True,
    **overrides: Any,
) -> LLMConfig:
    """Load config for a named preset such as ``'claude'``, ``'gpt'`` or ``'local'``.

    Preset-specific env vars take precedence, e.g. for ``name="claude"``:
    ``CLAUDE_API_KEY``, ``CLAUDE_MODEL``, ``CLAUDE_BASE_URL``.
    """
    if load_dotenv:
        _load_dotenv(env_file)
    env = dict(os.environ)
    key = name.strip().lower()
    if key not in _NAMED_PRESETS:
        raise ValueError(f"Unknown provider preset {name!r}. Known: {sorted(_NAMED_PRESETS)}")
    kind, default_model = _NAMED_PRESETS[key]
    prefix = key.replace("-", "_").upper()

    model = str(overrides.pop("model", None) or _get(env, f"{prefix}_MODEL") or default_model)
    api_key = overrides.pop("api_key", None) or _get(env, f"{prefix}_API_KEY")
    inception_family = prefix.startswith("INCEPTION")
    if not api_key and inception_family:
        api_key = _get(env, "INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY")
    base_url = overrides.pop("base_url", None) or _get(env, f"{prefix}_BASE_URL")
    if not base_url and inception_family:
        base_url = _get(env, "INCEPTION_BASE_URL", "AGENCY_INCEPTION_BASE_URL")

    # Generic ``LLM_*`` / ``AGENCY_LLM_*`` values describe the *default* provider,
    # not this preset. Without this, a preset with no credentials of its own
    # inherits another provider's key and endpoint (for example an ``anthropic``
    # preset sending Anthropic requests to a Google base URL) and looks usable.
    base = load_config(provider=kind, model=model, load_dotenv=False, env=_without_generic(env))
    data: dict[str, Any] = base.model_dump()
    if api_key:
        data["api_key"] = SecretStr(str(api_key))
    if base_url:
        data["base_url"] = str(base_url)
    data.update(overrides)
    return LLMConfig(**data)

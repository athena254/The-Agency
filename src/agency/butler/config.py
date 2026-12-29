"""Butler configuration — environment-driven runtime settings.

All values can be supplied via environment variables (prefixed with
``BUTLER_``) or a ``.env`` file in the working directory::

    BUTLER_HOST=127.0.0.1
    BUTLER_PORT=8001
    BUTLER_LLM_PROVIDER=ollama
    BUTLER_LLM_MODEL=llama3.1
    BUTLER_API_KEY_ENV_VAR=LLM_API_KEY
    BUTLER_MAX_MESSAGE_LENGTH=8000
    BUTLER_TIMEOUT=60.0
    BUTLER_DECISION_PROVIDER=jev
    BUTLER_JEV_MODEL=jev-latest
    BUTLER_PERSONA_ENABLED=1
    BUTLER_PERSONA_MAX_OUTPUT=20000
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ReferenceProfile(BaseModel):
    """Operator-selected instruction pin and phrases for specialist intake."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    skill_id: str = Field(min_length=1, max_length=128)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    phrases: tuple[str, ...] = Field(min_length=1, max_length=32)
    domains: tuple[str, ...] = Field(min_length=1)


class ButlerConfig(BaseSettings):
    """Runtime configuration for the Butler service."""

    model_config = SettingsConfigDict(
        env_prefix="BUTLER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Separate opt-in for owner chat. Never enable the public agent API by implication.
    factory_actors: str = ""
    factory_domains: str = ""
    factory_profiles: dict[str, ReferenceProfile] = Field(default_factory=dict)
    host: str = Field(default="127.0.0.1", description="Interface the HTTP server binds to.")
    port: int = Field(default=8001, ge=1, le=65535, description="Port the HTTP server binds to.")
    llm_provider: str = Field(
        default="none",
        description="LLM provider for routing decisions (e.g. 'openai', 'ollama', 'none').",
    )
    llm_model: str = Field(default="", description="Model name used for routing decisions.")
    api_key_env_var: str = Field(
        default="LLM_API_KEY",
        description="Name of the env var holding the LLM API key (value is read lazily).",
    )
    llm_base_url: str = Field(
        default="",
        description=(
            "Provider API base or OpenAI-compatible chat URL. Required for custom. "
            "Native Google, Anthropic and OpenRouter use their own HTTPS origins."
        ),
    )
    max_message_length: int = Field(
        default=8000, ge=1, le=1_000_000, description="Max accepted message length in chars."
    )
    timeout: float = Field(
        default=60.0, gt=0, description="Per-message execution timeout in seconds."
    )
    routing_timeout: float = Field(
        default=10.0,
        gt=0,
        description="Deadline in seconds for each LLM routing call; on expiry the keyword router decides.",
    )
    decision_provider: str = Field(
        default="none",
        description="Routing decision-model provider ('none' or 'jev').",
    )
    jev_model: str = Field(default="jev-latest", description="Jev System-1 model name.")
    jev_signal_threshold: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="Judgment probability that counts as a definite yes (route).",
    )
    jev_uncertain_low: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        description="Judgment probability below which the judgment is a definite no (defer).",
    )
    persona_enabled: bool = Field(
        default=True,
        description="Frame completed replies through the Butler persona (SOUL/IDENTITY docs).",
    )
    persona_max_output: int = Field(
        default=20000,
        ge=1,
        le=1_000_000,
        description="Hard cap on the framed reply length in chars (adds a truncation marker).",
    )
    forge_db: Path | None = Field(
        default=None,
        description=(
            "Forge jobs DB path; when set, the server lifespan wires the "
            "Butler forge-draft gateway (forge_db-gated, like the prototype)."
        ),
    )
    forge_repo: Path | None = Field(
        default=None,
        description="Repository the Forge gateway submits jobs against (required with forge_db).",
    )
    gateway_db: Path | None = Field(
        default=None,
        description="Butler gateway ledger DB path; defaults beside forge_db.",
    )
    lease_sweep_enabled: bool = Field(
        default=True,
        description=(
            "Run the bounded periodic crash-recovery sweep for abandoned bridge "
            "claim leases. Default on: the only other sweep is the channel "
            "consumer, which runs only when channel ingress is configured, so "
            "without this timer a bridge-alone process never recovers a crashed claim."
        ),
    )
    lease_sweep_interval: float = Field(
        default=30.0,
        gt=0,
        le=3600,
        description="Seconds between bounded bridge-lease recovery sweeps.",
    )
    lease_sweep_batch: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Max expired claims recovered per sweep (the store's own bound).",
    )

    @field_validator("forge_db", "forge_repo", "gateway_db", mode="before")
    @classmethod
    def _blank_forge_paths_to_none(cls, value: object) -> object:
        """Empty env values mean unset, not the current directory."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return value

    @model_validator(mode="after")
    def _validate_routing_timeout_within_timeout(self) -> Self:
        """Reject an explicit routing slice larger than the whole-turn budget.

        ``timeout`` is the whole-turn reply deadline and routing shares
        one sub-budget of it, so an explicit ``routing_timeout`` above
        ``timeout`` can never be honored. When ``routing_timeout`` is
        left at its 10s default, per-turn allocation clamps routing to
        25% of the turn budget anyway, so small turn budgets stay valid.
        """
        if "routing_timeout" in self.model_fields_set and self.routing_timeout > self.timeout:
            raise ValueError(
                "routing_timeout must not exceed timeout "
                f"({self.routing_timeout:g}s > {self.timeout:g}s)"
            )
        return self

    @field_validator("decision_provider")
    @classmethod
    def _validate_decision_provider(cls, value: str) -> str:
        """Reject unknown providers; store the canonical lowercase form."""
        normalized = value.strip().lower()
        if normalized not in ("none", "jev"):
            raise ValueError("decision_provider must be one of: none, jev")
        return normalized

    @property
    def llm_enabled(self) -> bool:
        """Return whether an LLM provider is configured."""
        return self.llm_provider.strip().lower() not in ("", "none", "disabled", "off")

    @property
    def decision_enabled(self) -> bool:
        """Return whether a decision model is configured to route first."""
        return self.decision_provider.strip().lower() == "jev"


# --------------------------------------------------------------------------- #
# Unified Butler LLM resolution (Wave 4 item 3)
# --------------------------------------------------------------------------- #

_PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "custom": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
    "openrouter": "openrouter/auto",
    "google": "gemini-3.5-flash-lite",
    "gemini": "gemini-3.5-flash-lite",
    "ollama": "llama3.1",
    "local": "local-model",
    "echo": "echo",
    "inception": "mercury-3",
    "inceptionlabs": "mercury-3",
    "inception-labs": "mercury-3",
    "mercury": "mercury-3",
    "mercury3": "mercury-3",
    "mercury-3": "mercury-3",
    "pollinations": "openai-fast",
}

_PROVIDER_KEY_VARS: dict[str, tuple[str, ...]] = {
    "openai": ("OPENAI_API_KEY", "AGENCY_OPENAI_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY", "AGENCY_ANTHROPIC_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY", "AGENCY_OPENROUTER_API_KEY"),
    "google": ("GOOGLE_API_KEY", "GEMINI_API_KEY", "AGENCY_GOOGLE_API_KEY"),
    "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY", "AGENCY_GOOGLE_API_KEY"),
    "inception": ("INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY"),
    "inceptionlabs": ("INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY"),
    "inception-labs": ("INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY"),
    "mercury": ("INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY"),
    "mercury3": ("INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY"),
    "mercury-3": ("INCEPTION_API_KEY", "AGENCY_INCEPTION_API_KEY"),
}


@dataclass(frozen=True, slots=True)
class ButlerLLMResolved:
    """One resolved Butler LLM endpoint + key.

    ``source_var_name`` names the env var the key came from (or ``explicit``
    / ``None``); it is the ONLY credential-adjacent value suitable for logs —
    key material itself must never be logged.
    """

    provider: str
    model: str
    base_url: str
    api_key: str | None
    source_var_name: str | None

    def http_base(self) -> str:
        """Resolve the same API root for startup, direct calls and the server adapter."""
        native = {
            "google": "https://generativelanguage.googleapis.com/v1beta",
            "gemini": "https://generativelanguage.googleapis.com/v1beta",
            "anthropic": "https://api.anthropic.com/v1",
            "openrouter": "https://openrouter.ai/api/v1",
        }
        default = native.get(self.provider, "")
        if self.provider == "openai":
            default = "https://api.openai.com/v1"
        base = (self.base_url or default).rstrip("/")
        if self.provider in ("openai", "openrouter", "custom"):
            base = base.removesuffix("/chat/completions")
        elif self.provider == "anthropic":
            base = base.removesuffix("/messages")
        if self.provider in native:
            if base != default:
                raise ValueError("Unexpected provider endpoint")
        elif self.provider not in ("openai", "custom"):
            raise ValueError(
                "Unsupported provider endpoint; custom providers must set BUTLER_LLM_BASE_URL"
            )
        else:
            parts = urlsplit(base)
            if (
                parts.scheme not in ("https", "http")
                or not parts.hostname
                or parts.username is not None
                or parts.query
                or parts.fragment
            ):
                raise ValueError("Invalid chat endpoint")
        return base

    def http_request(
        self, prompt: str, limit: int
    ) -> tuple[str, dict[str, str], dict[str, object]]:
        base = self.http_base()
        key = self.api_key or ""
        if self.provider in ("google", "gemini"):
            return (
                f"{base}/models/{self.model}:generateContent",
                {"x-goog-api-key": key},
                {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": limit, "temperature": 0},
                },
            )
        payload: dict[str, object] = {
            "model": self.model or "gpt-4o-mini",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": limit,
            "temperature": 0,
        }
        if self.provider == "anthropic":
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            return f"{base}/messages", headers, payload
        return f"{base}/chat/completions", {"Authorization": f"Bearer {key}"}, payload


def _env_value(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    return value.strip() if isinstance(value, str) else ""


def resolve_butler_llm_config(
    config: ButlerConfig,
    env: Mapping[str, str] | None = None,
    *,
    explicit_api_key: str | None = None,
) -> ButlerLLMResolved:
    """Resolve the Butler LLM provider/model/base_url/key exactly once.

    Precedence for the key: explicit override > the ``api_key_env_var``
    pointer target > ``LLM_API_KEY`` > ``AGENCY_LLM_API_KEY`` >
    provider-specific vars. A pointer target that is PRESENT wins even when
    its value turns out wrong — failures surface at the startup probe,
    never as a silent fallback to another key. Used by BOTH the server
    routing adapter and the service HTTP dispatch so the two paths can
    never diverge on source.
    """
    mapping: Mapping[str, str] = os.environ if env is None else env
    provider = config.llm_provider.strip().lower() or "none"
    model = (
        config.llm_model.strip()
        or _env_value(mapping, "LLM_MODEL")
        or _env_value(mapping, "AGENCY_LLM_MODEL")
        or _PROVIDER_DEFAULT_MODELS.get(provider, "")
    )
    base_url = config.llm_base_url.strip()

    api_key: str | None = None
    source_var_name: str | None = None
    if explicit_api_key and explicit_api_key.strip():
        api_key = explicit_api_key.strip()
        source_var_name = "explicit"
    else:
        candidates: list[str] = []
        pointer = config.api_key_env_var.strip()
        if pointer:
            candidates.append(pointer)
        if base_url.rstrip("/") == "https://router.bynara.id/v1":
            # Never send another provider's credential to Nara if its key is absent.
            candidates = ["NARA_API_KEY"]
        else:
            candidates.extend(["LLM_API_KEY", "AGENCY_LLM_API_KEY"])
            candidates.extend(_PROVIDER_KEY_VARS.get(provider, ()))
        for name in candidates:
            value = _env_value(mapping, name)
            if value:
                api_key = value
                source_var_name = name
                break
    return ButlerLLMResolved(
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        source_var_name=source_var_name,
    )


__all__ = ["ButlerConfig", "ButlerLLMResolved", "resolve_butler_llm_config"]

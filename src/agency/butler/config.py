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

from pathlib import Path
from typing import Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ButlerConfig(BaseSettings):
    """Runtime configuration for the Butler service."""

    model_config = SettingsConfigDict(
        env_prefix="BUTLER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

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
            "Full OpenAI-compatible chat-completions endpoint for HTTP LLM routing "
            "(e.g. https://api.cent-ai.dev/v1/chat/completions). Empty = OpenAI default."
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


__all__ = ["ButlerConfig"]

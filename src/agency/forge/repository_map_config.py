"""Fail-closed configuration for the Forge repository-map extractor.

An enabled config requires an absolute, existing executable. The map is on by
default and an unusable executable fails closed without authorizing a process
launch. Errors are generic: configuration values (local paths in particular)
are never echoed back to callers.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from agency.forge.repository_map import MAX_GRAPH_BYTES

ENABLED_ENV = "FORGE_REPO_MAP_ENABLED"
EXECUTABLE_ENV = "FORGE_REPO_MAP_EXECUTABLE"
SCHEMA_VERSION_ENV = "FORGE_REPO_MAP_SCHEMA_VERSION"
MAX_GRAPH_BYTES_ENV = "FORGE_REPO_MAP_MAX_GRAPH_BYTES"
TIMEOUT_ENV = "FORGE_REPO_MAP_TIMEOUT_S"
MAX_WORKERS_ENV = "FORGE_REPO_MAP_MAX_WORKERS"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_INT_FIELDS = (
    (SCHEMA_VERSION_ENV, "schema_version"),
    (MAX_GRAPH_BYTES_ENV, "max_graph_bytes"),
    (TIMEOUT_ENV, "timeout_s"),
    (MAX_WORKERS_ENV, "max_workers"),
)


class RepositoryMapConfigError(ValueError):
    """The repository-map configuration is invalid or unusable."""


class RepositoryMapConfig(BaseModel):
    """Validated, immutable extractor settings. Enabled unless explicitly switched off."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    executable: str = ""
    schema_version: int = 1
    max_graph_bytes: int = MAX_GRAPH_BYTES
    timeout_s: int = 30
    max_workers: int = 1

    @field_validator("executable")
    @classmethod
    def _absolute_or_empty(cls, value: str) -> str:
        if value and not Path(value).is_absolute():
            raise ValueError("executable must be an absolute path")
        return value

    @field_validator("schema_version", "max_graph_bytes", "timeout_s", "max_workers")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be a positive integer")
        return value

    @model_validator(mode="after")
    def _enabled_needs_executable(self) -> RepositoryMapConfig:
        if not self.enabled:
            return self
        if not self.executable:
            raise ValueError("enabled repository map requires an executable")
        if not Path(self.executable).is_absolute():
            raise ValueError("executable must be an absolute path")
        if not Path(self.executable).is_file():
            raise ValueError("configured executable is unavailable")
        return self


def _as_int(raw: str, name: str) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise RepositoryMapConfigError(f"invalid {name}") from None


def load_config(env: Mapping[str, str] | None = None) -> RepositoryMapConfig:
    """Build a config from an explicit mapping, or ``os.environ`` when omitted.

    Unset/empty means enabled; explicit falsy values switch the map off. Any
    other (unknown) value fails closed as well, so a typo cannot enable an
    extractor.
    """
    source: Mapping[str, str] = os.environ if env is None else env
    raw_enabled = str(source.get(ENABLED_ENV, "")).strip().lower()
    enabled = raw_enabled in _TRUE_VALUES or raw_enabled == ""
    executable = str(source.get(EXECUTABLE_ENV, ""))
    if enabled and not executable:
        discovered = shutil.which("graphify") or ""
        if Path(discovered).is_absolute():
            executable = discovered
    fields: dict[str, Any] = {"enabled": enabled, "executable": executable}
    for env_name, field_name in _INT_FIELDS:
        raw = source.get(env_name)
        if raw not in (None, ""):
            fields[field_name] = _as_int(raw, field_name)
    try:
        return RepositoryMapConfig(**fields)
    except ValidationError as exc:
        # Pydantic includes the offending input value in its message; report
        # only the sanitized reason so local paths never leave this boundary.
        reasons = dict.fromkeys(str(item["msg"]) for item in exc.errors())
        raise RepositoryMapConfigError("; ".join(reasons)) from None


__all__ = [
    "RepositoryMapConfig",
    "RepositoryMapConfigError",
    "load_config",
]

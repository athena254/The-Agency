"""Bounded, fail-closed adapter manifest for ``.factory/adapter.yaml``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field

ADAPTER_VERSION = 1
MAX_PROTECTED_PATHS = 20
MAX_SKILL_PROFILES = 20
MAX_STRING_CHARS = 200
_ADAPTER_RELATIVE_PATH = Path(".factory") / "adapter.yaml"
_ALLOWED_FIELDS = frozenset(
    {
        "version",
        "build_command",
        "test_command",
        "lint_command",
        "protected_paths",
        "skill_profile",
    }
)
_SECRET_KEY_MARKERS = ("token", "password", "api_key", "secret")
_SECRET_VALUE_MARKERS = ("sk-", "AKIA")
_COMMAND_FIELDS = ("build_command", "test_command", "lint_command")

BoundedString = Annotated[str, Field(min_length=1, max_length=MAX_STRING_CHARS)]


class AdapterManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=ADAPTER_VERSION, ge=ADAPTER_VERSION, le=ADAPTER_VERSION)
    build_command: BoundedString | None = None
    test_command: BoundedString | None = None
    lint_command: BoundedString | None = None
    protected_paths: list[BoundedString] = Field(
        default_factory=list, max_length=MAX_PROTECTED_PATHS
    )
    skill_profile: list[BoundedString] = Field(default_factory=list, max_length=MAX_SKILL_PROFILES)


def _check_string(value: object, field: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{field}: must be a string")  # noqa: TRY004
    if not value.strip():
        raise ValueError(f"{field}: must be a non-empty string")
    if len(value) > MAX_STRING_CHARS:
        raise ValueError(f"{field}: exceeds {MAX_STRING_CHARS} characters")
    if any(marker in value for marker in _SECRET_VALUE_MARKERS):
        raise ValueError(f"{field}: must not contain secret-like values")


def _check_list(value: object, field: str, cap: int) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{field}: must be a list of strings")  # noqa: TRY004
    if len(value) > cap:
        raise ValueError(f"{field}: exceeds {cap} entries")
    for index, item in enumerate(value):
        _check_string(item, f"{field}[{index}]")


def validate_adapter(data: Mapping[str, Any]) -> AdapterManifest:
    if not isinstance(data, Mapping):
        raise ValueError("adapter manifest must be a mapping of field names to values")  # noqa: TRY004
    for key in data:
        if not isinstance(key, str):
            raise ValueError(f"{key}: adapter field names must be strings")  # noqa: TRY004
        if any(marker in key.lower() for marker in _SECRET_KEY_MARKERS):
            raise ValueError(f"{key}: secret-looking keys are not allowed in an adapter manifest")
        if key not in _ALLOWED_FIELDS:
            raise ValueError(f"unknown adapter field: {key}")

    result: dict[str, Any] = {"version": ADAPTER_VERSION}
    if "version" in data:
        version = data["version"]
        if type(version) is not int or version != ADAPTER_VERSION:
            raise ValueError(f"version: must be {ADAPTER_VERSION}")
        result["version"] = version
    for field in _COMMAND_FIELDS:
        if field in data:
            value = data[field]
            if value is not None:
                _check_string(value, field)
            result[field] = value
    for field, cap in (
        ("protected_paths", MAX_PROTECTED_PATHS),
        ("skill_profile", MAX_SKILL_PROFILES),
    ):
        if field in data:
            _check_list(data[field], field, cap)
            result[field] = data[field]
    return AdapterManifest(**result)


def load_adapter(repo: Path) -> AdapterManifest:
    path = Path(repo).resolve() / _ADAPTER_RELATIVE_PATH
    if not path.is_file():
        raise FileNotFoundError(f"adapter manifest not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"malformed adapter YAML in {path}: {exc}") from exc
    if raw is None:
        raw = {}
    return validate_adapter(raw)


def write_adapter(repo: Path, manifest: AdapterManifest, *, overwrite: bool = False) -> Path:
    validated = validate_adapter(manifest.model_dump())
    path = Path(repo).resolve() / _ADAPTER_RELATIVE_PATH
    if path.exists() and not overwrite:
        raise FileExistsError(f"adapter manifest already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(validated.model_dump(), sort_keys=True), encoding="utf-8")
    return path

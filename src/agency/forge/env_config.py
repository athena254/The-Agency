"""Load a supplied .env into the Forge process without leaking its values."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

# Provider-auth keys the striker CLI itself may legitimately need in its
# environment. These win over the denylist below; everything else matching
# the denylist is release/parent credential material and never reaches a
# worker child process.
_PROVIDER_ALLOWLIST_EXACT = frozenset(
    {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "TOGETHER_API_KEY",
        "FIREWORKS_API_KEY",
        "OPENROUTER_API_KEY",
        "XAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "MISTRAL_API_KEY",
        "COHERE_API_KEY",
    }
)
_PROVIDER_ALLOWLIST_PREFIXES = ("OPENAI_", "ANTHROPIC_", "AGENCY_FORGE_LLM_")


def discover_env_file(root: str | Path, *, name: str = ".env") -> Path | None:
    """Return the repo-local ``.env`` at ``root`` when it exists.

    Only the repository root is inspected: parent directories and nested paths
    are never searched, so a worker cannot silently pick up an unrelated secret
    file. Callers load the result with :func:`load_env_file` (whose default
    ``overwrite=False`` keeps explicit environment variables authoritative).
    """
    candidate = Path(root) / name
    return candidate if candidate.is_file() else None


def parse_env_file(path: str | Path) -> dict[str, str]:
    """Parse KEY=VALUE lines into a dict without mutating ``os.environ``."""
    env_file = Path(path)
    if not env_file.is_file():
        return {}
    parsed: dict[str, str] = {}
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        name = key.strip()
        if not name:
            continue
        cleaned = value.strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
            cleaned = cleaned[1:-1]
        parsed[name] = cleaned
    return parsed


def load_env_file(path: str | Path, *, overwrite: bool = False) -> tuple[str, ...]:
    """Parse KEY=VALUE lines and set missing environment variables.

    Returns only the key names; values are never logged or returned.
    """
    loaded: list[str] = []
    for name, cleaned in parse_env_file(path).items():
        if not overwrite and name in os.environ:
            continue
        os.environ[name] = cleaned
        loaded.append(name)
    return tuple(loaded)


def _is_provider_allowlisted(name: str) -> bool:
    upper = name.upper()
    return upper in _PROVIDER_ALLOWLIST_EXACT or upper.startswith(_PROVIDER_ALLOWLIST_PREFIXES)


def _is_denylisted(name: str) -> bool:
    upper = name.upper()
    return "TOKEN" in upper or "SECRET" in upper or upper.startswith(("AWS_", "GH_", "GITHUB_"))


def scrubbed_child_env(
    base_env: Mapping[str, str], extra_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Build the environment for a worker child process.

    ``base_env`` (the parent process environment) wins over ``extra_env``
    (parsed repo ``.env`` values), matching :func:`load_env_file`'s
    explicit-environment-wins rule. Denylisted credential names
    (``*TOKEN*``, ``*SECRET*``, ``AWS_*``, ``GH_*``, ``GITHUB_*``) are
    removed unless they are provider-auth keys the runner CLI itself needs
    (allowlist above, e.g. ``OPENAI_API_KEY`` / ``AGENCY_FORGE_LLM_*``).
    Neither input mapping is mutated.
    """
    merged: dict[str, str] = {}
    if extra_env:
        merged.update(extra_env)
    merged.update(base_env)
    return {
        name: value
        for name, value in merged.items()
        if _is_provider_allowlisted(name) or not _is_denylisted(name)
    }

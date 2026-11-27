"""Two-family live critic construction for risky Forge work.

A second critic is a hard requirement: a single model, or the same model named
twice, is not a quorum. This module is the only place that reads critic-family
configuration; it never logs credentials and never performs a review itself.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from agency.forge.quorum import CriticAdapter
from agency.llm.adapter import LLMAdapter
from agency.llm.config import LLMConfig, ProviderKind, load_named_provider

CRITIC_FAMILIES_ENV = "AGENCY_CRITIC_FAMILIES"
MAX_CRITICS = 4
MAX_PROMPT_CHARS = 20_000
SECOND_CRITIC_UNAVAILABLE = "second_critic_unavailable"

_VERDICT_RE = re.compile(r"\b(APPROVE|REJECT|UNCERTAIN)\b")


class CriticUnavailableError(RuntimeError):
    """Fail-closed signal: fewer than two distinct live families are usable."""

    def __init__(self, reason: str = SECOND_CRITIC_UNAVAILABLE, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail[:200]


@dataclass(frozen=True)
class LiveCriticSpec:
    """One resolved critic family; secrets stay inside the frozen LLMConfig."""

    preset: str
    family: str
    config: LLMConfig


def _usable(config: LLMConfig) -> bool:
    if config.provider is ProviderKind.ECHO:
        return False
    if config.provider in (ProviderKind.OLLAMA, ProviderKind.LOCAL):
        return True
    return config.api_key is not None


def resolve_critic_specs(
    presets: Sequence[str],
    *,
    loader: Callable[[str], LLMConfig] | None = None,
) -> tuple[LiveCriticSpec, ...]:
    """Resolve distinct, usable critic families. Fail closed on duplicates."""
    names = [str(p).strip().lower() for p in presets if str(p).strip()]
    if len(names) < 2:
        raise CriticUnavailableError(detail="at least two critic families are required")
    load = loader or (lambda name: load_named_provider(name, load_dotenv=False))
    specs: list[LiveCriticSpec] = []
    families: set[str] = set()
    for name in names[:MAX_CRITICS]:
        try:
            config = load(name)
        except (ValueError, OSError) as exc:
            raise CriticUnavailableError(detail=f"cannot load {name}: {exc}") from exc
        if not _usable(config):
            continue
        family = f"{config.provider.value}:{config.model}"
        if family in families:
            continue  # same model twice is never a second family
        families.add(family)
        specs.append(LiveCriticSpec(preset=name, family=family, config=config))
    if len(specs) < 2:
        raise CriticUnavailableError(detail="fewer than two distinct usable families")
    return tuple(specs)


def configured_critic_families() -> tuple[str, ...]:
    """Read the configured preset names without echoing any configuration."""
    raw = os.environ.get(CRITIC_FAMILIES_ENV, "")
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def critic_prompt(diff: str) -> str:
    bounded = diff[:MAX_PROMPT_CHARS]
    return (
        "You are an independent code reviewer. Review the diff below and reply "
        "with exactly one verdict token: APPROVE, REJECT or UNCERTAIN, followed "
        "by one short reason. Do not approve without evidence.\n\nDIFF:\n" + bounded
    )


def verdict_from_text(text: str) -> str:
    match = _VERDICT_RE.search(text[:1000])
    return match.group(1) if match else "UNCERTAIN"


def _default_generate(config: LLMConfig, prompt: str) -> str:
    async def _run() -> str:
        return await LLMAdapter(config=config).generate(prompt)

    try:
        return asyncio.run(_run())
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_run())
        finally:
            loop.close()


def build_live_critics(
    presets: Sequence[str] | None = None,
    *,
    loader: Callable[[str], LLMConfig] | None = None,
    generate: Callable[[LLMConfig, str], str] | None = None,
) -> tuple[CriticAdapter, ...]:
    """Build bounded CriticAdapters, or fail closed with a named reason."""
    names = tuple(presets) if presets is not None else configured_critic_families()
    specs = resolve_critic_specs(names, loader=loader)
    call = generate or _default_generate
    critics: list[CriticAdapter] = []
    for spec in specs:

        def review(diff: str, *, _spec: LiveCriticSpec = spec) -> str:
            return verdict_from_text(call(_spec.config, critic_prompt(diff)))

        critics.append(
            CriticAdapter(
                critic_id=f"live:{spec.preset}",
                model_family=spec.family,
                review=review,
            )
        )
    return tuple(critics)


__all__ = [
    "CRITIC_FAMILIES_ENV",
    "SECOND_CRITIC_UNAVAILABLE",
    "CriticUnavailableError",
    "LiveCriticSpec",
    "build_live_critics",
    "configured_critic_families",
    "critic_prompt",
    "resolve_critic_specs",
    "verdict_from_text",
]

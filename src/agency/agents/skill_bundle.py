"""Bounded dynamic skill loading from the capability layer for agents.

The capability layer projects published skill *metadata* into contracts; it
never imports or executes a skill's implementation. This module renders a
small, deterministic text bundle that an agent can read at prompt-build time.
Invalid, unpublished or oversized records are skipped with a visible note,
never executed and never allowed to grow the prompt without bound.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from agency.capability.adapters import SkillCapabilityAdapter
from agency.capability.contract import (
    CapabilityError,
    CapabilityType,
)

MAX_DYNAMIC_SKILLS = 12
MAX_BUNDLE_CHARS = 2400
MAX_FIELD_CHARS = 300
PUBLISHED = "PUBLISHED"


@dataclass(frozen=True)
class DynamicSkill:
    """A published skill record reduced to prompt-safe metadata."""

    skill_id: str
    version: str
    name: str
    description: str
    implementation_ref: str


def _bounded(value: object, field: str) -> str:
    text = str(value or "").strip().replace("\n", " ")
    if not text:
        raise ValueError(f"empty skill field: {field}")
    return text[:MAX_FIELD_CHARS]


def load_dynamic_skills(
    refs: Sequence[tuple[str, str]],
    *,
    registry: object | None = None,
    adapter: Any | None = None,
) -> tuple[DynamicSkill, ...]:
    """Load published skill metadata for the given (id, version) refs."""
    pairs = tuple((str(a), str(b)) for a, b in refs[:MAX_DYNAMIC_SKILLS])
    if not pairs:
        return ()
    if adapter is None:
        if registry is None:
            return ()
        adapter = SkillCapabilityAdapter(
            registry, list_ids=lambda: [skill_id for skill_id, _ in pairs]
        )
    loaded: list[DynamicSkill] = []
    for skill_id, version in pairs:
        try:
            contract = adapter.get(skill_id, version)
            if contract.ref.capability_type is not CapabilityType.SKILL:
                continue
            if str(contract.native_state) != PUBLISHED:
                continue
            loaded.append(
                DynamicSkill(
                    skill_id=_bounded(contract.ref.capability_id, "skill_id"),
                    version=_bounded(contract.ref.version, "version"),
                    name=_bounded(contract.name, "name"),
                    description=_bounded(contract.description, "description"),
                    implementation_ref=_bounded(
                        contract.implementation_ref or "documentation-only",
                        "implementation",
                    ),
                )
            )
        except (CapabilityError, ValueError, TypeError, AttributeError):
            continue
    return tuple(loaded)


def render_dynamic_skills(skills: Sequence[DynamicSkill]) -> str:
    """Render a bounded prompt block. Empty input yields an empty string."""
    if not skills:
        return ""
    lines = ["DYNAMIC SKILLS (capability layer, metadata only):"]
    for skill in skills[:MAX_DYNAMIC_SKILLS]:
        lines.append(
            f"- {skill.skill_id}@{skill.version}: {skill.name} — "
            f"{skill.description} [implementation: {skill.implementation_ref}]"
        )
    return "\n".join(lines)[:MAX_BUNDLE_CHARS]


def dynamic_skill_prompt(
    refs: Sequence[tuple[str, str]],
    *,
    registry: object | None = None,
    adapter: Any | None = None,
) -> str:
    """One call for agents: load and render, or return empty string."""
    return render_dynamic_skills(load_dynamic_skills(refs, registry=registry, adapter=adapter))


__all__ = [
    "MAX_BUNDLE_CHARS",
    "MAX_DYNAMIC_SKILLS",
    "PUBLISHED",
    "DynamicSkill",
    "dynamic_skill_prompt",
    "load_dynamic_skills",
    "render_dynamic_skills",
]

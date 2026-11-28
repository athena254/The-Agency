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

MAX_SCAN_REFS = 200
MAX_DYNAMIC_SKILLS = 12
MAX_DETAIL_SKILLS = 3
MAX_BUNDLE_CHARS = 2400
MAX_FIELD_CHARS = 300
PUBLISHED = "PUBLISHED"
_STOPWORDS = frozenset(
    {"the", "a", "an", "and", "or", "to", "of", "in", "for", "with", "on", "please"}
)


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
    pairs = tuple((str(a), str(b)) for a, b in refs[:MAX_SCAN_REFS])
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


def _tokens(task: str) -> tuple[str, ...]:
    return tuple(
        word
        for word in task.casefold().replace("_", " ").split()
        if len(word) >= 3 and word not in _STOPWORDS
    )


def score_for(task: str, skill: DynamicSkill) -> int:
    haystack = f"{skill.skill_id} {skill.name} {skill.description}".casefold()
    return sum(1 for token in _tokens(task) if token in haystack)


def rank_skills(task: str, skills: Sequence[DynamicSkill]) -> tuple[DynamicSkill, ...]:
    """Rank by task-word overlap in name, description and id; deterministic ties."""
    if not _tokens(task):
        return tuple(skills)
    return tuple(sorted(skills, key=lambda s: (-score_for(task, s), s.skill_id, s.version)))


def select_relevant_skills(
    task: str, skills: Sequence[DynamicSkill], *, limit: int = MAX_DETAIL_SKILLS
) -> tuple[DynamicSkill, ...]:
    """Return the strongest matches only; no match means no disclosure."""
    if limit < 1:
        raise ValueError("limit must be positive")
    return tuple(s for s in rank_skills(task, skills)[:limit] if score_for(task, s) > 0)


def render_progressive_skills(
    task: str,
    skills: Sequence[DynamicSkill],
    *,
    catalog_limit: int = MAX_DYNAMIC_SKILLS,
    detail_limit: int = MAX_DETAIL_SKILLS,
) -> str:
    """Catalog first, then details for the strongest few matches."""
    ranked = rank_skills(task, skills)
    relevant = [skill for skill in ranked if score_for(task, skill) > 0]
    if not relevant:
        return ""
    catalog = relevant[: min(catalog_limit, MAX_DYNAMIC_SKILLS)]
    details = relevant[: min(detail_limit, MAX_DETAIL_SKILLS)]
    lines = ["RELEVANT SKILLS (capability layer, metadata only):"]
    lines.extend(f"- {s.skill_id}@{s.version}: {s.name}" for s in catalog)
    lines.append("DETAIL:")
    lines.extend(
        f"- {s.skill_id}: {s.description} [implementation: {s.implementation_ref}]" for s in details
    )
    return "\n".join(lines)[:MAX_BUNDLE_CHARS]


def dynamic_skill_prompt(
    refs: Sequence[tuple[str, str]],
    *,
    registry: object | None = None,
    adapter: Any | None = None,
    task: str = "",
    catalog_limit: int = MAX_DYNAMIC_SKILLS,
    detail_limit: int = MAX_DETAIL_SKILLS,
) -> str:
    """One call for agents: load, rank and render within a fixed budget."""
    skills = load_dynamic_skills(refs, registry=registry, adapter=adapter)
    if not skills:
        return ""
    if task.strip():
        return render_progressive_skills(
            task, skills, catalog_limit=catalog_limit, detail_limit=detail_limit
        )
    return render_dynamic_skills(skills[:catalog_limit])


__all__ = [
    "MAX_BUNDLE_CHARS",
    "MAX_DETAIL_SKILLS",
    "MAX_DYNAMIC_SKILLS",
    "MAX_SCAN_REFS",
    "PUBLISHED",
    "DynamicSkill",
    "dynamic_skill_prompt",
    "load_dynamic_skills",
    "rank_skills",
    "render_dynamic_skills",
    "render_progressive_skills",
    "score_for",
    "select_relevant_skills",
]

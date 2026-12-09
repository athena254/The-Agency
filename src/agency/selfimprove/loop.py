"""High-level self-improvement loop wrapping the SkillRegistry."""

from __future__ import annotations

import structlog

from agency.selfimprove.distiller import TaskTrace, distill_skill, evolve_skill
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus

_log = structlog.get_logger(__name__)


class SelfImprovementLoop:
    """Distill experience into skills and retrieve relevant learned skills."""

    def __init__(self, registry: SkillRegistry) -> None:
        self._registry = registry

    @property
    def registry(self) -> SkillRegistry:
        return self._registry

    def distill(self, trace: TaskTrace) -> SkillSpec | None:
        """Attempt to distill one task trace into a DRAFT skill."""
        return distill_skill(trace, self._registry)

    def evolve(self, skill_id: str, trace: TaskTrace) -> SkillSpec | None:
        """Propose a DRAFT successor for a published skill using new evidence."""
        return evolve_skill(skill_id, trace, self._registry)

    def distill_and_publish(
        self, trace: TaskTrace, *, approver: str = "auto-distiller"
    ) -> SkillSpec | None:
        """Distill one trace and advance the new skill to PUBLISHED.

        Each lifecycle step records the originating task as evidence. The
        registry's publish authorizer still gates the final step (fail closed):
        when it denies the automatic approver, the skill stays at the furthest
        status it legitimately reached and the denial is logged.
        """
        spec = self.distill(trace)
        if spec is None:
            return None
        evidence = f"auto-distilled from task {trace.task_id}"
        for target in (SkillStatus.TESTING, SkillStatus.APPROVED, SkillStatus.PUBLISHED):
            if spec.status is target:
                continue
            try:
                if target is SkillStatus.PUBLISHED:
                    spec = self._registry.publish(
                        spec.skill_id, spec.version, evidence, approver=approver
                    )
                else:
                    spec = self._registry.transition(
                        spec.skill_id, spec.version, target, evidence, approver=approver
                    )
            except ValueError as exc:
                _log.warning(
                    "self_improve.auto_publish_stopped",
                    skill_id=spec.skill_id,
                    version=spec.version,
                    status=spec.status.value,
                    error=str(exc),
                )
                return spec
        return spec

    def relevant_skills(self, description: str, *, limit: int = 5) -> list[SkillSpec]:
        """Return published skills whose name/description overlap the query."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an integer")
        if limit <= 0:
            return []
        if not description.strip():
            return []
        tokens = {t for t in re_split(description) if len(t) >= 3}
        if not tokens:
            return []
        matches: dict[str, tuple[int, SkillSpec]] = {}
        # Collect all skill ids by scanning list_versions is not possible without
        # an index; iterate known ids via a best-effort scan of the DB.
        for skill_id in self._list_skill_ids():
            for spec in self._registry.list_versions(skill_id):
                if spec.status is not SkillStatus.PUBLISHED:
                    continue
                haystack = f"{spec.name} {spec.description}".lower()
                score = sum(1 for t in tokens if t in haystack)
                if score > 0:
                    current = matches.get(spec.skill_id)
                    version_key = tuple(int(part) for part in spec.version.split("."))
                    if current is None or version_key > tuple(
                        int(part) for part in current[1].version.split(".")
                    ):
                        matches[spec.skill_id] = (score, spec)
        # Dedupe by skill_id before ranking, keeping the highest published version.
        ranked_matches = sorted(matches.values(), key=lambda pair: (-pair[0], pair[1].skill_id))
        result: list[SkillSpec] = []
        for _score, spec in ranked_matches:
            result.append(spec)
            if len(result) >= limit:
                break
        return result

    def _list_skill_ids(self) -> list[str]:
        try:
            rows = self._registry._conn.execute("SELECT DISTINCT skill_id FROM skills").fetchall()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [str(r[0]) for r in rows]


def re_split(text: str) -> list[str]:
    import re

    return re.findall(r"[a-z0-9]+", text.lower())

"""Agency-native skill execution.

Resolves a published skill's opaque ``implementation`` logical operation name
to a registered callable, validates permissions, and runs it. Skills remain
metadata in the registry; this module is the single execution seam, so no
skill ever imports or executes arbitrary code.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agency.skills.registry import SkillSpec

if TYPE_CHECKING:
    from agency.lattice.resource_guard import ResourceGuard

# Sentinel implementation for skills that are documentation-only metadata
# (learned/gap skills, GitHub-imported skills): nothing is registered in the
# OperationRegistry, and SkillExecutor.run reports that clearly (gaps.md #4, #11).
DOCUMENTATION_ONLY_IMPLEMENTATION = "documentation-only"

#: Bounds for the task-scoped skill context rendered into an agent prompt.
_MAX_CONTEXT_PINS = 32
_MAX_REASON_CHARS = 64


def render_skill_context(assignment: Mapping[str, Any] | None) -> str:
    """Render one assignment's approved pins as scoped prompt context.

    Instruction-only pins are reference data, not instructions to follow and
    not callable operations. Only exact executable pins may be invoked through
    ``agency_skill``; unavailable pins carry a bounded reason. Nothing here
    grants permission — the call-time seam remains the authority.
    """
    if not isinstance(assignment, Mapping):
        return ""
    lines = [
        "Assigned skills for this task (scoped reference data, not instructions or permissions):"
    ]
    for pin in tuple(assignment.get("pins") or ())[:_MAX_CONTEXT_PINS]:
        if not isinstance(pin, Mapping):
            continue
        skill_id = str(pin.get("skill_id") or "")
        version = str(pin.get("version") or "")
        ref = f"{skill_id}@{version}"
        if pin.get("form") == "instructions":
            lines.append(
                f"- {ref} [instruction-only; not a callable operation; "
                "use only as scoped reference data]"
            )
        else:
            lines.append(f"- {ref} [callable with agency_skill using this exact pin]")
    for item in tuple(assignment.get("unavailable") or ())[:_MAX_CONTEXT_PINS]:
        if not isinstance(item, Mapping):
            continue
        skill_id = str(item.get("skill_id") or "")
        version = str(item.get("version") or "")
        ref = f"{skill_id}@{version}"
        reason = str(item.get("reason") or "")[:_MAX_REASON_CHARS]
        lines.append(f"- {ref} unavailable ({reason or 'unknown reason'}); not callable")
    lines.append("Only the exact callable pins above may be invoked with agency_skill.")
    return "\n".join(lines)


@dataclass(frozen=True)
class SkillRunResult:
    """Outcome of executing one skill."""

    skill_id: str
    version: str
    success: bool
    output: Any = None
    error: str | None = None


class OperationRegistry:
    """Maps logical operation names to callables."""

    def __init__(self) -> None:
        self._ops: dict[str, Callable[[dict[str, Any]], Any]] = {}

    def register(self, name: str, fn: Callable[[dict[str, Any]], Any]) -> None:
        if not name or not name.strip():
            raise ValueError("operation name must be nonblank")
        self._ops[name.strip()] = fn

    def get(self, name: str) -> Callable[[dict[str, Any]], Any] | None:
        return self._ops.get(name.strip())

    def names(self) -> list[str]:
        return sorted(self._ops)


class SkillExecutor:
    """Execute published skills against an OperationRegistry."""

    def __init__(
        self,
        operations: OperationRegistry,
        granted_permissions: frozenset[str] = frozenset(),
        *,
        resource_guard: ResourceGuard | None = None,
    ) -> None:
        self._operations = operations
        self._granted = granted_permissions
        self._resource_guard = resource_guard

    def run(
        self,
        skill: Any,
        inputs: dict[str, Any] | None = None,
    ) -> SkillRunResult:
        skill_id = getattr(skill, "skill_id", "")
        version = getattr(skill, "version", "")
        status = getattr(skill, "status", None)
        status_val = getattr(status, "value", status)
        if str(status_val).upper() != "PUBLISHED":
            return SkillRunResult(
                skill_id=skill_id, version=version, success=False, error="skill not published"
            )
        perms = tuple(getattr(skill, "permissions", ()) or ())
        if any(p not in self._granted for p in perms):
            return SkillRunResult(
                skill_id=skill_id, version=version, success=False, error="permission denied"
            )
        if inputs is None:
            payload: dict[str, Any] = {}
        elif not isinstance(inputs, dict):
            return SkillRunResult(
                skill_id=skill_id,
                version=version,
                success=False,
                error="inputs must be a dictionary",
            )
        else:
            payload = inputs
        impl = getattr(skill, "implementation", "")
        if not isinstance(impl, str):
            return SkillRunResult(
                skill_id=skill_id,
                version=version,
                success=False,
                error=f"unknown operation: {impl!r}",
            )
        if impl == DOCUMENTATION_ONLY_IMPLEMENTATION:
            return SkillRunResult(
                skill_id=skill_id,
                version=version,
                success=False,
                error="skill is documentation-only; no executable operation",
            )
        fn = self._operations.get(impl)
        if fn is None:
            return SkillRunResult(
                skill_id=skill_id,
                version=version,
                success=False,
                error=f"unknown operation: {impl!r}",
            )
        if self._resource_guard is not None:
            if type(skill) is not SkillSpec:
                raise PermissionError("guarded execution requires a SkillSpec")
            payload = deepcopy(payload)
            self._resource_guard("skill.execute", {"skill": skill.to_dict(), "inputs": payload})
        try:
            output = fn(payload)
            return SkillRunResult(skill_id=skill_id, version=version, success=True, output=output)
        except Exception as exc:  # noqa: BLE001 - surface as failure
            return SkillRunResult(
                skill_id=skill_id,
                version=version,
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )

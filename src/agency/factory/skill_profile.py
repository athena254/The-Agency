"""Versioned, owner-approved skill profiles for governed agent issuance.

Purpose-relevance search is advisory only. The authoritative contract is an
:class:`AgentSkillProfile`: exact skill IDs and versions, pinned digests,
required/optional entries, instructions-vs-executable form, eligible roles,
approval and provenance. Pins are resolved through the existing
:class:`~agency.capability.resolver.CapabilityResolver` at approval/activation
and checked again at every skill call.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from agency.capability.contract import (
    CapabilityError,
    CapabilityRef,
    CapabilityType,
    canonical_sha256,
)
from agency.capability.resolver import CapabilityResolver, ResolverError
from agency.kernel.identity import Agent, Role, parse_role

MAX_PINS = 32
MAX_EVENTS = 512
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_FORMS = frozenset({"instructions", "executable"})
_PROFILE_STATUSES = frozenset({"DRAFT", "APPROVED", "ACTIVE", "RETIRED"})
_RETIRED_STATES = frozenset({"DEPRECATED", "RETIRED"})


class ProfileError(CapabilityError):
    pass


class ProfileResolutionError(ProfileError):
    """A required pin (or the profile itself) failed a governed check."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _nonblank(value: object, label: str, maximum: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"invalid {label}: {value!r}")
    return value.strip()


def _roles(value: Iterable[Any]) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError("eligible_roles must be a sequence of canonical roles")
    out: list[str] = []
    for item in value:
        role = parse_role(item).value
        if role not in out:
            out.append(role)
    return tuple(out)


@dataclass(frozen=True)
class SkillPin:
    """One exact, approved skill reference in an agent profile."""

    skill_id: str
    version: str
    digest: str | None = None
    required: bool = True
    form: str = "instructions"
    eligible_roles: tuple[str, ...] = ()
    min_scope: str = ""

    def __post_init__(self) -> None:
        _nonblank(self.skill_id, "skill_id")
        if _ID_RE.fullmatch(self.skill_id) is None:
            raise ValueError(f"invalid skill_id: {self.skill_id!r}")
        if not isinstance(self.version, str) or _VERSION_RE.fullmatch(self.version) is None:
            raise ValueError(f"invalid version: {self.version!r}")
        if self.digest is not None and (
            not isinstance(self.digest, str) or _DIGEST_RE.fullmatch(self.digest) is None
        ):
            raise ValueError(f"invalid digest: {self.digest!r}")
        if type(self.required) is not bool:
            raise ValueError("required must be a bool")
        if self.form not in _FORMS:
            raise ValueError(f"invalid skill form: {self.form!r}")
        object.__setattr__(self, "eligible_roles", _roles(self.eligible_roles))
        if not isinstance(self.min_scope, str) or len(self.min_scope) > 256:
            raise ValueError("min_scope must be a bounded string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "version": self.version,
            "digest": self.digest,
            "required": self.required,
            "form": self.form,
            "eligible_roles": list(self.eligible_roles),
            "min_scope": self.min_scope,
        }


@dataclass(frozen=True)
class AgentSkillProfile:
    """Versioned owner-approved contract for one role's skill set."""

    profile_id: str
    version: str
    role: Role
    specialty: str = ""
    pins: tuple[SkillPin, ...] = ()
    approver: str = ""
    status: str = "DRAFT"
    provenance: str = ""
    owner_id: str = ""
    creator: str = ""
    base_prompt_refs: tuple[tuple[str, str], ...] = ()
    instruction_body: str = ""

    def __post_init__(self) -> None:
        _nonblank(self.profile_id, "profile_id")
        if _ID_RE.fullmatch(self.profile_id) is None:
            raise ValueError(f"invalid profile_id: {self.profile_id!r}")
        if not isinstance(self.version, str) or _VERSION_RE.fullmatch(self.version) is None:
            raise ValueError(f"invalid version: {self.version!r}")
        object.__setattr__(self, "role", parse_role(self.role))
        if not isinstance(self.specialty, str) or len(self.specialty) > 128:
            raise ValueError("specialty must be a bounded string")
        pins = tuple(self.pins)
        if len(pins) > MAX_PINS:
            raise ValueError(f"too many pins: {len(pins)} > {MAX_PINS}")
        if any(not isinstance(pin, SkillPin) for pin in pins):
            raise ValueError("pins must contain SkillPin entries")
        object.__setattr__(self, "pins", pins)
        if self.status not in _PROFILE_STATUSES:
            raise ValueError(f"invalid profile status: {self.status!r}")
        refs: list[tuple[str, str]] = []
        for ref in self.base_prompt_refs:
            if not isinstance(ref, (list, tuple)) or len(ref) != 2:
                raise ValueError("base_prompt_refs must be (prompt_id, version) pairs")
            refs.append((_nonblank(ref[0], "prompt_id"), _nonblank(ref[1], "version")))
        object.__setattr__(self, "base_prompt_refs", tuple(refs))

    @property
    def ref(self) -> str:
        return f"{self.profile_id}@{self.version}"

    def digest(self) -> str:
        return canonical_sha256(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "version": self.version,
            "role": self.role.value,
            "specialty": self.specialty,
            "pins": [pin.to_dict() for pin in self.pins],
            "approver": self.approver,
            "status": self.status,
            "provenance": self.provenance,
            "owner_id": self.owner_id,
            "creator": self.creator,
            "base_prompt_refs": [list(ref) for ref in self.base_prompt_refs],
            "instruction_body": self.instruction_body,
        }


@dataclass(frozen=True)
class ResolvedSkillPin:
    """A pin after governed resolution, ready to persist on a blueprint."""

    skill_id: str
    version: str
    digest: str
    required: bool
    form: str
    eligible_roles: tuple[str, ...]
    min_scope: str = ""
    permissions: tuple[str, ...] = ()
    native_status: str = ""
    available: bool = True
    unavailable_reason: str = ""
    graph_digest: str = ""
    profile_ref: str = ""
    approver: str = ""
    provenance: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "version": self.version,
            "digest": self.digest,
            "required": self.required,
            "form": self.form,
            "eligible_roles": list(self.eligible_roles),
            "min_scope": self.min_scope,
            "permissions": list(self.permissions),
            "native_status": self.native_status,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "graph_digest": self.graph_digest,
            "profile_ref": self.profile_ref,
            "approver": self.approver,
            "provenance": self.provenance,
            "approved": True,
        }


@dataclass(frozen=True)
class ProfileResolution:
    profile_id: str
    version: str
    role: str
    profile_digest: str
    pins: tuple[ResolvedSkillPin, ...]
    suggestions: tuple[tuple[str, str], ...] = ()
    ignored_suggestions: tuple[tuple[str, str], ...] = ()

    @property
    def ref(self) -> str:
        return f"{self.profile_id}@{self.version}"

    @property
    def attached_skills(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (pin.skill_id, pin.version) for pin in self.pins if pin.available
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "version": self.version,
            "role": self.role,
            "profile_digest": self.profile_digest,
            "pins": [pin.to_dict() for pin in self.pins],
            "suggestions": [list(item) for item in self.suggestions],
            "ignored_suggestions": [list(item) for item in self.ignored_suggestions],
        }


def _classify_resolution_error(exc: Exception) -> str:
    text = str(exc)
    if "digest mismatch" in text.lower():
        return "digest_mismatch"
    if "RETIRED" in text or "DEPRECATED" in text:
        return "skill_retired"
    if "not eligible" in text:
        return "lifecycle_not_eligible"
    if "unknown capability" in text or "unknown:" in text or "not found" in text.lower():
        return "missing_required_pin"
    return "resolution_failed"


class ProfileRegistry:
    """Versioned profile authority with an append-only decision event log."""

    def __init__(self, authorizer: Callable[[str, str], bool] | None = None) -> None:
        self._authorizer = authorizer
        self._profiles: dict[tuple[str, str], AgentSkillProfile] = {}
        self._events: list[dict[str, str]] = []

    def _event(self, kind: str, actor: str, detail: str) -> None:
        self._events.append({"kind": kind, "actor": actor, "detail": detail[:512]})
        if len(self._events) > MAX_EVENTS:
            del self._events[: len(self._events) - MAX_EVENTS]

    @property
    def events(self) -> tuple[dict[str, str], ...]:
        return tuple(dict(event) for event in self._events)

    def register(self, profile: AgentSkillProfile) -> AgentSkillProfile:
        if not isinstance(profile, AgentSkillProfile):
            raise TypeError("profile must be an AgentSkillProfile")
        if profile.status != "DRAFT":
            raise ProfileError("new profiles must be registered as DRAFT")
        key = (profile.profile_id, profile.version)
        if key in self._profiles:
            raise ProfileError(f"duplicate profile version: {profile.ref}")
        self._profiles[key] = profile
        self._event("profile.registered", profile.creator, profile.ref)
        return profile

    def approve(
        self, profile_id: str, version: str, *, approver: str, evidence: str
    ) -> AgentSkillProfile:
        profile = self.get(profile_id, version)
        if profile.status != "DRAFT":
            raise ProfileError("approve requires DRAFT")
        approver = _nonblank(approver, "approver")
        evidence = _nonblank(evidence, "evidence", 1024)
        if approver == profile.creator:
            raise ProfileError("profile approver must differ from creator")
        if self._authorizer is None:
            raise ProfileError("no profile authorizer configured (fail closed)")
        try:
            allowed = self._authorizer(approver, "agent.approve")
        except Exception as exc:  # noqa: BLE001 - fail closed
            raise ProfileError(f"profile authorizer failed closed: {exc}") from exc
        if allowed is not True:
            raise ProfileError(f"approver {approver!r} denied for agent.approve")
        approved = AgentSkillProfile(
            profile_id=profile.profile_id,
            version=profile.version,
            role=profile.role,
            specialty=profile.specialty,
            pins=profile.pins,
            approver=approver,
            status="APPROVED",
            provenance=evidence,
            owner_id=profile.owner_id,
            creator=profile.creator,
            base_prompt_refs=profile.base_prompt_refs,
            instruction_body=profile.instruction_body,
        )
        self._profiles[(profile_id, version)] = approved
        self._event("profile.approved", approver, f"{profile.ref}: {evidence}")
        return approved

    def get(self, profile_id: str, version: str) -> AgentSkillProfile:
        try:
            return self._profiles[(profile_id, version)]
        except KeyError:
            raise ProfileResolutionError(
                "unknown_profile", f"profile {(profile_id, version)!r} is not registered"
            ) from None

    def record_ignored_suggestion(
        self, profile_ref: str, suggestion: tuple[str, str], actor: str
    ) -> None:
        self._event(
            "unapproved_suggestion_ignored",
            actor,
            f"{profile_ref}: {suggestion[0]}@{suggestion[1]}",
        )

    def resolve(
        self,
        profile_id: str,
        version: str,
        *,
        resolver: CapabilityResolver,
        role: Role | str | None = None,
        owner_id: str = "",
        task_scope: str = "",
        suggestions: Iterable[tuple[str, str]] = (),
        record_ignored: bool = False,
        skill_registry: Any = None,
    ) -> ProfileResolution:
        """Resolve every pin through CapabilityResolver; fail closed on required pins."""
        profile = self.get(profile_id, version)
        if profile.status not in {"APPROVED", "ACTIVE"}:
            raise ProfileResolutionError(
                "profile_not_approved", f"{profile.ref} status={profile.status}"
            )
        if role is not None and parse_role(role) is not profile.role:
            raise ProfileResolutionError(
                "role_mismatch",
                f"profile role {profile.role.value!r} differs from {parse_role(role).value!r}",
            )
        if owner_id and profile.owner_id and owner_id.strip() != profile.owner_id:
            raise ProfileResolutionError("owner_mismatch", f"{profile.ref} has another owner")

        resolved: list[ResolvedSkillPin] = []
        for pin in profile.pins:
            if pin.eligible_roles and role is not None and parse_role(role).value not in pin.eligible_roles:
                reason = "role_not_eligible"
                if pin.required:
                    raise ProfileResolutionError(reason, f"{profile.ref}: {pin.skill_id}")
                resolved.append(
                    self._unavailable_pin(pin, profile, reason, task_scope)
                )
                continue
            if pin.min_scope and pin.min_scope not in (task_scope or ""):
                reason = "scope_exceeded"
                if pin.required:
                    raise ProfileResolutionError(reason, f"{profile.ref}: {pin.skill_id}")
                resolved.append(
                    self._unavailable_pin(pin, profile, reason, task_scope)
                )
                continue
            ref = CapabilityRef(
                CapabilityType.SKILL, pin.skill_id, pin.version, digest=pin.digest
            )
            try:
                graph = resolver.resolve(ref, purpose="governed_composition")
            except Exception as exc:  # noqa: BLE001 - resolver already fails closed
                reason = _classify_resolution_error(exc)
                if pin.required:
                    raise ProfileResolutionError(reason, f"{profile.ref}: {pin.skill_id}: {exc}") from exc
                resolved.append(self._unavailable_pin(pin, profile, reason, task_scope))
                self._event("pin.unavailable", profile.approver, f"{profile.ref}:{pin.skill_id}={reason}")
                continue
            native = next(
                (
                    node.native_state
                    for node in graph.nodes
                    if node.ref.capability_id == pin.skill_id
                    and node.ref.version == pin.version
                ),
                "",
            )
            if native in _RETIRED_STATES:
                reason = "skill_retired"
                if pin.required:
                    raise ProfileResolutionError(reason, f"{profile.ref}: {pin.skill_id}")
                resolved.append(self._unavailable_pin(pin, profile, reason, task_scope))
                self._event("pin.unavailable", profile.approver, f"{profile.ref}:{pin.skill_id}={reason}")
                continue
            permissions = ()
            if skill_registry is not None:
                try:
                    spec = skill_registry.get(pin.skill_id, pin.version)
                    permissions = tuple(getattr(spec, "permissions", ()) or ())
                except Exception as exc:  # noqa: BLE001 - resolver already checked existence
                    if pin.required:
                        raise ProfileResolutionError(
                            _classify_resolution_error(exc), f"{profile.ref}: {pin.skill_id}"
                        ) from exc
            resolved_digest = graph.root.digest
            if not isinstance(resolved_digest, str):
                reason = "digest_unavailable"
                if pin.required:
                    raise ProfileResolutionError(reason, f"{profile.ref}: {pin.skill_id}")
                resolved.append(self._unavailable_pin(pin, profile, reason, task_scope))
                continue
            resolved.append(
                ResolvedSkillPin(
                    skill_id=pin.skill_id,
                    version=pin.version,
                    digest=resolved_digest,
                    required=pin.required,
                    form=pin.form,
                    eligible_roles=pin.eligible_roles,
                    min_scope=pin.min_scope,
                    permissions=permissions,
                    graph_digest=graph.graph_digest,
                    native_status=native,
                    profile_ref=profile.ref,
                    approver=profile.approver,
                    provenance=profile.provenance,
                )
            )
            self._event("pin.resolved", profile.approver, f"{profile.ref}:{pin.skill_id}@{pin.version}")

        suggestion_list = tuple(dict.fromkeys(suggestions))
        ignored = tuple(
            item
            for item in suggestion_list
            if item not in tuple((pin.skill_id, pin.version) for pin in resolved)
        )
        if record_ignored:
            for item in ignored:
                self.record_ignored_suggestion(profile.ref, item, profile.approver)
        return ProfileResolution(
            profile_id=profile.profile_id,
            version=profile.version,
            role=profile.role.value,
            profile_digest=profile.digest(),
            pins=tuple(resolved),
            suggestions=suggestion_list,
            ignored_suggestions=ignored,
        )

    @staticmethod
    def resolve_assigned_pins(
        pins: Iterable[Mapping[str, Any]],
        *,
        current_digest: Callable[[str, str], str],
        skill_status: Callable[[str, str], str],
        role: Any = None,
        task_scope: str = "",
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Re-resolve already-approved pins against live native state.

        Assignment and dispatch both call this with the pins selected by an
        approved manifest. It reuses the resolver's reason vocabulary: an
        unavailable required pin blocks fresh work, an unavailable optional
        pin is returned as a bounded, reportable reason.
        """
        available: list[dict[str, Any]] = []
        unavailable: list[dict[str, str]] = []
        role_value = getattr(role, "value", role)
        for raw in pins:
            if not isinstance(raw, Mapping):
                continue
            pin = dict(raw)
            skill_id = str(pin.get("skill_id") or "")
            version = str(pin.get("version") or "")
            reason = ""
            eligible = tuple(pin.get("eligible_roles") or ())
            if eligible and role_value not in eligible:
                reason = "role_not_eligible"
            else:
                min_scope = str(pin.get("min_scope") or "")
                if min_scope and min_scope not in task_scope:
                    reason = "scope_exceeded"
            if not reason:
                try:
                    if str(skill_status(skill_id, version)).upper() in _RETIRED_STATES:
                        reason = "skill_retired"
                except Exception:  # noqa: BLE001 - native state unavailable fails closed
                    reason = "missing_required_pin"
            if not reason:
                try:
                    live_digest = current_digest(skill_id, version)
                except Exception:  # noqa: BLE001 - unknown native pin
                    live_digest = ""
                    reason = "missing_required_pin"
                if not reason:
                    stored_digest = pin.get("digest")
                    if (
                        not isinstance(live_digest, str)
                        or not _DIGEST_RE.fullmatch(live_digest)
                        or not isinstance(stored_digest, str)
                        or not _DIGEST_RE.fullmatch(stored_digest)
                    ):
                        reason = "digest_unavailable"
                    elif live_digest != stored_digest:
                        reason = "digest_mismatch"
            if reason:
                if pin.get("required") is True:
                    raise ProfileResolutionError(reason, f"{skill_id}@{version}")
                unavailable.append(
                    {
                        "skill_id": skill_id,
                        "version": version,
                        "reason": reason[:64],
                    }
                )
                continue
            available.append(pin)
        return available, unavailable

    @staticmethod
    def _unavailable_pin(
        pin: SkillPin, profile: AgentSkillProfile, reason: str, _task_scope: str
    ) -> ResolvedSkillPin:
        return ResolvedSkillPin(
            skill_id=pin.skill_id,
            version=pin.version,
            digest="",
            required=pin.required,
            form=pin.form,
            eligible_roles=pin.eligible_roles,
            min_scope=pin.min_scope,
            available=False,
            unavailable_reason=reason,
            profile_ref=profile.ref,
            approver=profile.approver,
            provenance=profile.provenance,
        )


def evaluate_skill_call(
    pin: Mapping[str, Any],
    agent: Agent,
    *,
    current_digest: str,
    skill_status: str,
    authorizer: Callable[[str, str], bool] | None,
    task_grants: Mapping[str, Any] | None = None,
) -> str | None:
    """Return a distinguishable denial reason, or ``None`` when callable.

    This is the call-time intersection of approved profile, role, parent task
    scope and the host's permission gate. It never executes anything.
    """
    if pin.get("approved") is not True or not str(pin.get("profile_ref") or ""):
        return "profile_grant_missing"
    if str(skill_status).upper() in _RETIRED_STATES:
        return "skill_retired"
    stored = pin.get("digest")
    if not isinstance(stored, str) or _DIGEST_RE.fullmatch(stored) is None:
        return "digest_unavailable"
    if stored != current_digest:
        return "digest_mismatch"
    if pin.get("form") != "executable":
        return "form_not_executable"
    roles = tuple(pin.get("eligible_roles") or ())
    if roles:
        agent_role = str(agent.metadata.get("role") or getattr(agent.role, "value", ""))
        if agent_role not in roles:
            return "role_not_eligible"
    binding = agent.task_binding
    scope = str(getattr(binding, "scope", "") or "")
    if agent.role is Role.SUBAGENT and not agent.parent_id:
        return "parent_not_assigned"
    min_scope = str(pin.get("min_scope") or "")
    if min_scope and min_scope not in scope:
        return "scope_exceeded"
    grants = agent.metadata.get("grants")
    if grants is not None and not isinstance(grants, Mapping):
        return "permission_denied"
    for permission in tuple(pin.get("permissions") or ()):
        if not isinstance(permission, str) or not permission:
            return "permission_denied"
        if grants is not None and permission not in grants:
            return "permission_denied"
        # Task-side grants come from the server-built assignment, never from
        # model/tool arguments. An identity grant alone is insufficient.
        if task_grants is not None and permission not in task_grants:
            return "permission_denied"
        if not callable(authorizer):
            return "permission_denied"
        try:
            if authorizer(agent.id, permission) is not True:
                return "permission_denied"
        except Exception:  # noqa: BLE001 - authorization errors deny
            return "permission_denied"
    return None


__all__ = [
    "AgentSkillProfile",
    "MAX_PINS",
    "ProfileError",
    "ProfileRegistry",
    "ProfileResolution",
    "ProfileResolutionError",
    "ResolvedSkillPin",
    "SkillPin",
    "evaluate_skill_call",
]

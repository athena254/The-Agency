"""Agent identity, capabilities and trust levels.

The identity module defines *who* an agent is and *what* it may do. Every
security decision made by :mod:`agency.kernel.policies` is anchored to an
:class:`Agent` identity, so the fields here are deliberately explicit:

- ``id`` — stable, unique identifier referenced by permissions, tasks and audit.
- ``capabilities`` — named capabilities, each bounded by a maximum
  :class:`~agency.kernel.policies.ActionClass` level (least privilege by default).
- ``trust_level`` — the provenance confidence assigned to the agent.

The kernel treats an agent's *stated* capabilities as claims until they are
bound by an issued :class:`~agency.kernel.policies.Permission`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agency.kernel.policies import ActionClass


def utcnow() -> datetime:
    """Return a timezone-aware UTC timestamp (microsecond precision)."""
    return datetime.now(UTC)


class TrustLevel(str, Enum):
    """Provenance confidence assigned to an agent identity.

    Ordering matters: higher trust levels unlock higher-impact action
    classes. An agent with ``UNKNOWN`` provenance is trusted with
    observation only.

    Because the enum derives from ``str``, comparisons use the explicit
    :attr:`rank` instead of overriding ``__lt__``/``__ge__`` (which would
    violate Liskov substitutability against ``str``).
    """

    UNKNOWN = "unknown"
    OBSERVED = "observed"
    VERIFIED = "verified"
    TRUSTED = "trusted"
    HIGH_TRUST = "high_trust"

    @property
    def rank(self) -> int:
        """Return the numeric order 0 (least trusted) .. 4 (most trusted)."""
        return _TRUST_ORDER[self]


_TRUST_ORDER: dict[TrustLevel, int] = {
    TrustLevel.UNKNOWN: 0,
    TrustLevel.OBSERVED: 1,
    TrustLevel.VERIFIED: 2,
    TrustLevel.TRUSTED: 3,
    TrustLevel.HIGH_TRUST: 4,
}


class IdentitySource(str, Enum):
    """Trusted authority that issued an agent identity.

    ``UNKNOWN`` is the migration sentinel for identities created before the
    typed hierarchy contract existed; it is readable for evidence but must
    not be admitted to live work by the Phase 2 admission gate.
    """

    UNKNOWN = "unknown"
    FACTORY_BLUEPRINT = "factory_blueprint"
    FORGE_CONFIG = "forge_config"
    APPROVED_PROFILE = "approved_profile"
    APPROVED_MANIFEST = "approved_manifest"
    FIXTURE = "fixture"


class Role(str, Enum):
    """Owner-approved agent roles from GLOSSARY.md.

    ``UNCLASSIFIED`` is the additive-migration sentinel for historical
    records. It remains readable for evidence, but typed roles must be
    explicitly classified before an identity receives fresh work.
    """

    UNCLASSIFIED = "unclassified"
    BUTLER = "butler"
    DOMAIN = "domain"
    SPECIALIZED = "specialized"
    SUBAGENT = "subagent"
    BLACKSMITH = "blacksmith"
    STRIKER = "striker"
    APPRENTICE = "apprentice"


_ROLE_ALIASES = {
    "domain agent": Role.DOMAIN,
    "specialized agent": Role.SPECIALIZED,
    "sub agent": Role.SUBAGENT,
}


def parse_role(value: Any) -> Role:
    """Parse a canonical role; unknown values fail closed."""
    if isinstance(value, Role):
        return value
    if not isinstance(value, str):
        raise TypeError(f"role must be a string or Role, got {type(value).__name__}.")
    normalized = value.strip().lower()
    if normalized in _ROLE_ALIASES:
        return _ROLE_ALIASES[normalized]
    try:
        return Role(normalized)
    except ValueError:
        raise ValueError(f"unknown role {value!r}.") from None


def parse_identity_source(value: Any) -> IdentitySource:
    """Parse an identity source; unknown values fail closed."""
    if isinstance(value, IdentitySource):
        return value
    if not isinstance(value, str):
        raise TypeError("identity source must be a string or IdentitySource.")
    try:
        return IdentitySource(value.strip().lower())
    except ValueError:
        raise ValueError(f"unknown identity source {value!r}.") from None


class TaskBinding(BaseModel):
    """Bounded assignment attached to a temporary identity.

    Subagents carry a parent task, a deadline and a finite budget. Forge
    workers additionally carry the attempt they are admitted to.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    parent_task_id: str | None = None
    attempt_id: str | None = None
    deadline: datetime | None = None
    budget: int | None = Field(default=None, ge=0)
    scope: str = ""

    @field_validator("task_id", "scope")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        return value.strip()


_PARENT_ROLE: dict[Role, Role] = {
    Role.SPECIALIZED: Role.DOMAIN,
    Role.SUBAGENT: Role.SPECIALIZED,
    Role.STRIKER: Role.BLACKSMITH,
    Role.APPRENTICE: Role.BLACKSMITH,
}
_SINGLETON_ROLES = frozenset({Role.BUTLER, Role.DOMAIN, Role.BLACKSMITH})


def validate_agent_role(
    agent: Agent,
    *,
    parent: Agent | None = None,
    now: datetime | None = None,
) -> None:
    """Validate the role/parent/owner contract for a typed identity.

    Legacy ``UNCLASSIFIED`` identities are deliberately skipped here: they
    are readable for evidence, and the active-roster admission gate refuses
    them until an owner-approved classification is recorded.
    """
    if agent.role is Role.UNCLASSIFIED:
        return
    if not agent.owner_id.strip():
        raise ValueError(f"{agent.role.value} requires a nonblank owner_id.")
    if agent.identity_source is IdentitySource.UNKNOWN:
        raise ValueError(f"{agent.role.value} requires a trusted identity_source.")
    expected_parent = _PARENT_ROLE.get(agent.role)
    if expected_parent is None:
        if agent.parent_id is not None:
            raise ValueError(f"{agent.role.value} must not have a parent.")
        return
    if agent.parent_id is None or parent is None:
        raise ValueError(f"{agent.role.value} requires an active parent {expected_parent.value}.")
    if parent.role is not expected_parent:
        raise ValueError(
            f"parent role {parent.role.value!r} is not {expected_parent.value!r} "
            f"for {agent.role.value}."
        )
    if parent.revoked:
        raise ValueError("parent identity is revoked; child issuance refused.")
    if parent.owner_id != agent.owner_id:
        raise ValueError("parent owner differs from child owner (cross-owner attachment).")
    if agent.role is Role.SPECIALIZED and agent.domain != parent.domain:
        raise ValueError("specialized agent domain differs from its domain agent.")
    binding = agent.task_binding
    if agent.role is Role.SUBAGENT:
        if binding is None or not binding.parent_task_id or binding.deadline is None:
            raise ValueError("subagent requires a parent task, deadline and finite budget.")
        if binding.budget is None:
            raise ValueError("subagent requires a finite budget.")
        if binding.deadline <= (now or utcnow()):
            raise ValueError("subagent lease has expired; fresh work refused.")
    if agent.role in {Role.STRIKER, Role.APPRENTICE} and (
        binding is None or not binding.attempt_id or binding.budget is None
    ):
        raise ValueError(f"{agent.role.value} requires an attempt binding and finite budget.")


class Capability(BaseModel):
    """A named, bounded capability an agent may exercise.

    ``max_level`` is the ceiling of :class:`ActionClass` this capability can
    authorize. Capabilities default to :data:`ActionClass.L0_OBSERVATION`
    (least privilege) so a privilege escalation must always be explicit.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Unique capability name, e.g. 'inspect'.")
    description: str = Field(default="", description="Human-readable capability description.")
    max_level: ActionClass = Field(
        default=ActionClass.L0_OBSERVATION,
        description="Highest action class this capability can authorize.",
    )

    @field_validator("name")
    @classmethod
    def _normalize_name(cls, value: str) -> str:
        name = value.strip().lower()
        if not name:
            raise ValueError("Capability name must not be empty.")
        return name

    def __str__(self) -> str:
        return self.name


class Agent(BaseModel):
    """An identity within the agency.

    Attributes
    ----------
    id:
        Stable unique identifier; generated as a UUID v4 if not provided.
    name:
        Human-readable agent name.
    domain:
        Operational domain, e.g. ``security``, ``finance``, ``research``.
    capabilities:
        Capabilities claimed by the agent, each bounded by a max action
        class. Plain strings are coerced to default L0 capabilities.
    trust_level:
        Provenance confidence assigned to the identity.
    created_at:
        UTC creation timestamp; set automatically if not provided.
    metadata:
        Arbitrary identity metadata (team, model, owner, ...).
    role:
        Canonical hierarchy role. ``UNCLASSIFIED`` is the migration sentinel.
    owner_id:
        Owner scope this identity belongs to; required for typed roles.
    parent_id:
        Stable blueprint id of the parent identity for durable child roles.
    identity_source:
        Trusted authority that issued this identity.
    task_binding:
        Bounded assignment for temporary identities (Subagent/Forge worker).
    revoked:
        Set by :meth:`AgentRegistry.revoke`; a revoked identity cannot act.
    """

    model_config = ConfigDict(
        frozen=False,
        extra="forbid",
        json_schema_extra={"description": "An agency agent identity."},
    )

    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str = Field(min_length=1)
    domain: str = Field(default="general")
    capabilities: list[Capability] = Field(default_factory=list)
    trust_level: TrustLevel = Field(default=TrustLevel.UNKNOWN)
    created_at: datetime = Field(default_factory=utcnow)
    metadata: dict[str, Any] = Field(default_factory=dict)
    role: Role = Field(default=Role.UNCLASSIFIED)
    owner_id: str = Field(default="")
    parent_id: str | None = Field(default=None)
    identity_source: IdentitySource = Field(default=IdentitySource.UNKNOWN)
    task_binding: TaskBinding | None = Field(default=None)
    revoked: bool = Field(default=False, description="Identity has been revoked.")

    @field_validator("capabilities", mode="before")
    @classmethod
    def _coerce_capabilities(
        cls, value: list[str | Capability] | Capability | str | None
    ) -> list[Capability]:
        """Coerce plain capability names into default L0 :class:`Capability` objects."""
        if value is None:
            return []
        if isinstance(value, (str, Capability)):
            value = [value]
        result: list[Capability] = []
        for entry in value:
            if isinstance(entry, Capability):
                result.append(entry)
            elif isinstance(entry, str):
                result.append(Capability(name=entry))
            else:
                raise TypeError(f"Unsupported capability entry: {type(entry).__name__}")
        return result

    @field_validator("id")
    @classmethod
    def _normalize_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Agent id must not be empty.")
        return value

    def has_capability(self, name: str) -> bool:
        """Return whether this agent claims the named capability."""
        needle = name.strip().lower()
        return any(cap.name == needle for cap in self.capabilities)

    def capability_level(self, name: str) -> ActionClass | None:
        """Return the max action class bound to a capability, or ``None``."""
        for cap in self.capabilities:
            if cap.name == name.strip().lower():
                return cap.max_level
        return None

    def grant(self, capability: str | Capability) -> Agent:
        """Grant a capability in place; :returns:`self` for chaining."""
        cap = capability if isinstance(capability, Capability) else Capability(name=capability)
        if not self.has_capability(cap.name):
            self.capabilities.append(cap)
        return self

    def revoke_capability(self, name: str) -> Agent:
        """Remove a capability in place; :returns:`self` for chaining."""
        needle = name.strip().lower()
        self.capabilities = [cap for cap in self.capabilities if cap.name != needle]
        return self

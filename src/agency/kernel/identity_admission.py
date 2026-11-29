"""Pure admission policy for active agent identities (Phase 2).

Phase 1 added the typed contract to :class:`~agency.kernel.identity.Agent`:
role, owner, stable parent, identity source and (for temporary roles) a task
binding. This module is the *shared* gate that decides whether an identity may
take part in live routing. It is deliberately side-effect free except for
:func:`audit_active_identities`, which performs an explicit quarantine.

Design rules:

* ``UNCLASSIFIED`` roles and ``UNKNOWN``/``FIXTURE`` sources are readable for
  evidence and history but are never admitted to live work.
* Parent relationships are re-checked here (wrong parent role, cross-owner
  parent, revoked parent, wrong domain, expired lease), so a raw registry write
  cannot bypass the issuance contract.
* Butler (gateway) and Blacksmith (Forge manager) are singletons per owner.
  Quarantine always *retains* the kernel record; it only removes the identity
  from the runtime pool and the Butler router.

The module imports only kernel types so it can be used by the factory, the
HTTP intake router, install plans, the orchestrator and the Butler without
introducing an import cycle.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agency.kernel.identity import (
    Agent,
    Capability,
    IdentitySource,
    Role,
    parse_identity_source,
    parse_role,
    utcnow,
    validate_agent_role,
)

#: Owner-approved startup domains. Kept here (kernel policy) so the factory
#: defaults and requested-agent proposals cannot drift or import-cycle.
APPROVED_DOMAIN_ROSTER: tuple[str, ...] = (
    "coding",
    "personal",
    "work",
    "business",
    "research",
)
RETIRED_DEFAULT_DOMAINS: tuple[str, ...] = ("security", "general")

#: Sources that may issue an identity admitted to live routing. ``FIXTURE`` is
#: intentionally excluded: fixtures stay readable but never become live agents.
APPROVED_LIVE_SOURCES: frozenset[IdentitySource] = frozenset(
    {
        IdentitySource.FACTORY_BLUEPRINT,
        IdentitySource.FORGE_CONFIG,
        IdentitySource.APPROVED_PROFILE,
        IdentitySource.APPROVED_MANIFEST,
    }
)

#: Roles that may hold more than one instance per owner (the five approved
#: domains are all DOMAIN identities, so DOMAIN is not a singleton here).
SINGLETON_ROLES: frozenset[Role] = frozenset({Role.BUTLER, Role.BLACKSMITH})

#: Parent role required by each child role; mirrors the issuance contract.
CHILD_PARENT_ROLE: dict[Role, Role] = {
    Role.SPECIALIZED: Role.DOMAIN,
    Role.SUBAGENT: Role.SPECIALIZED,
    Role.STRIKER: Role.BLACKSMITH,
    Role.APPRENTICE: Role.BLACKSMITH,
}

#: Metadata keys that callers may not supply at a raw-identity ingress. Accepting
#: them would let a payload impersonate a typed identity or escalate grants.
RESERVED_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "role",
        "owner_id",
        "parent_id",
        "identity_source",
        "task_binding",
        "grants",
        "permissions",
    }
)


class IdentityNotAdmitted(ValueError):
    """Raised by :func:`require_admissible` when an identity is refused."""

    def __init__(self, decision: AdmissionDecision) -> None:
        super().__init__(f"identity not admitted: {decision.reason}")
        self.decision = decision


@dataclass(frozen=True)
class AdmissionDecision:
    """Result of an admission check. Never raises for a policy violation."""

    admitted: bool
    code: str = "admitted"
    reason: str = ""

    @classmethod
    def allow(cls) -> AdmissionDecision:
        return cls(True, "admitted", "")

    @classmethod
    def deny(cls, code: str, reason: str) -> AdmissionDecision:
        return cls(False, code, reason)


def _resolve_parent(agent: Agent, existing: list[Agent] | None) -> Agent | None:
    """Resolve ``agent.parent_id`` against a snapshot of candidate identities."""
    if not agent.parent_id or not existing:
        return None
    for candidate in existing:
        if candidate.id == agent.id:
            continue
        blueprint_id = candidate.metadata.get("blueprint_id")
        if candidate.id == agent.parent_id or blueprint_id == agent.parent_id:
            return candidate
    return None


def assert_admissible(
    agent: Agent,
    *,
    existing: list[Agent] | None = None,
    now: datetime | None = None,
) -> AdmissionDecision:
    """Return the admission decision for one active identity.

    ``existing`` is a snapshot of the other active identities in the owner
    scope, used to resolve parents and detect duplicate singletons. The caller
    owns concurrency; this function is pure.
    """
    if not isinstance(agent, Agent):
        raise TypeError("agent must be an Agent")
    if agent.revoked:
        return AdmissionDecision.deny("revoked_identity", "identity is revoked")
    if agent.role is Role.UNCLASSIFIED:
        return AdmissionDecision.deny("unclassified_role", "identity has no approved role")
    if agent.identity_source is IdentitySource.UNKNOWN:
        return AdmissionDecision.deny("unknown_source", "identity source is unknown")
    if agent.identity_source is IdentitySource.FIXTURE:
        return AdmissionDecision.deny("fixture_source", "fixture identities are not live-routed")
    if agent.identity_source not in APPROVED_LIVE_SOURCES:
        return AdmissionDecision.deny("unapproved_source", "identity source is not approved")
    if not agent.owner_id.strip():
        return AdmissionDecision.deny("missing_owner", "identity has no owner scope")
    if (
        agent.role in {Role.DOMAIN, Role.SPECIALIZED}
        and agent.domain.strip().lower() in RETIRED_DEFAULT_DOMAINS
    ):
        return AdmissionDecision.deny(
            "retired_domain", f"domain {agent.domain!r} is retired from live routing"
        )

    parent = _resolve_parent(agent, existing)
    try:
        validate_agent_role(agent, parent=parent, now=now)
    except (ValueError, TypeError) as exc:
        return AdmissionDecision.deny("invalid_role_contract", str(exc))

    if agent.role in SINGLETON_ROLES:
        for other in existing or ():
            if (
                other.id != agent.id
                and not other.revoked
                and other.role is agent.role
                and other.owner_id == agent.owner_id
            ):
                return AdmissionDecision.deny(
                    "duplicate_singleton",
                    f"duplicate active {agent.role.value} for owner {agent.owner_id!r}",
                )
    return AdmissionDecision.allow()


def require_admissible(
    agent: Agent,
    *,
    existing: list[Agent] | None = None,
    now: datetime | None = None,
) -> None:
    """Raise :class:`IdentityNotAdmitted` when ``agent`` cannot be live-routed."""
    decision = assert_admissible(agent, existing=existing, now=now)
    if not decision.admitted:
        raise IdentityNotAdmitted(decision)


class TypedAgentProposal(BaseModel):
    """The typed shape every creator must resolve before issuing an identity.

    It carries an immutable reference to the approved definition it came from;
    callers may not smuggle role, grants or source through free-form metadata.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    blueprint_id: str = Field(min_length=1)
    version: str = Field(default="1.0.0", min_length=1)
    role: Role
    owner_id: str = Field(min_length=1)
    parent_id: str | None = None
    identity_source: IdentitySource
    domain: str = Field(default="general", min_length=1)
    capabilities: tuple[str, ...] = ()
    source_digest: str = ""

    @field_validator("role", mode="before")
    @classmethod
    def _role(cls, value: Any) -> Role:
        return parse_role(value)

    @field_validator("identity_source", mode="before")
    @classmethod
    def _source(cls, value: Any) -> IdentitySource:
        return parse_identity_source(value)

    def to_agent(self, *, name: str, agent_id: str | None = None) -> Agent:
        """Build the identity described by this approved proposal."""
        return Agent(
            id=agent_id or self.blueprint_id,
            name=name,
            domain=self.domain,
            capabilities=[Capability(name=cap) for cap in self.capabilities],
            role=self.role,
            owner_id=self.owner_id,
            parent_id=self.parent_id,
            identity_source=self.identity_source,
            metadata={
                "blueprint_id": self.blueprint_id,
                "blueprint_version": self.version,
                "source_digest": self.source_digest,
            },
        )


@dataclass
class AuditReport:
    """Result of enumerating active identities across all three stores."""

    admitted: list[Agent] = field(default_factory=list)
    quarantined: list[tuple[Agent, AdmissionDecision]] = field(default_factory=list)
    orphans: list[str] = field(default_factory=list)
    by_store: dict[str, list[str]] = field(default_factory=dict)

    @property
    def quarantined_ids(self) -> list[str]:
        return [agent.id for agent, _decision in self.quarantined]

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe summary, useful for read surfaces and audit events."""
        return {
            "admitted": [agent.id for agent in self.admitted],
            "quarantined": [
                {"id": agent.id, "code": decision.code, "reason": decision.reason}
                for agent, decision in self.quarantined
            ],
            "orphans": list(self.orphans),
            "by_store": {key: list(value) for key, value in self.by_store.items()},
        }


def _router_ids(router: Any | None) -> set[str]:
    if router is None:
        return set()
    try:
        return {agent.id for agent in router.list_agents()}
    except Exception:  # noqa: BLE001 - a degraded read surface must not crash audit
        return set()


def _runtime_ids(runtime: Any | None) -> set[str]:
    if runtime is None:
        return set()
    try:
        return {record.agent.id for record in runtime.list_agents()}
    except Exception:  # noqa: BLE001 - a degraded store must not crash audit
        return set()


def audit_active_identities(
    kernel: Any,
    runtime: Any | None = None,
    router: Any | None = None,
    *,
    quarantine: bool = True,
    now: datetime | None = None,
) -> AuditReport:
    """Enumerate and reconcile active identities in kernel/runtime/router.

    Inadmissible identities are quarantined from *live routing* only: the
    runtime worker and Butler router entries are removed and the retained
    kernel record is marked revoked, so history and evidence stay readable.
    Pass ``quarantine=False`` for a read-only dry run.
    """
    active = list(kernel.list_agents(include_revoked=False))
    snapshot = list(active)
    report = AuditReport()
    report.by_store = {
        "kernel": [agent.id for agent in active],
        "runtime": sorted(_runtime_ids(runtime)),
        "router": sorted(_router_ids(router)),
    }
    runtime_ids = set(report.by_store["runtime"])
    router_ids = set(report.by_store["router"])
    kernel_ids = set(report.by_store["kernel"])

    for agent in active:
        decision = assert_admissible(agent, existing=snapshot, now=now or utcnow())
        if decision.admitted:
            report.admitted.append(agent)
            continue
        report.quarantined.append((agent, decision))
        if not quarantine:
            continue
        if runtime is not None and agent.id in runtime_ids:
            with suppress(Exception):  # best effort; the record is retained
                runtime.deregister(agent.id)
        if router is not None and agent.id in router_ids:
            with suppress(Exception):
                router.unregister_agent(agent.id)
        # Retain the kernel record as revoked history (never delete).
        try:
            kernel.revoke(agent.id)
        except (KeyError, AttributeError):
            pass

    for orphan_id in sorted((runtime_ids | router_ids) - kernel_ids):
        report.orphans.append(orphan_id)
        if not quarantine:
            continue
        if runtime is not None and orphan_id in runtime_ids:
            with suppress(Exception):
                runtime.deregister(orphan_id)
        if router is not None and orphan_id in router_ids:
            with suppress(Exception):
                router.unregister_agent(orphan_id)
    return report


__all__ = [
    "APPROVED_DOMAIN_ROSTER",
    "APPROVED_LIVE_SOURCES",
    "CHILD_PARENT_ROLE",
    "RESERVED_METADATA_KEYS",
    "RETIRED_DEFAULT_DOMAINS",
    "SINGLETON_ROLES",
    "AdmissionDecision",
    "AuditReport",
    "IdentityNotAdmitted",
    "TypedAgentProposal",
    "assert_admissible",
    "audit_active_identities",
    "require_admissible",
]

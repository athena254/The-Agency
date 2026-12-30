"""Governed factory blueprints for the built-in default domain agents.

Startup seeding (slice 2 of ``docs/PLAN_FACTORY_MANAGED_DEFAULT_AGENTS.md``):
turns each approved default domain agent (coding, personal, work, business,
research) into a factory-issued identity whose system prompt is the versioned
builtin prompt record composed from ``BASE_PROMPT_REFS`` plus the domain body.

This is *not* the ``POST /v1/agent-requests`` intake path — it seeds the
fixed, reviewable default set at startup. Every lifecycle write still goes
through the governed :class:`~agency.factory.service.AgentFactory`
create → approve → activate transitions, so an explicit authorizer and a
distinct approver are mandatory inputs (fail closed: no authorizer, blank
approver, or self-approval aborts the seeding). The authorizer must accept
``approver`` for ``agent.approve`` (new seeding), ``agent.classify``
(explicit startup classification of a pre-upgrade unclassified row) and
``agent.recover`` (restart rehydration); anything else is denied
fail-closed by the factory.

The caller must wire ``factory`` for prompts: ``is_prompt_published`` and
``prompt_resolver`` pointed at ``prompt_registry`` — approval re-validates
pinned prompt refs fail-closed. The factory's capability allowlist must
contain each domain name and ``"respond"`` (the blueprints pin exactly
``[domain, "respond"]``). Idempotency is derived from deterministic
blueprint ids (``<domain>-agent``): an already-ACTIVE blueprint is skipped
when its identity is still registered, and rehydrated through the factory's
explicit ``recover_active`` semantics otherwise (restart with fresh
registries; never auto-resurrected beyond what the service itself does).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from agency.factory.prompts_builtin import ensure_builtin_prompts
from agency.factory.requested_agent import BASE_PROMPT_REFS
from agency.factory.service import BlueprintStatus
from agency.kernel.identity import IdentitySource, Role
from agency.kernel.identity_admission import APPROVED_DOMAIN_ROSTER, RETIRED_DEFAULT_DOMAINS

if TYPE_CHECKING:
    from agency.capability.contract import CapabilityManifest
    from agency.factory.prompts import PromptRegistry
    from agency.factory.service import AgentFactory
    from agency.kernel.identity import Agent

DEFAULT_AGENT_DOMAINS: tuple[str, ...] = APPROVED_DOMAIN_ROSTER
DEFAULT_AGENT_PROMPT_VERSION = "1.0.0"
DEFAULT_AGENT_BLUEPRINT_VERSION = "1.0.0"
DEFAULT_AGENT_CREATOR = "factory-default-agents"
DEFAULT_AGENT_OWNER = "owner-default"
#: Permissions the seed approver must hold before any blueprint write: the
#: factory re-checks ``agent.recover``/``agent.classify`` on restart paths,
#: so an approve-only authorizer could seed rows it could never recover.
DEFAULT_AGENT_SEED_PERMISSIONS: tuple[str, ...] = (
    "agent.approve",
    "agent.recover",
    "agent.classify",
)


def default_agent_blueprint_id(domain: str) -> str:
    """Deterministic blueprint id for a default domain (restart-stable)."""
    return f"{domain}-agent"


def default_agent_prompt_id(domain: str) -> str:
    """Builtin prompt record id carrying the domain's system-prompt body."""
    return f"default-agent-{domain}"


def default_agent_prompt_refs(domain: str) -> list[tuple[str, str]]:
    """Pinned prompt refs for a default domain: shared segments + domain body."""
    return list(BASE_PROMPT_REFS) + [
        (default_agent_prompt_id(domain), DEFAULT_AGENT_PROMPT_VERSION)
    ]


def default_agent_manifest(
    domain: str, version: str, capabilities: list[str]
) -> CapabilityManifest:
    """Capability manifest binding a default agent to its exact prompt pins."""
    from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType

    refs = tuple(
        CapabilityRef(CapabilityType.PROMPT, prompt_id, prompt_version)
        for prompt_id, prompt_version in default_agent_prompt_refs(domain)
    )
    return CapabilityManifest(
        1,
        f"{default_agent_blueprint_id(domain)}@{version}",
        "domain",
        domain,
        refs,
        refs,
        (),
        tuple(capabilities),
    )


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def seed_default_agent_blueprints(
    factory: AgentFactory,
    prompt_registry: PromptRegistry,
    authorizer: Callable[[str, str], bool],
    *,
    approver: str,
    creator: str = DEFAULT_AGENT_CREATOR,
) -> dict[str, Agent]:
    """Create/approve/activate one governed blueprint per default domain.

    Idempotent: an ACTIVE blueprint is skipped when its issued identity is
    still registered, or rehydrated via ``factory.recover_active`` when the
    registries lost it (restart). Returns the issued identities keyed by
    domain. ``authorizer`` and ``approver`` are mandatory explicit inputs;
    the approver must differ from the creator (no self-approval).
    """
    if factory is None:
        raise TypeError("factory is required (fail closed).")
    if prompt_registry is None:
        raise TypeError("prompt_registry is required (fail closed).")
    if not callable(authorizer):
        raise TypeError("authorizer callback is required (fail closed).")
    if not isinstance(approver, str) or not approver.strip():
        raise ValueError("approver must be a nonblank string (fail closed).")
    if not isinstance(creator, str) or not creator.strip():
        raise ValueError("creator must be a nonblank string.")
    approver = approver.strip()
    creator = creator.strip()
    if approver == creator:
        raise ValueError("approver must differ from creator (no self-approval).")
    # Fail before any write if an unapproved domain entered the roster (e.g. a
    # monkeypatched or misconfigured startup list). Retired domains are only
    # fixtures/history and are never admitted to live routing.
    unapproved = set(DEFAULT_AGENT_DOMAINS) - set(APPROVED_DOMAIN_ROSTER)
    if unapproved:
        raise ValueError(f"unapproved default domains: {sorted(unapproved)} (fail closed).")
    # Explicit pre-gate through the caller-supplied callback: no write happens
    # unless the approver is authorized for ALL THREE lifecycle permissions
    # the seeding lifecycle can reach (approve for new rows, classify for a
    # pre-upgrade legacy row, recover for restart rehydration). Failing fast
    # here keeps an approve-only authorizer from seeding blueprints that a
    # later restart could neither classify nor recover. The factory's own
    # construction-time authorizer re-enforces each permission on the
    # corresponding lifecycle write (defense in depth).
    for permission in DEFAULT_AGENT_SEED_PERMISSIONS:
        try:
            allowed = authorizer(approver, permission)
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"authorizer failed closed: {exc}") from exc
        if allowed is not True:
            raise PermissionError(f"approver {approver!r} denied for {permission} (fail closed).")

    ensure_builtin_prompts(prompt_registry)
    issued: dict[str, Agent] = {}
    for domain in DEFAULT_AGENT_DOMAINS:
        issued[domain] = _seed_domain(
            factory, domain, authorizer, approver=approver, creator=creator
        )
    return issued


def _seed_domain(
    factory: AgentFactory,
    domain: str,
    authorizer: Callable[[str, str], bool],
    *,
    approver: str,
    creator: str,
) -> Agent:
    blueprint_id = default_agent_blueprint_id(domain)
    versions = factory.list_versions(blueprint_id)
    active = [bp for bp in versions if bp.status is BlueprintStatus.ACTIVE]
    if active:
        bp = active[-1]
        if bp.role is Role.UNCLASSIFIED:
            # Pre-upgrade legacy row: classify it explicitly through the
            # governed factory path (owner-approved evidence, authorizer
            # re-checked for agent.classify) instead of letting recovery
            # abort startup. The canonical default classification is fixed.
            factory.classify(
                blueprint_id,
                bp.version,
                role=Role.DOMAIN,
                owner_id=DEFAULT_AGENT_OWNER,
                actor=approver,
                evidence=(f"Legacy default {domain} agent classified at startup reconciliation"),
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
            )
            versions = factory.list_versions(blueprint_id)
            active = [
                candidate for candidate in versions if candidate.status is BlueprintStatus.ACTIVE
            ]
            bp = active[-1]
        prepared = [
            candidate
            for candidate in versions
            if candidate.status is BlueprintStatus.APPROVED
            and _version_key(candidate.version) > _version_key(bp.version)
        ]
        if prepared:
            replacement = prepared[-1]
            return factory.reversion(
                blueprint_id,
                replacement.version,
                bp.version,
                evidence=f"Approved {domain} default upgrade committed by startup reconciliation",
            )
        runtime_id = bp.runtime_agent_id
        if runtime_id:
            existing: Agent | None = factory.kernel_registry.get(runtime_id)
            if existing is not None:
                return existing
        return factory.recover_active(
            blueprint_id,
            bp.version,
            actor=approver,
            evidence=f"Default {domain} agent identity rehydrated after registry loss",
        )
    capabilities = [domain, "respond"]
    factory.create(
        blueprint_id,
        DEFAULT_AGENT_BLUEPRINT_VERSION,
        blueprint_id,
        domain=domain,
        capabilities=capabilities,
        prompt_refs=default_agent_prompt_refs(domain),
        role=Role.DOMAIN,
        owner_id=DEFAULT_AGENT_OWNER,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        capability_manifest=default_agent_manifest(
            domain, DEFAULT_AGENT_BLUEPRINT_VERSION, capabilities
        ),
        creator=creator,
    )
    factory.approve(
        blueprint_id,
        DEFAULT_AGENT_BLUEPRINT_VERSION,
        approver=approver,
        evidence=f"Default {domain} agent blueprint approved for startup seeding",
    )
    return factory.activate(blueprint_id, DEFAULT_AGENT_BLUEPRINT_VERSION)


__all__ = [
    "APPROVED_DOMAIN_ROSTER",
    "DEFAULT_AGENT_BLUEPRINT_VERSION",
    "DEFAULT_AGENT_CREATOR",
    "DEFAULT_AGENT_DOMAINS",
    "DEFAULT_AGENT_OWNER",
    "DEFAULT_AGENT_PROMPT_VERSION",
    "DEFAULT_AGENT_SEED_PERMISSIONS",
    "RETIRED_DEFAULT_DOMAINS",
    "default_agent_blueprint_id",
    "default_agent_manifest",
    "default_agent_prompt_id",
    "default_agent_prompt_refs",
    "seed_default_agent_blueprints",
]

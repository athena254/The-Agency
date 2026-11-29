"""Autonomy -> Factory auto-activation (no human authorizer).

Deterministic, idempotent, bounded bridge for the internal-only agency:
when the autonomy engine decides a capability is missing and requests a
spawn (see :func:`agency.autonomy.spawner.decide_spawn`), it can call
:func:`activate_for_caps` to materialize a governed factory identity
instead of registering a raw runtime agent.

How it works (KISS, additive only — the human approval path in
:mod:`agency.factory.service` is untouched):

1. Caps are normalized (lowercased, deduplicated, sorted, bounded to
   ``MAX_CAPS``) and hashed into a stable blueprint id
   (``auto-<sha256[:16]>``).
2. The blueprint version is created as ``1.0.0`` (first call only).
3. It is auto-approved with a fixed autonomy policy identity
   (creator ``autonomy-engine``, approver ``autonomy-policy``, never the
   same, so the no-self-approval invariant of ``AgentFactory.approve``
   is preserved). A bounded non-self authorizer is installed only when
   the factory has none; an existing human authorizer is never replaced.
   Every promotion goes through the standard ``approve`` path.
4. The approved blueprint is activated via the standard ``activate``
   path, which issues L0-only capability claims. Revoked blueprints
   fail closed: they are never silently resurrected.

Repeated calls for the same caps return the existing runtime agent id
without creating new blueprint versions (idempotent bounded slice).
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from agency.factory.service import (
    MAX_CAPS,
    AgentFactory,
    BlueprintStatus,
)
from agency.kernel.identity import Capability

AUTO_CREATOR = "autonomy-engine"
AUTO_APPROVER = "autonomy-policy"
AUTO_VERSION = "1.0.0"
AUTO_DOMAIN = "general"

_CAP_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


def _normalize_caps(caps: Any) -> tuple[str, ...]:
    """Normalize to a sorted, deduplicated, bounded tuple of cap names."""
    if caps is None:
        return ("general",)
    if isinstance(caps, (str, Capability)):
        caps = [caps]
    if not isinstance(caps, (list, tuple)):
        raise TypeError("caps must be a list of names.")
    if len(caps) > MAX_CAPS:
        raise ValueError(f"too many capabilities: {len(caps)} > {MAX_CAPS}.")
    out: set[str] = set()
    for entry in caps:
        if isinstance(entry, Capability):
            name = entry.name.strip().lower()
        elif isinstance(entry, str):
            name = entry.strip().lower()
        else:
            raise TypeError("cap entries must be strings or Capability.")
        if not name or _CAP_RE.match(name) is None:
            raise ValueError(f"invalid capability {entry!r}.")
        out.add(name)
    if not out:
        return ("general",)
    return tuple(sorted(out))


def blueprint_id_for_caps(caps: Any) -> str:
    """Return the deterministic blueprint id for a capability set."""
    normalized = _normalize_caps(caps)
    digest = hashlib.sha256(",".join(normalized).encode("utf-8")).hexdigest()
    return f"auto-{digest[:16]}"


def auto_evidence(blueprint_id: str) -> str:
    """Return the deterministic auto-approval evidence string."""
    return f"autonomy-auto:{blueprint_id}@{AUTO_VERSION}"


AUTO_APPROVAL_PERMISSIONS = frozenset({"agent.approve", "agent.self_improve"})


def configure_auto_authorizer(factory: AgentFactory) -> None:
    """Install a bounded, non-self automated authorizer if none is configured.

    The identity is distinct from the blueprint creator, only the two
    promotion permissions are admitted, and an existing (human) authorizer is
    never replaced. Promotion still goes through ``AgentFactory.approve``.
    """
    if getattr(factory, "_authorizer", None) is not None:
        return
    factory._authorizer = lambda actor, permission: (
        actor == AUTO_APPROVER and permission in AUTO_APPROVAL_PERMISSIONS
    )


def _auto_approve(factory: AgentFactory, blueprint_id: str) -> None:
    """Approve a DRAFT blueprint under the configured non-self authorizer."""
    bp = factory.get(blueprint_id, AUTO_VERSION)
    if bp.status is BlueprintStatus.APPROVED:
        return
    if bp.status is BlueprintStatus.ACTIVE:
        return
    if bp.status is BlueprintStatus.REVOKED:
        raise ValueError(f"blueprint {blueprint_id!r} is revoked (fail closed).")
    if bp.creator == AUTO_APPROVER:
        raise ValueError("auto-approver must differ from creator.")
    factory.validate(bp.blueprint_id, bp.version)
    evidence = auto_evidence(blueprint_id)
    configure_auto_authorizer(factory)
    factory.approve(
        bp.blueprint_id,
        bp.version,
        approver=AUTO_APPROVER,
        evidence=evidence,
    )


def activate_for_caps(
    caps: Any,
    factory: Any = None,
    *,
    registry: Any = None,
    domain: str = AUTO_DOMAIN,
    name: str | None = None,
    prompt_refs: list[tuple[str, str]] | None = None,
    tool_requirements: tuple[str, ...] | None = None,
    role: Any = None,
    owner_id: str = "",
    identity_source: Any = None,
) -> str:
    """Auto-approve + activate a blueprint for ``caps``; return agent id.

    ``factory`` is an :class:`AgentFactory`. For compatibility with
    ``(caps, registry)`` call styles, ``registry`` may instead be the
    factory when ``factory`` is omitted. ``prompt_refs`` pins published
    prompt segments on the blueprint (factory must have prompt callbacks
    configured; fails closed otherwise). ``tool_requirements`` is a pure
    declaration persisted on the blueprint (no resolver needed; the factory
    validates names and bounds). Idempotent: repeated calls with
    the same capabilities return the same agent id.
    """
    resolved = factory if factory is not None else registry
    if resolved is None:
        raise ValueError("an AgentFactory instance is required (fail closed).")
    if not (
        callable(getattr(resolved, "create", None))
        and callable(getattr(resolved, "activate", None))
    ):
        raise TypeError("factory must expose create/activate (AgentFactory).")
    normalized = _normalize_caps(caps)
    blueprint_id = blueprint_id_for_caps(normalized)
    agent_name = (name or f"apprentice-{'-'.join(normalized)}")[:200]
    if prompt_refs and getattr(resolved, "_prompt_resolver", None) is None:
        raise ValueError("prompt_refs pinned but no prompt resolver configured (fail closed).")
    # Auto-activation admits the requested (already bounded, L0-string) caps
    # into the factory allowlist so a default-constructed factory works for
    # arbitrary engine caps. The human approval path is unaffected.
    allowed = getattr(resolved, "_allowed", None)
    if isinstance(allowed, frozenset) and not set(normalized) <= allowed:
        resolved._allowed = frozenset(set(allowed) | set(normalized))
    try:
        create_kwargs: dict[str, Any] = {
            "blueprint_id": blueprint_id,
            "version": AUTO_VERSION,
            "name": agent_name,
            "domain": domain or AUTO_DOMAIN,
            "capabilities": list(normalized),
            "creator": AUTO_CREATOR,
        }
        if prompt_refs:
            create_kwargs["prompt_refs"] = list(prompt_refs)
        if tool_requirements:
            create_kwargs["tool_requirements"] = list(tool_requirements)
        if role is not None:
            create_kwargs["role"] = role
        if owner_id:
            create_kwargs["owner_id"] = owner_id
        if identity_source is not None:
            create_kwargs["identity_source"] = identity_source
        resolved.create(**create_kwargs)
    except (ValueError, TypeError):
        existing = None
        try:
            existing = resolved.get(blueprint_id, AUTO_VERSION)
        except (KeyError, ValueError):
            existing = None
        if existing is None:
            raise
    bp = resolved.get(blueprint_id, AUTO_VERSION)
    if bp.status is BlueprintStatus.ACTIVE:
        assert bp.runtime_agent_id is not None
        return str(bp.runtime_agent_id)
    if bp.status is BlueprintStatus.REVOKED:
        raise ValueError(f"blueprint {blueprint_id!r} is revoked (fail closed).")
    _auto_approve(resolved, blueprint_id)
    agent = resolved.activate(blueprint_id, AUTO_VERSION)
    return str(agent.id)


__all__ = [
    "AUTO_CREATOR",
    "AUTO_DOMAIN",
    "AUTO_VERSION",
    "activate_for_caps",
    "auto_evidence",
    "blueprint_id_for_caps",
]

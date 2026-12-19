"""Operator-only channel profiles and route bindings (offline configuration).

One Butler serves many channels: each provider installation gets a small,
versioned profile (tone preset, purpose, workspace, approved agents) and one
route binding it to an owned thread and destination. This module is the
operator surface: strict models, every row validated before one transaction,
dry run by default.

Nothing here runs from inbound payloads. Grants are made only from an
explicitly approved configuration, never from message text.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from agency.gateway.channel_keys import channel_key
from agency.gateway.contract import GatewayStore

__all__ = [
    "CHANNEL_TONE_CONTEXT_KEY",
    "KNOWN_PROVIDERS",
    "TONE_INSTRUCTIONS",
    "TONE_PRESETS",
    "ChannelConfigError",
    "ChannelConfigSpec",
    "ChannelProfileSpec",
    "ChannelRouteSpec",
    "account_key",
    "apply_channel_config",
    "approve_account",
    "destination_key",
    "list_redacted",
    "register_workspace_thread",
    "revoke_route",
    "route_key",
    "validate_channel_config",
]

# Tone presets are a closed set: style never grants an action or a scope.
TONE_PRESETS = ("warm", "concise", "playful", "professional")
# The only sentences a tone may add to a specialist's trusted instructions.
# Keyed by the closed preset set above, so neither a stored profile nor a
# caller can smuggle arbitrary prompt text into the worker.
TONE_INSTRUCTIONS: dict[str, str] = {
    "warm": "Use friendly, plain language.",
    "concise": "Lead with the answer and use short bullets.",
    "playful": "Use a light, conversational tone.",
    "professional": "Use formal, direct language.",
}
# Reserved task-context key: Butler stamps the route profile's tone here and
# the orchestrator reads it back. It is never accepted from a caller, a
# connector payload or message text.
CHANNEL_TONE_CONTEXT_KEY = "_channel_tone"
# Mirrors the gateway platform set; contract.py re-checks on every write.
KNOWN_PROVIDERS = frozenset({"local", "telegram", "slack", "whatsapp", "discord"})

# Mirrors GatewayStore's bounded identifier contract (private in contract.py).
_BoundedId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
_MAX_PURPOSE = 200


class ChannelConfigError(ValueError):
    """Every problem found before any write; nothing is applied when raised."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        super().__init__("; ".join(self.errors) or "invalid channel configuration")


class ChannelProfileSpec(BaseModel):
    """One small, versioned profile: style and scope, never authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: _BoundedId
    tone: Literal["warm", "concise", "playful", "professional"]
    purpose: str
    workspace: _BoundedId
    agents: tuple[_BoundedId, ...] = Field(min_length=1)

    @field_validator("purpose")
    @classmethod
    def _bounded_purpose(cls, value: str) -> str:
        text = value.strip()
        if not text or len(text) > _MAX_PURPOSE:
            raise ValueError("purpose must be 1-200 non-blank characters")
        return text

    @field_validator("agents")
    @classmethod
    def _unique_agents(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("agents must be unique")
        return value


class ChannelRouteSpec(BaseModel):
    """One provider conversation bound to one profile and one owned thread.

    ``account``, ``chat`` and ``topic`` are raw provider coordinates: they are
    protected routing input, never logged or stored in gateway records
    themselves (opaque installation-scoped keys are stored instead).
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    org: _BoundedId
    provider: str
    installation: _BoundedId
    account: _BoundedId
    chat: _BoundedId
    topic: _BoundedId
    profile: _BoundedId
    owner: _BoundedId
    thread: _BoundedId

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, value: str) -> str:
        if value not in KNOWN_PROVIDERS:
            raise ValueError("unsupported provider")
        return value


class ChannelConfigSpec(BaseModel):
    """The operator import: profiles and the routes that bind them."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    profiles: tuple[ChannelProfileSpec, ...] = ()
    routes: tuple[ChannelRouteSpec, ...] = ()


def account_key(secret: bytes, org: str, provider: str, installation: str, account: str) -> str:
    """Opaque installation-scoped account key; raw provider IDs never enter records."""
    return channel_key(secret, "account", org, provider, installation, account)


def destination_key(
    secret: bytes,
    org: str,
    provider: str,
    installation: str,
    account: str,
    chat: str,
    topic: str,
) -> str:
    """Opaque delivery coordinate key; resolved only through the protected lookup."""
    return channel_key(secret, "destination", org, provider, installation, account, chat, topic)


def route_key(
    secret: bytes,
    org: str,
    provider: str,
    installation: str,
    account: str,
    chat: str,
    topic: str,
) -> str:
    """Stable route identity: org, provider, installation, account, chat and topic."""
    return channel_key(secret, "route", org, provider, installation, account, chat, topic)


def register_workspace_thread(
    store: GatewayStore, *, org: str, workspace: str, owner_id: str, thread_id: str
) -> None:
    """Register one owned thread in a workspace (operator or fixture seeding)."""
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO channel_workspace_threads (org, workspace, owner_id, thread_id)"
            " VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (org, workspace, owner_id, thread_id),
        )


def approve_account(
    store: GatewayStore,
    secret: bytes,
    *,
    org: str,
    provider: str,
    installation: str,
    account: str,
    owner_id: str,
    approved_by: str,
) -> str:
    """Record explicit operator approval for one verified account; returns its key."""
    key = account_key(secret, org, provider, installation, account)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO channel_account_proofs"
            " (org, provider, installation, account_key, owner_id, approved_by)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(org, provider, installation, account_key) DO UPDATE SET"
            " owner_id = excluded.owner_id, approved_by = excluded.approved_by",
            (org, provider, installation, key, owner_id, approved_by),
        )
    return key


def _workspace_thread(
    store: GatewayStore, org: str, workspace: str, owner_id: str, thread_id: str
) -> bool:
    row = store.connection.execute(
        "SELECT 1 FROM channel_workspace_threads"
        " WHERE org = ? AND workspace = ? AND owner_id = ? AND thread_id = ?",
        (org, workspace, owner_id, thread_id),
    ).fetchone()
    return row is not None


def _account_proof(
    store: GatewayStore, org: str, provider: str, installation: str, account: str
) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT owner_id FROM channel_account_proofs"
        " WHERE org = ? AND provider = ? AND installation = ? AND account_key = ?",
        (org, provider, installation, account),
    ).fetchone()
    return row


def _latest_profile(store: GatewayStore, org: str, profile_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT * FROM channel_profiles WHERE org = ? AND id = ? ORDER BY version DESC LIMIT 1",
        (org, profile_id),
    ).fetchone()
    return row


def _active_route(store: GatewayStore, thread_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE thread_id = ? AND active = 1",
        (thread_id,),
    ).fetchone()
    return row


def _route(store: GatewayStore, key: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT * FROM channel_routes WHERE route_key = ?", (key,)
    ).fetchone()
    return row


def _profile_content(profile: ChannelProfileSpec) -> tuple[str, str, str, str]:
    return (
        profile.tone,
        profile.purpose,
        profile.workspace,
        json.dumps(list(profile.agents), separators=(",", ":")),
    )


def _stored_content(row: sqlite3.Row) -> tuple[str, str, str, str]:
    return (row["tone"], row["purpose"], row["workspace"], row["agents_json"])


@dataclass(frozen=True)
class _PlannedRoute:
    spec: ChannelRouteSpec
    key: str
    account: str
    destination: str
    version: int


@dataclass(frozen=True)
class _Plan:
    errors: tuple[str, ...]
    org: str | None
    profile_versions: dict[str, int]
    routes: tuple[_PlannedRoute, ...]


def _plan(store: GatewayStore, config: ChannelConfigSpec, secret: bytes) -> _Plan:
    errors: list[str] = []
    orgs = {route.org for route in config.routes}
    if len(orgs) > 1:
        # Profiles are stored per organization; an operator applies per org.
        errors.append("one import must target a single organization")
        return _Plan(tuple(errors), None, {}, ())
    org = next(iter(orgs)) if orgs else None

    versions: dict[str, int] = {}
    if org is not None:
        for profile in config.profiles:
            latest = _latest_profile(store, org, profile.id)
            if latest is None:
                versions[profile.id] = 1
            elif _stored_content(latest) == _profile_content(profile):
                versions[profile.id] = int(latest["version"])
            else:
                versions[profile.id] = int(latest["version"]) + 1

    planned: list[_PlannedRoute] = []
    seen_routes: set[str] = set()
    thread_claims: dict[str, str] = {}
    for route in config.routes:
        account = account_key(secret, route.org, route.provider, route.installation, route.account)
        destination = destination_key(
            secret,
            route.org,
            route.provider,
            route.installation,
            route.account,
            route.chat,
            route.topic,
        )
        key = route_key(
            secret,
            route.org,
            route.provider,
            route.installation,
            route.account,
            route.chat,
            route.topic,
        )
        if key in seen_routes:
            errors.append(f"duplicate route {key}")
            continue
        seen_routes.add(key)
        declared = next((p for p in config.profiles if p.id == route.profile), None)
        if declared is not None:
            workspace = declared.workspace
            version = versions[route.profile]
        else:
            stored = _latest_profile(store, route.org, route.profile)
            if stored is None:
                errors.append(f"route references unknown profile {route.profile}")
                continue
            workspace = str(stored["workspace"])
            version = int(stored["version"])
        if not _workspace_thread(store, route.org, workspace, route.owner, route.thread):
            errors.append(f"thread {route.thread} is not an owned thread in workspace {workspace}")
        principal = store.resolve_principal(route.provider, account, route.installation)
        if principal is None:
            errors.append(f"installation {route.installation} is not verified")
        elif principal.owner_id != route.owner:
            errors.append(f"installation {route.installation} is bound to another owner")
        proof = _account_proof(store, route.org, route.provider, route.installation, account)
        if proof is None or proof["owner_id"] != route.owner:
            errors.append(f"account for installation {route.installation} is not approved")
        claimed = thread_claims.get(route.thread)
        if claimed is not None and claimed != key:
            errors.append(f"thread {route.thread} would have two active routes")
        thread_claims.setdefault(route.thread, key)
        active = _active_route(store, route.thread)
        if active is not None and active["route_key"] != key:
            errors.append(f"thread {route.thread} already has an active route")
        planned.append(_PlannedRoute(route, key, account, destination, version))
    return _Plan(tuple(errors), org, versions, tuple(planned))


def validate_channel_config(
    store: GatewayStore, config: ChannelConfigSpec, *, secret: bytes
) -> list[str]:
    """Every problem this import would hit, in order; empty means applicable."""
    return list(_plan(store, config, secret).errors)


def list_redacted(store: GatewayStore, *, org: str) -> dict[str, list[dict[str, object]]]:
    """Operator view of one organization: no coordinates, no destinations.

    Provider identifiers and delivery keys live only in the protected lookup;
    this listing is safe to show and never resolves them.
    """
    conn = store.connection
    profiles = [
        {
            "id": row["id"],
            "version": int(row["version"]),
            "tone": row["tone"],
            "purpose": row["purpose"],
            "workspace": row["workspace"],
            "agents": json.loads(row["agents_json"]),
        }
        for row in conn.execute(
            "SELECT id, version, tone, purpose, workspace, agents_json FROM channel_profiles"
            " WHERE org = ? ORDER BY id, version",
            (org,),
        )
    ]
    routes = [
        {
            "route_key": row["route_key"],
            "profile_id": row["profile_id"],
            "version": int(row["version"]),
            "owner": row["owner_id"],
            "thread": row["thread_id"],
            "active": bool(row["active"]),
            "generation": int(row["generation"]),
        }
        for row in conn.execute(
            "SELECT route_key, profile_id, version, owner_id, thread_id, active, generation"
            " FROM channel_routes WHERE org = ? ORDER BY route_key",
            (org,),
        )
    ]
    return {"profiles": profiles, "routes": routes}


def revoke_route(store: GatewayStore, route_key: str) -> bool:
    """Deactivate one route and bump its generation, invalidating pending delivery.

    Returns False when the route is unknown or already inactive.
    """
    with store.transaction() as conn:
        cursor = conn.execute(
            "UPDATE channel_routes SET active = 0, generation = generation + 1"
            " WHERE route_key = ? AND active = 1",
            (route_key,),
        )
    return cursor.rowcount > 0


@dataclass(frozen=True)
class ApplyResult:
    """What a dry run planned, or what an apply wrote."""

    dry_run: bool
    route_keys: tuple[str, ...]
    threads: dict[str, str]


def apply_channel_config(
    store: GatewayStore,
    config: ChannelConfigSpec,
    *,
    secret: bytes,
    apply: bool = False,
) -> ApplyResult:
    """Validate every row, then (only when ``apply``) write them in one transaction.

    Dry run is the default. Raises :class:`ChannelConfigError` with every
    problem found before anything is written. Grants are made here only, from
    the approved configuration - never from inbound payloads.
    """
    plan = _plan(store, config, secret)
    if plan.errors:
        raise ChannelConfigError(plan.errors)
    threads: dict[str, str] = {}
    for route in plan.routes:
        stored = _route(store, route.key)
        # A stored route keeps its thread: history is never split on re-apply.
        threads[route.key] = str(stored["thread_id"]) if stored is not None else route.spec.thread
    result = ApplyResult(
        dry_run=not apply,
        route_keys=tuple(route.key for route in plan.routes),
        threads=threads,
    )
    if not apply or plan.org is None:
        return result
    with store.transaction() as conn:
        for profile in config.profiles:
            version = plan.profile_versions[profile.id]
            exists = conn.execute(
                "SELECT 1 FROM channel_profiles WHERE org = ? AND id = ? AND version = ?",
                (plan.org, profile.id, version),
            ).fetchone()
            if exists is None:
                tone, purpose, workspace, agents_json = _profile_content(profile)
                conn.execute(
                    "INSERT INTO channel_profiles"
                    " (org, id, version, tone, purpose, workspace, agents_json)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (plan.org, profile.id, version, tone, purpose, workspace, agents_json),
                )
        for route in plan.routes:
            spec = route.spec
            conn.execute(
                "INSERT INTO channel_destination_coordinates"
                " (destination, org, provider, installation, account, chat, topic, audience)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'private')"
                " ON CONFLICT(destination) DO UPDATE SET org = excluded.org,"
                " provider = excluded.provider, installation = excluded.installation,"
                " account = excluded.account, chat = excluded.chat, topic = excluded.topic",
                (
                    route.destination,
                    spec.org,
                    spec.provider,
                    spec.installation,
                    spec.account,
                    spec.chat,
                    spec.topic,
                ),
            )
            conn.execute(
                "INSERT INTO channel_routes"
                " (route_key, org, profile_id, version, owner_id, thread_id, destination,"
                "  active, generation)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1)"
                " ON CONFLICT(route_key) DO UPDATE SET"
                " generation = channel_routes.generation"
                " + (CASE WHEN channel_routes.version != excluded.version THEN 1 ELSE 0 END),"
                " version = excluded.version, active = 1",
                (
                    route.key,
                    spec.org,
                    spec.profile,
                    route.version,
                    spec.owner,
                    spec.thread,
                    route.destination,
                ),
            )
            store.bind_account(spec.owner, spec.provider, route.account, spec.installation)
            store.grant_thread_access(spec.owner, spec.thread, route.account, write=True)
            store.allow_destination(spec.owner, spec.thread, spec.provider, route.destination)
    return result

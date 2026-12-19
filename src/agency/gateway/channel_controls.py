"""Owner controls over channel installations and routes.

An owner (a verified bearer principal) may inspect the redacted state of
their own installations, pause or resume one route, and revoke one
installation. Scoping follows the channel ingress:

* the owner identity comes from the authenticated caller, never from the
  path, body or message text;
* an unknown route or installation and one owned by somebody else are the
  same ``AuthorizationError("not_found")`` - no existence oracle;
* resume re-resolves exactly what ingress would resolve now (installation
  principal, account proof, pinned profile, thread grant, one active route
  per thread) before anything is enabled;
* views stay redacted like :func:`agency.gateway.profiles.list_redacted`:
  no raw provider coordinate, account key or destination ever appears.

This module is storage and policy only - no network and no new deps.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from agency.gateway.contract import AuthorizationError, GatewayStore
from agency.gateway.profiles import KNOWN_PROVIDERS, account_key

__all__ = [
    "inspect_installation",
    "inspect_installations",
    "pause_route",
    "resume_route",
    "revoke_installation",
]

# Mirrors GatewayStore's bounded identifier contract (private in contract.py).
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _require_id(value: str, name: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a bounded identifier.")
    return value


def _require_provider(value: str) -> str:
    if value not in KNOWN_PROVIDERS:
        raise ValueError("unsupported provider")
    return value


def _coordinates(store: GatewayStore, destination: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT org, provider, installation, account, chat, topic, audience"
        " FROM channel_destination_coordinates WHERE destination = ?",
        (destination,),
    ).fetchone()
    return row


def _profile_at(store: GatewayStore, org: str, profile_id: str, version: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT tone, purpose, workspace, agents_json FROM channel_profiles"
        " WHERE org = ? AND id = ? AND version = ?",
        (org, profile_id, version),
    ).fetchone()
    return row


def _installation_active(
    store: GatewayStore, owner_id: str, provider: str, installation: str
) -> bool:
    row = store.connection.execute(
        "SELECT 1 FROM gateway_bindings"
        " WHERE owner_id = ? AND platform = ? AND installation_id = ? AND active = 1",
        (owner_id, provider, installation),
    ).fetchone()
    return row is not None


def _active_route_for_thread(store: GatewayStore, thread_id: str) -> str | None:
    row = store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE thread_id = ? AND active = 1",
        (thread_id,),
    ).fetchone()
    return None if row is None else str(row["route_key"])


def _route_view(store: GatewayStore, row: sqlite3.Row, *, owner_id: str) -> dict[str, Any]:
    """One redacted route: profile summary and state, never coordinates."""
    coordinates = _coordinates(store, str(row["destination"]))
    profile = _profile_at(store, str(row["org"]), str(row["profile_id"]), int(row["version"]))
    provider = str(coordinates["provider"]) if coordinates is not None else ""
    installation = str(coordinates["installation"]) if coordinates is not None else ""
    installation_active = bool(provider) and _installation_active(
        store, owner_id, provider, installation
    )
    active = bool(row["active"])
    return {
        "route_key": str(row["route_key"]),
        "org": str(row["org"]),
        "profile_id": str(row["profile_id"]),
        "profile_version": int(row["version"]),
        "tone": str(profile["tone"]) if profile is not None else None,
        "purpose": str(profile["purpose"]) if profile is not None else None,
        "workspace": str(profile["workspace"]) if profile is not None else None,
        "agents": list(json.loads(profile["agents_json"])) if profile is not None else [],
        "thread_id": str(row["thread_id"]),
        "audience": str(coordinates["audience"]) if coordinates is not None else None,
        "active": active,
        "generation": int(row["generation"]),
        # A route is only ever resumable while its installation binding lives.
        "state": "active" if active else ("paused" if installation_active else "revoked"),
    }


def inspect_installations(store: GatewayStore, *, owner_id: str) -> list[dict[str, Any]]:
    """Redacted state of one owner's installations, routes and profiles.

    Installation identity comes from the verified bindings and the routes'
    protected coordinates; the profile summary is the version the route pins.
    No account key, destination or raw provider coordinate is returned.
    """
    owner = _require_id(owner_id, "owner_id")
    conn = store.connection
    bindings = conn.execute(
        "SELECT platform, installation_id, active FROM gateway_bindings"
        " WHERE owner_id = ? ORDER BY platform, installation_id",
        (owner,),
    ).fetchall()
    proof_orgs = {
        (str(row["provider"]), str(row["installation"])): str(row["org"])
        for row in conn.execute(
            "SELECT org, provider, installation FROM channel_account_proofs WHERE owner_id = ?",
            (owner,),
        )
    }
    routes = conn.execute(
        "SELECT r.*, c.provider AS coordinate_provider, c.installation AS coordinate_installation"
        " FROM channel_routes r JOIN channel_destination_coordinates c"
        " ON c.destination = r.destination WHERE r.owner_id = ? ORDER BY r.route_key",
        (owner,),
    ).fetchall()
    grouped: dict[tuple[str, str], dict[str, Any]] = {}

    def group(provider: str, installation: str) -> dict[str, Any]:
        return grouped.setdefault(
            (provider, installation),
            {
                "org": proof_orgs.get((provider, installation)),
                "provider": provider,
                "installation": installation,
                "bound": False,
                "active": False,
                "routes": [],
            },
        )

    for row in bindings:
        if str(row["platform"]) == "local":
            # The loopback owner self-binding is not a channel installation.
            continue
        entry = group(str(row["platform"]), str(row["installation_id"]))
        entry["bound"] = True
        entry["active"] = entry["active"] or bool(row["active"])
    for row in routes:
        entry = group(str(row["coordinate_provider"]), str(row["coordinate_installation"]))
        entry["org"] = str(row["org"])
        entry["routes"].append(_route_view(store, row, owner_id=owner))
    return sorted(
        grouped.values(),
        key=lambda view: (str(view["org"] or ""), str(view["provider"]), str(view["installation"])),
    )


def inspect_installation(
    store: GatewayStore, *, owner_id: str, provider: str, installation: str
) -> dict[str, Any] | None:
    """One owner's installation view, or None when unknown to that owner."""
    owner = _require_id(owner_id, "owner_id")
    if provider not in KNOWN_PROVIDERS:
        return None
    bot = _require_id(installation, "installation")
    return next(
        (
            view
            for view in inspect_installations(store, owner_id=owner)
            if view["provider"] == provider and view["installation"] == bot
        ),
        None,
    )


def pause_route(store: GatewayStore, route_key: str, *, owner_id: str) -> dict[str, Any]:
    """Owner-scoped pause: deactivate one route and invalidate pending delivery.

    Idempotent: pausing an already inactive route changes nothing and does not
    bump the generation again. Raises ``AuthorizationError("not_found")`` for
    an unknown route or one owned by somebody else.
    """
    owner = _require_id(owner_id, "owner_id")
    key = _require_id(route_key, "route_key")
    with store.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM channel_routes WHERE route_key = ? AND owner_id = ?", (key, owner)
        ).fetchone()
        if row is None:
            raise AuthorizationError("not_found")
        if row["active"]:
            conn.execute(
                "UPDATE channel_routes SET active = 0, generation = generation + 1"
                " WHERE route_key = ? AND active = 1",
                (key,),
            )
            row = conn.execute(
                "SELECT * FROM channel_routes WHERE route_key = ?", (key,)
            ).fetchone()
    assert row is not None
    return _route_view(store, row, owner_id=owner)


def resume_route(
    store: GatewayStore, secret: bytes, route_key: str, *, owner_id: str
) -> dict[str, Any]:
    """Owner-scoped resume, rechecking exactly what ingress would resolve now.

    The installation principal, its account proof (through the derived opaque
    account key), the pinned profile version, the thread grant and the
    one-active-route-per-thread rule must all still hold; otherwise nothing is
    enabled and ``AuthorizationError("conflict")`` is raised. Idempotent for an
    already active route. Unknown or foreign is ``not_found``.
    """
    if not isinstance(secret, bytes) or not secret:
        raise ValueError("secret must be non-empty bytes")
    owner = _require_id(owner_id, "owner_id")
    key = _require_id(route_key, "route_key")
    with store.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM channel_routes WHERE route_key = ? AND owner_id = ?", (key, owner)
        ).fetchone()
        if row is None:
            raise AuthorizationError("not_found")
        if not row["active"]:
            coordinates = _coordinates(store, str(row["destination"]))
            profile = _profile_at(
                store, str(row["org"]), str(row["profile_id"]), int(row["version"])
            )
            if coordinates is None or profile is None:
                raise AuthorizationError("conflict")
            if str(coordinates["org"]) != str(row["org"]):
                raise AuthorizationError("conflict")
            if _active_route_for_thread(store, str(row["thread_id"])) is not None:
                raise AuthorizationError("conflict")
            provider = str(coordinates["provider"])
            installation = str(coordinates["installation"])
            opaque = account_key(
                secret, str(row["org"]), provider, installation, str(coordinates["account"])
            )
            principal = store.resolve_principal(provider, opaque, installation)
            if principal is None or principal.owner_id != owner:
                raise AuthorizationError("conflict")
            try:
                store.authorize_thread(
                    owner_id=owner,
                    thread_id=str(row["thread_id"]),
                    principal_id=principal.account_id,
                    platform=provider,
                    destination_id=str(row["destination"]),
                    write=True,
                )
            except AuthorizationError:
                raise AuthorizationError("conflict") from None
            conn.execute(
                "UPDATE channel_routes SET active = 1, generation = generation + 1"
                " WHERE route_key = ? AND active = 0",
                (key,),
            )
            row = conn.execute(
                "SELECT * FROM channel_routes WHERE route_key = ?", (key,)
            ).fetchone()
    assert row is not None
    return _route_view(store, row, owner_id=owner)


def revoke_installation(
    store: GatewayStore, *, owner_id: str, provider: str, installation: str
) -> dict[str, Any]:
    """Owner-scoped permanent disable of one installation.

    Revokes every verified account binding of that installation and
    deactivates each of its routes with a generation bump, so ingress, queued
    jobs and pending delivery all stop immediately. Idempotent while the
    installation still exists; unknown or foreign is ``not_found``.
    """
    owner = _require_id(owner_id, "owner_id")
    provider = _require_provider(provider)
    bot = _require_id(installation, "installation")
    now = _now()
    with store.transaction() as conn:
        routes = conn.execute(
            "SELECT r.route_key FROM channel_routes r"
            " JOIN channel_destination_coordinates c ON c.destination = r.destination"
            " WHERE r.owner_id = ? AND c.provider = ? AND c.installation = ?",
            (owner, provider, bot),
        ).fetchall()
        binding = conn.execute(
            "SELECT 1 FROM gateway_bindings"
            " WHERE owner_id = ? AND platform = ? AND installation_id = ?",
            (owner, provider, bot),
        ).fetchone()
        if not routes and binding is None:
            raise AuthorizationError("not_found")
        for row in routes:
            conn.execute(
                "UPDATE channel_routes SET active = 0, generation = generation + 1"
                " WHERE route_key = ?",
                (str(row["route_key"]),),
            )
        conn.execute(
            "UPDATE gateway_bindings SET active = 0, revoked_at = ?"
            " WHERE owner_id = ? AND platform = ? AND installation_id = ? AND active = 1",
            (now, owner, provider, bot),
        )
    view = inspect_installation(store, owner_id=owner, provider=provider, installation=bot)
    assert view is not None
    return view

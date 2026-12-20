"""Explicit, owner-approved handoff of one admitted channel request.

Task 14 of the channels plan: a project-scoped snapshot can move from one
verified channel route to another only when both routes resolve to the same
owner in the same organization, the handoff is created explicitly by that
owner, and the admitted request keeps its identity - no second request, no
new task and no transcript merge.

A grant is a durable row carrying the approved source snapshot (its content
version and exact excerpt), the target route, organization, project,
approver, expiry and revocation. Every read and the delivery re-verify both
sides (active route, installation principal, account proof, pinned profile,
thread grant); a revoked or expired grant, a changed source or a route that
stopped resolving denies the whole operation.

Delivery is one-way: it records ``delivered_at`` and returns the exact text
plus the target destination for that channel's adapter. It never appends an
event to the source request (a reply is never relayed back by default),
never writes permanent recall, and already delivered text cannot be
recalled - a later revocation only stops further reads.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from agency.gateway.channel_keys import channel_key
from agency.gateway.contract import AuthorizationError, GatewayStore
from agency.gateway.profiles import account_key

__all__ = [
    "DEFAULT_HANDOFF_TTL_S",
    "MAX_HANDOFF_TTL_S",
    "HandoffDelivery",
    "HandoffGrant",
    "HandoffPreview",
    "create_handoff",
    "deliver_handoff",
    "read_handoff",
    "revoke_handoff",
]

# Short-lived by default: a handoff is a one-shot move, not a standing share.
DEFAULT_HANDOFF_TTL_S = 900
MAX_HANDOFF_TTL_S = 86400

# Mirrors GatewayStore's bounded identifier contract (private in contract.py).
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _require_id(value: str, name: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a bounded identifier.")
    return value


@dataclass(frozen=True)
class HandoffGrant:
    """One durable, owner-approved source-to-target handoff."""

    grant_id: str
    request_id: str
    source_route_key: str
    target_route_key: str
    org: str
    project_id: str
    approver: str
    source_version: str
    excerpt: str
    created_at: str
    expires_at: str
    revoked_at: str | None
    delivered_at: str | None

    @property
    def delivered(self) -> bool:
        """True once the snapshot left for the target; it cannot be recalled."""
        return self.delivered_at is not None


@dataclass(frozen=True)
class HandoffPreview:
    """What the approver sees before delivery: exact excerpt and target profile.

    No provider coordinate, account key or destination is included, and no
    other part of the source thread is ever summarized into it.
    """

    grant: HandoffGrant
    source_profile_id: str
    target_profile_id: str
    target_profile_version: int
    target_tone: str
    target_workspace: str
    # Already delivered text cannot be recalled; this is always False.
    recallable: bool = False


@dataclass(frozen=True)
class HandoffDelivery:
    """The delivered snapshot: same request identity, target-side destination."""

    grant_id: str
    request_id: str
    target_route_key: str
    target_destination: str
    text: str
    delivered_at: str
    replayed: bool


@dataclass(frozen=True)
class _Checked:
    grant: HandoffGrant
    source_profile: sqlite3.Row
    target_profile: sqlite3.Row
    target_coordinates: sqlite3.Row


def _inbox(store: GatewayStore, request_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT * FROM channel_inbox WHERE request_id = ?", (request_id,)
    ).fetchone()
    return row


def _route(store: GatewayStore, route_key: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT * FROM channel_routes WHERE route_key = ?", (route_key,)
    ).fetchone()
    return row


def _profile(store: GatewayStore, org: str, profile_id: str, version: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT * FROM channel_profiles WHERE org = ? AND id = ? AND version = ?",
        (org, profile_id, version),
    ).fetchone()
    return row


def _verified_route(
    store: GatewayStore, secret: bytes, route: sqlite3.Row, *, write: bool
) -> sqlite3.Row:
    """Re-resolve one route exactly like ingress; returns its coordinates.

    The protected destination must resolve back to the route's own
    organization, installation and account, the installation principal must
    still be the route owner, its account proof must exist and the pinned
    profile and thread grant must still allow the access. Any miss raises the
    same ``not_found``-style error as ingress: no existence oracle.
    """
    conn = store.connection
    destination = str(route["destination"])
    coordinates: sqlite3.Row | None = conn.execute(
        "SELECT * FROM channel_destination_coordinates WHERE destination = ?", (destination,)
    ).fetchone()
    if coordinates is None:
        raise AuthorizationError("not_found")
    org = str(route["org"])
    owner = str(route["owner_id"])
    if str(coordinates["org"]) != org:
        raise AuthorizationError("not_found")
    provider = str(coordinates["provider"])
    installation = str(coordinates["installation"])
    opaque = account_key(secret, org, provider, installation, str(coordinates["account"]))
    principal = store.resolve_principal(provider, opaque, installation)
    if principal is None or principal.owner_id != owner:
        raise AuthorizationError("unbound_principal")
    proof = conn.execute(
        "SELECT owner_id FROM channel_account_proofs"
        " WHERE org = ? AND provider = ? AND installation = ? AND account_key = ?",
        (org, provider, installation, opaque),
    ).fetchone()
    if proof is None or str(proof["owner_id"]) != owner:
        raise AuthorizationError("unbound_principal")
    if _profile(store, org, str(route["profile_id"]), int(route["version"])) is None:
        raise AuthorizationError("thread_not_allowed")
    store.authorize_thread(
        owner_id=owner,
        thread_id=str(route["thread_id"]),
        principal_id=principal.account_id,
        platform=provider,
        destination_id=destination,
        write=write,
    )
    return coordinates


def _grant_from_row(row: sqlite3.Row) -> HandoffGrant:
    return HandoffGrant(
        grant_id=str(row["grant_id"]),
        request_id=str(row["request_id"]),
        source_route_key=str(row["source_route_key"]),
        target_route_key=str(row["target_route_key"]),
        org=str(row["org"]),
        project_id=str(row["project_id"]),
        approver=str(row["approver"]),
        source_version=str(row["source_version"]),
        excerpt=str(row["excerpt"]),
        created_at=str(row["created_at"]),
        expires_at=str(row["expires_at"]),
        revoked_at=None if row["revoked_at"] is None else str(row["revoked_at"]),
        delivered_at=None if row["delivered_at"] is None else str(row["delivered_at"]),
    )


def _grant_row(store: GatewayStore, grant_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = store.connection.execute(
        "SELECT * FROM channel_handoffs WHERE grant_id = ?", (grant_id,)
    ).fetchone()
    if row is None:
        raise AuthorizationError("not_found")
    return row


def _check(store: GatewayStore, secret: bytes, row: sqlite3.Row) -> _Checked:
    """Re-verify both sides now; any miss denies the whole operation."""
    grant = _grant_from_row(row)
    if grant.revoked_at is not None or grant.expires_at <= _now():
        # Expired and revoked are the same denial for a caller.
        raise AuthorizationError("revoked")
    request = store.get_request(grant.request_id)
    if request is None or request.owner_id != grant.approver:
        raise AuthorizationError("not_found")
    if request.fingerprint != grant.source_version:
        # The approved snapshot is no longer the admitted content.
        raise AuthorizationError("conflict")
    inbox = _inbox(store, grant.request_id)
    if inbox is None or str(inbox["route_key"]) != grant.source_route_key:
        raise AuthorizationError("not_found")
    source = _route(store, grant.source_route_key)
    target = _route(store, grant.target_route_key)
    if source is None or target is None:
        raise AuthorizationError("not_found")
    for route in (source, target):
        if str(route["owner_id"]) != grant.approver or str(route["org"]) != grant.org:
            raise AuthorizationError("not_found")
        if not route["active"]:
            raise AuthorizationError("revoked")
    _verified_route(store, secret, source, write=False)
    target_coordinates = _verified_route(store, secret, target, write=True)
    source_profile = _profile(store, grant.org, str(source["profile_id"]), int(source["version"]))
    target_profile = _profile(store, grant.org, str(target["profile_id"]), int(target["version"]))
    if source_profile is None or target_profile is None:
        raise AuthorizationError("thread_not_allowed")
    return _Checked(
        grant=grant,
        source_profile=source_profile,
        target_profile=target_profile,
        target_coordinates=target_coordinates,
    )


def create_handoff(
    store: GatewayStore,
    secret: bytes,
    *,
    request_id: str,
    target_route_key: str,
    approver: str,
    ttl_s: int = DEFAULT_HANDOFF_TTL_S,
) -> HandoffGrant:
    """Create (or return) the explicit handoff of one admitted request.

    Both routes must be active and verified for ``approver`` - the owner of
    the request and of both routes - in one organization. The approved
    excerpt is snapshotted here; later reads never re-read the thread.
    Idempotent per ``(request, target route)``: an existing grant is returned
    unchanged, so a revoked grant stays revoked and a delivered one stays
    delivered.
    """
    if not isinstance(secret, bytes) or not secret:
        raise ValueError("secret must be non-empty bytes")
    if type(ttl_s) is not int or not 1 <= ttl_s <= MAX_HANDOFF_TTL_S:
        raise ValueError("ttl_s out of range")
    approver_id = _require_id(approver, "approver")
    target_key = _require_id(target_route_key, "target_route_key")
    with store.transaction():
        request = store.get_request(request_id)
        if request is None:
            raise AuthorizationError("not_found")
        inbox = _inbox(store, request.request_id)
        if inbox is None:
            raise AuthorizationError("not_found")
        source = _route(store, str(inbox["route_key"]))
        target = _route(store, target_key)
        if source is None or target is None:
            raise AuthorizationError("not_found")
        if source["route_key"] == target["route_key"]:
            raise AuthorizationError("conflict")
        if request.owner_id != approver_id:
            raise AuthorizationError("not_found")
        for route in (source, target):
            if str(route["owner_id"]) != approver_id:
                raise AuthorizationError("not_found")
            if str(route["org"]) != str(source["org"]):
                # A handoff never crosses an organization boundary.
                raise AuthorizationError("not_found")
            if not route["active"]:
                raise AuthorizationError("revoked")
        _verified_route(store, secret, source, write=False)
        _verified_route(store, secret, target, write=True)
        source_profile = _profile(
            store, str(source["org"]), str(source["profile_id"]), int(source["version"])
        )
        if source_profile is None:
            raise AuthorizationError("thread_not_allowed")

        excerpt = str(inbox["task_text"])
        if hashlib.sha256(excerpt.encode("utf-8")).hexdigest() != request.fingerprint:
            # The stored text and the admitted fingerprint disagree: never
            # approve a snapshot that is not exactly the admitted content.
            raise AuthorizationError("conflict")
        grant_id = channel_key(secret, "handoff", request.request_id, target_key)
        now = datetime.now(UTC)
        expires = (now + timedelta(seconds=ttl_s)).isoformat()
        store.connection.execute(
            "INSERT INTO channel_handoffs"
            " (grant_id, request_id, source_route_key, target_route_key, org, project_id,"
            "  approver, source_version, excerpt, created_at, expires_at, revoked_at,"
            "  delivered_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)"
            " ON CONFLICT(grant_id) DO NOTHING",
            (
                grant_id,
                request.request_id,
                str(source["route_key"]),
                target_key,
                str(source["org"]),
                request.project_id or str(source_profile["workspace"]),
                approver_id,
                request.fingerprint,
                excerpt,
                now.isoformat(),
                expires,
            ),
        )
        row = _grant_row(store, grant_id)
    return _grant_from_row(row)


def read_handoff(
    store: GatewayStore, secret: bytes, *, grant_id: str, owner_id: str
) -> HandoffPreview:
    """Preview one grant: exact excerpt, target profile, delivery state.

    Both sides are re-verified now; a revoked or expired grant, a changed
    source or a route that no longer resolves raises instead of previewing.
    Only the grant's own approver can read it.
    """
    owner = _require_id(owner_id, "owner_id")
    row = _grant_row(store, _require_id(grant_id, "grant_id"))
    if str(row["approver"]) != owner:
        raise AuthorizationError("not_found")
    checked = _check(store, secret, row)
    grant = checked.grant
    return HandoffPreview(
        grant=grant,
        source_profile_id=str(checked.source_profile["id"]),
        target_profile_id=str(checked.target_profile["id"]),
        target_profile_version=int(checked.target_profile["version"]),
        target_tone=str(checked.target_profile["tone"]),
        target_workspace=str(checked.target_profile["workspace"]),
        recallable=False,
    )


def deliver_handoff(
    store: GatewayStore, secret: bytes, *, grant_id: str, owner_id: str
) -> HandoffDelivery:
    """Move the approved snapshot to the target channel, once.

    The delivery is recorded on the grant (``delivered_at``) and returned with
    the target destination for that channel's adapter. Nothing is appended to
    the source request's events, so no reply is relayed back to the source
    channel by default; no new request or task is created; no memory is
    written. A repeated call replays the same delivery; a revoked or expired
    grant refuses even that.
    """
    owner = _require_id(owner_id, "owner_id")
    with store.transaction():
        row = _grant_row(store, _require_id(grant_id, "grant_id"))
        if str(row["approver"]) != owner:
            raise AuthorizationError("not_found")
        checked = _check(store, secret, row)
        grant = checked.grant
        target_destination = str(checked.target_coordinates["destination"])
        if grant.delivered_at is not None:
            return HandoffDelivery(
                grant_id=grant.grant_id,
                request_id=grant.request_id,
                target_route_key=grant.target_route_key,
                target_destination=target_destination,
                text=grant.excerpt,
                delivered_at=grant.delivered_at,
                replayed=True,
            )
        now = _now()
        cursor = store.connection.execute(
            "UPDATE channel_handoffs SET delivered_at = ?"
            " WHERE grant_id = ? AND delivered_at IS NULL AND revoked_at IS NULL"
            " AND expires_at > ?",
            (now, grant.grant_id, now),
        )
        current = store.connection.execute(
            "SELECT delivered_at FROM channel_handoffs WHERE grant_id = ?", (grant.grant_id,)
        ).fetchone()
    if cursor.rowcount != 1:
        # A concurrent revocation or expiry won: never deliver after it.
        if current is not None and current["delivered_at"] is not None:
            return HandoffDelivery(
                grant_id=grant.grant_id,
                request_id=grant.request_id,
                target_route_key=grant.target_route_key,
                target_destination=target_destination,
                text=grant.excerpt,
                delivered_at=str(current["delivered_at"]),
                replayed=True,
            )
        raise AuthorizationError("revoked")
    return HandoffDelivery(
        grant_id=grant.grant_id,
        request_id=grant.request_id,
        target_route_key=grant.target_route_key,
        target_destination=target_destination,
        text=grant.excerpt,
        delivered_at=now,
        replayed=False,
    )


def revoke_handoff(store: GatewayStore, *, grant_id: str, owner_id: str) -> HandoffGrant:
    """Owner-scoped, durable revocation: no further read or delivery.

    Already delivered text stays delivered - the grant keeps its
    ``delivered_at`` and the excerpt is never erased. Revoking an already
    revoked grant changes nothing; unknown or foreign is ``not_found``.
    """
    owner = _require_id(owner_id, "owner_id")
    key = _require_id(grant_id, "grant_id")
    with store.transaction() as conn:
        row = conn.execute("SELECT * FROM channel_handoffs WHERE grant_id = ?", (key,)).fetchone()
        if row is None or str(row["approver"]) != owner:
            raise AuthorizationError("not_found")
        if row["revoked_at"] is None:
            conn.execute(
                "UPDATE channel_handoffs SET revoked_at = ?"
                " WHERE grant_id = ? AND revoked_at IS NULL",
                (_now(), key),
            )
            row = conn.execute(
                "SELECT * FROM channel_handoffs WHERE grant_id = ?", (key,)
            ).fetchone()
    assert row is not None
    return _grant_from_row(row)

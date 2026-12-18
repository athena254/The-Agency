"""Private channel ingress: verify the installation, resolve the route.

A trusted connector (a provider webhook after its own signature check, or a
poller) presents a dedicated installation credential plus the
provider-verified account, chat, topic, event ID and text. Installation and
organization come from the credential; the route, current principal, thread
and destination are resolved from operator configuration. Nothing in the
payload grants a scope, selects an owner or overrides a destination.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agency.gateway.channel_keys import channel_key
from agency.gateway.contract import (
    AuthorizationError,
    GatewayStore,
    RequestRecord,
    status_link,
)
from agency.gateway.profiles import KNOWN_PROVIDERS, account_key, route_key

__all__ = [
    "DEFAULT_RECEIPT_DEADLINE_S",
    "DEFAULT_TOKENS_ENV_VAR",
    "ChannelIngressReceipt",
    "ChannelRequestPayload",
    "InstallationAuthError",
    "InstallationCredential",
    "InstallationRegistry",
    "ResolvedChannelRoute",
    "intake_channel_request",
    "read_channel_request",
    "recheck_channel_scope",
    "resolve_channel_route",
]

DEFAULT_TOKENS_ENV_VAR = "BUTLER_CHANNEL_TOKENS"
# How long an admitted request may wait for a worker before it is overdue.
DEFAULT_RECEIPT_DEADLINE_S = 300
_MAX_RECEIPT_DEADLINE_S = 3600
_MIN_TOKEN_CHARS = 24
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"


class InstallationAuthError(Exception):
    """The presented installation credential is missing or unknown."""


@dataclass(frozen=True)
class InstallationCredential:
    """A dedicated connector identity: one installation inside one org.

    It is not an Agency owner principal: it can only reach the private
    channel ingress, never the local owner APIs.
    """

    org: str
    provider: str
    installation: str


class InstallationRegistry:
    """In-memory index of per-installation credentials (constant-time match)."""

    def __init__(self, entries: list[tuple[str, InstallationCredential]]) -> None:
        self._entries = list(entries)

    @classmethod
    def from_env(cls, env_var: str = DEFAULT_TOKENS_ENV_VAR) -> InstallationRegistry | None:
        """Load from the JSON file named by ``env_var``; ``None`` when unset."""
        path = os.environ.get(env_var, "").strip()
        if not path:
            return None
        return cls.load(path)

    @classmethod
    def load(cls, path: str | Path) -> InstallationRegistry:
        """Parse and validate one installation credential file.

        Format::

            [{"token": "…", "org": "o1", "provider": "telegram", "installation": "botA"}]
        """
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise TypeError("channel token file must be a JSON array")
        entries: list[tuple[str, InstallationCredential]] = []
        seen_tokens: set[str] = set()
        seen_installations: set[tuple[str, str, str]] = set()
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                raise TypeError(f"entry {index} must be an object")
            token = item.get("token")
            org = item.get("org")
            provider = item.get("provider")
            installation = item.get("installation")
            if not isinstance(token, str) or len(token) < _MIN_TOKEN_CHARS:
                raise ValueError(f"entry {index} token missing/short")
            if not (
                isinstance(org, str)
                and isinstance(provider, str)
                and isinstance(installation, str)
                and all(_ID_RE.fullmatch(value) for value in (org, provider, installation))
            ):
                raise ValueError(f"entry {index} installation identity invalid")
            identity = (org, provider, installation)
            if provider not in KNOWN_PROVIDERS:
                raise ValueError(f"entry {index} unknown provider")
            if token in seen_tokens:
                raise ValueError(f"entry {index} duplicate token")
            if identity in seen_installations:
                raise ValueError(f"entry {index} duplicate installation")
            seen_tokens.add(token)
            seen_installations.add(identity)
            entries.append((token, InstallationCredential(org, provider, installation)))
        return cls(entries)

    def authenticate(self, authorization: str | None) -> InstallationCredential:
        """Resolve one installation from its bearer credential; fail closed."""
        if not self._entries:
            raise InstallationAuthError("no installation credentials configured")
        presented: str | None = None
        if isinstance(authorization, str):
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                presented = token.strip()
        if presented is not None:
            for token, credential in self._entries:
                if secrets.compare_digest(presented, token):
                    return credential
        raise InstallationAuthError("invalid or missing installation credential")


class ChannelRequestPayload(BaseModel):
    """What a trusted connector supplies after verifying the provider event.

    ``extra="forbid"`` is the boundary: owner, permissions, callback, style,
    workspace, thread, raw context, installation and destination overrides
    are not part of the contract and are rejected, never ignored.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    account: str = Field(pattern=_ID_PATTERN, description="Provider-verified sender account.")
    chat: str = Field(pattern=_ID_PATTERN, description="Verified conversation/chat ID.")
    topic: str = Field(
        default="root", pattern=_ID_PATTERN, description="Topic/thread ID or 'root'."
    )
    event_id: str = Field(pattern=_ID_PATTERN, description="Provider event/update ID.")
    text: str = Field(min_length=1, description="Verified message text.")


@dataclass(frozen=True)
class ResolvedChannelRoute:
    """Exactly one active operator-bound route for a verified conversation."""

    route_key: str
    org: str
    profile_id: str
    profile_version: int
    generation: int
    owner_id: str
    thread_id: str
    destination: str
    account_key: str


@dataclass(frozen=True)
class ChannelIngressReceipt:
    """Opaque reference for one durably admitted channel request."""

    request_id: str
    status_link: str
    state: str
    thread_id: str
    replayed: bool


def resolve_channel_route(
    store: GatewayStore,
    secret: bytes,
    *,
    org: str,
    provider: str,
    installation: str,
    account: str,
    chat: str,
    topic: str,
) -> ResolvedChannelRoute:
    """Resolve the exact active route, principal, thread and destination.

    Any unknown, inactive or ambiguous binding raises
    :class:`AuthorizationError` before a caller can write anything.
    """
    conn = store.connection
    key = route_key(secret, org, provider, installation, account, chat, topic)
    row = conn.execute("SELECT * FROM channel_routes WHERE route_key = ?", (key,)).fetchone()
    if row is None:
        raise AuthorizationError("not_found")
    if not row["active"]:
        raise AuthorizationError("revoked")
    thread_id = str(row["thread_id"])
    competing = conn.execute(
        "SELECT COUNT(*) FROM channel_routes WHERE thread_id = ? AND active = 1", (thread_id,)
    ).fetchone()
    if int(competing[0]) != 1:
        # Two active routes for one thread are ambiguous: deny, never pick one.
        raise AuthorizationError("conflict")
    destination = str(row["destination"])
    coordinates = conn.execute(
        "SELECT org, provider, installation, account, chat, topic"
        " FROM channel_destination_coordinates WHERE destination = ?",
        (destination,),
    ).fetchone()
    if coordinates is None or (
        str(coordinates["org"]),
        str(coordinates["provider"]),
        str(coordinates["installation"]),
        str(coordinates["account"]),
        str(coordinates["chat"]),
        str(coordinates["topic"]),
    ) != (org, provider, installation, account, chat, topic):
        raise AuthorizationError("destination_not_allowed")
    profile = conn.execute(
        "SELECT tone FROM channel_profiles WHERE org = ? AND id = ? AND version = ?",
        (org, row["profile_id"], row["version"]),
    ).fetchone()
    if profile is None:
        raise AuthorizationError("thread_not_allowed")
    opaque_account = account_key(secret, org, provider, installation, account)
    principal = store.resolve_principal(provider, opaque_account, installation)
    if principal is None or principal.owner_id != row["owner_id"]:
        raise AuthorizationError("unbound_principal")
    store.authorize_thread(
        owner_id=principal.owner_id,
        thread_id=thread_id,
        principal_id=principal.account_id,
        platform=provider,
        destination_id=destination,
        write=True,
    )
    return ResolvedChannelRoute(
        route_key=key,
        org=org,
        profile_id=str(row["profile_id"]),
        profile_version=int(row["version"]),
        generation=int(row["generation"]),
        owner_id=principal.owner_id,
        thread_id=thread_id,
        destination=destination,
        account_key=opaque_account,
    )


def intake_channel_request(
    store: GatewayStore,
    *,
    secret: bytes,
    credential: InstallationCredential,
    payload: ChannelRequestPayload,
    deadline_s: int = DEFAULT_RECEIPT_DEADLINE_S,
) -> ChannelIngressReceipt:
    """Admit one verified channel event behind its resolved route.

    The request key namespaces the resolved route (org, provider,
    installation, account, chat and topic) and the provider event, so the
    same sender and event on two bots never share a receipt. Text is excluded
    from the key and compared as a separate content fingerprint on replay
    (changed content is a conflict).

    The request, its acknowledgement and the inbox row commit in one SQLite
    transaction before the receipt is returned; a failure leaves none. No
    turn is started here, and a replay never starts a queued task.
    """
    if type(deadline_s) is not int or not 1 <= deadline_s <= _MAX_RECEIPT_DEADLINE_S:
        raise ValueError("deadline_s out of range")
    # One store unit: route resolution reads and the admission write are
    # serialized on the shared connection, so concurrent submissions of the
    # same event cannot interleave their statements.
    with store.transaction():
        resolved = resolve_channel_route(
            store,
            secret,
            org=credential.org,
            provider=credential.provider,
            installation=credential.installation,
            account=payload.account,
            chat=payload.chat,
            topic=payload.topic,
        )
        request_id = channel_key(secret, "request", resolved.route_key, payload.event_id)
        fingerprint = hashlib.sha256(payload.text.encode("utf-8")).hexdigest()
        deadline = (datetime.now(UTC) + timedelta(seconds=deadline_s)).isoformat()
        record, replayed = store.admit_inbox_request(
            request_id=request_id,
            fingerprint=fingerprint,
            owner_id=resolved.owner_id,
            platform=credential.provider,
            sender_id=resolved.account_key,
            conversation_id=resolved.destination,
            thread_id=resolved.thread_id,
            destination_id=resolved.destination,
            installation_id=credential.installation,
            route_key=resolved.route_key,
            generation=resolved.generation,
            profile_version=resolved.profile_version,
            event_key=payload.event_id,
            task_text=payload.text,
            deadline=deadline,
        )
        state = record.state
        thread_id = resolved.thread_id
    return ChannelIngressReceipt(
        request_id=request_id,
        status_link=status_link(request_id),
        state=state,
        thread_id=thread_id,
        replayed=replayed,
    )


def read_channel_request(
    store: GatewayStore, *, credential: InstallationCredential, request_id: str
) -> dict[str, Any]:
    """Status for one request, only inside the presenting installation's scope.

    The installation, sender and original conversation (including topic) are
    re-resolved now; a request from another installation, organization or
    sender - or one whose route no longer exists - is indistinguishable from
    an unknown one.
    """
    if _ID_RE.fullmatch(request_id) is None:
        raise AuthorizationError("not_found")
    record = store.get_request(request_id)
    if (
        record is None
        or record.platform != credential.provider
        or record.installation_id != credential.installation
    ):
        raise AuthorizationError("not_found")
    recheck_channel_scope(
        store,
        record,
        org=credential.org,
        provider=credential.provider,
        installation=credential.installation,
        owner_id=record.owner_id,
    )
    return store.status(request_id)


def recheck_channel_scope(
    store: GatewayStore,
    record: RequestRecord,
    *,
    org: str | None,
    provider: str,
    installation: str,
    owner_id: str,
) -> None:
    """Re-resolve the installation, sender and original conversation (topic).

    The stored destination resolves back to its protected provider
    coordinates (topic included), the sender must still be the same verified
    principal and the original route must still be the active one for this
    thread. Every miss raises the same ``not_found``: no existence oracle.
    """
    conn = store.connection
    coordinates = conn.execute(
        "SELECT org, provider, installation FROM channel_destination_coordinates"
        " WHERE destination = ?",
        (record.destination,),
    ).fetchone()
    if coordinates is None:
        raise AuthorizationError("not_found")
    coordinate_org = str(coordinates["org"])
    if (
        str(coordinates["provider"]) != provider
        or str(coordinates["installation"]) != installation
        or (org is not None and coordinate_org != org)
    ):
        raise AuthorizationError("not_found")
    principal = store.resolve_principal(provider, record.sender_id, installation)
    if principal is None or principal.owner_id != owner_id:
        raise AuthorizationError("not_found")
    route = conn.execute(
        "SELECT route_key, org, owner_id, active FROM channel_routes"
        " WHERE destination = ? AND thread_id = ?",
        (record.destination, record.thread_id),
    ).fetchone()
    if (
        route is None
        or not route["active"]
        or str(route["org"]) != coordinate_org
        or str(route["owner_id"]) != owner_id
    ):
        raise AuthorizationError("not_found")
    inbox = conn.execute(
        "SELECT route_key FROM channel_inbox WHERE request_id = ?", (record.request_id,)
    ).fetchone()
    if inbox is not None and str(inbox["route_key"]) != str(route["route_key"]):
        # The original route (topic included) is not this thread's route now.
        raise AuthorizationError("not_found")
    store.authorize_thread(
        owner_id=owner_id,
        thread_id=record.thread_id,
        principal_id=principal.account_id,
        platform=provider,
        destination_id=record.destination,
    )

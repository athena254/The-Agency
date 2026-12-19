"""Discord HTTP interactions over the private channel ingress.

A Discord interaction is authenticated by the application's Ed25519 key, not
by a bearer token: the hook path names one candidate installation and only
that installation's configured public key can verify the signed request. The
verified payload's application identity must then match the same
installation; guild or DM, channel and invoking user are matched by resolving
the operator-bound route. Nothing in the payload grants a scope or selects an
owner.

Commands::

    /ask text                    admit one durable channel request
    /status reference [page]     show the private result of that request
    /cancel reference            record durable cancellation intent

The interaction ID is the provider event identity, so a replayed interaction
converges on one request while changed text under the same ID conflicts. The
one-time interaction token is never parsed into a field, stored or reused: a
result is retrieved by a fresh private status interaction, which is why a
result that finishes after the token's 15-minute lifetime is still readable.
Every reply is ephemeral (type 4, flags 64), mention-suppressed and paged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import structlog
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agency.gateway.channel_ingress import (
    DEFAULT_RECEIPT_DEADLINE_S,
    ChannelRequestPayload,
    InstallationCredential,
    intake_channel_request,
    read_channel_request,
    resolve_channel_route,
)
from agency.gateway.contract import AuthorizationError, GatewayStore

__all__ = [
    "DISCORD_MAX_CONTENT",
    "EPHEMERAL_FLAG",
    "DiscordInstallation",
    "DiscordInstallations",
    "DiscordInteraction",
    "DiscordInteractions",
    "DiscordPayloadError",
    "DiscordReply",
    "DiscordVerificationError",
    "paginate_content",
    "parse_interaction",
    "verify_discord_request",
]

log = structlog.get_logger(__name__)

# Discord's message content limit and interaction response types.
DISCORD_MAX_CONTENT = 2000
EPHEMERAL_FLAG = 64
_PING = 1
_APPLICATION_COMMAND = 2
_CHANNEL_MESSAGE_WITH_SOURCE = 4
# Leave room for a page header and the paging hint inside one response.
_PAGE_LIMIT = DISCORD_MAX_CONTENT - 64
_MAX_ASK_CHARS = 4000
_MAX_PAGE = 1000

# Mirrors the bounded identifier contract of the channel ingress: provider
# IDs and references are opaque tokens, never free text.
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_COMMANDS = frozenset({"ask", "status", "cancel"})
_USAGE = "Usage: `/ask text`, `/status reference [page]` or `/cancel reference`."
_DENIED = "This conversation is not authorized for Agency commands."
_UNKNOWN_REF = "Unknown reference."
_UNAVAILABLE = "The Agency is unavailable right now; try again."


class DiscordVerificationError(ValueError):
    """The request does not carry one valid Ed25519 signature for its path."""


class DiscordPayloadError(ValueError):
    """A verified Discord interaction is not one unambiguous command."""


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True)
class DiscordInstallation:
    """One Discord application installation: public key plus declared identity.

    ``org`` and ``installation`` name the channel tenant this webhook acts
    for; ``application_id`` is the provider identity every verified payload
    must match. ``public_key`` is the raw 32-byte Ed25519 key Discord shows in
    the application settings.
    """

    org: str
    installation: str
    application_id: str
    public_key: bytes

    def __post_init__(self) -> None:
        _require_text(self.org, "org")
        _require_text(self.installation, "installation")
        _require_text(self.application_id, "application_id")
        if not isinstance(self.public_key, bytes) or len(self.public_key) != 32:
            raise ValueError("public_key must be 32 raw Ed25519 bytes")


class DiscordInstallations:
    """In-memory index of Discord installations keyed by their hook path name."""

    def __init__(self, entries: Iterable[DiscordInstallation]) -> None:
        by_name: dict[str, DiscordInstallation] = {}
        for entry in entries:
            if not isinstance(entry, DiscordInstallation):
                raise TypeError("entries must be DiscordInstallation values")
            if entry.installation in by_name:
                raise ValueError(f"duplicate Discord installation {entry.installation}")
            by_name[entry.installation] = entry
        self._by_name = by_name

    def get(self, installation: str) -> DiscordInstallation | None:
        """The candidate installation for one hook path; None when unknown."""
        return self._by_name.get(installation)


@dataclass(frozen=True)
class DiscordInteraction:
    """Verified provider identity of one interaction.

    ``token`` is deliberately absent: it is a one-time capability this module
    never needs, so it cannot be stored by accident.
    """

    application_id: str
    interaction_id: str
    interaction_type: int
    guild_id: str | None
    channel_id: str | None
    user_id: str | None
    command: str | None
    options: Mapping[str, str | int]

    @property
    def topic(self) -> str:
        """The route topic: the guild ID, or ``dm`` for a direct message."""
        return self.guild_id if self.guild_id is not None else "dm"


@dataclass(frozen=True)
class DiscordReply:
    """One provider answer: HTTP status plus an optional interaction body."""

    status_code: int
    body: dict[str, Any] | None = None


def verify_discord_request(
    *,
    public_key: bytes,
    timestamp: str | None,
    signature: str | None,
    raw_body: bytes,
) -> None:
    """Verify X-Signature-Ed25519 over timestamp bytes followed by the raw body.

    Discord signs ``timestamp + body`` with the application's Ed25519 key and
    sends the signature hex-encoded. Missing, malformed or wrong-key material
    raises :class:`DiscordVerificationError`; the caller maps it to 401.
    """
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise DiscordVerificationError("public key unavailable")
    if not timestamp or not signature:
        raise DiscordVerificationError("missing signature headers")
    if not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 20:
        raise DiscordVerificationError("invalid timestamp")
    if not signature.isascii() or len(signature) != 128:
        raise DiscordVerificationError("invalid signature")
    try:
        signature_bytes = bytes.fromhex(signature)
    except ValueError:
        raise DiscordVerificationError("invalid signature") from None
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature_bytes, timestamp.encode() + raw_body
        )
    except InvalidSignature:
        raise DiscordVerificationError("signature mismatch") from None


def _required_id(value: object, name: str) -> str:
    if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
        raise DiscordPayloadError(f"invalid {name}")
    return value


def _optional_id(value: object, name: str) -> str | None:
    return None if value is None else _required_id(value, name)


def _user_id(user: object) -> str:
    if not isinstance(user, dict):
        raise DiscordPayloadError("missing user")
    return _required_id(user.get("id"), "user.id")


def _parse_options(raw: object) -> dict[str, str | int]:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise DiscordPayloadError("options must be a list")
    options: dict[str, str | int] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise DiscordPayloadError("option must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise DiscordPayloadError("missing option name")
        if name in options:
            raise DiscordPayloadError(f"duplicate option {name}")
        value = item.get("value")
        if isinstance(value, bool) or not isinstance(value, str | int):
            raise DiscordPayloadError(f"invalid option {name}")
        options[name] = value
    return options


def parse_interaction(raw_body: bytes) -> DiscordInteraction:
    """Parse a verified interaction body; never carries the interaction token.

    Called only after :func:`verify_discord_request`. PING needs no context;
    an application command must name a command and carry the guild-or-DM
    context, channel and invoking user ID.
    """
    try:
        raw: object = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DiscordPayloadError("body is not JSON") from None
    if not isinstance(raw, dict):
        raise DiscordPayloadError("interaction must be an object")
    interaction_type = raw.get("type")
    if isinstance(interaction_type, bool) or not isinstance(interaction_type, int):
        raise DiscordPayloadError("missing type")
    application_id = _required_id(raw.get("application_id"), "application_id")
    interaction_id = _required_id(raw.get("id"), "id")
    if interaction_type == _PING:
        return DiscordInteraction(
            application_id=application_id,
            interaction_id=interaction_id,
            interaction_type=_PING,
            guild_id=None,
            channel_id=None,
            user_id=None,
            command=None,
            options={},
        )
    if interaction_type != _APPLICATION_COMMAND:
        raise DiscordPayloadError("unsupported interaction type")
    data = raw.get("data")
    if not isinstance(data, dict):
        raise DiscordPayloadError("missing data")
    command = data.get("name")
    if not isinstance(command, str) or not command.strip():
        raise DiscordPayloadError("missing command name")
    guild_id = _optional_id(raw.get("guild_id"), "guild_id")
    channel_id = _required_id(raw.get("channel_id"), "channel_id")
    # In a guild the invoking member.user.id is authoritative; a DM has no
    # member and uses user.id. Never fall back from one to the other.
    if guild_id is not None:
        member = raw.get("member")
        user = member.get("user") if isinstance(member, dict) else None
    else:
        user = raw.get("user")
    user_id = _user_id(user)
    return DiscordInteraction(
        application_id=application_id,
        interaction_id=interaction_id,
        interaction_type=_APPLICATION_COMMAND,
        guild_id=guild_id,
        channel_id=channel_id,
        user_id=user_id,
        command=command.strip(),
        options=_parse_options(data.get("options")),
    )


def paginate_content(text: str, limit: int = DISCORD_MAX_CONTENT) -> tuple[str, ...]:
    """Split text into provider-sized pages, preferring line boundaries."""
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive int")
    remaining = text.strip("\n")
    if not remaining:
        return ("",)
    pages: list[str] = []
    while remaining:
        if len(remaining) <= limit:
            pages.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        pages.append(remaining[:cut].rstrip("\n"))
        remaining = remaining[cut:].lstrip("\n")
    return tuple(pages)


def _ephemeral(text: str, *, page: int = 1) -> DiscordReply:
    """One private, mention-suppressed reply; long text is paged, never cut."""
    pages = paginate_content(text, limit=_PAGE_LIMIT)
    index = min(max(page, 1), len(pages))
    header = f"Page {index}/{len(pages)}\n" if len(pages) > 1 else ""
    hint = "\nUse the page option to read more." if index < len(pages) else ""
    return DiscordReply(
        status_code=200,
        body={
            "type": _CHANNEL_MESSAGE_WITH_SOURCE,
            "data": {
                "content": header + pages[index - 1] + hint,
                "flags": EPHEMERAL_FLAG,
                "allowed_mentions": {"parse": []},
            },
        },
    )


def _command_arguments(command: str, options: Mapping[str, str | int]) -> tuple[str, int] | None:
    """Validate the registered option shape; None means the usage reply."""
    if command == "ask":
        if set(options) != {"text"}:
            return None
        text = options["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_ASK_CHARS:
            return None
        return text.strip(), 1
    if command == "status":
        if "reference" not in options or not set(options) <= {"reference", "page"}:
            return None
        reference = options["reference"]
        page = options.get("page", 1)
        if not isinstance(reference, str) or _ID_RE.fullmatch(reference) is None:
            return None
        if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= _MAX_PAGE:
            return None
        return reference, page
    if command == "cancel":
        if set(options) != {"reference"}:
            return None
        reference = options["reference"]
        if not isinstance(reference, str) or _ID_RE.fullmatch(reference) is None:
            return None
        return reference, 1
    return None


class DiscordInteractions:
    """Verify Discord interactions and run their commands over the ingress."""

    def __init__(
        self,
        store: GatewayStore,
        *,
        secret: bytes,
        installations: DiscordInstallations,
        receipt_deadline_s: int = DEFAULT_RECEIPT_DEADLINE_S,
    ) -> None:
        if not isinstance(store, GatewayStore):
            raise TypeError("store must be a GatewayStore")
        if not isinstance(secret, bytes) or not secret:
            raise ValueError("secret must be non-empty bytes")
        if not isinstance(installations, DiscordInstallations):
            raise TypeError("installations must be DiscordInstallations")
        if type(receipt_deadline_s) is not int or not 1 <= receipt_deadline_s <= 3600:
            raise ValueError("receipt_deadline_s out of range")
        self._store = store
        self._secret = secret
        self._installations = installations
        self._receipt_deadline_s = receipt_deadline_s

    def handle(
        self,
        installation_name: str,
        *,
        timestamp: str | None,
        signature: str | None,
        raw_body: bytes,
    ) -> DiscordReply:
        """Authenticate one Discord interaction and answer it.

        Input errors never raise: an unknown path is 404, an invalid signature
        401, a malformed verified body 400, and every answer after successful
        verification is private (PING excepted, which is Discord's own probe).
        """
        installation = self._installations.get(installation_name)
        if installation is None:
            return DiscordReply(status_code=404)
        try:
            verify_discord_request(
                public_key=installation.public_key,
                timestamp=timestamp,
                signature=signature,
                raw_body=raw_body,
            )
        except DiscordVerificationError:
            return DiscordReply(status_code=401)
        try:
            interaction = parse_interaction(raw_body)
        except DiscordPayloadError:
            return DiscordReply(status_code=400)
        if interaction.application_id != installation.application_id:
            return DiscordReply(status_code=401)
        if interaction.interaction_type == _PING:
            return DiscordReply(status_code=200, body={"type": _PING})
        if interaction.command not in _COMMANDS:
            return _ephemeral(_USAGE)
        arguments = _command_arguments(interaction.command, interaction.options)
        if arguments is None:
            return _ephemeral(_USAGE)
        reference, page = arguments
        if interaction.user_id is None or interaction.channel_id is None:
            return DiscordReply(status_code=400)
        credential = InstallationCredential(
            org=installation.org,
            provider="discord",
            installation=installation.installation,
        )
        try:
            route = resolve_channel_route(
                self._store,
                self._secret,
                org=installation.org,
                provider="discord",
                installation=installation.installation,
                account=interaction.user_id,
                chat=interaction.channel_id,
                topic=interaction.topic,
            )
        except AuthorizationError:
            return _ephemeral(_DENIED)
        if interaction.command == "ask":
            return self._ask(credential, interaction, reference)
        if interaction.command == "status":
            return self._status(credential, route.route_key, reference, page)
        return self._cancel(credential, route.route_key, reference)

    def _request_for(self, route_key: str, reference: str) -> str | None:
        """The request only when this exact route admitted it; no cross-route read."""
        row = self._store.connection.execute(
            "SELECT request_id, route_key FROM channel_inbox WHERE request_id = ?",
            (reference,),
        ).fetchone()
        if row is None or str(row["route_key"]) != route_key:
            return None
        return str(row["request_id"])

    def _ask(
        self,
        credential: InstallationCredential,
        interaction: DiscordInteraction,
        text: str,
    ) -> DiscordReply:
        if interaction.user_id is None or interaction.channel_id is None:
            return DiscordReply(status_code=400)
        try:
            receipt = intake_channel_request(
                self._store,
                secret=self._secret,
                credential=credential,
                payload=ChannelRequestPayload(
                    account=interaction.user_id,
                    chat=interaction.channel_id,
                    topic=interaction.topic,
                    event_id=interaction.interaction_id,
                    text=text,
                ),
                deadline_s=self._receipt_deadline_s,
            )
        except AuthorizationError as exc:
            if exc.code == "conflict":
                return _ephemeral("This interaction was already used with different text.")
            return _ephemeral(_DENIED)
        except Exception:  # noqa: BLE001 - never ack work that was not committed.
            log.warning("discord.ask_failed", installation=credential.installation)
            return _ephemeral(_UNAVAILABLE)
        if receipt.replayed:
            return _ephemeral(
                f"Already accepted as {receipt.request_id}."
                f" Use `/status reference:{receipt.request_id}` for the private result."
            )
        return _ephemeral(
            f"Accepted as {receipt.request_id}."
            f" Use `/status reference:{receipt.request_id}` for the private result."
        )

    def _status(
        self,
        credential: InstallationCredential,
        route_key: str,
        reference: str,
        page: int,
    ) -> DiscordReply:
        request_id = self._request_for(route_key, reference)
        if request_id is None:
            return _ephemeral(_UNKNOWN_REF)
        try:
            data: dict[str, Any] = read_channel_request(
                self._store, credential=credential, request_id=request_id
            )
        except AuthorizationError:
            return _ephemeral(_UNKNOWN_REF)
        lines = [f"State: {data['state']}"]
        if data["cancel_requested"]:
            lines.append("Cancellation requested.")
        result = data["last_verified_step"]
        if isinstance(result, str) and result:
            lines.append(f"Result: {result}")
        failures = data["failures"]
        if isinstance(failures, list):
            lines.extend(f"Note: {failure}" for failure in failures)
        return _ephemeral("\n".join(lines), page=page)

    def _cancel(
        self,
        credential: InstallationCredential,
        route_key: str,
        reference: str,
    ) -> DiscordReply:
        request_id = self._request_for(route_key, reference)
        if request_id is None:
            return _ephemeral(_UNKNOWN_REF)
        try:
            before = read_channel_request(self._store, credential=credential, request_id=request_id)
        except AuthorizationError:
            return _ephemeral(_UNKNOWN_REF)
        record = self._store.request_cancel(request_id)
        if not record.cancel_requested:
            return _ephemeral(f"Request is already {record.state}.")
        if before["cancel_requested"]:
            return _ephemeral("Cancellation already requested.")
        return _ephemeral("Cancellation requested.")

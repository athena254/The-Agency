"""Slack slash commands over the private channel ingress.

A Slack request is authenticated by its signing secret, not by a bearer
token: the hook path names one candidate installation and only that
installation's secret can verify the raw body. The verified payload's app,
team and enterprise identity must then match the same installation; channel
and user are matched by resolving the operator-bound route. Nothing in the
payload grants a scope or selects an owner.

Commands are REF-based and every REF is scoped to the resolved route::

    /agency ask REF text    admit one durable channel request
    /agency status REF      show the private result of that request
    /agency cancel REF      record durable cancellation intent

Slack slash commands carry no documented event ID, so REF is the caller's
retry-stable identity. It is digested (keyed, route-scoped) before use and
never stored raw: an exact replay and a resubmission converge on one
request, while the same REF with changed text is refused as a conflict.
Replies are ephemeral only - the one-time ``response_url`` is never stored
or used, so nothing is ever published to the room.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs

import structlog

from agency.gateway.channel_ingress import (
    DEFAULT_RECEIPT_DEADLINE_S,
    ChannelRequestPayload,
    InstallationCredential,
    intake_channel_request,
    read_channel_request,
    resolve_channel_route,
)
from agency.gateway.channel_keys import channel_key
from agency.gateway.contract import AuthorizationError, GatewayStore

__all__ = [
    "SLACK_TIMESTAMP_TOLERANCE_S",
    "SlackCommand",
    "SlackCommands",
    "SlackInstallation",
    "SlackInstallations",
    "SlackPayloadError",
    "SlackReply",
    "SlackVerificationError",
    "parse_slack_command",
    "verify_slack_request",
]

log = structlog.get_logger(__name__)

# Slack recommends rejecting requests older or newer than five minutes.
SLACK_TIMESTAMP_TOLERANCE_S = 300

_COMMAND = "/agency"
# Mirrors the bounded identifier contract of the channel ingress: a REF is an
# opaque caller token, never free text.
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_USAGE = "Usage: `/agency ask REF text`, `/agency status REF` or `/agency cancel REF`."
_DENIED = "This conversation is not authorized for Agency commands."
_UNKNOWN_REF = "Unknown reference."
_UNAVAILABLE = "The Agency is unavailable right now; try again."
_TERMINAL_STATES = frozenset({"completed", "failed", "uncertain", "cancelled"})


class SlackVerificationError(ValueError):
    """The request is not a fresh, correctly signed Slack request."""


class SlackPayloadError(ValueError):
    """A verified Slack request does not carry one unambiguous command."""


@dataclass(frozen=True)
class SlackInstallation:
    """One Slack app installation: signing secret plus declared identity.

    ``org`` and ``installation`` name the channel tenant this webhook acts
    for; ``app_id``, ``team_id`` and the optional ``enterprise_id`` are the
    provider identity every verified payload must match.
    """

    org: str
    installation: str
    signing_secret: bytes
    app_id: str
    team_id: str
    enterprise_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("org", "installation", "app_id", "team_id"):
            _require_text(getattr(self, name), name)
        if not isinstance(self.signing_secret, bytes) or not self.signing_secret:
            raise ValueError("signing_secret must be non-empty bytes")
        if self.enterprise_id is not None:
            _require_text(self.enterprise_id, "enterprise_id")


class SlackInstallations:
    """In-memory index of Slack installations keyed by their hook path name."""

    def __init__(self, entries: Iterable[SlackInstallation]) -> None:
        by_name: dict[str, SlackInstallation] = {}
        for entry in entries:
            if not isinstance(entry, SlackInstallation):
                raise TypeError("entries must be SlackInstallation values")
            if entry.installation in by_name:
                raise ValueError(f"duplicate Slack installation {entry.installation}")
            by_name[entry.installation] = entry
        self._by_name = by_name

    def get(self, installation: str) -> SlackInstallation | None:
        """The candidate installation for one hook path; None when unknown."""
        return self._by_name.get(installation)


@dataclass(frozen=True)
class SlackCommand:
    """Verified fields of one slash command.

    ``response_url`` is deliberately absent: it is a one-time capability and
    this module never needs it, so it cannot be stored by accident.
    """

    app_id: str
    team_id: str
    enterprise_id: str | None
    is_enterprise_install: bool
    channel_id: str
    user_id: str
    command: str
    text: str
    trigger_id: str


@dataclass(frozen=True)
class SlackReply:
    """One provider answer: HTTP status plus an optional ephemeral body."""

    status_code: int
    body: dict[str, str] | None = None


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def verify_slack_request(
    *,
    signing_secret: bytes,
    timestamp: str | None,
    signature: str | None,
    raw_body: bytes,
    now: float | None = None,
    tolerance_s: int = SLACK_TIMESTAMP_TOLERANCE_S,
) -> None:
    """Verify the Slack signature over the exact raw body.

    The base string is ``v0:{timestamp}:{raw_body}`` and the header carries
    ``v0=`` plus its HMAC-SHA256 with the installation's signing secret,
    compared in constant time. A timestamp outside the tolerance window (in
    either direction) is rejected before the digest is even computed.
    """
    if not isinstance(signing_secret, bytes) or not signing_secret:
        raise SlackVerificationError("signing secret unavailable")
    if not timestamp or not signature:
        raise SlackVerificationError("missing signature headers")
    if not timestamp.isdigit() or len(timestamp) > 20:
        raise SlackVerificationError("invalid timestamp")
    if not signature.isascii():
        raise SlackVerificationError("invalid signature")
    current = time.time() if now is None else now
    if abs(current - int(timestamp)) > tolerance_s:
        raise SlackVerificationError("stale timestamp")
    base = f"v0:{timestamp}:".encode() + raw_body
    expected = "v0=" + hmac.new(signing_secret, base, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise SlackVerificationError("signature mismatch")


def _single_field(fields: dict[str, list[str]], name: str, *, required: bool = True) -> str:
    values = fields.get(name, [])
    if len(values) > 1:
        raise SlackPayloadError(f"duplicate {name}")
    if not values:
        if required:
            raise SlackPayloadError(f"missing {name}")
        return ""
    value = values[0]
    if required and not value.strip():
        raise SlackPayloadError(f"blank {name}")
    return value


def parse_slack_command(raw_body: bytes) -> SlackCommand:
    """Parse the form body of a verified slash command.

    Called only after :func:`verify_slack_request`; ``response_url`` stays in
    the parsed mapping and is never copied into the command.
    """
    try:
        fields = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError:
        raise SlackPayloadError("body is not UTF-8") from None
    enterprise = _single_field(fields, "enterprise_id", required=False) or None
    flag = _single_field(fields, "is_enterprise_install", required=False).strip().lower()
    if flag not in {"", "true", "false"}:
        raise SlackPayloadError("invalid enterprise flag")
    return SlackCommand(
        app_id=_single_field(fields, "api_app_id"),
        team_id=_single_field(fields, "team_id"),
        enterprise_id=enterprise,
        is_enterprise_install=flag == "true",
        channel_id=_single_field(fields, "channel_id"),
        user_id=_single_field(fields, "user_id"),
        command=_single_field(fields, "command"),
        text=_single_field(fields, "text", required=False),
        trigger_id=_single_field(fields, "trigger_id", required=False),
    )


def _identity_matches(installation: SlackInstallation, command: SlackCommand) -> bool:
    """True only when the verified payload names the configured installation.

    Enterprise installs and mismatched enterprise identities are refused:
    a shared installation is not supported, and a workspace installation
    never answers for an Enterprise Grid payload.
    """
    if command.app_id != installation.app_id or command.team_id != installation.team_id:
        return False
    if command.is_enterprise_install:
        return False
    if command.enterprise_id is not None:
        return (
            installation.enterprise_id is not None
            and command.enterprise_id == installation.enterprise_id
        )
    return installation.enterprise_id is None


def _ephemeral(text: str) -> SlackReply:
    return SlackReply(status_code=200, body={"response_type": "ephemeral", "text": text})


def _parse_command_text(text: str) -> tuple[str, str, str] | None:
    """Split ``verb REF [text]``; None for anything the usage line covers."""
    parts = text.strip().split(maxsplit=2)
    if not parts:
        return None
    verb = parts[0].casefold()
    if verb == "ask":
        if len(parts) != 3:
            return None
        ask_text = parts[2].strip()
        if not ask_text:
            return None
        return verb, parts[1], ask_text
    if verb in {"status", "cancel"}:
        if len(parts) != 2:
            return None
        return verb, parts[1], ""
    return None


class SlackCommands:
    """Verify Slack webhooks and run their REF-scoped commands over the ingress."""

    def __init__(
        self,
        store: GatewayStore,
        *,
        secret: bytes,
        installations: SlackInstallations,
        receipt_deadline_s: int = DEFAULT_RECEIPT_DEADLINE_S,
    ) -> None:
        if not isinstance(store, GatewayStore):
            raise TypeError("store must be a GatewayStore")
        if not isinstance(secret, bytes) or not secret:
            raise ValueError("secret must be non-empty bytes")
        if not isinstance(installations, SlackInstallations):
            raise TypeError("installations must be SlackInstallations")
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
        now: float | None = None,
    ) -> SlackReply:
        """Authenticate one Slack request and answer its command.

        Input errors never raise: unauthenticated requests get 401 (404 for an
        unknown path, 400 for a malformed verified body), and every answer
        after successful verification is a private ephemeral 200.
        """
        installation = self._installations.get(installation_name)
        if installation is None:
            return SlackReply(status_code=404)
        try:
            verify_slack_request(
                signing_secret=installation.signing_secret,
                timestamp=timestamp,
                signature=signature,
                raw_body=raw_body,
                now=now,
            )
        except SlackVerificationError:
            return SlackReply(status_code=401)
        try:
            command = parse_slack_command(raw_body)
        except SlackPayloadError:
            return SlackReply(status_code=400)
        if not _identity_matches(installation, command):
            return SlackReply(status_code=401)
        if command.command.strip() != _COMMAND:
            return _ephemeral(f"Unsupported command. {_USAGE}")
        parsed = _parse_command_text(command.text)
        if parsed is None or _REF_RE.fullmatch(parsed[1]) is None:
            return _ephemeral(_USAGE)
        verb, ref, text = parsed
        credential = InstallationCredential(
            org=installation.org,
            provider="slack",
            installation=installation.installation,
        )
        try:
            route = resolve_channel_route(
                self._store,
                self._secret,
                org=installation.org,
                provider="slack",
                installation=installation.installation,
                account=command.user_id,
                chat=command.channel_id,
                topic="root",
            )
        except AuthorizationError:
            return _ephemeral(_DENIED)
        if verb == "ask":
            return self._ask(credential, route.route_key, command, ref, text)
        if verb == "status":
            return self._status(credential, route.route_key, ref)
        return self._cancel(credential, route.route_key, ref)

    def _event_key(self, route_key: str, ref: str) -> str:
        """Route-scoped keyed digest of the caller reference.

        REF is the only retry-stable identity Slack offers. Digesting it under
        the route makes an exact replay and a resubmission converge on one
        request, keeps the same REF in another conversation separate, and
        never stores the raw caller text.
        """
        return channel_key(self._secret, "slack-ref", route_key, ref)

    def _request_for(self, route_key: str, ref: str) -> str | None:
        row = self._store.connection.execute(
            "SELECT request_id FROM channel_inbox WHERE route_key = ? AND event_key = ?",
            (route_key, self._event_key(route_key, ref)),
        ).fetchone()
        return None if row is None else str(row["request_id"])

    def _ask(
        self,
        credential: InstallationCredential,
        route_key: str,
        command: SlackCommand,
        ref: str,
        text: str,
    ) -> SlackReply:
        try:
            receipt = intake_channel_request(
                self._store,
                secret=self._secret,
                credential=credential,
                payload=ChannelRequestPayload(
                    account=command.user_id,
                    chat=command.channel_id,
                    topic="root",
                    event_id=self._event_key(route_key, ref),
                    text=text,
                ),
                deadline_s=self._receipt_deadline_s,
            )
        except AuthorizationError as exc:
            if exc.code == "conflict":
                return _ephemeral(f"Reference {ref} was already used with different text.")
            return _ephemeral(_DENIED)
        except Exception:  # noqa: BLE001 - never ack work that was not committed.
            log.warning("slack.ask_failed", installation=credential.installation, provider="slack")
            return _ephemeral(_UNAVAILABLE)
        if receipt.replayed:
            return _ephemeral(
                f"Already accepted as {ref}. Use `/agency status {ref}` for the private result."
            )
        return _ephemeral(f"Accepted as {ref}. Use `/agency status {ref}` for the private result.")

    def _status(self, credential: InstallationCredential, route_key: str, ref: str) -> SlackReply:
        request_id = self._request_for(route_key, ref)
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
        return _ephemeral("\n".join(lines))

    def _cancel(self, credential: InstallationCredential, route_key: str, ref: str) -> SlackReply:
        request_id = self._request_for(route_key, ref)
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

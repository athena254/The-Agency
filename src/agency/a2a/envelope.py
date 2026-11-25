"""A2A envelope and canonical codec (message transport layer only).

Scope and authority bounds (recorded from the two peer-protocol specs):
  * This module carries typed messages between registered Agency agents. It is
    **not** a grant, a ballot, a certificate, or an execution authorization. No
    actuation authority is invented and no kernel task is created or advanced
    here; the existing task lifecycle, audit, and policy remain authoritative.
  * ``digest`` is tamper-*evidence* over the canonical message body. It is not
    a signature and does not authenticate the sender. Authenticity belongs to
    the loopback-only, bearer-token-gated transport, which is a separate
    surface; this codec must never be read as proof of who sent the bytes.
  * The specs mark fault bound, quorum, validator set, membership change,
    expiry/skew and human-input proof UNDECIDED. None is decided or encoded
    here: the codec fails closed on anything unknown and leaves those choices
    to the governed protocol, never to a wire field.

Wire format is documented in ``docs/A2A_WIRE_FORMAT.md``. Canonical JSON is
re-used unchanged from :mod:`agency.peer_envelope` so the two protocols agree
byte-for-byte on NFC, key order, integer-only numbers, and shape limits.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from agency.kernel.tasks import TaskStatus
from agency.peers.canonical import (
    SchemaError,
    canonical_json,
    digest_hex,
    validate_closed,
    validate_digest,
    validate_enum,
    validate_mapping,
    validate_string,
)

__all__ = [
    "KINDS",
    "MAX_WIRE_BYTES",
    "PROTO",
    "A2AError",
    "A2AMessage",
    "canonical_json",
    "decode",
    "digest_of",
    "encode",
    "make_message",
]

PROTO: Final = "agency-a2a/1"
MAX_WIRE_BYTES: Final = 65536

KINDS: Final = frozenset({"task-request", "task-status", "task-result", "task-cancel", "error"})

ENVELOPE_FIELDS: Final = frozenset(
    {"proto", "id", "kind", "sender", "recipient", "payload", "digest"}
)
BODY_FIELDS: Final = frozenset({"proto", "id", "kind", "sender", "recipient", "payload"})

_PAYLOAD_FIELDS: Final[dict[str, frozenset[str]]] = {
    "task-request": frozenset({"task_id", "title", "input"}),
    "task-status": frozenset({"task_id", "status"}),
    "task-result": frozenset({"task_id", "output"}),
    "task-cancel": frozenset({"task_id", "reason"}),
    "error": frozenset({"task_id", "code", "message"}),
}
_STATUSES: Final = frozenset(status.value for status in TaskStatus)


class A2AError(ValueError):
    """Noncanonical, unknown, or tampered A2A message. Never an authority result."""


@dataclass(frozen=True, slots=True)
class A2AMessage:
    """A validated typed A2A message; treat ``payload`` as immutable."""

    id: str
    kind: str
    sender: str
    recipient: str
    payload: dict[str, Any]
    digest: str

    @property
    def proto(self) -> str:
        return PROTO

    def body(self) -> dict[str, Any]:
        """The digest input: every envelope field except ``digest`` itself."""

        return {
            "proto": PROTO,
            "id": self.id,
            "kind": self.kind,
            "sender": self.sender,
            "recipient": self.recipient,
            "payload": self.payload,
        }


def digest_of(body: Mapping[str, Any]) -> str:
    """Lowercase hex SHA-256 of the canonical JSON of a message body."""

    return digest_hex(canonical_json(dict(body)))


def _validate_payload(kind: str, payload: dict[str, Any]) -> None:
    validate_string(payload["task_id"], "task_id", maximum=128)
    if kind == "task-request":
        validate_string(payload["title"], "title", minimum=0, maximum=256)
        validate_mapping(payload["input"], "input")
    elif kind == "task-status":
        validate_enum(payload["status"], _STATUSES, "status")
    elif kind == "task-result":
        validate_mapping(payload["output"], "output")
    elif kind == "task-cancel":
        validate_string(payload["reason"], "reason", maximum=512)
    else:  # error — the closed kind set makes this branch exhaustive
        validate_string(payload["code"], "code", maximum=64)
        validate_string(payload["message"], "message", maximum=1024)


def _validate_body(body: Any) -> dict[str, Any]:
    checked = validate_closed(body, BODY_FIELDS, "a2a body")
    if checked["proto"] != PROTO:
        raise A2AError("unsupported protocol version")
    validate_string(checked["id"], "id", maximum=128)
    kind = validate_enum(checked["kind"], KINDS, "kind")
    validate_string(checked["sender"], "sender", maximum=128)
    validate_string(checked["recipient"], "recipient", maximum=128)
    payload = validate_closed(checked["payload"], _PAYLOAD_FIELDS[kind], "a2a payload")
    _validate_payload(kind, payload)
    checked["payload"] = payload
    return checked


def make_message(
    *,
    id: str,
    kind: str,
    sender: str,
    recipient: str,
    payload: Mapping[str, Any],
) -> A2AMessage:
    """Build a typed message; reject unknown kinds and malformed fields."""

    body: dict[str, Any] = {
        "proto": PROTO,
        "id": id,
        "kind": kind,
        "sender": sender,
        "recipient": recipient,
        "payload": payload,
    }
    try:
        checked = _validate_body(body)
    except SchemaError as exc:
        raise A2AError(str(exc)) from exc
    return A2AMessage(
        id=str(checked["id"]),
        kind=str(checked["kind"]),
        sender=str(checked["sender"]),
        recipient=str(checked["recipient"]),
        payload=dict(checked["payload"]),
        digest=digest_of(checked),
    )


def encode(message: A2AMessage) -> bytes:
    """Serialize one message to byte-stable canonical JSON."""

    if type(message) is not A2AMessage:
        raise A2AError("expected an A2AMessage")
    try:
        validate_digest(message.digest, "digest")
        body = _validate_body(message.body())
    except SchemaError as exc:
        raise A2AError(str(exc)) from exc
    if message.digest != digest_of(body):
        raise A2AError("digest mismatch")
    return canonical_json({**body, "digest": message.digest})


def decode(wire: bytes) -> A2AMessage:
    """Decode and strictly validate wire bytes; return an untrusted message.

    Rejects noncanonical bytes, unknown fields and kinds, schema violations,
    and any body whose digest no longer matches. A successful return is not
    admission, authorization, or execution of the delegated task.
    """

    if type(wire) is not bytes or not wire or len(wire) > MAX_WIRE_BYTES:
        raise A2AError("invalid wire size or type")
    try:
        value = json.loads(wire.decode("utf-8", errors="strict"))
        if canonical_json(value) != wire:
            raise A2AError("noncanonical wire encoding")
        envelope = validate_closed(value, ENVELOPE_FIELDS, "a2a envelope")
        digest = validate_digest(envelope["digest"], "digest")
        body = _validate_body({field: envelope[field] for field in BODY_FIELDS})
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, A2AError):
            raise
        raise A2AError("invalid a2a wire encoding") from exc
    if digest != digest_of(body):
        raise A2AError("digest mismatch")
    return A2AMessage(
        id=str(body["id"]),
        kind=str(body["kind"]),
        sender=str(body["sender"]),
        recipient=str(body["recipient"]),
        payload=dict(body["payload"]),
        digest=digest,
    )

"""Signed opaque pagination cursors shared by the prototype APIs.

One encoder and one decoder. The decoder keeps the bounded-length guard so a
long cursor is rejected before any MAC work; the two earlier copies had drifted
(only one of them had it).
"""

from __future__ import annotations

import base64
import hashlib
import hmac

from agency.admission.models import PilotError


def encode_cursor(secret: str, owner_id: str, sequence: int) -> str:
    payload = f"{owner_id}:{sequence}".encode()
    mac = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(payload + mac).decode("ascii").rstrip("=")


def decode_cursor(secret: str, owner_id: str, cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if len(raw) <= 16 or len(cursor) > 256:
            raise ValueError
        payload, mac = raw[:-16], raw[-16:]
        expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            raise ValueError
        owner, value = payload.decode("utf-8").split(":", 1)
        if owner != owner_id or not value.isdigit():
            raise ValueError
        return int(value)
    except (ValueError, UnicodeError, TypeError):
        raise PilotError("invalid_request") from None

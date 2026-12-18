"""Installation-scoped keys for channel requests.

Every identity component that selects a bot, workspace or business number is
part of the key input, so two installations never share a request namespace.
Text and profile versions are deliberately excluded from a retry key.
"""

from __future__ import annotations

import hashlib
import hmac
import json

__all__ = ["channel_key"]


def channel_key(secret: bytes, kind: str, *parts: str) -> str:
    """Return a stable, bounded key for one channel identity tuple.

    ``secret`` is a persistent dedicated secret in production; callers must
    fail closed when it is unavailable. ``kind`` namespaces key purposes
    (request, event, destination, ...).
    """
    if not isinstance(secret, bytes) or not secret:
        raise ValueError("missing channel identity")
    if not parts or any(not isinstance(p, str) or not p.strip() for p in (kind, *parts)):
        raise ValueError("missing channel identity")
    data = json.dumps([kind, *parts], separators=(",", ":")).encode()
    return "ch." + hmac.new(secret, data, hashlib.sha256).hexdigest()

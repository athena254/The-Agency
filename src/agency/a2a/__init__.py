"""A2A (agent-to-agent) typed envelope and canonical codec.

Message-only surface: loopback transport, bearer-token gating, and task
delegation through the existing kernel lifecycle live in separate modules. See
:mod:`agency.a2a.envelope` for the wire format and authority bounds.
"""

from __future__ import annotations

from agency.a2a.envelope import (
    KINDS,
    MAX_WIRE_BYTES,
    PROTO,
    A2AError,
    A2AMessage,
    canonical_json,
    decode,
    digest_of,
    encode,
    make_message,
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

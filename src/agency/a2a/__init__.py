"""A2A (agent-to-agent) typed envelope and canonical codec.

The envelope is transport-only; :mod:`agency.a2a.delegation` carries a local
delegation over the existing kernel lifecycle and fails closed for remote peers.
See :mod:`agency.a2a.envelope` for the wire format and authority bounds.
"""

from __future__ import annotations

from agency.a2a.delegation import DelegationOutcome, DelegationStatus, delegate_over_a2a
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
    "DelegationOutcome",
    "DelegationStatus",
    "canonical_json",
    "decode",
    "delegate_over_a2a",
    "digest_of",
    "encode",
    "make_message",
]

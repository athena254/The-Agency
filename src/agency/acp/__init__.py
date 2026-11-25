"""ACP (Agent Client Protocol) server for the Agency.

JSON-RPC 2.0 over stdio. See :mod:`agency.acp.server` for the wire format and
the fail-closed bounds recorded from the peer-protocol specs.
"""

from __future__ import annotations

from agency.acp.server import (
    PROTOCOL_VERSION,
    SERVER_NAME,
    AcpConfig,
    AcpError,
    AcpServer,
    PromptOutcome,
    process_stream,
    serve_stdio,
)

__all__ = [
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "AcpConfig",
    "AcpError",
    "AcpServer",
    "PromptOutcome",
    "process_stream",
    "serve_stdio",
]

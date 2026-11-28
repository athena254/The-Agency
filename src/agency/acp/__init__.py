"""ACP (Agent Client Protocol) server for the Agency.

JSON-RPC 2.0 over stdio. See :mod:`agency.acp.server` for the wire format and
:mod:`agency.acp.runtime` for the fail-closed binding to the existing agent
runtime, both recorded from the peer-protocol specs.
"""

from __future__ import annotations

from agency.acp.runtime import AcpRuntime, AcpRuntimeError
from agency.acp.server import (
    PROTOCOL_VERSION,
    SERVER_NAME,
    AcpConfig,
    AcpError,
    AcpServer,
    AgentMessageChunk,
    PromptOutcome,
    SessionUpdateNotification,
    SessionUpdateParams,
    TextContent,
    process_stream,
    serve_stdio,
)

__all__ = [
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "AcpConfig",
    "AcpError",
    "AcpRuntime",
    "AcpRuntimeError",
    "AcpServer",
    "AgentMessageChunk",
    "PromptOutcome",
    "SessionUpdateNotification",
    "SessionUpdateParams",
    "TextContent",
    "process_stream",
    "serve_stdio",
]

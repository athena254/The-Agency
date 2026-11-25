"""Run the Agency ACP server as ``python -m agency.acp``."""

from __future__ import annotations

from agency.acp.server import serve_stdio

raise SystemExit(serve_stdio())

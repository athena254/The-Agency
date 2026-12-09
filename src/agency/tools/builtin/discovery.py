"""Read-only agent discovery: see registered peers before delegating.

Pairs with :mod:`agency.tools.builtin.delegate`: an agent can list the live
identities it may hand work to, then call ``delegate_task`` with a real id
instead of guessing one.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

from agency.tools.base import ToolContext, ToolResult, ToolRisk, ToolSpec

logger = structlog.get_logger(__name__)

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200


class ListAgentsTool:
    """List registered (non-revoked) agents, optionally filtered by domain."""

    def __init__(self, registry: Any) -> None:
        # ``registry`` is the kernel AgentRegistry of the running orchestrator.
        self._registry = registry
        self.spec = ToolSpec(
            name="list_agents",
            description=(
                "List registered Agency agents available for delegation. "
                "Optionally filter by 'domain'. Returns id, name, domain and role "
                "for each agent; use an id as delegate_task's target_agent_id."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "domain": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_LIMIT},
                },
                "additionalProperties": False,
            },
            risk=ToolRisk.READ_ONLY,
        )

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        started = time.perf_counter()
        domain = args.get("domain")
        if domain is not None and not isinstance(domain, str):
            return ToolResult(
                tool="list_agents",
                ok=False,
                error="domain must be a string",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        limit = args.get("limit", _DEFAULT_LIMIT)
        if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
            limit = _DEFAULT_LIMIT
        rows = [
            {
                "id": agent.id,
                "name": agent.name,
                "domain": agent.domain,
                "role": agent.role.value,
            }
            for agent in self._registry.list_agents(include_revoked=False)
            if not domain or agent.domain == domain.strip()
        ]
        total = len(rows)
        return ToolResult(
            tool="list_agents",
            ok=True,
            output={"agents": rows[:limit], "total": total, "truncated": total > limit},
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

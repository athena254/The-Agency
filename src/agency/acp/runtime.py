"""Bind ACP sessions to the Agency's existing agent runtime.

An :class:`AcpRuntime` couples a session to the *same* :class:`TaskManager`
the governed dispatcher consumes and to the kernel :class:`AgentRegistry`
that decides which agent id a client may claim. ACP therefore queues work in
the one runtime instead of standing up a parallel queue or a second identity
store.

Bound recorded from ``docs/SPEC_KNOWN_PEER_PROTOCOL.md`` and
``docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md``: agent resolution is a
lookup, not an authorization. This module does not select a fault bound,
membership rule, quorum threshold or finality rule (all UNDECIDED in the
specs) and invents no peer grant, quorum or execution authorization. An
unknown, revoked or absent agent is refused so a session can never inherit a
privileged identity by omission; admitting a task still never marks it
terminal and still never executes it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agency.kernel.registry import AgentRegistry
    from agency.kernel.tasks import TaskManager


class AcpRuntimeError(Exception):
    """A session could not be bound to an authorized agent identity."""


@dataclass(frozen=True, slots=True)
class AcpRuntime:
    """The seam an ACP session binds to.

    ``tasks`` is the runtime's shared queue. ``agents`` is the kernel identity
    registry; with no registry bound the legacy agent-less kernel path is
    kept. ``default_agent_id`` fixes the agent when a client sends none, and
    is itself resolved through ``agents`` like any requested id.
    """

    tasks: TaskManager
    agents: AgentRegistry | None = None
    default_agent_id: str | None = None

    def bind_agent(self, requested: str | None) -> str | None:
        """Resolve an agent id for one session, failing closed.

        With no registry this returns ``None`` so embedders that do not bind
        an agent keep the historical behaviour. With a registry, a missing
        binding, an unknown id or a revoked id is refused rather than silently
        falling back to a privileged identity.
        """
        if self.agents is None:
            return None
        agent_id = requested or self.default_agent_id
        if not agent_id:
            raise AcpRuntimeError("no agent bound for ACP session")
        agent = self.agents.get(agent_id)
        if agent is None:
            raise AcpRuntimeError(f"unknown agent: {agent_id}")
        if agent.revoked:
            raise AcpRuntimeError(f"agent revoked: {agent_id}")
        return agent.id


__all__ = ["AcpRuntime", "AcpRuntimeError"]

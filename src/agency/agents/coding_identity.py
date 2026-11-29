"""Kernel/runtime identity registration for the coding agent.

Provides :func:`register_coding_agent`, which creates an :class:`Agent`
identity with the coding capabilities (``code-edit``, ``verify``,
``inspect``) bounded to L0 observation only and registers it in both the
kernel (identity) and runtime (worker) registries.
"""

from __future__ import annotations

from agency.agents.registry import AgentRegistry as RuntimeAgentRegistry
from agency.kernel.identity import Agent, Capability, IdentitySource, Role
from agency.kernel.identity_admission import require_admissible
from agency.kernel.policies import ActionClass
from agency.kernel.registry import AgentRegistry as KernelAgentRegistry

CODING_DOMAIN_OWNER = "owner-default"
CODING_BLUEPRINT_ID = "coding-agent"


def register_coding_agent(
    kernel_registry: KernelAgentRegistry,
    runtime_registry: RuntimeAgentRegistry,
    *,
    agent_id: str = "coding-agent",
    name: str = "Coding Agent",
) -> Agent:
    """Resolve (or issue) the canonical Coding Domain identity.

    The legacy bootstrap alias is now a typed Factory-style Domain identity;
    repeated calls resolve to the one canonical identity instead of creating a
    duplicate in either registry. Callers keep the existing authority checks.
    """
    existing = kernel_registry.get(agent_id)
    if existing is not None:
        require_admissible(existing, existing=kernel_registry.list_agents(include_revoked=True))
        return existing
    capabilities = [
        Capability(name="code-edit", max_level=ActionClass.L0_OBSERVATION),
        Capability(name="verify", max_level=ActionClass.L0_OBSERVATION),
        Capability(name="inspect", max_level=ActionClass.L0_OBSERVATION),
    ]
    agent = Agent(
        id=agent_id,
        name=name,
        domain="coding",
        capabilities=capabilities,
        role=Role.DOMAIN,
        owner_id=CODING_DOMAIN_OWNER,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        metadata={"blueprint_id": CODING_BLUEPRINT_ID, "factory": "agent-factory-v1"},
    )
    require_admissible(agent, existing=kernel_registry.list_agents(include_revoked=True))
    kernel_registry.register(agent)
    runtime_registry.register(agent)
    return agent


__all__ = ["register_coding_agent"]

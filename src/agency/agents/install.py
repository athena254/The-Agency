"""Install plans for externally-installed agents.

An ``InstalledAgent`` metadata record (from ``agency.factory.manager``) is turned
into runtime ``Agent`` identities via :class:`InstallPlan`:

- install: ensure the kernel/runtime identity exists (idempotent), grant the
  installed agent's name as an L0 capability.
- removals: deterministically deregister identities by id.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from agency.factory.manager import InstalledAgent
from agency.kernel.identity import Agent, Capability, IdentitySource, Role
from agency.kernel.identity_admission import require_admissible
from agency.kernel.policies import ActionClass

# Legacy manifest names resolve to the canonical Factory-issued identity so
# an install never creates a second live Coding/Blacksmith agent.
LEGACY_CANONICAL_IDS: dict[str, str] = {
    "coding": "coding-agent",
    "legacy-coding-agent": "coding-agent",
    "blacksmith-agent": "blacksmith",
    "auto-71b41d6dd48dc58e": "blacksmith",
}

_METADATA_KEYS = (
    "name",
    "version",
    "domain",
    "prompt_id",
    "description",
    "path",
    "modified_date",
)


def _agent_for(entry: InstallPlanEntry) -> Agent:
    a = entry.agent
    metadata = {key: getattr(a, key) for key in _METADATA_KEYS}
    if a.source_digest:
        metadata["source_digest"] = a.source_digest
    return Agent(
        id=a.id,
        name=a.name,
        domain=a.domain,
        capabilities=[Capability(name=a.id, max_level=ActionClass.L0_OBSERVATION)],
        metadata=metadata,
        role=a.role,
        owner_id=a.owner_id,
        parent_id=a.parent_id,
        identity_source=a.identity_source,
    )


@dataclass(frozen=True)
class InstallPlanEntry:
    agent: InstalledAgent


@dataclass(frozen=True)
class InstallPlan:
    installs: tuple[InstallPlanEntry, ...]
    removals: tuple[str, ...] = ()

    def get(self) -> tuple[tuple[str, str], ...]:
        return tuple((entry.agent.id, entry.agent.version) for entry in self.installs)

    def invert(self) -> InstallPlan:
        return InstallPlan(installs=(), removals=tuple(agent_id for agent_id, _ in self.get()))

    def merge(self, other: InstallPlan) -> InstallPlan:
        return InstallPlan(
            installs=self.installs + other.installs,
            removals=self.removals + other.removals,
        )


@dataclass(frozen=True)
class PAKSyncInstallPlan:
    installs: tuple[InstallPlanEntry, ...]
    repo_root: str
    install_from_main: bool
    all_repo_root: str

    def get(self) -> InstallPlan:
        return InstallPlan(installs=self.installs)

    def invert(self) -> PAKSyncInstallPlan:
        return PAKSyncInstallPlan(
            installs=(),
            repo_root=self.repo_root,
            install_from_main=self.install_from_main,
            all_repo_root=self.all_repo_root,
        )

    def merge(self, other: PAKSyncInstallPlan) -> PAKSyncInstallPlan:
        return PAKSyncInstallPlan(
            installs=self.installs + other.installs,
            repo_root=self.repo_root,
            install_from_main=self.install_from_main or other.install_from_main,
            all_repo_root=self.all_repo_root or other.all_repo_root,
        )


def install(agents: Iterable[InstalledAgent]) -> InstallPlan:
    return InstallPlan(tuple(InstallPlanEntry(agent) for agent in agents))


def check(plan: InstallPlan) -> list[str]:
    return [agent_id for agent_id, _ in plan.get()]


def apply_install_plan(plan: InstallPlan, kernel_registry: Any) -> list[str]:
    """Install only approved, typed manifests; never a raw untyped identity."""
    applied: list[str] = []
    existing = kernel_registry.list_agents(include_revoked=True)
    for entry in plan.installs:
        canonical_id = LEGACY_CANONICAL_IDS.get(entry.agent.id, entry.agent.id)
        canonical = kernel_registry.get(canonical_id)
        if canonical is None and canonical_id == "blacksmith":
            canonical = next(
                (
                    agent
                    for agent in existing
                    if agent.role is Role.BLACKSMITH
                    and agent.identity_source is IdentitySource.FORGE_CONFIG
                    and agent.owner_id == "forge-owner"
                    and not agent.revoked
                ),
                None,
            )
        if canonical is not None:
            applied.append(canonical.id)
            continue
        agent = _agent_for(entry)
        require_admissible(agent, existing=existing)
        if kernel_registry.get(agent.id) is None:
            kernel_registry.register(agent)
            existing.append(agent)
        kernel_registry.grant_capability(agent.id, agent.capabilities[0])
        applied.append(agent.id)
    for agent_id in plan.removals:
        if kernel_registry.get(agent_id) is not None:
            kernel_registry.deregister(agent_id)
    return applied


__all__ = [
    "InstallPlan",
    "InstallPlanEntry",
    "PAKSyncInstallPlan",
    "apply_install_plan",
    "check",
    "install",
]

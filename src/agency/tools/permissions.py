"""Owner-managed grants shared by every orchestrator queue consumer."""

import tomllib
from pathlib import Path

import structlog
from pydantic import BaseModel, ConfigDict, Field

WORKSPACE_TOOLS = frozenset({"read_file", "write_file", "edit_file", "shell"})
DEFAULT_POLICY = Path(__file__).resolve().parents[3] / "config/tool_permissions.toml"
_log = structlog.get_logger(__name__)


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    grant: list[str] = Field(default_factory=list)
    revoke: list[str] = Field(default_factory=list)


class ToolPermissions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    everyone: Rules = Field(alias="global")
    agents: dict[str, Rules] = Field(default_factory=dict)


def effective_tools(path: Path, agent_id: str, defaults: set[str]) -> frozenset[str]:
    """Re-read the trusted file at dispatch so revocation wins across processes."""
    try:
        with path.open("rb") as stream:
            policy = ToolPermissions.model_validate(tomllib.load(stream))
    except (OSError, ValueError):
        _log.error("tool_permissions_unavailable", path=str(path))
        return frozenset()

    shared = policy.everyone
    agent = policy.agents.get(agent_id, Rules())
    denied = set(shared.revoke + agent.revoke)
    return WORKSPACE_TOOLS | (defaults.union(shared.grant, agent.grant) - denied)

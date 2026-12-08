"""Factory manager: agent selection data and manifest of installed agents.

``AgentManager`` loads ``data/agents/agents.yaml`` and exposes the agent
selector view (``list_agents`` / ``list_active_agents`` / ``get_agent_by_id``
/ ``get_agent_paths``) that bootstrap/install flows use. ``InstalledAgent``
records may reference a factory blueprint id via ``prompt_id`` +
``version``.

``data/agents/agents.yaml`` is the single source of the installed-agent
registry (gaps.md #16): the duplicate ``agents.toml`` artifact is derived
via :meth:`AgentManager.to_toml` / :meth:`AgentManager.write_toml` and is
never hand-edited.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from agency.factory.service import AgentFactory, Blueprint, BlueprintStatus
from agency.kernel.identity import IdentitySource, Role

DEFAULT_AGENTS_DIR = Path("data/agents")
AGENTS_FILE = DEFAULT_AGENTS_DIR / "agents.yaml"
AGENTS_TOML_FILE = Path("agents.toml")


@dataclass(frozen=True)
class InstalledAgent:
    name: str
    id: str
    version: str
    domain: str
    prompt_id: str
    description: str = ""
    path: str = ""
    modified_date: str = ""
    # Phase 2 identity contract. A manifest only becomes a live identity when
    # it carries an approved role/source and a digest-pinned reference.
    role: Role = Role.UNCLASSIFIED
    owner_id: str = ""
    parent_id: str | None = None
    identity_source: IdentitySource = IdentitySource.UNKNOWN
    source_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "domain": self.domain,
            "prompt_id": self.prompt_id,
            "description": self.description,
            "path": self.path,
            "modified_date": self.modified_date,
        }
        if self.role is not Role.UNCLASSIFIED:
            data["role"] = self.role.value
            data["owner_id"] = self.owner_id
            data["identity_source"] = self.identity_source.value
            if self.parent_id:
                data["parent_id"] = self.parent_id
            if self.source_digest:
                data["source_digest"] = self.source_digest
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstalledAgent:
        return cls(
            name=str(data["name"]),
            id=str(data["id"]),
            version=str(data["version"]),
            domain=str(data["domain"]),
            prompt_id=str(data["prompt_id"]),
            description=str(data.get("description", "")),
            path=str(data.get("path", "")),
            modified_date=str(data.get("modified_date", "")),
            role=Role(str(data["role"])) if data.get("role") else Role.UNCLASSIFIED,
            owner_id=str(data.get("owner_id", "")),
            parent_id=data.get("parent_id"),
            identity_source=(
                IdentitySource(str(data["identity_source"]))
                if data.get("identity_source")
                else IdentitySource.UNKNOWN
            ),
            source_digest=str(data.get("source_digest", "")),
        )


def parse_version(text: str) -> tuple[int, int, int]:
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", text)
    if match is None:
        raise ValueError(f"invalid version {text!r}")
    first, second, third = (int(part) for part in match.groups())
    return (first, second, third)


def format_version(value: tuple[int, int, int]) -> str:
    return f"{value[0]}.{value[1]}.{value[2]}"


def _newer(a: str, b: str) -> bool:
    if not a or not b:
        return False
    try:
        return datetime.fromisoformat(a) > datetime.fromisoformat(b)
    except ValueError:
        return False


_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TOML_FIELDS = ("name", "version", "domain", "prompt_id", "path")


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_key(key: str) -> str:
    if _TOML_BARE_KEY_RE.match(key):
        return key
    return _toml_string(key)


def _agents_toml(agents: Iterable[InstalledAgent]) -> str:
    """Render the manifest as the derived ``agents.toml`` artifact (gaps.md #16)."""
    blocks = []
    for agent in agents:
        lines = [f"[agents.{_toml_key(agent.id)}]"]
        lines.extend(f"{field} = {_toml_string(getattr(agent, field))}" for field in _TOML_FIELDS)
        blocks.append("\n".join(lines))
    rendered = "\n\n".join(blocks)
    return f"{rendered}\n" if rendered else ""


class AgentManager:
    """Durable installed-agent registry persisted as ``data/agents/agents.yaml``."""

    def __init__(
        self,
        factory: AgentFactory | None = None,
        path: Path = AGENTS_FILE,
    ) -> None:
        self._factory = factory
        self.path = Path(path)

    @staticmethod
    def parse_yaml(raw: str) -> list[InstalledAgent]:
        data = yaml.safe_load(raw) or {}
        entries = data.get("agents", [])
        if not isinstance(entries, list):
            raise TypeError("agents.yaml must define an 'agents' list")
        return [InstalledAgent.from_dict(entry) for entry in entries]

    def load(self) -> list[InstalledAgent]:
        if not self.path.exists():
            return []
        return self.parse_yaml(self.path.read_text(encoding="utf-8"))

    def installed(self) -> list[InstalledAgent]:
        return self.load()

    def save(self, agents: Iterable[InstalledAgent]) -> None:
        payload = {"agents": [agent.to_dict() for agent in agents]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        tmp_path.write_text(yaml.safe_dump(payload, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, self.path)

    def get_agent_by_id(self, agent_id: str) -> InstalledAgent | None:
        return next((agent for agent in self.load() if agent.id == agent_id), None)

    def get_agent_paths(self) -> list[tuple[str, str]]:
        """Return ``(agent_id, blueprint_version)`` paths of installed agents."""
        out: list[tuple[str, str]] = []
        for agent in self.load():
            if self._factory is not None:
                versions = self._factory.list_versions(agent.id)
                if versions:
                    out.append((agent.id, versions[-1].version))
                    continue
            out.append((agent.id, agent.version))
        return out

    def list_agents(self) -> list[Blueprint]:
        """ACTIVE factory blueprints for installed agents (agent selector)."""
        if self._factory is None:
            return []
        active: list[Blueprint] = []
        for agent in self.load():
            for version in self._factory.list_versions(agent.id):
                if version.status is BlueprintStatus.ACTIVE:
                    active.append(version)
        return sorted(active, key=lambda b: (b.updated_at, b.name))

    def list_active_agents(self) -> list[Blueprint]:
        return self.list_agents()

    def register_or_raise(self, agent: InstalledAgent) -> None:
        agents = self.load()
        if any(existing.id == agent.id for existing in agents):
            raise ValueError(f"agent '{agent.id}' already registered in agents.yaml")
        agents.append(agent)
        agents.sort(key=lambda a: a.name)
        self.save(agents)

    def to_toml(self) -> str:
        """Render the manifest as the derived ``agents.toml`` artifact (gaps.md #16)."""
        return _agents_toml(self.load())

    def write_toml(self, path: Path = AGENTS_TOML_FILE) -> None:
        """Regenerate the duplicate ``agents.toml`` artifact from the manifest."""
        Path(path).write_text(self.to_toml(), encoding="utf-8")

    def remove(self, agent_id: str) -> None:
        self.save([agent for agent in self.load() if agent.id != agent_id])


def _json_safe(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def _now() -> str:
    return datetime.now(UTC).isoformat()


__all__ = [
    "AGENTS_FILE",
    "AGENTS_TOML_FILE",
    "DEFAULT_AGENTS_DIR",
    "AgentManager",
    "Blueprint",
    "BlueprintStatus",
    "InstalledAgent",
]

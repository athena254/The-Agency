"""Read-only owner/workspace agent capability projection (ui-spec §4.4).

Browsing this surface reads existing registries and inventories only: no tool
call, connection test, command execution or hook invocation is ever performed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agency.admission.models import OwnerPrincipal, PilotError
from agency.prototype.capability_copy import copy_for
from agency.prototype.owner_guard import guard_owner_request

CAPABILITY_KEY = "agent_capabilities"
UNKNOWN = "Unknown"
READ_ONLY = "Read only"
ROUTE_PREFIX = "/api/pilot/agents"
MAX_ROWS = 100
# Task 3 persists the digest-bound selection on Task.input under this key.
_CAPABILITY_ASSIGNMENT_KEY = "_capability_assignment"
_DEFAULT_MCP_CONFIG = Path("data/mcp_servers.json")
_SECRET_KEY_RE = re.compile(
    r"(?i)(?:api.?key|secret|token|password|passwd|credential|private.?key|authorization|bearer)"
)
_SOURCE = Literal[
    "blueprint", "workspace policy", "agent override", "runtime", "inventory", "Unknown"
]
_SECTION_NAME = Literal[
    "personalization",
    "behavior_tools",
    "memory",
    "subagents",
    "plugins",
    "mcp_servers",
    "skills",
    "commands",
    "hooks",
]
_AGENT_ID = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
]
_WORKSPACE_ID = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
]
_WORKSPACE_QUERY = Query(default=None)
_COMMAND_HELP: dict[str, tuple[str, str]] = {
    "new": ("Create a thread in the owner's workspace", "/new <title>"),
    "threads": ("List the owner's threads", "/threads"),
    "switch": ("Switch the active thread", "/switch <n|title>"),
    "current": ("Show the active thread", "/current"),
}


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CapabilityRow(_Wire):
    label: str
    value: str
    source: _SOURCE
    available_action: str | None = None
    unavailable_reason: str | None = None


class SectionView(_Wire):
    available: bool
    reason: str | None = None
    message: str = ""
    fix: str | None = None
    rows: list[CapabilityRow]


class SectionsView(_Wire):
    personalization: SectionView
    behavior_tools: SectionView
    memory: SectionView
    subagents: SectionView
    plugins: SectionView
    mcp_servers: SectionView
    skills: SectionView
    commands: SectionView
    hooks: SectionView


class CapabilityState(_Wire):
    available: bool
    reason: str
    message: str = ""
    fix: str | None = None


class WorkspaceScope(_Wire):
    mode: Literal["owner", "workspace"]
    workspace_id: str
    available: bool
    reason: str


class AgentCapabilitiesView(_Wire):
    agent_id: str
    workspace_id: str
    agent_version: str | None = None
    sections: SectionsView
    available_actions: list[str]
    workspace_scope: WorkspaceScope
    agent_capabilities: CapabilityState


@dataclass(frozen=True)
class _Ctx:
    state: Any
    butler: Any
    agent: Any
    agent_id: str
    metadata: Mapping[str, Any]
    blueprint: Any
    runtime: Any
    tool_registry: Any
    skill_registry: Any
    ams_configured: bool
    mcp_configs: tuple[Any, ...]
    plugin_inventory: Any
    hook_inventory: Any
    workspace_id: str
    workspace_mode: bool
    assignment: Mapping[str, Any] | None


def _text(value: Any, limit: int = 200) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Enum):
        value = value.value
    if not isinstance(value, (str, int, float)):
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _safe_meta(metadata: Any) -> dict[str, Any]:
    if not isinstance(metadata, Mapping):
        return {}
    return {
        str(key): value
        for key, value in metadata.items()
        if isinstance(key, str) and _SECRET_KEY_RE.search(key) is None
    }


def _records(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        entries: list[Any] = [value]
    else:
        try:
            entries = list(value)
        except TypeError:
            return []
    return [entry for entry in entries[:MAX_ROWS] if isinstance(entry, Mapping)]


def _safe_list(value: Any) -> list[str] | None:
    if value is None or isinstance(value, (str, bytes, Mapping)):
        return None
    try:
        entries = list(value)
    except TypeError:
        return None
    return [
        text
        for text in (_text(entry) for entry in entries[:MAX_ROWS])
        if text is not None and _SECRET_KEY_RE.search(text) is None
    ]


def _row(
    label: str,
    value: str | None,
    source: _SOURCE,
    action: str | None = None,
    reason: str | None = None,
) -> CapabilityRow:
    return CapabilityRow(
        label=label[:120],
        value=value[:240] if value is not None else UNKNOWN,
        source=source,
        available_action=action,
        unavailable_reason=reason,
    )


def _section(available: bool, reason: str | None, rows: list[CapabilityRow]) -> dict[str, Any]:
    if available:
        effective_reason = None
        message, fix = "This section is available.", None
    else:
        effective_reason = reason or "unavailable"
        message, fix = copy_for(effective_reason, available=False)
    return {
        "available": available,
        "reason": effective_reason,
        "message": message,
        "fix": fix,
        "rows": rows[:MAX_ROWS],
    }


def _lookup(registry: Any, key: str) -> Any | None:
    getter = getattr(registry, "get", None)
    if not callable(getter):
        return None
    try:
        return getter(key)
    except Exception:  # noqa: BLE001 — a degraded read is data, never a failure.
        return None


def _blueprint(factory: Any, metadata: Mapping[str, Any]) -> Any | None:
    blueprint_id = _text(metadata.get("blueprint_id"))
    version = _text(metadata.get("blueprint_version"))
    if factory is None or blueprint_id is None or version is None:
        return None
    getter = getattr(factory, "get", None)
    if not callable(getter):
        return None
    try:
        return getter(blueprint_id, version)
    except Exception:  # noqa: BLE001 — a missing blueprint is an unresolved value.
        return None


def _list_specs(registry: Any) -> list[Any] | None:
    lister = getattr(registry, "list_specs", None)
    if not callable(lister):
        return None
    try:
        return list(lister())
    except Exception:  # noqa: BLE001 — a broken catalog degrades one section only.
        return None


def _mcp_configs(state: Any) -> tuple[Any, ...]:
    from agency.tools.mcp_bridge import load_mcp_configs

    supplied = getattr(state, "mcp_configs", None)
    if isinstance(supplied, (tuple, list)):
        return tuple(supplied[:MAX_ROWS])
    path = getattr(state, "mcp_config_path", None)
    try:
        return load_mcp_configs(path if path is not None else _DEFAULT_MCP_CONFIG)[:MAX_ROWS]
    except (OSError, ValueError, TypeError):
        return ()


def _skill_records(registry: Any) -> list[tuple[str, str, str]] | None:
    conn = getattr(registry, "_conn", None)
    if conn is None:
        return None
    try:
        rows = conn.execute(
            "SELECT skill_id, version, status FROM skills ORDER BY skill_id, version LIMIT ?",
            (MAX_ROWS,),
        ).fetchall()
    except Exception:  # noqa: BLE001 — a broken registry is reported, not fatal.
        return None
    records: list[tuple[str, str, str]] = []
    for row in rows:
        try:
            skill_id, version, status = (_text(row[0]), _text(row[1]), _text(row[2]))
        except (IndexError, TypeError, KeyError):
            continue
        if skill_id and version and status:
            records.append((skill_id, version, status))
    return records


def _skill_pin_entries(value: Any) -> list[tuple[str, str, Mapping[str, Any]]] | None:
    """Read digest pin records; raw ``skill_refs`` pairs are not effective pins."""
    if value is None:
        return None
    pins: list[tuple[str, str, Mapping[str, Any]]] = []
    for entry in _records(value):
        skill_id = _text(_value(entry, "skill_id")) or _text(_value(entry, "id"))
        version = _text(_value(entry, "version"))
        if skill_id and version:
            pins.append((skill_id, version, entry))
    return pins


def _prompt_refs(blueprint: Any) -> str | None:
    refs = _value(blueprint, "prompt_refs", ())
    if not isinstance(refs, (list, tuple)):
        return None
    parts: list[str] = []
    for ref in refs[:20]:
        if isinstance(ref, (list, tuple)) and len(ref) == 2:
            left, right = _text(ref[0]), _text(ref[1])
            if left and right:
                parts.append(f"{left}@{right}")
        else:
            text = _text(ref)
            if text:
                parts.append(text)
    return ", ".join(parts) if parts else None


def _documents(butler: Any) -> list[str]:
    documents = _value(_value(butler, "_persona", None), "_documents", None)
    if not isinstance(documents, Mapping):
        return []
    return sorted(
        name for name in documents if isinstance(name, str) and _SECRET_KEY_RE.search(name) is None
    )


def _command_catalog() -> list[str]:
    from agency.butler import commands as command_module

    try:
        text = command_module.unknown_command_text("x")
    except Exception:  # noqa: BLE001 — no catalog means the section is unavailable.
        return []
    available = text.split("Available:", 1)[-1]
    return sorted(set(re.findall(r"/([a-z][a-z0-9_-]*)", available)))


def _grants(ctx: _Ctx) -> tuple[frozenset[str] | None, _SOURCE]:
    orch = getattr(ctx.butler, "_orchestrator", None) or getattr(ctx.butler, "orchestrator", None)
    resolve = getattr(orch, "_resolve_allowed_tools", None)
    from agency.tools.registry import ToolRegistry

    if callable(resolve) and isinstance(ctx.tool_registry, ToolRegistry):
        allowed = resolve(ctx.agent_id)
        if isinstance(allowed, frozenset):
            return allowed.intersection(
                spec.name for spec in ctx.tool_registry.list_specs()
            ), "workspace policy"
    for key in ("allowed_tools", "tool_grants"):
        listed = _safe_list(ctx.metadata.get(key))
        if listed is not None:
            return frozenset(listed), "agent override"
    policy = _value(ctx.state, "agent_tool_policy", None)
    if isinstance(policy, Mapping):
        listed = _safe_list(policy.get(ctx.agent_id))
        if listed is not None:
            return frozenset(listed), "workspace policy"
    requirements = _safe_list(_value(ctx.blueprint, "tool_requirements"))
    if requirements is not None:
        return frozenset(requirements), "blueprint"
    return None, "Unknown"


def _personalization(ctx: _Ctx) -> dict[str, Any]:
    documents = _documents(ctx.butler)
    if ctx.blueprint is None and not documents:
        return _section(False, "no_personalization_inventory", [])
    rows = [
        _row("Display name", _text(_value(ctx.agent, "name")), "runtime", READ_ONLY),
        _row("Role", _text(_value(ctx.agent, "domain")), "runtime", READ_ONLY),
    ]
    prompt = _prompt_refs(ctx.blueprint)
    if prompt is not None:
        rows.append(_row("Approved prompt reference", prompt, "blueprint", "View source"))
    elif documents:
        rows.append(
            _row("Approved prompt reference", ", ".join(documents), "agent override", "View source")
        )
    else:
        rows.append(
            _row("Approved prompt reference", None, "Unknown", None, "prompt_reference_unavailable")
        )
    version = _text(_value(ctx.blueprint, "version"))
    if version is not None:
        rows.append(_row("Version", version, "blueprint", READ_ONLY))
    else:
        override = _text(ctx.metadata.get("version"))
        rows.append(
            _row(
                "Version",
                override,
                "agent override" if override else "Unknown",
                READ_ONLY if override else None,
                None if override else "version_unavailable",
            )
        )
    return _section(True, None, rows)


def _behavior_tools(ctx: _Ctx) -> dict[str, Any]:
    grants, source = _grants(ctx)
    specs = _list_specs(ctx.tool_registry)
    if grants is None and specs is None:
        return _section(False, "tool_inventory_unavailable", [])
    rows = [_row("Domain", _text(_value(ctx.agent, "domain")), "runtime", READ_ONLY)]
    rows.append(
        _row(
            "Tool catalog",
            f"{len(specs)} registered tools" if specs is not None else None,
            "inventory" if specs is not None else "Unknown",
            READ_ONLY if specs is not None else None,
            None if specs is not None else "tool_registry_unavailable",
        )
    )
    if grants is None:
        rows.append(_row("Effective tool grants", None, "Unknown", None, "tool_grants_unavailable"))
    elif not grants:
        rows.append(_row("Effective tool grants", "none", source, READ_ONLY))
    else:
        rows.append(_row("Effective tool grants", ", ".join(sorted(grants)), source, READ_ONLY))
    limits = _text(ctx.metadata.get("tool_limits"))
    rows.append(
        _row(
            "Tool limits",
            limits,
            "agent override" if limits else "Unknown",
            READ_ONLY if limits else None,
            None if limits else "tool_limits_unavailable",
        )
    )
    provider = _text(ctx.metadata.get("provider"))
    model = _text(ctx.metadata.get("model"))
    disclosed = "/".join(part for part in (provider, model) if part) or None
    rows.append(
        _row(
            "Provider/model",
            disclosed,
            "agent override" if disclosed else "Unknown",
            READ_ONLY if disclosed else None,
            None if disclosed else "provider_not_disclosed",
        )
    )
    for block in _records(ctx.metadata.get("policy_blocks")):
        name = _text(_value(block, "name"))
        if name is None:
            continue
        reason = _text(_value(block, "reason"))
        rows.append(
            _row(
                "Policy: " + name,
                "blocked",
                "workspace policy",
                READ_ONLY,
                reason or "policy_reason_unavailable",
            )
        )
    return _section(True, None, rows)


def _memory(ctx: _Ctx) -> dict[str, Any]:
    """Project the AMS capability surface for the authorized scope.

    The service identity, the server-resolved workspace and the link to the
    already-scoped Memories view come from the server. No legacy store method
    is called and no raw memory item, tier or importance is ever projected.
    """
    if getattr(ctx.state, "memory_disabled", False) is True:
        return _section(False, "memory_service_disabled", [])
    if not ctx.ams_configured:
        return _section(False, "memory_inventory_unavailable", [])
    rows = [
        _row("Memory service", "agency_memory_service", "runtime", READ_ONLY),
        _row("Authorized workspace", ctx.workspace_id, "workspace policy", READ_ONLY),
    ]
    scopes = _safe_list(ctx.metadata.get("memory_scopes"))
    if scopes is None:
        rows.append(_row("Memory scopes", None, "Unknown", None, "memory_scopes_unavailable"))
    elif not scopes:
        rows.append(_row("Memory scopes", "none", "agent override", READ_ONLY))
    else:
        rows.append(_row("Memory scopes", ", ".join(scopes), "agent override", READ_ONLY))
    rows.append(_row("Recall", "available", "runtime", "View memories"))
    rows.append(
        _row(
            "Write",
            "not available",
            "runtime",
            READ_ONLY,
            "read_only_projection",
        )
    )
    rows.append(
        _row(
            "Scoped Memories view",
            "/api/pilot/observe/memories",
            "runtime",
            "View memories",
        )
    )
    return _section(True, None, rows)


def _subagents(ctx: _Ctx) -> dict[str, Any]:
    from agency.a2a.delegation import DelegationStatus

    targets = _safe_list(ctx.metadata.get("can_delegate_to"))
    source: _SOURCE = "agent override"
    if targets is None:
        if ctx.runtime is None:
            return _section(False, "delegation_inventory_unavailable", [])
        targets = []
        source = "runtime"
    if not targets:
        rows = [
            _row("Allowed delegate targets", None, "Unknown", None, "delegate_targets_unavailable")
        ]
    else:
        rows = [_row("Allowed delegate targets", ", ".join(targets), source, READ_ONLY)]
    limits = _text(ctx.metadata.get("delegation_limits"))
    rows.append(
        _row(
            "Delegation limits",
            limits,
            "agent override" if limits else "Unknown",
            READ_ONLY if limits else None,
            None if limits else "delegation_limits_unavailable",
        )
    )
    rows.append(
        _row(
            "Delegation states",
            ", ".join(state.value for state in DelegationStatus),
            "runtime",
            READ_ONLY,
        )
    )
    external = _text(ctx.metadata.get("external_worker_identity"))
    rows.append(
        _row(
            "External requester worker identity",
            external or "none",
            "agent override" if external else "Unknown",
            READ_ONLY if external else None,
            None if external else "external_worker_identity_unavailable",
        )
    )
    parent_identity = _text(ctx.metadata.get("parent_id"))
    if parent_identity:
        rows.append(_row("Parent identity", parent_identity, "blueprint", READ_ONLY))
    assignment = ctx.assignment
    if assignment is not None:
        executor = _text(assignment.get("executor_id"))
        if executor:
            rows.append(_row("Actual executor", executor, "runtime", READ_ONLY))
        parent_task = _text(assignment.get("parent_task_id"))
        if parent_task:
            rows.append(_row("Parent task", parent_task, "runtime", READ_ONLY))
        evidence = _text(assignment.get("evidence_ref"))
        if evidence:
            rows.append(_row("Assignment evidence", evidence, "runtime", READ_ONLY))
    return _section(True, None, rows)


def _plugins(ctx: _Ctx) -> dict[str, Any]:
    if not ctx.plugin_inventory:
        return _section(False, "no_plugin_inventory", [])
    assigned = set(_safe_list(ctx.metadata.get("plugins")) or ())
    rows: list[CapabilityRow] = []
    for entry in _records(ctx.plugin_inventory):
        name = _text(_value(entry, "name"))
        if name is None or _SECRET_KEY_RE.search(name):
            continue
        provides = _text(_value(entry, "provides"))
        provenance = _text(_value(entry, "provenance"))
        value = (
            f"provides {provides or UNKNOWN}; provenance {provenance or UNKNOWN}; "
            f"assigned {'yes' if name in assigned else 'no'}"
        )
        rows.append(
            _row(
                "Plugin: " + name,
                value,
                "inventory",
                READ_ONLY,
                None if provides and provenance else "plugin_metadata_unavailable",
            )
        )
    return _section(True, None, rows) if rows else _section(False, "no_plugin_inventory", [])


def _mcp_servers(ctx: _Ctx) -> dict[str, Any]:
    if not ctx.mcp_configs:
        return _section(False, "no_mcp_configuration", [])
    reported = _value(ctx.state, "mcp_reachability", None)
    reported = reported if isinstance(reported, Mapping) else {}
    grants, grants_source = _grants(ctx)
    rows: list[CapabilityRow] = []
    for config in ctx.mcp_configs:
        name = _text(_value(config, "name"))
        if name is None:
            continue
        allowlist = _safe_list(_value(config, "tool_allowlist")) or []
        rows.append(_row("MCP " + name + ": configured", "yes", "workspace policy", READ_ONLY))
        reach = _text(_value(reported, name))
        if reach is None:
            rows.append(
                _row(
                    "MCP " + name + ": reachable",
                    None,
                    "Unknown",
                    None,
                    "reachability_not_reported",
                )
            )
        else:
            rows.append(_row("MCP " + name + ": reachable", reach, "runtime", READ_ONLY))
        if grants is None:
            rows.append(
                _row("MCP " + name + ": allowed", None, "Unknown", None, "tool_grants_unavailable")
            )
        else:
            allowed = sorted(
                tool for tool in allowlist if tool in grants or f"{name}__{tool}" in grants
            )
            rows.append(
                _row(
                    "MCP " + name + ": allowed",
                    ", ".join(allowed) if allowed else "none",
                    grants_source,
                    READ_ONLY,
                )
            )
    return _section(True, None, rows) if rows else _section(False, "no_mcp_configuration", [])


def _skills(ctx: _Ctx) -> dict[str, Any]:
    records = _skill_records(ctx.skill_registry)
    if records is None:
        return _section(False, "skill_registry_unavailable", [])
    imported = [record for record in records if record[2] in ("DRAFT", "TESTING")]
    approved = {
        (skill_id, version)
        for skill_id, version, status in records
        if status in ("APPROVED", "PUBLISHED")
    }
    rows = [
        _row(
            "Imported skills",
            str(len(imported)) if records else None,
            "inventory" if records else "Unknown",
            READ_ONLY if records else None,
            None if records else "skill_inventory_unavailable",
        ),
        _row("Approved skills", str(len(approved)), "inventory", READ_ONLY),
    ]
    blueprint = ctx.blueprint
    if blueprint is not None:
        blueprint_id = _text(_value(blueprint, "blueprint_id"))
        blueprint_version = _text(_value(blueprint, "version"))
        if blueprint_id and blueprint_version:
            rows.append(
                _row("Blueprint", f"{blueprint_id}@{blueprint_version}", "blueprint", READ_ONLY)
            )
    assignment = ctx.assignment
    profile = ctx.metadata.get("skill_profile")
    profile = profile if isinstance(profile, Mapping) else {}
    manifest = ""
    if assignment is not None:
        manifest = _text(assignment.get("profile_ref")) or _text(profile.get("profile_id")) or ""
        digest = _text(assignment.get("manifest_digest"))
        evidence = _text(assignment.get("evidence_ref"))
        if manifest:
            rows.append(_row("Manifest", manifest, "blueprint", READ_ONLY))
        if digest:
            rows.append(_row("Manifest digest", digest, "runtime", READ_ONLY))
        if evidence:
            rows.append(_row("Evidence", evidence, "runtime", READ_ONLY))

    source = assignment.get("pins") if assignment is not None else ctx.metadata.get("skills")
    pins = _skill_pin_entries(source)
    if pins is None:
        rows.append(
            _row("Effective skills", None, "Unknown", None, "skill_assignments_unavailable")
        )
        return _section(True, None, rows)

    unavailable: dict[tuple[str, str], str] = {}
    if assignment is not None:
        for entry in _records(assignment.get("unavailable")):
            skill_id = _text(_value(entry, "skill_id"))
            version = _text(_value(entry, "version"))
            reason = _text(_value(entry, "reason"))
            if skill_id and version and reason:
                unavailable[(skill_id, version)] = reason[:64]
    effective = [
        (skill_id, version, pin)
        for skill_id, version, pin in pins
        if (skill_id, version) in approved and (skill_id, version) not in unavailable
    ]
    rows.append(
        _row(
            "Effective skills",
            ", ".join(f"{skill_id}@{version}" for skill_id, version, _ in effective)
            if effective
            else "none",
            "agent override",
            READ_ONLY,
        )
    )
    for skill_id, version, pin in effective:
        provenance = _text(pin.get("provenance"))
        rows.append(
            _row(
                f"Skill: {skill_id}@{version}",
                f"approved; provenance {provenance or 'not_reported'}",
                "blueprint" if manifest else "inventory",
                "View source",
                None if provenance else "pin_provenance_unavailable",
            )
        )
    # Union keeps pins omitted from the admitted set by dispatch visible with
    # the same bounded reason the runtime returned, never a blank "Unknown".
    missing = {
        (skill_id, version): pin
        for skill_id, version, pin in pins
        if (skill_id, version) not in approved
    }
    for key in unavailable:
        missing.setdefault(key, {})
    for skill_id, version in missing:
        label = f"Skill: {skill_id}@{version}"
        bounded = unavailable.get((skill_id, version))
        rows.append(
            _row(
                label,
                "unavailable" if bounded else None,
                "runtime" if bounded else "Unknown",
                None,
                bounded or "pinned_skill_version_unavailable",
            )
        )
    return _section(True, None, rows)


def _commands(ctx: _Ctx) -> dict[str, Any]:
    catalog = _command_catalog()
    if not catalog:
        return _section(False, "command_catalog_unavailable", [])
    channel = _text(getattr(ctx.state, "command_channel", None)) or "pilot"
    rows = [_row("Channel", channel, "runtime", READ_ONLY)]
    for name in catalog:
        purpose, usage = _COMMAND_HELP.get(name, (None, None))
        rows.append(
            _row(
                "Command /" + name,
                f"{purpose or UNKNOWN}; usage: {usage or UNKNOWN}",
                "inventory",
                READ_ONLY,
                None if purpose else "command_documentation_unavailable",
            )
        )
    return _section(True, None, rows)


def _hooks(ctx: _Ctx) -> dict[str, Any]:
    if not ctx.hook_inventory:
        return _section(False, "no_hook_inventory", [])
    builtin = set(_safe_list(getattr(ctx.state, "builtin_hooks", ())) or ())
    rows: list[CapabilityRow] = []
    for entry in _records(ctx.hook_inventory):
        event = _text(_value(entry, "event"))
        if event is None:
            continue
        effect = _text(_value(entry, "effect"))
        scope = _text(_value(entry, "scope"))
        outcome = _text(_value(entry, "last_outcome"))
        rows.append(
            _row(
                "Hook: " + event,
                f"effect {effect or UNKNOWN}; scope {scope or UNKNOWN}; outcome {outcome or UNKNOWN}",
                "runtime" if event in builtin else "inventory",
                READ_ONLY,
                None if effect else "hook_effect_unavailable",
            )
        )
    return _section(True, None, rows) if rows else _section(False, "no_hook_inventory", [])


_BUILDERS: dict[_SECTION_NAME, Callable[[_Ctx], dict[str, Any]]] = {
    "personalization": _personalization,
    "behavior_tools": _behavior_tools,
    "memory": _memory,
    "subagents": _subagents,
    "plugins": _plugins,
    "mcp_servers": _mcp_servers,
    "skills": _skills,
    "commands": _commands,
    "hooks": _hooks,
}


async def _boundary(request: Request) -> tuple[Any, OwnerPrincipal]:
    principal, _ = await guard_owner_request(
        request,
        getattr(request.app.state, "owner_authenticator", None),
        csrf_token=None,
        write=False,
    )
    pilot = getattr(request.app.state, "pilot", None)
    if pilot is None:
        raise PilotError("disabled")
    return pilot, principal


async def _saved_assignment(orchestrator: Any, agent_id: str) -> Mapping[str, Any] | None:
    """Read the last digest-bound selection dispatch persisted for this agent."""
    manager = getattr(orchestrator, "_task_manager", None)
    lister = getattr(manager, "list_tasks", None)
    if not callable(lister):
        return None
    try:
        tasks = await lister(created_by=agent_id)
    except Exception:  # noqa: BLE001 — degraded assignment evidence stays bounded.
        return None
    saved: list[Mapping[str, Any]] = []
    for task in tasks:
        task_input = _value(task, "input", None)
        facts = (
            task_input.get(_CAPABILITY_ASSIGNMENT_KEY) if isinstance(task_input, Mapping) else None
        )
        if isinstance(facts, Mapping) and _text(facts.get("executor_id")) == agent_id:
            saved.append(facts)
    return dict(saved[-1]) if saved else None


async def _context(
    request: Request,
    principal: OwnerPrincipal,
    agent_id: str,
    workspace_id: str,
    workspace_mode: bool,
) -> _Ctx:
    state = request.app.state
    butler = getattr(state, "butler", None)
    orchestrator = getattr(butler, "_orchestrator", None) or getattr(butler, "orchestrator", None)
    identities = getattr(orchestrator, "_identity_registry", None)
    agent = _lookup(identities, agent_id)
    if agent is None:
        raise PilotError("not_found")
    metadata = _safe_meta(_value(agent, "metadata", None))
    owner = _text(metadata.get("owner_id"))
    if owner is not None and owner != principal.owner_id:
        raise PilotError("not_found")
    declared = _text(metadata.get("workspace_id"))
    if workspace_mode and declared is not None and declared != workspace_id:
        raise PilotError("forbidden")
    config = getattr(orchestrator, "_config", None)
    factory = getattr(orchestrator, "_factory", None) or _value(config, "agent_factory", None)
    return _Ctx(
        state=state,
        butler=butler,
        agent=agent,
        agent_id=agent_id,
        metadata=metadata,
        blueprint=_blueprint(factory, metadata),
        runtime=getattr(orchestrator, "_runtime_registry", None),
        tool_registry=getattr(orchestrator, "_tool_registry", None),
        skill_registry=getattr(orchestrator, "_skill_registry", None),
        ams_configured=(
            getattr(state, "memory_disabled", False) is not True
            and getattr(orchestrator, "_memory_store", None) is not None
        ),
        mcp_configs=_mcp_configs(state),
        plugin_inventory=getattr(state, "plugin_inventory", None),
        hook_inventory=getattr(state, "hook_inventory", None),
        workspace_id=workspace_id,
        workspace_mode=workspace_mode,
        assignment=await _saved_assignment(orchestrator, agent_id),
    )


def _route_paths(routes: Any) -> set[str]:
    paths: set[str] = set()
    for route in routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            paths |= _route_paths(getattr(nested, "routes", ()))
        else:
            paths.add(str(getattr(route, "path", "")))
    return paths


def capability_state(app: Any = None) -> dict[str, dict[str, Any]]:
    """Additive capability key for ``/api/pilot/capabilities`` integration."""
    available = True
    reason = "owner_scoped_read_only_projection"
    if app is not None:
        paths = _route_paths(getattr(app, "routes", ()))
        if not any(path.startswith(ROUTE_PREFIX) for path in paths):
            available = False
            reason = "agent_capabilities_route_unmounted"
    message, fix = copy_for(reason, available=available)
    return {
        CAPABILITY_KEY: {
            "available": available,
            "reason": reason,
            "message": message,
            "fix": fix,
        }
    }


def _project(ctx: _Ctx, app: Any) -> AgentCapabilitiesView:
    sections = SectionsView(
        **{name: SectionView.model_validate(builder(ctx)) for name, builder in _BUILDERS.items()}
    )
    version = _text(_value(ctx.blueprint, "version")) or _text(ctx.metadata.get("version"))
    scope = WorkspaceScope(
        mode="workspace" if ctx.workspace_mode else "owner",
        workspace_id=ctx.workspace_id,
        available=ctx.workspace_mode,
        reason="workspace_mode"
        if ctx.workspace_mode
        else "workspace_mode_unavailable_using_owner_scope",
    )
    return AgentCapabilitiesView(
        agent_id=ctx.agent_id,
        workspace_id=ctx.workspace_id,
        agent_version=version,
        sections=sections,
        available_actions=["view_source", "request_change"],
        workspace_scope=scope,
        agent_capabilities=CapabilityState.model_validate(capability_state(app)[CAPABILITY_KEY]),
    )


router = APIRouter(prefix=ROUTE_PREFIX, tags=["owner-agent-capabilities"])


@router.get(
    "/{agent_id}/capabilities",
    response_model=AgentCapabilitiesView,
    response_model_exclude_none=True,
)
async def agent_capabilities(
    request: Request,
    agent_id: _AGENT_ID,
    workspace: _WORKSPACE_ID | None = _WORKSPACE_QUERY,
) -> AgentCapabilitiesView:
    _pilot, principal = await _boundary(request)
    state = request.app.state
    workspace_mode = getattr(state, "workspace_mode", None) is True
    if workspace_mode and workspace is None:
        raise PilotError("invalid_request")
    resolved = workspace or principal.owner_id
    ctx = await _context(request, principal, agent_id, resolved, workspace_mode)
    return _project(ctx, request.app)


__all__ = [
    "CAPABILITY_KEY",
    "AgentCapabilitiesView",
    "CapabilityRow",
    "CapabilityState",
    "SectionView",
    "SectionsView",
    "WorkspaceScope",
    "agent_capabilities",
    "capability_state",
    "router",
]

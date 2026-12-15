"""Hermetic route tests for the read-only agent capability projection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import PilotError
from agency.butler import commands as command_module
from agency.butler.persona import PersonaFraming
from agency.capability.adapters import SkillCapabilityAdapter
from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType
from agency.factory.service import AgentFactory, Blueprint, BlueprintStatus
from agency.factory.skill_profile import ProfileResolution, ResolvedSkillPin
from agency.kernel.identity import Agent, Capability, IdentitySource, Role, TrustLevel
from agency.prototype.agent_capabilities_api import (
    _COMMAND_HELP,
    CAPABILITY_KEY,
    capability_state,
    router,
)
from agency.prototype.pilot import pilot_error_response
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus
from agency.tools import mcp_bridge
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
OTHER_TOKEN = "SYNTHETIC_OTHER_OWNER_TOKEN_32_CHARS"
CSRF = "synthetic-csrf-token"
SECRET_ARG = "SYNTHETIC_ARG_SECRET_7c1b"
SECRET_VALUE = "SYNTHETIC_CONFIG_SECRET_2e5d"
SECRET_META = "SYNTHETIC_META_SECRET_4a9f"
SECTIONS = frozenset(
    {
        "personalization",
        "behavior_tools",
        "memory",
        "subagents",
        "plugins",
        "mcp_servers",
        "skills",
        "commands",
        "hooks",
    }
)
SOURCES = frozenset(
    {"blueprint", "workspace policy", "agent override", "runtime", "inventory", "Unknown"}
)


class _FakeFactory:
    def __init__(self, blueprint: Blueprint) -> None:
        self.blueprint = blueprint

    def get(self, blueprint_id: str, version: str) -> Blueprint:
        if (blueprint_id, version) == (self.blueprint.blueprint_id, self.blueprint.version):
            return self.blueprint
        raise KeyError((blueprint_id, version))


class _FakeToolRegistry:
    def list_specs(self) -> list[object]:
        return [object()]

    def run(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("tool execution attempted during a read")


class _ExplodingToolRegistry:
    def list_specs(self) -> list[object]:
        return []

    def run(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("tool execution attempted during a read")

    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("tool execution attempted during a read")


class _FakeMemoryStore:
    def list_all(self, *_args: Any, **_kwargs: Any) -> list[object]:
        return []

    def search(self, *_args: Any, **_kwargs: Any) -> list[object]:
        return []

    def add(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("memory write attempted during a read")


class _ExplodingHook:
    def run(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("hook execution attempted during a read")


@pytest.fixture
async def api(concrete: Any):
    c = concrete
    service = make_service(c)
    orch = c["orch"]
    previous = getattr(orch, "_skill_registry", None)
    if previous is not None:
        previous.close()
    orch._skill_registry = SkillRegistry(":memory:", allowed_permissions=frozenset({"inspect"}))
    authenticator = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr(OWNER_TOKEN),
    )
    app = FastAPI()
    app.state.butler = c["butler"]
    app.state.pilot = service
    app.state.owner_authenticator = authenticator
    app.state.csrf_token = CSRF
    app.include_router(router)
    app.add_exception_handler(PilotError, lambda _request, exc: pilot_error_response(exc))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": CSRF,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, c, app
    registry = orch._skill_registry
    if registry is not None:
        registry.close()


def register_agent(
    c: Any,
    agent_id: str,
    *,
    metadata: dict[str, Any] | None = None,
    domain: str = "research",
) -> Agent:
    agent = Agent(
        id=agent_id,
        name=agent_id.title(),
        domain=domain,
        trust_level=TrustLevel.TRUSTED,
        capabilities=[Capability(name="inspect")],
        metadata=dict(metadata or {}),
    )
    c["orch"]._identity_registry.register(agent)
    c["orch"]._runtime_registry.register(agent)
    return agent


def make_blueprint(**changes: Any) -> Blueprint:
    values: dict[str, Any] = {
        "blueprint_id": "bp-a",
        "version": "1.2.3",
        "name": "Blueprint A",
        "domain": "research",
        "tool_requirements": ("calculator", "utc_time"),
        "prompt_refs": (("pack", "1.0.0"),),
        "status": BlueprintStatus.ACTIVE,
    }
    values.update(changes)
    return Blueprint(**values)


def register_skill(orch: Any, *, status: SkillStatus = SkillStatus.PUBLISHED) -> None:
    registry = orch._skill_registry
    registry.register(
        SkillSpec(
            skill_id="approved_skill",
            version="1.0.0",
            name="Synthetic skill",
            description="Synthetic",
            inputs={},
            outputs={},
            permissions=("inspect",),
            implementation="synthetic.skill",
            provenance="synthetic",
            status=SkillStatus.DRAFT,
        )
    )
    if status is not SkillStatus.DRAFT:
        registry.transition("approved_skill", "1.0.0", SkillStatus.TESTING, "synthetic")
    if status in (SkillStatus.APPROVED, SkillStatus.PUBLISHED):
        registry.transition("approved_skill", "1.0.0", SkillStatus.APPROVED, "synthetic")
    if status is SkillStatus.PUBLISHED:
        registry.transition("approved_skill", "1.0.0", SkillStatus.PUBLISHED, "synthetic")


def write_mcp_config(path: Path, *, reachability: bool = True) -> None:
    path.write_text(
        json.dumps(
            [
                {
                    "name": "fake_mcp",
                    "command": "/synthetic/" + SECRET_ARG,
                    "args": ["--token", SECRET_ARG],
                    "env": {"API_KEY": SECRET_VALUE},
                    "tool_allowlist": ["calculator", "web_search"],
                }
            ]
        ),
        encoding="utf-8",
    )


def row_value(body: dict[str, Any], section: str, label: str) -> str:
    return next(row["value"] for row in body["sections"][section]["rows"] if row["label"] == label)


def all_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for section in body["sections"].values() for row in section["rows"]]


async def test_all_sections_populated_with_safe_values(api: Any, tmp_path: Path) -> None:
    client, c, app = api
    register_agent(
        c,
        "agent-a",
        metadata={
            "blueprint_id": "bp-a",
            "blueprint_version": "1.2.3",
            "allowed_tools": ["calculator", "utc_time"],
            "tool_limits": "max 4 calls",
            "provider": "echo",
            "model": "synthetic-model",
            "memory_scopes": ["owner", "agent"],
            "can_delegate_to": ["agent-b"],
            "delegation_limits": "max 2 handoffs",
            "external_worker_identity": "worker-a",
            "plugins": ["ext-one"],
            "skills": [{"skill_id": "approved_skill", "version": "1.0.0"}],
            "api_key": SECRET_META,
        },
    )
    c["orch"]._factory = _FakeFactory(make_blueprint())
    c["orch"]._tool_registry = _FakeToolRegistry()
    c["orch"]._memory_store = _FakeMemoryStore()
    c["butler"]._persona = PersonaFraming(None, {"SOUL": "soul text", "IDENTITY": "identity text"})
    register_skill(c["orch"])
    app.state.plugin_inventory = [
        {"name": "ext-one", "provides": "synthetic extension", "provenance": "synthetic"}
    ]
    app.state.hook_inventory = [
        {
            "event": "tool_preflight",
            "effect": "deny unsafe calls",
            "scope": "owner",
            "last_outcome": "ok",
        }
    ]
    app.state.builtin_hooks = ["tool_preflight"]
    mcp_path = tmp_path / "mcp.json"
    write_mcp_config(mcp_path)
    app.state.mcp_config_path = str(mcp_path)
    app.state.mcp_reachability = {"fake_mcp": "reachable"}

    response = await client.get("/api/pilot/agents/agent-a/capabilities?workspace=ws-1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "agent_id",
        "workspace_id",
        "agent_version",
        "sections",
        "available_actions",
        "workspace_scope",
        CAPABILITY_KEY,
    }
    assert body["agent_id"] == "agent-a"
    assert body["workspace_id"] == "ws-1"
    assert body["agent_version"] == "1.2.3"
    assert body["available_actions"] == ["view_source", "request_change"]
    assert body["workspace_scope"] == {
        "mode": "owner",
        "workspace_id": "ws-1",
        "available": False,
        "reason": "workspace_mode_unavailable_using_owner_scope",
    }
    # Additive plain-English copy: message always present in the view;
    # fix is excluded (None) while available via response_model_exclude_none.
    capability_entry = body[CAPABILITY_KEY]
    assert capability_entry["available"] is True
    assert capability_entry["reason"] == "owner_scoped_read_only_projection"
    assert capability_entry["message"] and "_" not in capability_entry["message"]
    assert "fix" not in capability_entry
    assert set(body["sections"]) == SECTIONS
    for section in body["sections"].values():
        assert section["available"] is True and section["rows"]
        assert section["message"] and "_" not in section["message"]
        assert "fix" not in section
        assert (
            {"available", "rows", "message"}
            <= set(section)
            <= {
                "available",
                "reason",
                "rows",
                "message",
                "fix",
            }
        )
    for row in all_rows(body):
        assert set(row) <= {"label", "value", "source", "available_action", "unavailable_reason"}
        assert row["source"] in SOURCES
        assert "Unknown" not in row["value"]
        assert row["source"] != "Unknown"
    assert "calculator" in row_value(body, "behavior_tools", "Effective tool grants")
    assert "web_search" not in row_value(body, "behavior_tools", "Effective tool grants")
    assert "calculator" in row_value(body, "mcp_servers", "MCP fake_mcp: allowed")
    assert "web_search" not in row_value(body, "mcp_servers", "MCP fake_mcp: allowed")
    assert row_value(body, "mcp_servers", "MCP fake_mcp: reachable") == "reachable"
    assert "pack@1.0.0" in row_value(body, "personalization", "Approved prompt reference")
    assert "approved_skill@1.0.0" in row_value(body, "skills", "Effective skills")
    for secret in (SECRET_ARG, SECRET_VALUE, SECRET_META, "API_KEY", "args", "env"):
        assert secret not in response.text
    assert c["requests"] == []


async def test_two_agents_have_distinct_tool_grants(api: Any) -> None:
    client, c, _app = api
    register_agent(c, "agent-a", metadata={"allowed_tools": ["calculator", "utc_time"]})
    register_agent(c, "agent-b", metadata={"allowed_tools": ["web_search"]})
    c["orch"]._tool_registry = _FakeToolRegistry()

    first = await client.get("/api/pilot/agents/agent-a/capabilities")
    second = await client.get("/api/pilot/agents/agent-b/capabilities")
    assert first.status_code == second.status_code == 200
    first_grants = row_value(first.json(), "behavior_tools", "Effective tool grants")
    second_grants = row_value(second.json(), "behavior_tools", "Effective tool grants")
    assert first_grants == "calculator, utc_time"
    assert second_grants == "web_search"


async def test_all_sections_unavailable_when_inventories_are_absent(
    api: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, c, app = api
    register_agent(c, "bare")
    c["orch"]._tool_registry = None
    c["orch"]._memory_store = None
    c["orch"]._runtime_registry = None
    c["orch"]._skill_registry = None
    c["orch"]._config.pop("agent_factory", None)
    c["orch"]._factory = None
    c["butler"]._persona = None
    monkeypatch.setattr(command_module, "unknown_command_text", lambda _command: "")
    app.state.mcp_config_path = str(tmp_path / "missing.json")

    response = await client.get("/api/pilot/agents/bare/capabilities")
    assert response.status_code == 200, response.text
    body = response.json()
    reasons: dict[str, str] = {}
    for name, section in body["sections"].items():
        assert section["available"] is False
        assert section["rows"] == []
        assert isinstance(section["reason"], str) and section["reason"]
        assert section["message"] and "_" not in section["message"]
        assert section["reason"] not in section["message"]
        assert section["fix"] and "_" not in section["fix"]
        reasons[name] = section["reason"]
    assert reasons == {
        "personalization": "no_personalization_inventory",
        "behavior_tools": "tool_inventory_unavailable",
        "memory": "memory_inventory_unavailable",
        "subagents": "delegation_inventory_unavailable",
        "plugins": "no_plugin_inventory",
        "mcp_servers": "no_mcp_configuration",
        "skills": "skill_registry_unavailable",
        "commands": "command_catalog_unavailable",
        "hooks": "no_hook_inventory",
    }


async def test_unknown_values_are_labelled(
    api: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, c, app = api
    register_agent(
        c,
        "partial",
        metadata={
            "blueprint_id": "bp-a",
            "blueprint_version": "1.2.3",
            "skills": [{"skill_id": "absent", "version": "2.0.0"}],
        },
    )
    c["orch"]._factory = _FakeFactory(make_blueprint(prompt_refs=(), tool_requirements=()))
    c["orch"]._memory_store = object()
    c["butler"]._persona = None
    app.state.plugin_inventory = [{"name": "ext-two"}]
    app.state.hook_inventory = [{"event": "preflight"}]
    mcp_path = tmp_path / "mcp.json"
    write_mcp_config(mcp_path)
    app.state.mcp_config_path = str(mcp_path)
    monkeypatch.setitem(_COMMAND_HELP, "new", (None, None))

    response = await client.get("/api/pilot/agents/partial/capabilities")
    assert response.status_code == 200, response.text
    body = response.json()
    for name, section in body["sections"].items():
        assert section["available"] is True, (name, section)
        marked = [
            row
            for row in section["rows"]
            if row["source"] == "Unknown" or "Unknown" in row["value"]
        ]
        assert marked, name
    assert row_value(body, "personalization", "Approved prompt reference") == "Unknown"
    assert row_value(body, "mcp_servers", "MCP fake_mcp: reachable") == "Unknown"
    assert row_value(body, "skills", "Skill: absent@2.0.0") == "Unknown"


async def test_browsing_never_invokes_tools_commands_hooks_or_connections(
    api: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, c, app = api
    register_agent(c, "quiet", metadata={"allowed_tools": ["calculator"]})
    c["orch"]._tool_registry = _ExplodingToolRegistry()
    c["orch"]._memory_store = _FakeMemoryStore()
    app.state.hook_inventory = [{"event": "preflight", "effect": "deny", "run": _ExplodingHook()}]
    mcp_path = tmp_path / "mcp.json"
    write_mcp_config(mcp_path)
    app.state.mcp_config_path = str(mcp_path)

    def no_spawn(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("mcp connection attempted during a read")

    monkeypatch.setattr(mcp_bridge.subprocess, "Popen", no_spawn)
    monkeypatch.setattr(mcp_bridge, "discover_tools", no_spawn)
    monkeypatch.setattr(mcp_bridge, "_StdioSession", no_spawn)
    monkeypatch.setattr(command_module.ThreadCommands, "execute", no_spawn)

    response = await client.get("/api/pilot/agents/quiet/capabilities")
    assert response.status_code == 200, response.text
    assert c["requests"] == []


async def test_guards_cross_scope_and_status_codes(
    api: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, c, app = api
    register_agent(c, "agent-a", metadata={"workspace_id": "ws-2"})
    register_agent(c, "foreign", metadata={"owner_id": "other"})

    client.headers.pop("Authorization")
    missing = await client.get("/api/pilot/agents/agent-a/capabilities")
    assert missing.status_code == 401 and missing.json()["code"] == "unauthorized"
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    wrong = await client.get("/api/pilot/agents/agent-a/capabilities")
    assert wrong.status_code == 401 and wrong.json()["code"] == "unauthorized"
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"

    foreign_origin = await client.get(
        "/api/pilot/agents/agent-a/capabilities", headers={"Origin": "http://evil.invalid"}
    )
    assert foreign_origin.status_code == 403 and foreign_origin.json()["code"] == "forbidden"
    foreign_host = await client.get(
        "/api/pilot/agents/agent-a/capabilities", headers={"Host": "evil.invalid"}
    )
    assert foreign_host.status_code == 403

    assert (await client.get("/api/pilot/agents/missing/capabilities")).status_code == 404
    foreign_owner = await client.get("/api/pilot/agents/foreign/capabilities")
    assert foreign_owner.status_code == 404 and foreign_owner.json()["code"] == "not_found"
    assert (await client.get("/api/pilot/agents/bad!id/capabilities")).status_code == 422
    assert (await client.post("/api/pilot/agents/agent-a/capabilities", json={})).status_code == 405

    app.state.workspace_mode = True
    assert (await client.get("/api/pilot/agents/agent-a/capabilities")).status_code == 422
    denied = await client.get("/api/pilot/agents/agent-a/capabilities?workspace=ws-1")
    assert denied.status_code == 403 and denied.json()["code"] == "forbidden"
    allowed = await client.get("/api/pilot/agents/agent-a/capabilities?workspace=ws-2")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["workspace_scope"]["mode"] == "workspace"
    assert allowed.json()["workspace_scope"]["available"] is True


async def test_capability_state_is_additive(api: Any) -> None:
    _client, _c, app = api
    state = capability_state(app)
    assert set(state) == {CAPABILITY_KEY}
    entry = state[CAPABILITY_KEY]
    assert entry["available"] is True
    assert entry["reason"] == "owner_scoped_read_only_projection"
    assert entry["message"] and "_" not in entry["message"]
    assert entry["fix"] is None
    merged = {"tools": {"available": True, "reason": "owner_tool_policy"}, **state}
    assert set(merged) == {"tools", CAPABILITY_KEY}
    unmounted = capability_state(FastAPI())[CAPABILITY_KEY]
    assert unmounted["available"] is False
    assert unmounted["reason"] == "agent_capabilities_route_unmounted"
    assert unmounted["message"] and "_" not in unmounted["message"]
    assert unmounted["reason"] not in unmounted["message"]
    assert unmounted["fix"] and "_" not in unmounted["fix"]


def _publish_skill(orch: Any, skill_id: str, version: str, implementation: str) -> str:
    registry = orch._skill_registry
    registry.register(
        SkillSpec(
            skill_id=skill_id,
            version=version,
            name=f"{skill_id} fixture",
            description="Governed capability evidence fixture.",
            inputs={},
            outputs={},
            permissions=(),
            implementation=implementation,
            provenance="real factory metadata",
            status=SkillStatus.DRAFT,
        )
    )
    registry.transition(skill_id, version, SkillStatus.TESTING, "fixture")
    registry.transition(skill_id, version, SkillStatus.APPROVED, "fixture")
    registry.publish(skill_id, version, "fixture")
    return SkillCapabilityAdapter(registry).get(skill_id, version).content_digest


def _approved_pin(
    skill_id: str, version: str, digest: str, *, available: bool = True
) -> ResolvedSkillPin:
    return ResolvedSkillPin(
        skill_id=skill_id,
        version=version,
        digest=digest,
        required=available,
        form="executable",
        eligible_roles=(),
        min_scope="",
        permissions=(),
        native_status="PUBLISHED",
        available=available,
        unavailable_reason="" if available else "skill_retired",
        graph_digest=digest,
        profile_ref="gov-profile@1.0.0",
        approver="human-approver",
        provenance="approved manifest",
    )


async def test_factory_identity_shows_effective_assignment_evidence(api: Any) -> None:
    """The view reports what dispatch admitted, not a rewritten skill list."""
    client, c, _app = api
    orch = c["orch"]
    digest = _publish_skill(orch, "e2e-count", "1.0.0", "e2e.count")
    optional_digest = _publish_skill(orch, "e2e-optional", "2.0.0", "e2e.optional")
    orch._skill_registry.transition("e2e-optional", "2.0.0", SkillStatus.DEPRECATED, "fixture")
    orch._skill_registry.transition("e2e-optional", "2.0.0", SkillStatus.RETIRED, "fixture")
    pinned = [
        _approved_pin("e2e-count", "1.0.0", digest),
        _approved_pin("e2e-optional", "2.0.0", optional_digest, available=False),
    ]
    pins = [pin.to_dict() for pin in pinned]
    manifest = CapabilityManifest(
        1,
        "gov-profile@1.0.0",
        Role.SPECIALIZED.value,
        "engineering",
        (),
        tuple(
            CapabilityRef(
                CapabilityType.SKILL, pin["skill_id"], pin["version"], digest=pin["digest"]
            )
            for pin in pins
        ),
        tuple(pin["graph_digest"] for pin in pins),
        (),
    )
    blueprint = Blueprint(
        blueprint_id="bp-frontend",
        version="1.0.0",
        name="Frontend blueprint",
        domain="engineering",
        role=Role.SPECIALIZED,
        owner_id="owner",
        parent_id="coding-domain",
        skill_refs=(("e2e-count", "1.0.0"), ("e2e-optional", "2.0.0")),
        skill_profile_json=json.dumps(
            ProfileResolution(
                profile_id="gov-profile",
                version="1.0.0",
                role=Role.SPECIALIZED.value,
                profile_digest=manifest.digest,
                pins=pinned,
            ).to_dict()
        ),
        capability_manifest_json=json.dumps(manifest.to_dict()),
        status=BlueprintStatus.ACTIVE,
    )
    # Real Factory identity metadata: skill_refs are [id, version] pairs while
    # the governed profile writes dict-shaped pins plus skill_profile.
    metadata = AgentFactory._typed_metadata(blueprint)
    assert metadata["skill_refs"] == [["e2e-count", "1.0.0"], ["e2e-optional", "2.0.0"]]
    assert metadata["skills"] == pins
    assert metadata["skill_profile"]["profile_id"] == "gov-profile"
    c["orch"]._factory = _FakeFactory(blueprint)
    domain = Agent(
        id="coding-domain",
        name="Coding",
        domain="engineering",
        role=Role.DOMAIN,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        owner_id="owner",
        trust_level=TrustLevel.TRUSTED,
        capabilities=[Capability(name="inspect")],
        metadata={"blueprint_id": "coding-domain", "owner_id": "owner"},
    )
    orch._identity_registry.register(domain)
    orch._runtime_registry.register(domain)
    agent = Agent(
        id="frontend-specialized",
        name="Frontend",
        domain="engineering",
        role=Role.SPECIALIZED,
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
        owner_id="owner",
        parent_id="coding-domain",
        trust_level=TrustLevel.TRUSTED,
        capabilities=[Capability(name="inspect")],
        metadata=metadata,
    )
    orch._identity_registry.register(agent)
    orch._runtime_registry.register(agent)

    parent = await orch._task_manager.create_task(
        title="accessibility handoff",
        created_by="coding-domain",
        input={"description": "review accessibility", "grants": {}},
    )
    assignment = orch._resolve_assignment(
        agent, scope="review accessibility", parent_task=parent, parent_task_id=parent.task_id
    )
    assert assignment is not None
    await orch._task_manager.create_task(
        title="a11y leaf",
        created_by=agent.id,
        input={"description": "a11y", "_capability_assignment": assignment},
    )

    response = await client.get(
        "/api/pilot/agents/frontend-specialized/capabilities?workspace=ws-1"
    )
    assert response.status_code == 200, response.text
    body = response.json()

    def skill_row(label: str) -> dict[str, Any]:
        return next(row for row in body["sections"]["skills"]["rows"] if row["label"] == label)

    def delegation_row(label: str) -> dict[str, Any]:
        return next(row for row in body["sections"]["subagents"]["rows"] if row["label"] == label)

    assert skill_row("Blueprint")["value"] == "bp-frontend@1.0.0"
    assert skill_row("Manifest")["value"] == "gov-profile@1.0.0"
    assert skill_row("Manifest digest")["value"] == assignment["manifest_digest"]
    assert skill_row("Evidence")["value"] == assignment["evidence_ref"]
    assert skill_row("Effective skills")["value"] == "e2e-count@1.0.0"
    published = skill_row("Skill: e2e-count@1.0.0")
    assert "approved manifest" in published["value"]  # provenance
    assert published["source"] != "Unknown"
    unavailable = skill_row("Skill: e2e-optional@2.0.0")
    assert unavailable["value"] != "Unknown"
    assert unavailable["unavailable_reason"] == "skill_retired"
    assert delegation_row("Actual executor")["value"] == agent.id
    assert delegation_row("Parent task")["value"] == parent.task_id
    assert delegation_row("Parent identity")["value"] == "coding-domain"
    assert c["requests"] == []


async def test_factory_identity_pin_resolves_in_capability_view(api: Any, tmp_path: Path) -> None:
    """H-4(c): a real factory-issued identity's dual-written ``skills`` pins
    resolve in the read path — no saved assignment, no "Unknown" skill."""
    client, c, _app = api
    orch = c["orch"]
    digest = _publish_skill(orch, "h4-count", "1.0.0", "h4.count")
    pin = _approved_pin("h4-count", "1.0.0", digest)
    profile = ProfileResolution(
        profile_id="gov-profile",
        version="1.0.0",
        role=Role.DOMAIN.value,
        profile_digest="a" * 64,
        pins=[pin],
    ).to_dict()
    factory = AgentFactory(
        str(tmp_path / "h4-factory.db"),
        authorizer=lambda _actor, permission: permission == "agent.approve",
        allowed_capabilities={"inspect"},
        is_skill_published=lambda _sid, _ver: True,
    )
    try:
        factory.create(
            "h4-agent",
            "1.0.0",
            "H4 Agent",
            domain="research",
            capabilities=["inspect"],
            skill_refs=[("h4-count", "1.0.0")],
            role=Role.DOMAIN,
            owner_id="owner",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            skill_profile=profile,
            creator="maker",
        )
        factory.approve("h4-agent", "1.0.0", approver="approver-1", evidence="approved")
        agent = factory.activate("h4-agent", "1.0.0")
        # Dual-write: legacy pin check reads skill_refs, the view reads skills.
        assert agent.metadata["skill_refs"] == [["h4-count", "1.0.0"]]
        assert agent.metadata["skills"][0]["skill_id"] == "h4-count"
        orch._factory = factory
        orch._identity_registry.register(agent)
        orch._runtime_registry.register(agent)

        response = await client.get(f"/api/pilot/agents/{agent.id}/capabilities?workspace=ws-1")
        assert response.status_code == 200, response.text
        body = response.json()
        rows = body["sections"]["skills"]["rows"]
        effective = next(row for row in rows if row["label"] == "Effective skills")
        skill = next(row for row in rows if row["label"] == "Skill: h4-count@1.0.0")
        assert effective["value"] == "h4-count@1.0.0"
        assert effective["source"] != "Unknown"
        assert skill["value"] != "Unknown"
        assert skill["source"] != "Unknown"
    finally:
        factory.close()

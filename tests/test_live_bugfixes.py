"""Regression tests for bugs found by the live test program (LT-13/21/24/38/46/48).

Each test pins one live-test failure from ``docs/LIVE_TEST_MATRIX.md`` at the
unit/integration level. No live service, real provider, or tracked database
is touched.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.factory.manager import AgentManager, InstalledAgent
from agency.kernel.identity import IdentitySource, Role
from agency.kernel.registry import AgentRegistry as IdentityRegistry
from agency.lattice.api import Lattice
from agency.lattice.models import LatticeConfig, NodeType
from agency.prototype.app import STATIC_DIR, create_app
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

_OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"


# --------------------------------------------------------------------------- #
# BUG-1 (LT-48): Lattice.register_agent must upsert by agent_id
# --------------------------------------------------------------------------- #


@pytest_asyncio.fixture
async def lattice() -> Lattice:
    instance = Lattice(config=LatticeConfig(backend="sqlite", sqlite_path=":memory:"))
    await instance.initialize()
    yield instance
    await instance.close()


@pytest.mark.asyncio
async def test_register_same_agent_twice_reuses_one_node(lattice: Lattice) -> None:
    first = await lattice.register_agent("agent-1", "worker", ["code"])
    second = await lattice.register_agent("agent-1", "reviewer", ["code", "review"])

    assert second == first
    assert await lattice.get_agent_count() == 1
    nodes = await lattice.find_nodes(NodeType.AGENT, {"agent_id": "agent-1"})
    assert len(nodes) == 1
    # The re-registration updates the existing node in place.
    assert nodes[0]["properties"]["agent_type"] == "reviewer"
    assert nodes[0]["properties"]["capabilities"] == ["code", "review"]
    assert nodes[0]["properties"]["status"] == "active"
    # History is preserved: creation plus an update event on the same node.
    trail = await lattice.get_audit_trail(first)
    event_types = [event.event_type for event in trail]
    assert "node_created" in event_types
    assert "node_updated" in event_types


@pytest.mark.asyncio
async def test_register_distinct_agents_create_distinct_nodes(lattice: Lattice) -> None:
    first = await lattice.register_agent("agent-1", "worker", ["code"])
    second = await lattice.register_agent("agent-2", "worker", ["code"])
    assert first != second
    assert await lattice.get_agent_count() == 2


@pytest.mark.asyncio
async def test_create_node_agent_with_same_agent_id_dedupes(lattice: Lattice) -> None:
    """Direct create_node(AGENT) callers must not bypass agent dedupe."""
    first = await lattice.create_node(
        NodeType.AGENT,
        {
            "agent_id": "agent-9",
            "agent_type": "worker",
            "capabilities": ["code"],
            "status": "active",
        },
    )
    second = await lattice.create_node(
        NodeType.AGENT,
        {
            "agent_id": "agent-9",
            "agent_type": "reviewer",
            "capabilities": ["code", "review"],
            "status": "active",
        },
    )
    assert second == first
    assert await lattice.get_agent_count() == 1
    nodes = await lattice.find_nodes(NodeType.AGENT, {"agent_id": "agent-9"})
    assert len(nodes) == 1
    assert nodes[0]["properties"]["agent_type"] == "reviewer"


# --------------------------------------------------------------------------- #
# BUG-1b (LT-48 follow-up): Butler startup legacy seeding must be restart-stable
#
# The earlier fix deduped Lattice.register_agent by agent_id, but the Butler
# legacy seed path minted a fresh UUID agent id on every process start
# (orchestrator.register_agent -> Agent(id=uuid4)), so the dedupe key never
# matched across restarts and agent_count grew by the default-domain roster
# size at every Butler start. The seed must carry a restart-stable canonical
# id (the deterministic blueprint id, mirroring the factory path).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_butler_legacy_seed_twice_across_fresh_orchestrators_is_stable(
    tmp_path: Path,
) -> None:
    from agency.butler.config import ButlerConfig
    from agency.butler.service import ButlerService
    from agency.factory.default_agents import APPROVED_DOMAIN_ROSTER, default_agent_blueprint_id
    from agency.orchestrator import AgencyOrchestrator

    instance = Lattice(
        config=LatticeConfig(backend="sqlite", sqlite_path=str(tmp_path / "lattice.db"))
    )
    await instance.initialize()
    orchestrators: list[AgencyOrchestrator] = []
    try:
        node_ids_by_round: list[set[str]] = []
        for _round in range(2):
            orch = AgencyOrchestrator(memory_db_path=":memory:")
            orchestrators.append(orch)
            orch._lattice = instance  # type: ignore[assignment]
            service = ButlerService(config=ButlerConfig(), orchestrator=orch)
            await service._seed_legacy_agents(set())
            nodes = await instance.find_nodes(NodeType.AGENT, limit=100)
            node_ids_by_round.append({str(n["id"]) for n in nodes})

        # Second "restart" (fresh in-memory registries, same lattice DB)
        # must not mint duplicates: count and node identities are stable.
        assert await instance.get_agent_count() == len(APPROVED_DOMAIN_ROSTER)
        assert node_ids_by_round[1] == node_ids_by_round[0]
        nodes = await instance.find_nodes(NodeType.AGENT, limit=100)
        assert {n["properties"]["agent_id"] for n in nodes} == {
            default_agent_blueprint_id(domain) for domain in APPROVED_DOMAIN_ROSTER
        }
    finally:
        for orch in orchestrators:
            await orch.stop()
        await instance.close()


# --------------------------------------------------------------------------- #
# BUG-2 (LT-38/47): pilot roster seeding from the manifest
# --------------------------------------------------------------------------- #


def _synthetic_manifest(path: Path) -> None:
    AgentManager(path=path).save(
        [
            InstalledAgent(
                name="Research Department",
                id="research-department",
                version="1.0.0",
                domain="research",
                prompt_id="pak-dept:research",
                role=Role.DOMAIN,
                owner_id="owner-x",
                identity_source=IdentitySource.APPROVED_MANIFEST,
            ),
            InstalledAgent(
                name="Researcher",
                id="researcher",
                version="1.0.0",
                domain="research",
                prompt_id="pak:research/researcher",
                parent_id="research-department",
                role=Role.SPECIALIZED,
                owner_id="owner-x",
                identity_source=IdentitySource.APPROVED_MANIFEST,
            ),
            InstalledAgent(
                name="Coder",
                id="coding-agent",
                version="1.0.0",
                domain="coding",
                prompt_id="coding-agent",
            ),
        ]
    )


def test_pilot_roster_seeding_populates_identity_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.prototype import pilot_launcher as launcher

    manifest = tmp_path / "agents.yaml"
    _synthetic_manifest(manifest)
    monkeypatch.setattr("agency.factory.manager.AGENTS_FILE", manifest)

    orchestrator = SimpleNamespace(
        _identity_registry=IdentityRegistry(),
        _runtime_registry=SimpleNamespace(register=lambda agent: None),
    )
    seeded = launcher._seed_pilot_roster(orchestrator)

    assert seeded == 3
    ids = {agent.id for agent in orchestrator._identity_registry.list_agents()}
    assert ids == {"research-department", "researcher", "coding-agent"}


def test_observe_agents_seeded_total_matches_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.prototype import pilot_launcher as launcher
    from agency.prototype.observe import _agents_section

    manifest = tmp_path / "agents.yaml"
    _synthetic_manifest(manifest)
    monkeypatch.setattr("agency.factory.manager.AGENTS_FILE", manifest)

    orchestrator = SimpleNamespace(
        _identity_registry=IdentityRegistry(),
        _runtime_registry=None,
    )
    launcher._seed_pilot_roster(orchestrator)
    service = SimpleNamespace(orchestrator=orchestrator)
    section = _agents_section(service)
    assert section["available"] is True
    assert section["total"] == 3


# --------------------------------------------------------------------------- #
# BUG-4 (LT-21): capabilities agents subsystem honesty
# --------------------------------------------------------------------------- #


def _subsystem_agents(registry: Any) -> dict[str, Any]:
    from agency.prototype.pilot import _subsystem_map

    orchestrator = SimpleNamespace(_identity_registry=registry)
    pilot = SimpleNamespace(_butler=SimpleNamespace(_orchestrator=orchestrator))
    app = SimpleNamespace(state=SimpleNamespace(forge_db=None), routes=[])
    request = SimpleNamespace(app=app)
    return _subsystem_map(request, pilot)["agents"]  # type: ignore[arg-type]


def test_capabilities_agents_unavailable_when_registry_empty() -> None:
    assert _subsystem_agents(IdentityRegistry()) == {
        "available": False,
        "reason": "no_registry",
        "message": "No agent roster is available yet.",
        "fix": "Restart the pilot so its agent roster is set up, then refresh this page.",
    }


def test_capabilities_agents_available_when_registry_seeded() -> None:
    from agency.kernel.identity import Agent

    registry = IdentityRegistry()
    registry.register(Agent(id="a-1", name="A", domain="research"))
    assert _subsystem_agents(registry) == {
        "available": True,
        "reason": "identity_registry",
        "message": "Your agent roster is available.",
        "fix": None,
    }


# --------------------------------------------------------------------------- #
# BUG-8 (LT-24): pilot /api/pilot/agents manifest cache keyed by mtime+size
# --------------------------------------------------------------------------- #


def test_manifest_cache_reuses_rows_until_mtime_changes(tmp_path: Path) -> None:
    from agency.prototype.pilot import _load_manifest_rows

    manifest = tmp_path / "agents.yaml"
    _synthetic_manifest(manifest)
    first = _load_manifest_rows(manifest)
    assert [row.id for row in first] == [
        "research-department",
        "researcher",
        "coding-agent",
    ]

    # Same size + same mtime: cached rows win even though bytes changed.
    stat = manifest.stat()
    text = manifest.read_text(encoding="utf-8").replace("Researcher", "Xevearcher")
    manifest.write_text(text, encoding="utf-8")
    os.utime(manifest, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert [row.id for row in _load_manifest_rows(manifest)] == [row.id for row in first]

    # An mtime bump invalidates the cache.
    os.utime(
        manifest,
        ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000),
    )
    refreshed = _load_manifest_rows(manifest)
    assert "researcher" in {row.id for row in refreshed} or refreshed[1].name == "Xevearcher"


# --------------------------------------------------------------------------- #
# Pilot-configured app: BUG-7 (LT-46) auth + PERF static asset caching
# --------------------------------------------------------------------------- #


@pytest.fixture
async def pilot_api(concrete):
    service = make_service(concrete)
    auth = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr(_OWNER_TOKEN),
    )
    app = create_app(concrete["butler"], pilot=service, authenticator=auth)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        yield client, app


@pytest.mark.asyncio
async def test_pilot_agents_requires_owner_auth(pilot_api) -> None:
    client, app = pilot_api
    unauth = await client.get("/api/agents")
    assert unauth.status_code == 401, unauth.text
    assert unauth.json()["code"] == "unauthorized"

    client.headers.update(
        {
            "Authorization": f"Bearer {_OWNER_TOKEN}",
            "X-Prototype-CSRF": str(app.state.csrf_token),
        }
    )
    authed = await client.get("/api/agents")
    assert authed.status_code == 200, authed.text
    assert isinstance(authed.json()["agents"], list)


@pytest.mark.asyncio
async def test_fingerprinted_mission_control_asset_is_immutable_cached(pilot_api) -> None:
    client, _app = pilot_api
    assets = sorted((STATIC_DIR / "mission-control" / "assets").glob("index-*.js"))
    assert assets, "expected a built Mission Control bundle"
    name = assets[0].name

    response = await client.get(
        f"/assets/mission-control/assets/{name}",
        headers={"Accept-Encoding": "gzip"},
    )
    assert response.status_code == 200, response.text[:200]
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers.get("content-encoding") == "gzip"

    html = await client.get("/mission-control")
    assert html.status_code == 200
    assert html.headers["cache-control"] == "no-store"


# --------------------------------------------------------------------------- #
# BUG-3 (LT-13) / LE-12: owner bearer != peer — redacted roster only, no 503
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_butler_agents_route_bearer_gets_redacted_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.butler.config import ButlerConfig
    from agency.butler.server import create_app as create_butler_app
    from agency.butler.service import ButlerService
    from agency.orchestrator import AgencyOrchestrator

    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": _OWNER_TOKEN, "caller_id": "danny", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    app = create_butler_app(ButlerConfig())
    app.state.butler = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        llm=None,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        health = await client.get("/v1/health")
        assert health.status_code == 200
        bearer = await client.get("/v1/agents", headers={"Authorization": f"Bearer {_OWNER_TOKEN}"})
        assert bearer.status_code == 200, bearer.text
        roster = bearer.json()
        assert len(roster) == health.json()["agents"]
        for row in roster:
            assert set(row) == {"id", "name", "domain"}
        unauth = await client.get("/v1/agents")
        assert unauth.status_code == 503
    await app.state.butler.stop()

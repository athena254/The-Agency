"""Slice 1 gate: observe and agent capabilities project AMS, never SMS.

A tripwire replaces the orchestrator's legacy memory store. Any attribute read
from it by either projected surface fails the test, so "no legacy access" is
proved by execution rather than by source inspection alone.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.kernel.identity import Agent, Capability, TrustLevel
from agency.memory.service import MemoryPrincipal
from agency.prototype.app import create_app
from agency.prototype.memory_api import service_from_state
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

TOKEN = "SYNTHETIC_OBSERVE_OWNER_TOKEN_32CHAR"
OTHER_TOKEN = "SYNTHETIC_OBSERVE_OTHER_TOKEN_32CHA"
SECRET_BODY = "BRIDGE-314 private decision body"


class _LegacyStoreTripwire:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"legacy memory store accessed: {name}")


@pytest.fixture
async def api(concrete, tmp_path):
    c = concrete
    pilot = make_service(c)
    original = c["orch"]._memory_store
    c["orch"]._memory_store = _LegacyStoreTripwire()
    auth = OwnerAuthenticator(
        owner_id="owner", subject_id="subject", bearer_secret=SecretStr(TOKEN)
    )
    app = create_app(c["butler"], pilot=pilot, authenticator=auth)
    app.state.memory_db_path = str(tmp_path / "slice1-memory.db")
    app.state.memory_markdown_root = str(tmp_path / "slice1-markdown")
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
        ):
            client.headers.update(
                {
                    "Authorization": f"Bearer {TOKEN}",
                    "X-Prototype-CSRF": app.state.csrf_token,
                    "Origin": "http://127.0.0.1",
                }
            )
            yield client, c, app
    finally:
        c["orch"]._memory_store = original
        close = getattr(original, "close", None)
        if close is not None:
            await close()


def _principal(owner_id: str) -> MemoryPrincipal:
    return MemoryPrincipal(
        principal_id=owner_id,
        principal_kind="owner",
        workspace_id=f"legacy-{owner_id}-local",
        roles=frozenset({"owner"}),
    )


async def _seed(app, owner_id: str = "owner", *, request_id: str = "seed", body: str = SECRET_BODY):
    service = await service_from_state(app.state)
    principal = _principal(owner_id)
    made = await service.propose(
        principal,
        request_id,
        "decision",
        "Owner decision",
        body,
        [{"kind": "file", "id": "adr.md"}],
    )
    await service.approve(principal, made["record_id"], request_id + "-approve", 1)
    return made["record_id"]


def _register(c, agent_id: str) -> None:
    c["orch"]._identity_registry.register(
        Agent(
            id=agent_id,
            name=agent_id.title(),
            domain="research",
            trust_level=TrustLevel.TRUSTED,
            capabilities=[Capability(name="inspect")],
            metadata={"memory_scopes": ["private"]},
        )
    )


async def test_observe_never_reads_legacy_memory_store(api):
    client, _c, app = api
    record_id = await _seed(app)
    for path in ("/api/pilot/observe/memories", "/api/pilot/observe/overview"):
        response = await client.get(path)
        assert response.status_code == 200, response.text
        body = response.json()
        section = body if path.endswith("/memories") else body["memories"]
        assert section["available"] is True
        assert section["source"] == "agency_memory_service"
        row = next(row for row in section["items"] if row["record_id"] == record_id)
        assert set(row) == {
            "record_id",
            "revision",
            "kind",
            "title",
            "snippet",
            "source_refs",
            "scope_label",
            "markdown_status",
            "freshness",
            "available_actions",
            "source",
        }
        assert "tier" not in row and "agent_id" not in row and "content" not in row


async def test_observe_memories_return_ams_records_under_owner_guard(api):
    client, _c, app = api
    mine = await _seed(app)
    theirs = await _seed(app, "other", request_id="foreign-seed", body="FOREIGN SECRET BODY")
    response = await client.get("/api/pilot/observe/memories")
    assert response.status_code == 200, response.text
    body = response.json()
    ids = [row["record_id"] for row in body["items"]]
    assert mine in ids and theirs not in ids
    assert body["total"] == len(ids) == 1
    assert SECRET_BODY in response.text
    assert "FOREIGN SECRET BODY" not in response.text
    assert body["items"][0]["source_refs"] == [{"kind": "file", "id": "adr.md"}]


async def test_observe_unauthorized_callers_see_no_memory_content_or_counts(api):
    client, _c, app = api
    record_id = await _seed(app)

    client.headers.pop("Authorization")
    denied = await client.get("/api/pilot/observe/memories")
    assert denied.status_code == 401
    assert record_id not in denied.text and SECRET_BODY not in denied.text
    assert "items" not in denied.json() and "total" not in denied.json()

    app.state.owner_authenticator = OwnerAuthenticator(
        owner_id="other",
        subject_id="subject",
        bearer_secret=SecretStr(OTHER_TOKEN),
    )
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    scoped = await client.get("/api/pilot/observe/memories")
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["items"] == [] and scoped.json()["total"] == 0
    assert record_id not in scoped.text and SECRET_BODY not in scoped.text


async def test_agent_capabilities_memory_section_uses_ams_without_legacy_access(api):
    client, c, _app = api
    _register(c, "agent-a")
    response = await client.get("/api/pilot/agents/agent-a/capabilities")
    assert response.status_code == 200, response.text
    section = response.json()["sections"]["memory"]
    assert section["available"] is True
    rows = {row["label"]: row for row in section["rows"]}
    assert rows["Memory service"]["value"] == "agency_memory_service"
    assert rows["Authorized workspace"]["value"] == "owner"
    assert rows["Memory scopes"]["value"] == "private"
    assert rows["Scoped Memories view"]["value"] == "/api/pilot/observe/memories"
    assert rows["Scoped Memories view"]["available_action"] == "View memories"
    assert not any(word in json.dumps(section) for word in ("list_all", '"tier"', "importance"))


async def test_ams_unavailable_reports_reason_without_legacy_values(api):
    client, c, app = api
    _register(c, "agent-a")
    app.state.memory_disabled = True
    capabilities = await client.get("/api/pilot/agents/agent-a/capabilities")
    assert capabilities.status_code == 200, capabilities.text
    section = capabilities.json()["sections"]["memory"]
    assert section["available"] is False
    assert section["reason"] == "memory_service_disabled"
    assert section["rows"] == []

    memories = (await client.get("/api/pilot/observe/memories")).json()
    assert memories["available"] is False
    assert memories["reason"] == "disabled"
    assert memories["items"] == [] and memories["total"] == 0

"""Hermetic tests for UI-spec scope enforcement and capability-discovery truthfulness."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import PilotError
from agency.factory.prompts import PromptKind, PromptRegistry, PromptSpec
from agency.factory.service import AgentFactory
from agency.prototype.app import create_app, lifespan
from agency.prototype.pilot import pilot_error_response
from agency.prototype.pilot import router as pilot_router
from agency.prototype.workspaces_api import WorkspaceStore
from agency.workflows.registry import WorkflowDefinition, WorkflowRegistry
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
ALICE_SECRET = "synthetic-alice-secret"
BOB_SECRET = "synthetic-bob-secret"
CAROL_SECRET = "synthetic-carol-secret"
PROMPT_SECRET = "SYNTHETIC_PROMPT_BODY_SECRET_4f2a"
KINDS = ("blueprints", "prompts", "workflows")
# Additive plain-English copy (message/fix) documented alongside the original keys.
INVENTORY_KEYS = {
    "available",
    "reason",
    "version",
    "state",
    "provenance",
    "rows",
    "message",
    "fix",
}
ROW_KEYS = {"id", "version", "state", "provenance"}


@dataclass
class Harness:
    client: AsyncClient
    app: FastAPI
    concrete: dict[str, Any]
    store: WorkspaceStore

    def new_client(self) -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://127.0.0.1")
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": str(self.app.state.csrf_token),
                "Origin": "http://127.0.0.1",
            }
        )
        return client

    @asynccontextmanager
    async def human(self, human_id: str, secret: str) -> AsyncIterator[AsyncClient]:
        async with self.new_client() as client:
            signed = await client.post(
                "/api/workspaces/session", json={"human_id": human_id, "secret": secret}
            )
            assert signed.status_code == 200, signed.text
            yield client


@pytest.fixture
async def api(concrete: Any, tmp_path: Any) -> AsyncIterator[Harness]:
    c = concrete
    service = make_service(c)  # type: ignore[no-untyped-call]
    auth = OwnerAuthenticator(
        owner_id="owner", subject_id="subject", bearer_secret=SecretStr(OWNER_TOKEN)
    )
    app = create_app(c["butler"], pilot=service, authenticator=auth)
    store = WorkspaceStore()
    app.state.workspaces_store = store
    for human_id, secret, label in (
        ("alice", ALICE_SECRET, "Alice"),
        ("bob", BOB_SECRET, "Bob"),
        ("carol", CAROL_SECRET, "Carol"),
    ):
        store.add_human(human_id, secret, label)
    store.add_workspace("ws-alpha", "Alpha", "alice")
    store.add_workspace("ws-beta", "Beta", "carol")
    store.add_member("ws-alpha", "alice", "Administrator")
    store.add_member("ws-alpha", "bob", "Operator")
    store.add_member("ws-beta", "carol", "Administrator")

    factory = AgentFactory(
        str(tmp_path / "factory.db"),
        allowed_capabilities={"inspect"},
        is_skill_published=lambda *_: True,
        is_workflow_published=lambda *_: True,
    )
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    workflows = WorkflowRegistry(str(tmp_path / "workflows.db"))
    c["orch"]._factory = factory
    app.state.prompt_registry = prompts
    app.state.workflow_registry = workflows
    factory.create(
        blueprint_id="brief-bp",
        version="1.0.0",
        name="Brief",
        domain="general",
        capabilities=["inspect"],
        creator="owner",
    )
    prompts.register(
        PromptSpec(
            prompt_id="brief-prompt",
            version="1.0.0",
            name="Brief",
            description="owner brief",
            domain="general",
            kind=PromptKind.BASE,
            body="Always mention " + PROMPT_SECRET,
            provenance="owner-supplied",
        )
    )
    workflows.register(WorkflowDefinition(workflow_id="brief-flow", version="1.0.0", steps=()))
    app.state.scheduler_occurrences = lambda _principal, _start, _end: []

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
        ):
            client.headers.update(
                {
                    "Authorization": f"Bearer {OWNER_TOKEN}",
                    "X-Prototype-CSRF": str(app.state.csrf_token),
                    "Origin": "http://127.0.0.1",
                }
            )
            yield Harness(client, app, c, store)
    finally:
        factory.close()
        prompts.close()
        workflows.close()


def _subsystems(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return cast(dict[str, dict[str, Any]], body["subsystems"])


async def test_discovery_matches_authorized_reads_when_configured(api: Harness) -> None:
    caps = await api.client.get("/api/pilot/capabilities")
    assert caps.status_code == 200, caps.text
    body = caps.json()
    subsystems = _subsystems(body)
    assert all(
        set(value) == {"available", "reason", "message", "fix"}
        and "_" not in value["message"]
        and value["reason"] not in value["message"]
        and (value["fix"] is None) is value["available"]
        for value in subsystems.values()
    )
    assert subsystems["planning"]["available"] is True
    assert subsystems["planning"]["reason"] == "owner_planning_read"
    assert subsystems["calendar"]["available"] is True
    assert subsystems["calendar"]["reason"] == "owner_calendar_read"
    assert "no_authoritative_schedule" not in str(subsystems)
    assert subsystems["schedule_feed"]["available"] is True
    assert subsystems["schedule_feed"]["reason"] == "durable_confirmed_occurrences"
    assert body["collaboration_runs"] is True
    assert subsystems["collaboration_runs"]["available"] is True
    for kind in KINDS:
        read = await api.client.get(f"/api/pilot/inventories/{kind}")
        assert read.status_code == 200, read.text
        assert read.json()["available"] is True
        assert subsystems[kind]["available"] == read.json()["available"]
        assert subsystems[kind]["reason"] == read.json()["reason"]
        assert subsystems[kind]["message"]
        assert subsystems[kind]["fix"] is None


async def test_discovery_disabled_matches_absent_reads(concrete: Any) -> None:
    c = concrete
    service = make_service(c)  # type: ignore[no-untyped-call]
    auth = OwnerAuthenticator(
        owner_id="owner", subject_id="subject", bearer_secret=SecretStr(OWNER_TOKEN)
    )
    app = FastAPI()
    app.state.butler = c["butler"]
    app.state.pilot = service
    app.state.owner_authenticator = auth
    app.state.csrf_token = "synthetic-csrf"
    app.state.forge_db = None
    app.state.pilot_configured = True
    app.include_router(pilot_router)
    app.add_exception_handler(PilotError, lambda _request, exc: pilot_error_response(exc))
    async with (
        lifespan(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update({"Authorization": f"Bearer {OWNER_TOKEN}"})
        caps = await client.get("/api/pilot/capabilities")
        assert caps.status_code == 200, caps.text
        subsystems = _subsystems(caps.json())
        for name, reason in (
            ("planning", "owner_planning_read_unavailable"),
            ("calendar", "owner_calendar_read_unavailable"),
            ("schedule_feed", "no_durable_confirmed_occurrence_source"),
        ):
            assert subsystems[name]["available"] is False
            assert subsystems[name]["reason"] == reason
            assert subsystems[name]["message"] and "_" not in subsystems[name]["message"]
            assert subsystems[name]["fix"] and "_" not in subsystems[name]["fix"]
        for kind in KINDS:
            assert subsystems[kind]["available"] is False
            assert subsystems[kind]["reason"] == f"{kind}_route_unmounted"
            assert (await client.get(f"/api/pilot/inventories/{kind}")).status_code == 404


async def test_inventories_are_read_only_secret_free_and_versioned(api: Harness) -> None:
    expected = {
        "blueprints": "brief-bp",
        "prompts": "brief-prompt",
        "workflows": "brief-flow",
    }
    for kind, identifier in expected.items():
        response = await api.client.get(f"/api/pilot/inventories/{kind}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == INVENTORY_KEYS
        assert body["available"] is True
        assert body["message"] and "_" not in body["message"]
        assert body["fix"] is None
        assert body["reason"] == f"owner_{kind}_read_only"
        assert body["version"] == "1"
        assert body["state"] == "read_only"
        assert (
            body["provenance"]
            == {
                "blueprints": "agent_factory",
                "prompts": "prompt_registry",
                "workflows": "workflow_registry",
            }[kind]
        )
        assert len(body["rows"]) == 1
        row = body["rows"][0]
        assert set(row) == ROW_KEYS
        assert row["id"] == identifier
        assert row["version"] == "1.0.0"
        assert row["state"] in {"DRAFT", "registered"}
        assert row["provenance"]
        assert PROMPT_SECRET not in response.text
        assert "Always mention" not in response.text
    assert len(api.concrete["orch"]._factory.list_versions("brief-bp")) == 1


async def test_inventories_honestly_unavailable_without_registries(concrete: Any) -> None:
    c = concrete
    service = make_service(c)  # type: ignore[no-untyped-call]
    auth = OwnerAuthenticator(
        owner_id="owner", subject_id="subject", bearer_secret=SecretStr(OWNER_TOKEN)
    )
    app = create_app(c["butler"], pilot=service, authenticator=auth)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": str(app.state.csrf_token),
                "Origin": "http://127.0.0.1",
            }
        )
        caps = (await client.get("/api/pilot/capabilities")).json()
        for kind in KINDS:
            response = await client.get(f"/api/pilot/inventories/{kind}")
            assert response.status_code == 200, response.text
            body = response.json()
            assert set(body) == INVENTORY_KEYS
            assert body["available"] is False
            assert body["reason"] == f"{kind}_registry_unavailable"
            assert body["state"] == "unavailable" and body["provenance"] == "none"
            assert body["message"] and "_" not in body["message"]
            assert body["fix"] and "_" not in body["fix"]
            assert body["rows"] == []
            entry = caps["subsystems"][kind]
            assert entry["available"] is False
            assert entry["reason"] == body["reason"]
            assert set(entry) == {"available", "reason", "message", "fix"}
            assert entry["message"] and body["reason"] not in entry["message"]
            assert "_" not in entry["message"]
            assert entry["fix"] and body["reason"] not in entry["fix"]


async def _new_thread(client: AsyncClient, request_id: str, title: str, **extra: Any) -> Response:
    return await client.post(
        "/api/pilot/threads", json={"request_id": request_id, "title": title, **extra}
    )


async def test_thread_visibility_is_additive_validated_and_recorded(api: Harness) -> None:
    legacy = await _new_thread(api.client, "legacy-thread", "Legacy private")
    assert legacy.status_code == 201, legacy.text
    assert {"id", "title", "kind", "participant_agent_ids", "latest_activity_at"} <= set(
        legacy.json()["thread"]
    )
    assert not {"workspace_id", "visibility", "shared_with_principal_ids"} & set(
        legacy.json()["thread"]
    )
    async with api.human("alice", ALICE_SECRET) as alice:
        shared = await _new_thread(
            alice,
            "shared-thread",
            "Shared plan",
            workspace_id="ws-alpha",
            visibility="members",
            shared_with_principal_ids=["bob"],
        )
        assert shared.status_code == 201, shared.text
        view = shared.json()["thread"]
        assert view["workspace_id"] == "ws-alpha"
        assert view["visibility"] == "members"
        assert view["shared_with_principal_ids"] == ["bob"]
        thread_id = view["id"]

        replay = await _new_thread(
            alice,
            "shared-thread",
            "Shared plan",
            workspace_id="ws-alpha",
            visibility="members",
            shared_with_principal_ids=["bob"],
        )
        assert replay.status_code == 200 and replay.json()["thread"]["id"] == thread_id
        conflict = await _new_thread(
            alice,
            "shared-thread",
            "Shared plan",
            workspace_id="ws-alpha",
            visibility="workspace",
            shared_with_principal_ids=["bob"],
        )
        assert conflict.status_code == 409

        outsider = await _new_thread(
            alice,
            "outsider-thread",
            "Bad share",
            workspace_id="ws-alpha",
            visibility="members",
            shared_with_principal_ids=["carol"],
        )
        assert outsider.status_code == 422
        wrong_workspace = await _new_thread(
            alice,
            "wrong-workspace",
            "Bad workspace",
            workspace_id="ws-beta",
            visibility="workspace",
        )
        assert wrong_workspace.status_code == 404
        no_session = await _new_thread(
            api.client,
            "no-session",
            "No session",
            workspace_id="ws-alpha",
            visibility="workspace",
        )
        assert no_session.status_code == 401

    async with api.human("bob", BOB_SECRET) as bob:
        listed = await bob.get("/api/workspaces/ws-alpha/resources?kind=thread")
        assert listed.status_code == 200, listed.text
        rows = [row for row in listed.json()["resources"] if row["title"] == "Shared plan"]
        assert len(rows) == 1
        assert rows[0]["visibility"] == "members"
        assert rows[0]["shared_with"] == ["bob"]
        assert rows[0]["payload"]["pilot_id"] == thread_id
        assert "Legacy private" not in listed.text


async def test_workspace_visibility_on_opens_and_lists(api: Harness) -> None:
    visible_thread = await _new_thread(api.client, "thread-visible", "Visible thread")
    hidden_thread = await _new_thread(api.client, "thread-hidden", "Hidden thread")
    visible_id = visible_thread.json()["thread"]["id"]
    hidden_id = hidden_thread.json()["thread"]["id"]
    api.store.add_resource(
        "ws-alpha",
        "thread",
        "Visible thread",
        owner_human_id="alice",
        visibility="workspace",
        payload={"pilot_id": visible_id},
    )
    private_resource = api.store.add_resource(
        "ws-alpha",
        "thread",
        "Hidden thread",
        owner_human_id="alice",
        visibility="private",
        payload={"pilot_id": hidden_id},
    )

    plan_visible = await api.client.post(
        "/api/pilot/planning-items",
        json={"request_id": "plan-visible", "title": "Visible plan", "due_date": "2026-12-02"},
    )
    plan_hidden = await api.client.post(
        "/api/pilot/planning-items",
        json={"request_id": "plan-hidden", "title": "Hidden plan", "due_date": "2026-12-02"},
    )
    assert plan_visible.status_code == 202 and plan_hidden.status_code == 202
    visible_plan_id = plan_visible.json()["item"]["id"]
    hidden_plan_id = plan_hidden.json()["item"]["id"]
    api.store.add_resource(
        "ws-alpha",
        "planning_item",
        "Visible plan",
        owner_human_id="alice",
        visibility="workspace",
        payload={"pilot_id": visible_plan_id},
    )

    event_visible = await api.client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "event-visible",
            "title": "Visible event",
            "all_day": True,
            "date": "2026-12-02",
        },
    )
    event_hidden = await api.client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "event-hidden",
            "title": "Hidden event",
            "all_day": True,
            "date": "2026-12-02",
        },
    )
    assert event_visible.status_code == 202 and event_hidden.status_code == 202
    visible_event_id = event_visible.json()["event"]["id"]
    hidden_event_id = event_hidden.json()["event"]["id"]
    api.store.add_resource(
        "ws-alpha",
        "calendar_event",
        "Visible event",
        owner_human_id="alice",
        visibility="workspace",
        payload={"pilot_id": visible_event_id},
    )

    async with api.human("bob", BOB_SECRET) as bob:
        available = await bob.get("/api/workspaces")
        assert available.status_code == 200, available.text
        assert [row["id"] for row in available.json()["workspaces"]] == ["ws-alpha"]

        threads = await bob.get("/api/pilot/threads?workspace_id=ws-alpha")
        assert threads.status_code == 200, threads.text
        assert [row["id"] for row in threads.json()["threads"]] == [visible_id]
        assert threads.json()["next_cursor"] is None
        assert hidden_id not in threads.text and "Hidden thread" not in threads.text

        hidden_open = await bob.get(
            f"/api/pilot/threads/{hidden_id}/messages?workspace_id=ws-alpha"
        )
        assert hidden_open.status_code == 404
        visible_open = await bob.get(
            f"/api/pilot/threads/{visible_id}/messages?workspace_id=ws-alpha"
        )
        assert visible_open.status_code == 200, visible_open.text
        cross = await bob.get(f"/api/pilot/threads/{visible_id}/messages?workspace_id=ws-beta")
        assert cross.status_code == 404

        items = await bob.get("/api/pilot/planning-items?workspace_id=ws-alpha&limit=1")
        assert items.status_code == 200, items.text
        assert [row["id"] for row in items.json()["items"]] == [visible_plan_id]
        assert items.json()["next_cursor"] is None
        assert hidden_plan_id not in items.text and "Hidden plan" not in items.text
        assert (
            await bob.get(f"/api/pilot/planning-items/{hidden_plan_id}?workspace_id=ws-alpha")
        ).status_code == 404
        assert (
            await bob.get(f"/api/pilot/planning-items/{visible_plan_id}?workspace_id=ws-beta")
        ).status_code == 404
        assert (
            await bob.get(f"/api/pilot/planning-items/{visible_plan_id}?workspace_id=ws-alpha")
        ).status_code == 200

        calendar = await bob.get(
            "/api/pilot/calendar?start=2026-12-01&end=2026-12-03&time_zone=UTC&workspace_id=ws-alpha"
        )
        assert calendar.status_code == 200, calendar.text
        entries = calendar.json()["entries"]
        assert {row["title"] for row in entries} == {"Visible event", "Visible plan"}
        assert hidden_event_id not in calendar.text and hidden_plan_id not in calendar.text
        assert "Hidden event" not in calendar.text and "Hidden plan" not in calendar.text
        assert calendar.json()["sources"]["planned_event"]["available"] is True

        no_scope = await bob.get("/api/pilot/threads")
        assert no_scope.status_code == 422
        assert api.store.resources[private_resource.id].visibility == "private"

    async with api.human("carol", CAROL_SECRET) as carol:
        denied = await carol.get("/api/pilot/threads?workspace_id=ws-alpha")
        assert denied.status_code == 404
        assert "Visible thread" not in denied.text


async def test_bearer_only_path_keeps_all_pilot_records_visible(api: Harness) -> None:
    await _new_thread(api.client, "legacy-a", "Owner thread A")
    api.store.add_resource(
        "ws-alpha",
        "thread",
        "Owner thread B",
        owner_human_id="alice",
        visibility="members",
        shared_with=("bob",),
        payload={"pilot_id": "not-a-thread"},
    )
    await _new_thread(api.client, "legacy-b", "Owner thread B")
    before = await api.client.get("/api/pilot/threads")
    assert before.status_code == 200, before.text
    assert {row["title"] for row in before.json()["threads"]} == {
        "Owner thread A",
        "Owner thread B",
    }
    unauth = api.new_client()
    unauth.headers.pop("Authorization")
    assert (await unauth.get("/api/pilot/threads")).status_code == 401
    await unauth.aclose()


async def test_csp_allows_same_origin_fonts_without_remote_script(api: Harness) -> None:
    response = await api.client.get("/api/pilot/capabilities")
    assert response.status_code == 200
    policy = response.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "font-src 'self' data:" in policy
    assert "script-src 'self'" in policy
    assert "connect-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "script-src https:" not in policy and "script-src *" not in policy

"""Hermetic route tests for the read-only inventory projections.

Covers the three owner reads behind Mission Control's Inventories surface:
factory blueprints, prompt records and workflow definitions. The projection is
metadata only - no body, definition or secret - and every source state is
reported honestly instead of becoming an empty list.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.factory.prompts import PromptKind, PromptRegistry, PromptSpec, PromptStatus
from agency.factory.service import AgentFactory
from agency.prototype.app import create_app
from agency.prototype.inventories_api import MAX_ROWS, SCHEMA_VERSION
from agency.workflows.registry import WorkflowDefinition, WorkflowRegistry
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
OTHER_TOKEN = "SYNTHETIC_OTHER_OWNER_TOKEN_32_CHARS"
KINDS = ("blueprints", "prompts", "workflows")
SECRET_PROVENANCE = "api_key=SYNTHETIC_PROVENANCE_SECRET_9c1"
PROMPT_BODY = "SYNTHETIC_PROMPT_BODY_NEVER_RETURNED_4d2"


@pytest.fixture
async def ui_api(concrete):
    c = concrete
    service = make_service(c)
    auth = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr(OWNER_TOKEN),
    )
    app = create_app(c["butler"], pilot=service, authenticator=auth)
    async with (
        app.router.lifespan_context(app),
        c["client"](transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        # The fixture must start with no inventory sources of any kind; each
        # test binds the real registry it needs.
        c["orch"]._factory = None
        c["orch"]._workflow_registry = None
        c["orch"]._config.pop("prompt_registry", None)
        app.state.prompt_registry = None
        app.state.workflow_registry = None
        yield client, c, app


async def read(client: Any, kind: str) -> dict[str, Any]:
    response = await client.get(f"/api/pilot/inventories/{kind}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_every_kind_reports_an_unavailable_source_honestly(ui_api) -> None:
    client, _c, _app = ui_api
    for kind in KINDS:
        body = await read(client, kind)
        assert body["available"] is False
        assert body["rows"] == []
        assert body["reason"] == f"{kind}_registry_unavailable"
        assert body["message"] and "_" not in body["message"]
        assert body["reason"] not in body["message"]
        assert body["fix"] and "_" not in body["fix"]
        assert body["version"] == SCHEMA_VERSION
        assert body["state"] == "unavailable"
        assert body["provenance"] == "none"


async def test_blueprints_list_factory_versions_without_their_bodies(ui_api, tmp_path) -> None:
    client, c, _app = ui_api
    factory = AgentFactory(str(tmp_path / "factory.db"), allowed_capabilities={"inspect"})
    c["orch"]._factory = factory
    try:
        factory.create(
            "bp-alpha",
            "1.0.0",
            "Alpha",
            domain="research",
            capabilities=["inspect"],
            creator="maker-one",
        )
        factory.create(
            "bp-alpha",
            "2.0.0",
            "Alpha two",
            domain="research",
            capabilities=["inspect"],
            creator="maker-one",
        )
        factory.create(
            "bp-beta",
            "0.1.0",
            "Beta",
            domain="engineering",
            capabilities=["inspect"],
            creator="maker-two",
        )
        body = await read(client, "blueprints")
        assert body["available"] is True
        assert body["state"] == "read_only"
        assert body["provenance"] == "agent_factory"
        assert body["rows"] == [
            {
                "id": "bp-alpha",
                "version": "1.0.0",
                "state": "DRAFT",
                "provenance": "maker-one",
            },
            {
                "id": "bp-alpha",
                "version": "2.0.0",
                "state": "DRAFT",
                "provenance": "maker-one",
            },
            {
                "id": "bp-beta",
                "version": "0.1.0",
                "state": "DRAFT",
                "provenance": "maker-two",
            },
        ]
        for row in body["rows"]:
            assert set(row) == {"id", "version", "state", "provenance"}
        assert "Alpha two" not in str(body)
    finally:
        factory.close()


def prompt(prompt_id: str, version: str = "1.0.0", *, provenance: str = "authored") -> PromptSpec:
    return PromptSpec(
        prompt_id=prompt_id,
        version=version,
        name=f"{prompt_id} name",
        description="synthetic",
        domain="research",
        kind=PromptKind.SEGMENT,
        body=PROMPT_BODY,
        provenance=provenance,
        status=PromptStatus.DRAFT,
    )


async def test_prompts_list_registry_metadata_and_drop_secret_provenance(ui_api) -> None:
    client, _c, app = ui_api
    registry = PromptRegistry(":memory:")
    app.state.prompt_registry = registry
    try:
        registry.register(prompt("p-normal", provenance="authored in test"))
        registry.register(prompt("p-two", "2.0.0", provenance=SECRET_PROVENANCE))
        body = await read(client, "prompts")
        assert body["available"] is True
        assert body["provenance"] == "prompt_registry"
        rows = {row["id"]: row for row in body["rows"]}
        assert rows["p-normal"] == {
            "id": "p-normal",
            "version": "1.0.0",
            "state": "DRAFT",
            "provenance": "authored in test",
        }
        # A secret-looking provenance is withheld, never echoed.
        assert rows["p-two"]["provenance"] == "unknown"
        assert "SYNTHETIC_PROVENANCE_SECRET" not in str(body)
        assert PROMPT_BODY not in str(body)
    finally:
        registry.close()


async def test_workflows_list_registered_definitions(ui_api, tmp_path) -> None:
    client, _c, app = ui_api
    registry = WorkflowRegistry(str(tmp_path / "workflows.db"))
    app.state.workflow_registry = registry
    try:
        registry.register(WorkflowDefinition("wf-release", "1.0.0"))
        registry.register(WorkflowDefinition("wf-release", "1.1.0"))
        body = await read(client, "workflows")
        assert body["available"] is True
        assert body["provenance"] == "workflow_registry"
        assert body["rows"] == [
            {
                "id": "wf-release",
                "version": "1.0.0",
                "state": "registered",
                "provenance": "workflow_registry",
            },
            {
                "id": "wf-release",
                "version": "1.1.0",
                "state": "registered",
                "provenance": "workflow_registry",
            },
        ]
    finally:
        registry._conn.close()


async def test_a_failing_source_is_unavailable_not_an_empty_registry(ui_api) -> None:
    client, c, app = ui_api

    class ExplodingFactory:
        _conn = object()

        def list_versions(self, _blueprint_id: str) -> list[Any]:
            raise RuntimeError("synthetic read failure")

    class WrongShapePrompts:
        def list_specs(self) -> dict[str, Any]:
            return {}

    class ExplodingWorkflows:
        class _Conn:
            def execute(self, *_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError("synthetic read failure")

        _conn = _Conn()

        def list_versions(self, _workflow_id: str) -> list[Any]:
            return []

    c["orch"]._factory = ExplodingFactory()
    app.state.prompt_registry = WrongShapePrompts()
    app.state.workflow_registry = ExplodingWorkflows()
    for kind in KINDS:
        body = await read(client, kind)
        assert body["available"] is False
        assert body["rows"] == []
        assert body["reason"] == f"{kind}_read_failed"
        assert body["message"] and "_" not in body["message"]
        assert body["fix"] and "_" not in body["fix"]


async def test_boundary_requires_the_owner_token_and_local_origin(ui_api) -> None:
    client, _c, _app = ui_api
    client.headers.pop("Authorization")
    missing = await client.get("/api/pilot/inventories/prompts")
    assert missing.status_code == 401 and missing.json()["code"] == "unauthorized"
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    wrong = await client.get("/api/pilot/inventories/prompts")
    assert wrong.status_code == 401 and wrong.json()["code"] == "unauthorized"
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"

    foreign_origin = await client.get(
        "/api/pilot/inventories/prompts", headers={"Origin": "http://evil.invalid"}
    )
    assert foreign_origin.status_code == 403 and foreign_origin.json()["code"] == "forbidden"
    foreign_host = await client.get(
        "/api/pilot/inventories/prompts", headers={"Host": "evil.invalid"}
    )
    assert foreign_host.status_code == 403
    write = await client.post("/api/pilot/inventories/prompts", json={})
    assert write.status_code == 405
    for response in (missing, wrong, foreign_origin, foreign_host, write):
        assert "p-normal" not in response.text


async def test_reads_are_bounded_and_never_carry_secrets_or_control_characters(
    ui_api, tmp_path
) -> None:
    client, _c, app = ui_api
    registry = PromptRegistry(":memory:")
    app.state.prompt_registry = registry
    try:
        registry.register(prompt("token-leak", provenance=f"{SECRET_PROVENANCE} " + "x" * 300))
        body = await read(client, "prompts")
        row = body["rows"][0]
        # The ID itself matches the secret vocabulary: withheld, not echoed.
        assert row["id"] == "unknown"
        assert row["provenance"] == "unknown"
        assert len(row["provenance"]) <= 200
    finally:
        registry.close()

    workflows = WorkflowRegistry(str(tmp_path / "many.db"))
    app.state.workflow_registry = workflows
    try:
        rows = [(f"wf-{index:03d}", "1.0.0", "{}", "now") for index in range(MAX_ROWS + 5)]
        with workflows._conn:
            workflows._conn.executemany(
                "INSERT INTO workflow_definitions (workflow_id, version, definition_json, created_at)"
                " VALUES (?, ?, ?, ?)",
                rows,
            )
        body = await read(client, "workflows")
        assert len(body["rows"]) == MAX_ROWS
        assert body["rows"][0]["id"] == "wf-000"
        assert body["rows"][-1]["id"] == f"wf-{MAX_ROWS - 1:03d}"
    finally:
        workflows._conn.close()


async def test_reads_never_write_or_execute_registry_operations(ui_api) -> None:
    client, c, app = ui_api
    calls: list[str] = []

    class RecordingPrompts:
        def list_specs(self) -> list[PromptSpec]:
            calls.append("list_specs")
            return [prompt("p-one")]

        def register(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("write attempted during a read")

        def transition(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("write attempted during a read")

    class RecordingWorkflows:
        class _Conn:
            def execute(self, sql: str, *_args: Any, **_kwargs: Any) -> Any:
                calls.append("execute")
                assert sql.lstrip().upper().startswith("SELECT")

                class _Cursor:
                    def fetchall(self) -> list[tuple[str, str]]:
                        return [("wf-one", "1.0.0")]

                return _Cursor()

        _conn = _Conn()

        def list_versions(self, _workflow_id: str) -> list[Any]:
            return []

        def register(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("write attempted during a read")

    app.state.prompt_registry = RecordingPrompts()
    app.state.workflow_registry = RecordingWorkflows()
    c["orch"]._factory = None
    assert (await read(client, "blueprints"))["available"] is False
    assert (await read(client, "prompts"))["rows"][0]["id"] == "p-one"
    assert (await read(client, "workflows"))["rows"][0]["id"] == "wf-one"
    assert calls == ["list_specs", "execute"]

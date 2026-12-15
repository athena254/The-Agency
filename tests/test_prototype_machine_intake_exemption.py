"""Pilot middleware must not owner-gate the machine intake surface.

``/api/agent-intake/v1/*`` authenticates in its own router (``agi_`` digest,
workspace, status). The pilot middleware exemption only skips the owner
bearer guard; it grants nothing by itself.
"""

from __future__ import annotations

from pathlib import Path

from tests.test_owner_pilot_api import api as api_fixture
from tests.test_owner_pilot_api import concrete  # noqa: F401 -- fixture dependency

api = api_fixture

BASE = "/api/agent-intake/v1/workspaces/ws-alpha/requests"
OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"


async def _provision(client, app, tmp_path: Path) -> str:
    app.state.agent_intake_db = str(tmp_path / "intake.db")
    created = await client.post(
        "/api/pilot/agent-connections",
        json={
            "request_id": "conn-machine",
            "display_name": "Codex instance",
            "connector_type": "codex",
            "workspace_id": "ws-alpha",
            "allowed_work_types": ["research"],
            "allowed_resource_refs": [],
            "request_limit": 20,
            "can_cancel": False,
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["credential"])


def _submit_body() -> dict[str, str]:
    return {
        "request_id": "r-1",
        "title": "Prepare findings",
        "goal": "Summarize local caching options",
        "work_type": "research",
    }


async def test_bad_machine_token_gets_machine_401_not_owner_401(api, tmp_path: Path) -> None:
    client, _c, app = api
    await _provision(client, app, tmp_path)
    response = await client.post(
        BASE,
        headers={"Authorization": "Bearer agi_forged_token_that_is_long_enough_123456"},
        json=_submit_body(),
    )
    assert response.status_code == 401, response.text
    body = response.json()
    # Machine router shape, not the owner guard's pilot_error_response shape.
    assert body["error"] == "Intake request denied."
    assert body["code"] == "unauthorized"


async def test_valid_machine_submit_works_in_pilot_mode(api, tmp_path: Path) -> None:
    client, _c, app = api
    credential = await _provision(client, app, tmp_path)
    assert credential.startswith("agi_")
    response = await client.post(
        BASE,
        headers={"Authorization": f"Bearer {credential}"},
        json=_submit_body(),
    )
    assert response.status_code == 202, response.text
    assert response.json()["receipt"]["state"] == "needs_review"


async def test_owner_token_is_still_rejected_by_machine_auth(api, tmp_path: Path) -> None:
    client, _c, app = api
    await _provision(client, app, tmp_path)
    response = await client.post(
        BASE,
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
        json=_submit_body(),
    )
    assert response.status_code == 401, response.text
    body = response.json()
    assert body["error"] == "Intake request denied."
    assert body["code"] == "unauthorized"

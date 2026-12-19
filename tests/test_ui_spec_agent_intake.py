"""Hermetic wire tests for the §10.2/§10.3 external agent intake contract."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from starlette.requests import Request

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import OwnerTaskRequest
from agency.prototype.agent_intake_api import (
    IntakeDispatcher,
    IntakeStore,
    machine_router,
    review_router,
)
from tests.test_owner_service import concrete as _concrete_fixture
from tests.test_owner_service import make_service

concrete = _concrete_fixture

OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
OTHER_TOKEN = "SYNTHETIC_OTHER_OWNER_TOKEN_32_CHARS"
WS_A = "ws-alpha"
WS_B = "ws-beta"
BASE = "/api/agent-intake/v1/workspaces"
PILOT = "/api/pilot"


@pytest.fixture(autouse=True)
def _striker_on_path(striker_on_path: None) -> None:
    """Intake gates on the contract, never on a striker this host lacks."""


@dataclass
class RecordingDispatcher(IntakeDispatcher):
    routes: list[dict[str, Any]] = field(default_factory=list)
    cancels: list[str] = field(default_factory=list)
    result_state: str = "queued"
    cancel_settles: bool = False

    async def route(self, request: Any, principal: Any, row: dict[str, Any]) -> dict[str, Any]:
        self.routes.append(
            {
                "id": row["id"],
                "request_id": row["request_id"],
                "work_type": row["work_type"],
                "owner": principal.owner_id,
            }
        )
        return {
            "id": f"job-{len(self.routes)}",
            "state": self.result_state,
            "output_summary": "routed to existing admission",
        }

    async def cancel(self, request: Any, row: dict[str, Any]) -> bool:
        self.cancels.append(str(row["id"]))
        return self.cancel_settles


@dataclass
class Harness:
    client: AsyncClient
    app: FastAPI
    store: IntakeStore
    dispatcher: RecordingDispatcher
    db: Path


@pytest.fixture
async def api(tmp_path: Path) -> Any:
    db = tmp_path / "intake.db"
    app = FastAPI()
    app.state.agent_intake_db = str(db)
    app.state.owner_authenticator = OwnerAuthenticator(
        owner_id="owner", subject_id="subject", bearer_secret=SecretStr(OWNER_TOKEN)
    )
    app.state.csrf_token = "csrf-token"
    dispatcher = RecordingDispatcher()
    app.state.agent_intake_dispatcher = dispatcher
    app.include_router(machine_router)
    app.include_router(review_router)
    store = IntakeStore(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": "csrf-token",
                "Origin": "http://127.0.0.1",
            }
        )
        yield Harness(client, app, store, dispatcher, db)


def machine(token: str | None) -> dict[str, str]:
    return {} if token is None else {"Authorization": f"Bearer {token}"}


async def provision(
    h: Harness,
    *,
    workspace: str = WS_A,
    name: str = "Codex instance",
    connector_type: str = "codex",
    work_types: list[str] | None = None,
    refs: list[dict[str, str]] | None = None,
    limit: int = 20,
    can_cancel: bool = False,
) -> tuple[str, str]:
    response = await h.client.post(
        f"{PILOT}/agent-connections",
        json={
            "request_id": f"conn-{name.replace(' ', '-')}-{workspace}",
            "display_name": name,
            "connector_type": connector_type,
            "workspace_id": workspace,
            "allowed_work_types": work_types
            or ["research", "marketing", "coding", "software_build"],
            "allowed_resource_refs": refs or [],
            "request_limit": limit,
            "can_cancel": can_cancel,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return str(body["connection"]["id"]), str(body["credential"])


async def submit(
    h: Harness,
    token: str | None,
    request_id: str = "r-1",
    *,
    workspace: str = WS_A,
    work_type: str = "research",
    **extra: Any,
) -> Any:
    body: dict[str, Any] = {
        "request_id": request_id,
        "title": "Prepare findings",
        "goal": "Summarize local caching options",
        "work_type": work_type,
        **extra,
    }
    return await h.client.post(f"{BASE}/{workspace}/requests", headers=machine(token), json=body)


async def read(h: Harness, token: str | None, receipt_id: str, workspace: str = WS_A) -> Any:
    return await h.client.get(f"{BASE}/{workspace}/requests/{receipt_id}", headers=machine(token))


async def incoming(h: Harness, **params: str) -> Any:
    return await h.client.get(f"{PILOT}/incoming", params=params)


async def decide(h: Harness, receipt_id: str, version: int, decision: str, reason: str) -> Any:
    return await h.client.post(
        f"{PILOT}/incoming/{receipt_id}/decision",
        json={"version": version, "decision": decision, "reason": reason},
    )


def rows(h: Harness, table: str) -> list[dict[str, Any]]:
    return h.store._all(f"SELECT * FROM {table}", ())


async def test_receipt_exact_replay_and_changed_conflict(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    created = await submit(h, token)
    assert created.status_code == 202, created.text
    receipt = created.json()["receipt"]
    assert created.json()["replayed"] is False
    assert set(receipt) == {"id", "request_id", "state", "updated_at"}
    assert receipt["state"] == "needs_review" and receipt["request_id"] == "r-1"
    assert (await read(h, token, str(receipt["id"]))).json() == receipt

    replay = await submit(h, token)
    assert replay.status_code == 200 and replay.json() == {"receipt": receipt, "replayed": True}
    conflict = await submit(h, token, goal="A different goal")
    assert conflict.status_code == 409 and conflict.json()["code"] == "conflict"
    assert "A different goal" not in conflict.text
    assert len(rows(h, "requests")) == 1
    page = await incoming(h)
    assert page.status_code == 200 and page.json()["next_cursor"] is None
    assert len(page.json()["items"]) == 1
    item = page.json()["items"][0]
    assert item["requested_by"] == "Codex instance"
    assert item["source"] == "codex" and item["work_type"] == "research"
    assert item["goal"] == "Summarize local caching options"
    assert item["submitted_at"] and item["version"] == 1
    assert h.dispatcher.routes == []


async def test_concurrent_same_id_replay_is_one_receipt(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    responses = await asyncio.gather(*(submit(h, token) for _ in range(8)))
    assert [response.status_code for response in responses].count(202) == 1
    assert [response.status_code for response in responses].count(200) == 7
    assert {response.json()["receipt"]["id"] for response in responses} == {
        responses[0].json()["receipt"]["id"]
    }
    assert len(rows(h, "requests")) == 1


async def test_different_clients_reuse_request_id_independently(api: Any) -> None:
    h: Harness = api
    _a, token_a = await provision(h, name="Codex A")
    _b, token_b = await provision(h, name="OpenClaw B", connector_type="openclaw")
    first = await submit(h, token_a)
    second = await submit(h, token_b)
    assert first.status_code == 202 and second.status_code == 202
    id_a = first.json()["receipt"]["id"]
    id_b = second.json()["receipt"]["id"]
    assert id_a != id_b
    assert (await read(h, token_a, str(id_b))).status_code == 404
    assert (await read(h, token_b, str(id_a))).status_code == 404
    assert (await read(h, token_a, str(id_a))).status_code == 200
    assert len((await incoming(h)).json()["items"]) == 2
    filtered = await incoming(h, kind="external_agent", connection=str(_a))
    assert [row["id"] for row in filtered.json()["items"]] == [id_a]
    assert (await incoming(h, kind="human")).json()["items"] == []


async def test_quota_is_per_client_and_replay_still_works(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h, limit=1)
    assert (await submit(h, token, "r-1")).status_code == 202
    rejected = await submit(h, token, "r-2")
    assert rejected.status_code == 429 and rejected.json()["code"] == "quota"
    replay = await submit(h, token, "r-1")
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    _other, other_token = await provision(h, name="Second client")
    assert (await submit(h, other_token, "r-1")).status_code == 202


async def test_forged_sender_and_bounded_fields_fail_closed(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    assert (await submit(h, None)).status_code == 401
    assert (await submit(h, "agi_forged_token_that_is_long_enough_123456")).status_code == 401
    assert (
        await h.client.post(
            f"{BASE}/{WS_A}/requests",
            headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
            json={
                "request_id": "r-owner",
                "title": "Forged",
                "goal": "Owner token must not work here",
                "work_type": "research",
            },
        )
    ).status_code == 401
    for extra, expected in (
        ({"requested_by": "owner"}, 422),
        ({"client_id": "other"}, 422),
        ({"authority": "publish"}, 422),
        ({"work_type": "deploy"}, 422),
        ({"goal": "x" * 8001}, 422),
        ({"acceptance_criteria": ["x" * 1001]}, 422),
        ({"resource_refs": [{"kind": "repository", "id": "x", "secret": "leak"}]}, 422),
    ):
        response = await submit(h, token, **extra)
        assert response.status_code == expected, (extra, response.text)
    assert rows(h, "requests") == []


async def test_cross_workspace_reference_and_scope(api: Any) -> None:
    h: Harness = api
    _a, token_a = await provision(h, workspace=WS_A, refs=[{"kind": "repository", "id": "repo-a"}])
    _b, token_b = await provision(h, workspace=WS_B, refs=[{"kind": "repository", "id": "repo-b"}])
    foreign = await submit(h, token_a, resource_refs=[{"kind": "repository", "id": "repo-b"}])
    assert foreign.status_code == 422 and foreign.json()["code"] == "invalid_request"
    assert rows(h, "requests") == []
    good = await submit(h, token_a, resource_refs=[{"kind": "repository", "id": "repo-a"}])
    assert good.status_code == 202
    receipt_id = str(good.json()["receipt"]["id"])
    assert (await submit(h, token_a, workspace=WS_B)).status_code == 403
    assert (await read(h, token_a, receipt_id, workspace=WS_B)).status_code == 403
    assert (await read(h, token_b, receipt_id, workspace=WS_B)).status_code == 404
    assert (await incoming(h, workspace=WS_B)).json()["items"] == []


async def test_rotation_pause_and_revocation_block_access(api: Any) -> None:
    h: Harness = api
    conn, token = await provision(h)
    created = await submit(h, token)
    assert created.status_code == 202
    receipt_id = str(created.json()["receipt"]["id"])
    listed = await h.client.get(f"{PILOT}/agent-connections")
    assert listed.status_code == 200
    assert all("digest" not in row and "credential" not in row for row in listed.json()["items"])

    paused = await h.client.patch(
        f"{PILOT}/agent-connections/{conn}", json={"version": 1, "status": "paused"}
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["connection"]["status"] == "paused"
    assert "credential" not in paused.json()
    assert (await submit(h, token, "r-2")).status_code == 403
    assert (await read(h, token, receipt_id)).status_code == 403

    stale_resume = await h.client.patch(
        f"{PILOT}/agent-connections/{conn}", json={"version": 99, "status": "active"}
    )
    assert stale_resume.status_code == 409 and stale_resume.json()["code"] == "conflict"
    resumed = await h.client.patch(
        f"{PILOT}/agent-connections/{conn}", json={"version": 2, "status": "active"}
    )
    assert resumed.status_code == 200 and resumed.json()["connection"]["status"] == "active"

    rotated = await h.client.patch(
        f"{PILOT}/agent-connections/{conn}", json={"version": 3, "rotate": True}
    )
    assert rotated.status_code == 200, rotated.text
    new_token = rotated.json()["credential"]
    assert new_token != token and rotated.json()["connection"]["version"] == 4
    assert (await read(h, token, receipt_id)).status_code == 401
    assert (await read(h, new_token, receipt_id)).status_code == 200

    revoked = await h.client.request("DELETE", f"{PILOT}/agent-connections/{conn}")
    assert revoked.status_code == 200 and revoked.json()["revoked"] is True
    assert (await submit(h, new_token, "r-3")).status_code == 403
    assert (await read(h, new_token, receipt_id)).status_code == 403
    assert (await incoming(h)).json()["items"][0]["state"] == "needs_review"


async def test_competing_decisions_settle_once_and_route_once(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    receipt_id = str((await submit(h, token)).json()["receipt"]["id"])
    stale = await decide(h, receipt_id, 99, "accept", "ok")
    assert stale.status_code == 409 and stale.json()["item"]["version"] == 1

    results = await asyncio.gather(
        decide(h, receipt_id, 1, "accept", "approved"),
        decide(h, receipt_id, 1, "accept", "approved again"),
        decide(h, receipt_id, 99, "decline", "stale"),
    )
    assert [result.status_code for result in results].count(200) == 1
    assert [result.status_code for result in results].count(409) == 2
    assert len(rows(h, "destinations")) == 1
    assert len(h.dispatcher.routes) == 1
    settled = next(result for result in results if result.status_code == 200).json()["item"]
    assert settled["decision"] == "accept" and settled["version"] == 3
    assert (await decide(h, receipt_id, 3, "accept", "again")).status_code == 409

    receipt = (await read(h, token, receipt_id)).json()
    assert receipt["state"] == "queued" and receipt["result_ref"] == "job-1"
    assert receipt["output_summary"] == "routed to existing admission"
    replay = await submit(h, token)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert len(h.dispatcher.routes) == 1


async def test_clarification_reason_and_result_are_scoped(api: Any) -> None:
    h: Harness = api
    _a, token_a = await provision(h, name="Research client")
    _b, token_b = await provision(h, name="Other client")
    receipt_id = str((await submit(h, token_a)).json()["receipt"]["id"])
    clarification = await decide(
        h, receipt_id, 1, "request_clarification", "Need acceptance criteria"
    )
    assert clarification.status_code == 200
    receipt = (await read(h, token_a, receipt_id)).json()
    assert receipt["state"] == "needs_clarification"
    assert receipt["decision_reason"] == "Need acceptance criteria"
    assert (await read(h, token_b, receipt_id)).status_code == 404
    assert (await incoming(h, status="needs_clarification")).json()["items"][0]["id"] == receipt_id

    h.dispatcher.result_state = "completed"
    accepted = await decide(h, receipt_id, 2, "accept", "scope approved")
    assert accepted.status_code == 200
    done = (await read(h, token_a, receipt_id)).json()
    assert done["state"] == "completed" and done["result_ref"] == "job-1"
    assert (await read(h, token_b, receipt_id)).status_code == 404


async def test_cancel_is_permission_gated_idempotent_and_distinct(api: Any) -> None:
    h: Harness = api
    _conn, denied = await provision(h, name="No cancel")
    blocked_id = str((await submit(h, denied)).json()["receipt"]["id"])
    blocked = await h.client.post(
        f"{BASE}/{WS_A}/requests/{blocked_id}/cancel",
        headers=machine(denied),
        json={"request_id": "r-1"},
    )
    assert blocked.status_code == 403 and blocked.json()["code"] == "forbidden"

    _other, token = await provision(h, name="Cancel allowed", can_cancel=True)
    receipt_id = str((await submit(h, token, "r-2")).json()["receipt"]["id"])
    assert (await decide(h, receipt_id, 1, "accept", "ok")).status_code == 200
    url = f"{BASE}/{WS_A}/requests/{receipt_id}/cancel"
    first = await h.client.post(url, headers=machine(token), json={"request_id": "r-2"})
    second = await h.client.post(url, headers=machine(token), json={"request_id": "r-2"})
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["stop_requested"] is True and first.json()["replayed"] is False
    assert second.json()["stop_requested"] is True and second.json()["replayed"] is True
    assert first.json()["state"] == "queued"
    assert h.dispatcher.cancels == [receipt_id]
    receipt = (await read(h, token, receipt_id)).json()
    assert "stop_requested" not in receipt and receipt["state"] == "queued"
    wrong = await h.client.post(url, headers=machine(token), json={"request_id": "different"})
    assert wrong.status_code == 409
    _third, stranger = await provision(h, name="Cancel stranger", can_cancel=True)
    cross = await h.client.post(url, headers=machine(stranger), json={"request_id": "r-2"})
    assert cross.status_code == 404
    assert h.dispatcher.cancels == [receipt_id]


async def test_cancel_settlement_only_after_dispatcher_acknowledgement(api: Any) -> None:
    h: Harness = api
    h.dispatcher.cancel_settles = True
    _conn, token = await provision(h, can_cancel=True)
    receipt_id = str((await submit(h, token)).json()["receipt"]["id"])
    response = await h.client.post(
        f"{BASE}/{WS_A}/requests/{receipt_id}/cancel",
        headers=machine(token),
        json={"request_id": "r-1"},
    )
    assert response.status_code == 200 and response.json()["state"] == "cancelled"
    assert response.json()["stop_requested"] is True


async def test_no_secret_in_receipts_logs_or_persisted_bytes(api: Any, caplog: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    receipt_id = str((await submit(h, token)).json()["receipt"]["id"])
    await read(h, token, receipt_id)
    await decide(h, receipt_id, 1, "accept", "approved")
    rotated = await h.client.patch(
        f"{PILOT}/agent-connections/{_conn}", json={"version": 1, "rotate": True}
    )
    assert rotated.status_code == 200
    new_token = rotated.json()["credential"]
    payloads = [
        (await incoming(h)).text,
        (await read(h, new_token, receipt_id)).text,
        (await h.client.get(f"{PILOT}/agent-connections")).text,
    ]
    combined = "".join(payloads) + caplog.text + h.db.read_bytes().decode("utf-8", "ignore")
    for secret in (token, new_token, OWNER_TOKEN):
        assert secret not in combined


async def test_owner_authority_and_cross_owner_isolation(api: Any, monkeypatch: Any) -> None:
    h: Harness = api
    await provision(h)
    assert (await submit(h, "agi_" + "a" * 32)).status_code == 401
    denied = await h.client.get(f"{PILOT}/incoming", headers={"Authorization": ""})
    assert denied.status_code == 401 and "reason" in denied.json()
    bad_csrf = await h.client.post(
        f"{PILOT}/agent-connections",
        json={
            "request_id": "conn-x",
            "display_name": "X",
            "connector_type": "generic",
            "workspace_id": WS_A,
            "allowed_work_types": ["research"],
        },
        headers={"X-Prototype-CSRF": "wrong"},
    )
    assert bad_csrf.status_code == 403
    foreign_origin = await h.client.get(
        f"{PILOT}/incoming", headers={"Origin": "http://evil.invalid"}
    )
    assert foreign_origin.status_code == 403

    other = await h.client.get(f"{PILOT}/incoming", headers=machine(OTHER_TOKEN))
    assert other.status_code == 401
    monkeypatch.setattr(
        h.app.state,
        "owner_authenticator",
        OwnerAuthenticator(
            owner_id="other", subject_id="subject-other", bearer_secret=SecretStr(OTHER_TOKEN)
        ),
    )
    other_connection = await h.client.post(
        f"{PILOT}/agent-connections",
        json={
            "request_id": "conn-other",
            "display_name": "Other",
            "connector_type": "generic",
            "workspace_id": WS_A,
            "allowed_work_types": ["research"],
        },
        headers={"Authorization": f"Bearer {OTHER_TOKEN}"},
    )
    assert other_connection.status_code == 201
    assert (await h.client.get(f"{PILOT}/incoming", headers=machine(OTHER_TOKEN))).json()[
        "items"
    ] == []
    visible = (
        await h.client.get(f"{PILOT}/agent-connections", headers=machine(OTHER_TOKEN))
    ).json()
    assert [row["id"] for row in visible["items"]] == [other_connection.json()["connection"]["id"]]
    monkeypatch.setattr(h.app.state, "owner_authenticator", None)
    unavailable = await h.client.get(
        f"{PILOT}/incoming", headers={"Authorization": f"Bearer {OWNER_TOKEN}"}
    )
    assert unavailable.status_code == 503 and unavailable.json()["code"] == "disabled"
    assert "reason" in unavailable.json()


async def test_default_dispatcher_calls_existing_admission(concrete: Any, monkeypatch: Any) -> None:
    service = make_service(concrete)
    calls: list[tuple[Any, ...]] = []

    async def create_thread(principal: Any, request_id: str, title: str, parent: Any = None) -> Any:
        calls.append(("thread", request_id, title))
        return None, SimpleNamespace(id="thread-1")

    async def submit(principal: Any, payload: Any) -> Any:
        assert isinstance(payload, OwnerTaskRequest)
        calls.append(("submit", payload.request_id, payload.thread_id, payload.message))
        return SimpleNamespace(task_id="task-1")

    monkeypatch.setattr(service, "create_thread", create_thread)
    monkeypatch.setattr(service, "submit", submit)
    app = FastAPI()
    app.state.pilot = service
    request = Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "method": "POST",
            "path": "/",
            "query_string": b"",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("127.0.0.1", 1234),
        }
    )
    row = {
        "id": "req_x",
        "request_id": "r-x",
        "work_type": "research",
        "title": "Find options",
        "goal": "Compare caches",
        "acceptance_criteria": '["cited findings"]',
    }
    result = await IntakeDispatcher().route(request, concrete["owner"], row)
    assert result["id"] == "task-1" and result["state"] == "queued"
    assert calls[0][1] == "intake-thread-req_x"
    assert calls[1][1] == "intake-task-req_x" and calls[1][2] == "thread-1"
    assert "cited findings" in calls[1][3]


async def test_decision_binds_optional_request_id(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    first = str((await submit(h, token, "r-1")).json()["receipt"]["id"])
    second = str((await submit(h, token, "r-2")).json()["receipt"]["id"])
    wrong = await h.client.post(
        f"{PILOT}/incoming/{first}/decision",
        json={"request_id": "r-2", "version": 1, "decision": "accept", "reason": "ok"},
    )
    assert wrong.status_code == 409
    good = await h.client.post(
        f"{PILOT}/incoming/{first}/decision",
        json={"request_id": "r-1", "version": 1, "decision": "accept", "reason": "ok"},
    )
    assert good.status_code == 200 and good.json()["item"]["decision"] == "accept"
    assert (await incoming(h, status="needs_review")).json()["items"][0]["id"] == second


def test_threaded_replay_and_decision_are_atomic(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from agency.prototype.agent_intake_api import NewConnection, NewIntakeRequest

    store = IntakeStore(tmp_path / "threaded.db")
    connection, _ = store.create_connection(
        "owner",
        NewConnection.model_validate(
            {
                "request_id": "conn-thread",
                "display_name": "Threaded client",
                "connector_type": "generic",
                "workspace_id": WS_A,
                "allowed_work_types": ["research"],
            }
        ),
    )
    payload = NewIntakeRequest.model_validate(
        {
            "request_id": "r-thread",
            "title": "Threaded",
            "goal": "Atomic replay",
            "work_type": "research",
        }
    )
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(
            pool.map(
                lambda _: store.submit(
                    connection=connection,
                    payload=payload,
                    fingerprint="fingerprint",
                    refs=[],
                ),
                range(8),
            )
        )
    assert [replayed for _receipt, replayed in outcomes].count(False) == 1
    receipt_id = outcomes[0][0]["id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        decisions = list(
            pool.map(
                lambda _: store.decide(
                    owner_id="owner",
                    workspace_id=WS_A,
                    receipt_id=receipt_id,
                    version=1,
                    decision="accept",
                    reason="approved",
                    actor="owner",
                ),
                range(4),
            )
        )
    assert [claimed for _row, claimed in decisions].count(True) == 1
    assert len(store._all("SELECT * FROM destinations", ())) == 1


def _intake_row(tmp_path: Path, **extra: Any) -> dict[str, Any]:
    from agency.prototype.agent_intake_api import NewConnection, NewIntakeRequest

    store = IntakeStore(tmp_path / "intake-scope.db")
    connection, _token = store.create_connection(
        "owner",
        NewConnection.model_validate(
            {
                "request_id": "conn-scope",
                "display_name": "Scope client",
                "connector_type": "generic",
                "workspace_id": WS_A,
                "allowed_work_types": ["software_build"],
            }
        ),
    )
    payload = NewIntakeRequest.model_validate(
        {
            "request_id": "build-1",
            "title": "Build a web app",
            "goal": "Implement a weather web application",
            "work_type": "software_build",
            "acceptance_criteria": ["tests pass"],
            **extra,
        }
    )
    _receipt, _replayed = store.submit(
        connection=connection, payload=payload, fingerprint="fp-scope", refs=[]
    )
    row = store._one("SELECT * FROM requests WHERE request_id='build-1'", ())
    assert row is not None
    return row


def _forge_request(app: FastAPI, tmp_path: Path) -> Any:
    app.state.forge_db = tmp_path / "forge.db"
    app.state.forge_repo = tmp_path
    return Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "method": "POST",
            "path": "/",
            "query_string": b"",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("127.0.0.1", 1234),
        }
    )


async def test_intake_persists_contract_fields(concrete: Any, tmp_path: Path) -> None:
    contract = "a" * 64
    row = _intake_row(
        tmp_path,
        test_paths=["tests/test_app.py"],
        acceptance_ids=["ACC-1"],
        contract_sha256=contract,
    )
    import json as _json

    assert _json.loads(row["test_paths"]) == ["tests/test_app.py"]
    assert _json.loads(row["acceptance_ids"]) == ["ACC-1"]
    assert row["contract_sha256"] == contract


async def test_intake_rejects_malformed_contract() -> None:
    from pydantic import ValidationError

    from agency.prototype.agent_intake_api import NewIntakeRequest

    with pytest.raises(ValidationError):
        NewIntakeRequest.model_validate(
            {
                "request_id": "build-bad",
                "title": "Build a web app",
                "goal": "Implement it",
                "work_type": "software_build",
                "contract_sha256": "not-a-digest",
            }
        )


async def test_intake_code_without_contract_queues_blocked_job(
    concrete: Any, tmp_path: Path
) -> None:
    from agency.forge.orchestration import JobState
    from agency.prototype.forge_api import ForgeGateway

    app = FastAPI()
    app.state.pilot = make_service(concrete)
    request = _forge_request(app, tmp_path)
    row = _intake_row(tmp_path)
    gateway = ForgeGateway(tmp_path / "forge.db", tmp_path)
    app.state.forge_gateway = gateway
    try:
        result = await IntakeDispatcher().route(request, concrete["owner"], row)
        job = gateway.raw_job(result["id"])
        assert job.scope == "code"
        assert job.contract_sha256 == ""
        replay = await IntakeDispatcher().route(request, concrete["owner"], row)
        assert replay["id"] == result["id"]
        assert gateway._ops.status().total == 1
        blocked = gateway._ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "contract" in blocked.failure_detail
    finally:
        gateway.close()


async def test_intake_agent_contract_is_stored_not_trusted_as_authorization(
    concrete: Any, tmp_path: Path
) -> None:
    """Agent-supplied contract fields stay visible in intake, never authorize."""
    from agency.forge.orchestration import JobState
    from agency.prototype.agent_intake_api import incoming_view
    from agency.prototype.forge_api import ForgeGateway

    contract = "b" * 64
    app = FastAPI()
    app.state.pilot = make_service(concrete)
    request = _forge_request(app, tmp_path)
    row = _intake_row(
        tmp_path,
        test_paths=["tests/test_app.py"],
        acceptance_ids=["ACC-9"],
        contract_sha256=contract,
    )
    gateway = ForgeGateway(tmp_path / "forge.db", tmp_path)
    app.state.forge_gateway = gateway
    try:
        result = await IntakeDispatcher().route(request, concrete["owner"], row)
        job = gateway.raw_job(result["id"])
        assert job.scope == "code"
        # No server-verified contract: queued awaiting owner authorization,
        # so dispatch blocks instead of running on the agent's digest.
        assert job.contract_sha256 == ""
        assert job.test_paths == ("tests/test_app.py",)
        blocked = gateway._ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "contract" in blocked.failure_detail
        # The agent-supplied fields remain stored and visible in intake.
        view = incoming_view(row)
        assert view["contract_sha256"] == contract
        assert view["acceptance_ids"] == ["ACC-9"]
        assert view["test_paths"] == ["tests/test_app.py"]
    finally:
        gateway.close()


async def test_intake_accept_never_mints_authorize_code_from_agent_fields(
    concrete: Any, tmp_path: Path
) -> None:
    from agency.forge.orchestration import JobState
    from agency.prototype.forge_api import ForgeGateway

    app = FastAPI()
    app.state.pilot = make_service(concrete)
    request = _forge_request(app, tmp_path)
    # Agent supplies test_paths + acceptance criteria but no verified
    # contract: route must not mint authorize_code from those strings.
    row = _intake_row(tmp_path, test_paths=["tests/test_app.py"])
    gateway = ForgeGateway(tmp_path / "forge.db", tmp_path)
    app.state.forge_gateway = gateway
    try:
        result = await IntakeDispatcher().route(request, concrete["owner"], row)
        job = gateway.raw_job(result["id"])
        assert job.scope == "code"
        assert job.contract_sha256 == ""
        blocked = gateway._ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "contract" in blocked.failure_detail
    finally:
        gateway.close()


async def test_state_survives_store_restart(api: Any) -> None:
    h: Harness = api
    _conn, token = await provision(h)
    receipt_id = str((await submit(h, token)).json()["receipt"]["id"])
    restarted = IntakeStore(h.db)
    h.app.state.agent_intake_store = restarted
    h.store = restarted
    replay = await submit(h, token)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert (await read(h, token, receipt_id)).json()["id"] == receipt_id
    assert (await h.client.get(f"{PILOT}/agent-connections")).json()["items"][0]["id"] == _conn

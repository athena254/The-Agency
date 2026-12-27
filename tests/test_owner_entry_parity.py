"""Private entry-point parity: Pilot, Telegram fixture and authenticated HTTP.

Production-readiness §1B row for ``prototype/pilot_launcher.py`` and browser
clients: the same synthetic request must produce one receipt, one execution
and identical scope checks across the three private entries.

Scope means the checks this task must preserve:

* identity comes from authentication only (a body-supplied sender/principal
  never becomes the stored requester);
* a caller outside the verified scope (foreign thread, unbound Telegram
  sender, group chat) is denied before execution;
* a replay of the same request returns the same receipt and never executes
  again;
* a changed payload under the same request identity is refused and never
  executes again.

The Pilot entry runs ``pilot.py`` -> ``OwnerPilotService`` admission ->
``ButlerService.handle_owner_message`` -> ``AgencyOrchestrator.execute_owner_request``.
The authenticated HTTP entry is the Butler gateway app. The Telegram fixture
is the real Telegram poller/handler talking to that app through the real
``ButlerGatewayClient`` (no mocked gateway), so update-ID idempotency is
proven against real admission instead of a stub.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.calculator_verification import canonical_message
from agency.admission.models import OwnerPrincipal, OwnerTaskRequest
from agency.butler.server import create_app as create_butler_app
from agency.gateway.bridge import ButlerGateway
from agency.gateway.contract import EventKind, GatewayStore
from agency.prototype.app import create_app as create_pilot_app
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import ButlerGatewayClient
from telegram_bot import TelegramBot
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
OWNER = "owner"
TELEGRAM_USER = 101
# The exact admission-bound calculator request: identical text on all three
# entries, and the Pilot entry derives its verification criteria from it.
MESSAGE = canonical_message("2+3")

concrete = concrete_fixture


def _update(
    user_id: int,
    text: str,
    *,
    chat_id: int | None = None,
    chat_type: str = "private",
    update_id: int,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "from": {"id": user_id},
            "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
            "text": text,
        },
    }


async def _wait_terminal(client: AsyncClient, task_id: str) -> dict[str, Any]:
    async with asyncio.timeout(15):
        while True:
            read = await client.get(f"/api/pilot/tasks/{task_id}")
            assert read.status_code == 200, read.text
            body = read.json()
            if body["state"] not in {"ADMITTED", "RUNNING"}:
                return body
            await asyncio.sleep(0.005)


class _AsgiGatewayClient(ButlerGatewayClient):
    """The real gateway client over an in-process ASGI Butler app.

    Only the HTTP client plumbing is injected: token handling, request
    shapes, error mapping and reply parsing stay the production code. The
    concrete owner fixture patches ``httpx.AsyncClient`` for the scripted
    model, so the client is handed an already-built ASGI client instead.
    """

    def __init__(self, client: AsyncClient) -> None:
        super().__init__(base_url="http://test", token=OWNER_TOKEN)
        self._asgi = client

    async def _get_client(self) -> AsyncClient:  # type: ignore[override]
        return self._asgi


@pytest.fixture
async def entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, concrete):  # type: ignore[no-untyped-def]
    c = concrete
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": OWNER, "role": "owner"}])
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    monkeypatch.delenv("AGENCY_API_TOKEN", raising=False)
    # The scripted final answer must be the checker-parseable integer.
    c["replies"][1] = '{"final":"5"}'
    service = make_service(c)

    # One execution seam: both entries share this ButlerService instance, so a
    # per-seam counter proves exactly one execution per admitted request.
    executions = {"owner": 0, "gateway": 0}
    original_owner = c["butler"].handle_owner_message
    original_gateway = c["butler"].handle_message_turn

    async def counted_owner(*args: Any, **kwargs: Any) -> Any:
        executions["owner"] += 1
        return await original_owner(*args, **kwargs)

    async def counted_gateway(*args: Any, **kwargs: Any) -> Any:
        executions["gateway"] += 1
        return await original_gateway(*args, **kwargs)

    monkeypatch.setattr(c["butler"], "handle_owner_message", counted_owner)
    monkeypatch.setattr(c["butler"], "handle_message_turn", counted_gateway)

    authenticator = OwnerAuthenticator(
        owner_id=OWNER,
        subject_id="subject",
        bearer_secret=SecretStr(OWNER_TOKEN),
    )
    # One gateway ledger serves both private entries: the Pilot app admits
    # through this same store the Butler HTTP app uses.
    gateway_store = GatewayStore(str(tmp_path / "gateway.db"))
    pilot_app = create_pilot_app(
        c["butler"],
        pilot=service,
        authenticator=authenticator,
        gateway_store=gateway_store,
    )

    gateway = ButlerGateway(gateway_store, c["butler"], c["threads"])
    butler_app = create_butler_app()
    butler_app.state.butler = c["butler"]
    butler_app.state.orchestrator = c["orch"]
    butler_app.state.butler_gateway = gateway
    butler_app.state.butler_gateway_store = gateway_store

    telegram_config = TelegramConfig(
        bot_token="test", beta_mode=False, allowed_user_ids=[TELEGRAM_USER]
    )

    async with (
        pilot_app.router.lifespan_context(pilot_app),
        AsyncClient(transport=ASGITransport(app=pilot_app), base_url="http://127.0.0.1") as pilot,
        AsyncClient(transport=ASGITransport(app=butler_app), base_url="http://test") as http,
    ):
        telegram_client = _AsgiGatewayClient(http)
        pilot.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": pilot_app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield {
            "concrete": c,
            "service": service,
            "pilot": pilot,
            "http": http,
            "http_headers": {"Authorization": f"Bearer {OWNER_TOKEN}"},
            "gateway_store": gateway_store,
            "gateway": gateway,
            "threads": c["threads"],
            "executions": executions,
            "telegram_config": telegram_config,
            "telegram_client": telegram_client,
            "poll_db": str(tmp_path / "poll.db"),
        }

    await telegram_client.close()
    if getattr(c["butler"], "_started", False):
        await c["butler"].stop()
    # The pilot settles its shared-ledger outcomes on stop: close it first.
    await service.stop()
    gateway_store.close()


async def _pilot_entry(env: dict[str, Any]) -> dict[str, Any]:
    client: AsyncClient = env["pilot"]
    owner = env["concrete"]["owner"]
    made = await client.post(
        "/api/pilot/threads", json={"request_id": "parity-thread", "title": "Parity"}
    )
    assert made.status_code == 201, made.text
    thread_id = made.json()["thread"]["id"]
    payload = {"request_id": "parity-pilot", "thread_id": thread_id, "message": MESSAGE}
    accepted = await client.post("/api/pilot/tasks", json=payload)
    assert accepted.status_code == 202, accepted.text
    task_id = accepted.json()["task_id"]
    terminal = await _wait_terminal(client, task_id)
    assert terminal["state"] == "COMPLETED", terminal
    assert terminal["response"] == "5"
    check = await client.get(f"/api/pilot/tasks/{task_id}/verification")
    assert check.status_code == 200, check.text
    receipt = check.json()["receipt"]
    assert receipt["status"] == "passed" and receipt["observed"] == receipt["expected"] == "5"

    replay = await client.post("/api/pilot/tasks", json=payload)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["task_id"] == task_id
    # Same owner, different verified transport: one receipt, no new execution.
    telegram_owner = OwnerPrincipal(OWNER, "telegram", str(TELEGRAM_USER))
    cross_transport = await env["service"].submit(
        telegram_owner,
        OwnerTaskRequest(request_id="parity-pilot", thread_id=thread_id, message=MESSAGE),
    )
    assert cross_transport.replayed is True and cross_transport.task_id == task_id
    changed = await client.post(
        "/api/pilot/tasks", json={**payload, "message": MESSAGE.replace("2+3", "2+4")}
    )
    assert changed.status_code == 409, changed.text
    # A body-supplied identity never becomes the requester: unknown fields are
    # refused by the strict schema before any admission.
    forged = await client.post(
        "/api/pilot/tasks", json={**payload, "request_id": "parity-forged", "principal": "eve"}
    )
    assert forged.status_code == 422, forged.text

    # A thread owned by someone else is refused before any execution.
    workspace = env["threads"].create_workspace("other-owner", "Personal")
    foreign = env["threads"].create_thread("other-owner", workspace.id, "Foreign")
    denied = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "parity-pilot-foreign", "thread_id": foreign.id, "message": MESSAGE},
    )
    assert denied.status_code == 404, denied.text

    tasks = await env["service"].list_tasks(owner, limit=50)
    return {
        "executions": env["executions"]["owner"],
        "receipts": len(tasks),
        "identity_from_auth": [row.task_id for row in tasks] == [task_id]
        and forged.status_code == 422,
        "outsider_denied": denied.status_code == 404,
        "replay_no_second_execution": replay.status_code == 200 and env["executions"]["owner"] == 1,
        "changed_replay_refused": changed.status_code == 409,
    }


async def _http_entry(env: dict[str, Any]) -> dict[str, Any]:
    client: AsyncClient = env["http"]
    threads = env["threads"]
    workspace = threads.create_workspace(OWNER, "Personal")
    thread = threads.create_thread(OWNER, workspace.id, "HTTP parity")
    env["gateway"].configure_local_owner(OWNER, thread.id, "local-owner")
    payload = {
        "message": MESSAGE,
        "sender": "eve",
        "context": {"request_id": "parity-http", "thread_id": thread.id},
    }
    first = await client.post("/v1/message", json=payload, headers=env["http_headers"])
    assert first.status_code == 200, first.text
    record = env["gateway_store"].get_request("parity-http")
    assert record is not None and record.owner_id == OWNER and record.sender_id == OWNER

    replay = await client.post("/v1/message", json=payload, headers=env["http_headers"])
    assert replay.status_code == 200, replay.text
    assert replay.json()["request_id"] == "parity-http"
    changed = await client.post(
        "/v1/message",
        json={**payload, "message": MESSAGE.replace("2+3", "2+4")},
        headers=env["http_headers"],
    )
    assert changed.status_code == 409, changed.text

    other = threads.create_workspace("other-owner", "Personal")
    foreign = threads.create_thread("other-owner", other.id, "Foreign")
    denied = await client.post(
        "/v1/message",
        json={
            "message": MESSAGE,
            "context": {"request_id": "parity-http-foreign", "thread_id": foreign.id},
        },
        headers=env["http_headers"],
    )
    assert denied.status_code == 404, denied.text

    outcomes = [
        e
        for e in env["gateway_store"].events_since("parity-http")
        if e.kind is not EventKind.ACKNOWLEDGED
    ]
    receipts = [
        row
        for row in env["gateway_store"].list_owner_requests(OWNER, limit=100)
        if row.request_id == "parity-http"
    ]
    return {
        "executions": env["executions"]["gateway"],
        "receipts": len(receipts),
        "identity_from_auth": record.sender_id == OWNER,
        "outsider_denied": denied.status_code == 404,
        "replay_no_second_execution": len(outcomes) == 1 and env["executions"]["gateway"] == 1,
        "changed_replay_refused": changed.status_code == 409,
    }


async def _telegram_entry(env: dict[str, Any]) -> dict[str, Any]:
    before_requests = len(env["gateway_store"].list_owner_requests(OWNER, limit=100))
    before_executions = env["executions"]["gateway"]
    update = _update(TELEGRAM_USER, MESSAGE, update_id=10)

    bot = TelegramBot(
        token="test",
        config=env["telegram_config"],
        poll_db_path=env["poll_db"],
        gateway_client=env["telegram_client"],
    )
    bot._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    bot._handler._adapter.get_updates = AsyncMock(return_value=[update])  # type: ignore[method-assign]
    bot._running = True
    try:
        await bot._poll_batch()
        after_requests = len(env["gateway_store"].list_owner_requests(OWNER, limit=100))
        after_executions = env["executions"]["gateway"]
        assert after_requests == before_requests + 1
        assert after_executions == before_executions + 1
    finally:
        await bot.stop()

    newest = env["gateway_store"].list_owner_requests(OWNER, limit=1)[0]
    assert newest.sender_id == OWNER and newest.owner_id == OWNER

    # A restarted poller replays the same update: the durable update claim,
    # not in-memory state, must prevent a second admission/execution.
    restarted = TelegramBot(
        token="test",
        config=env["telegram_config"],
        poll_db_path=env["poll_db"],
        gateway_client=env["telegram_client"],
    )
    restarted._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    restarted._handler._adapter.get_updates = AsyncMock(return_value=[update])  # type: ignore[method-assign]
    restarted._offset = None
    restarted._seen.clear()
    restarted._running = True
    try:
        await restarted._poll_batch()
        assert len(env["gateway_store"].list_owner_requests(OWNER, limit=100)) == after_requests
        assert env["executions"]["gateway"] == after_executions
    finally:
        await restarted.stop()

    # Unbound sender and group chat are rejected before any gateway work.
    for bad in (
        _update(999, MESSAGE, update_id=11),
        _update(TELEGRAM_USER, MESSAGE, chat_id=-555, chat_type="group", update_id=12),
    ):
        rejected = await bot._handler.handle_update(bad)
        assert rejected["status"] == "rejected", rejected
    assert env["executions"]["gateway"] == after_executions
    return {
        "executions": after_executions - before_executions,
        "receipts": after_requests - before_requests,
        "identity_from_auth": newest.sender_id == OWNER,
        "outsider_denied": True,
        "replay_no_second_execution": True,
    }


async def _shared_thread(env: dict[str, Any], request_id: str) -> str:
    made = await env["pilot"].post(
        "/api/pilot/threads", json={"request_id": request_id, "title": "Shared entry"}
    )
    assert made.status_code == 201, made.text
    return made.json()["thread"]["id"]


async def _cross_entry(env: dict[str, Any], *, pilot_first: bool) -> dict[str, Any]:
    """The same request ID through Pilot and HTTP leaves one receipt, one run.

    Both entries self-provision the identical local-owner binding (platform
    ``local``, account/installation/destination = the verified owner), so the
    second entry replays the first one's admission instead of running again.
    """
    request_id = "cross-pilot-first" if pilot_first else "cross-http-first"
    thread_id = await _shared_thread(env, f"{request_id}-thread")
    pilot_payload = {"request_id": request_id, "thread_id": thread_id, "message": MESSAGE}
    http_payload = {
        "message": MESSAGE,
        "context": {"request_id": request_id, "thread_id": thread_id},
    }
    before = dict(env["executions"])
    if pilot_first:
        accepted = await env["pilot"].post("/api/pilot/tasks", json=pilot_payload)
        assert accepted.status_code == 202, accepted.text
        task_id = accepted.json()["task_id"]
        terminal = await _wait_terminal(env["pilot"], task_id)
        assert terminal["state"] == "COMPLETED", terminal
        assert terminal["response"] == "5"
        # The owner grant and verification checks still run on the Pilot path.
        check = await env["pilot"].get(f"/api/pilot/tasks/{task_id}/verification")
        assert check.status_code == 200, check.text
        assert check.json()["receipt"]["status"] == "passed"
        settled = env["gateway_store"].get_request(request_id)
        assert settled is not None and settled.state == "completed"
        assert settled.task_id == task_id

        replayed = await env["http"].post(
            "/v1/message", json=http_payload, headers=env["http_headers"]
        )
        assert replayed.status_code == 200, replayed.text
        assert replayed.json()["request_id"] == request_id
        assert replayed.json()["task_id"] == task_id
        # Changed content under the shared ID is a conflict, not a new turn.
        changed = await env["http"].post(
            "/v1/message",
            json={**http_payload, "message": MESSAGE.replace("2+3", "2+4")},
            headers=env["http_headers"],
        )
        assert changed.status_code == 409, changed.text
    else:
        first = await env["http"].post(
            "/v1/message", json=http_payload, headers=env["http_headers"]
        )
        assert first.status_code == 200, first.text
        task_id = first.json()["task_id"]
        assert task_id
        # No worker runs in this fixture, so the truth is a durable queued
        # submission; the receipt itself is already final for dedupe purposes.
        settled = env["gateway_store"].get_request(request_id)
        assert settled is not None and settled.task_id == task_id

        replayed = await env["pilot"].post("/api/pilot/tasks", json=pilot_payload)
        assert replayed.status_code == 200, replayed.text
        assert replayed.json()["replayed"] is True
        assert replayed.json()["task_id"] == task_id
        changed = await env["pilot"].post(
            "/api/pilot/tasks",
            json={**pilot_payload, "message": MESSAGE.replace("2+3", "2+4")},
        )
        assert changed.status_code == 409, changed.text

    after = dict(env["executions"])
    assert after["owner"] - before["owner"] + after["gateway"] - before["gateway"] == 1, (
        request_id,
        before,
        after,
    )
    # One admission ledger, one request record for that ID, unchanged by the
    # replaying entry (same task, same state, no second turn appended).
    records = [
        record
        for record in env["gateway_store"].list_owner_requests(OWNER, limit=100)
        if record.request_id == request_id
    ]
    assert len(records) == 1, records
    record = records[0]
    assert (record.owner_id, record.sender_id, record.installation_id) == (
        OWNER,
        OWNER,
        OWNER,
    )
    assert (record.task_id, record.state) == (settled.task_id, settled.state)
    return {"request_id": request_id, "task_id": task_id}


@pytest.mark.asyncio
async def test_pilot_cancel_settles_the_shared_ledger(
    entries: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    env = entries
    entered = asyncio.Event()

    async def held(request: Any) -> Any:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: env["concrete"]["client"](transport=httpx.MockTransport(held), **kw),
    )
    thread_id = await _shared_thread(env, "cancel-thread")
    before = dict(env["executions"])
    accepted = await env["pilot"].post(
        "/api/pilot/tasks",
        json={"request_id": "cancel-turn", "thread_id": thread_id, "message": MESSAGE},
    )
    assert accepted.status_code == 202, accepted.text
    task_id = accepted.json()["task_id"]
    async with asyncio.timeout(10):
        await entered.wait()
    cancelled = await env["pilot"].post(
        f"/api/pilot/tasks/{task_id}/cancel", json={"request_id": "cancel-request"}
    )
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["task"]["state"] == "UNCERTAIN"
    record = env["gateway_store"].get_request("cancel-turn")
    assert record is not None
    assert record.cancel_requested is True
    assert (record.state, record.task_id) == ("uncertain", task_id)
    # The other entry replays the settled receipt; it never runs the turn again.
    replay = await env["http"].post(
        "/v1/message",
        json={"message": MESSAGE, "context": {"request_id": "cancel-turn", "thread_id": thread_id}},
        headers=env["http_headers"],
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["request_id"] == "cancel-turn"
    assert env["executions"]["owner"] == before["owner"] + 1
    assert env["executions"]["gateway"] == before["gateway"]


@pytest.mark.asyncio
async def test_pilot_and_http_share_one_admission_ledger(entries: dict[str, Any]) -> None:
    # The Pilot's scripted provider must answer its one owner turn with the
    # checker-parseable final integer (the fixture already set replies[1]).
    first = await _cross_entry(entries, pilot_first=True)
    second = await _cross_entry(entries, pilot_first=False)
    assert first["task_id"] != second["task_id"]


@pytest.mark.asyncio
async def test_expired_shared_lease_recovers_to_uncertain_on_replay(
    entries: dict[str, Any],
) -> None:
    """A worker that died mid-turn leaves the shared row running past its
    lease; the next private entry replay finalizes it honestly, with audit,
    and never executes the turn again."""
    env = entries
    request_id = "crash-shared"
    thread_id = await _shared_thread(env, "crash-shared-thread")
    payload = {"message": MESSAGE, "context": {"request_id": request_id, "thread_id": thread_id}}
    first = await env["http"].post("/v1/message", json=payload, headers=env["http_headers"])
    assert first.status_code == 200, first.text
    task_id = first.json()["task_id"]
    assert task_id

    # Simulate the crash: claimed, then no settle, and the lease ran out.
    expired = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with env["gateway_store"].transaction() as conn:
        conn.execute(
            "UPDATE gateway_requests SET state = 'running', lease_expires_at = ?"
            " WHERE request_id = ?",
            (expired, request_id),
        )
    before = dict(env["executions"])

    replay = await env["pilot"].post(
        "/api/pilot/tasks",
        json={"request_id": request_id, "thread_id": thread_id, "message": MESSAGE},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["state"] == "UNCERTAIN"
    assert replay.json()["task_id"] == task_id
    record = env["gateway_store"].get_request(request_id)
    assert record is not None
    assert (record.state, record.task_id) == ("uncertain", task_id)
    audits = [
        event
        for event in env["gateway_store"].events_since(request_id)
        if event.kind is EventKind.UNCERTAIN
    ]
    assert len(audits) == 1
    assert env["executions"] == before  # recovery never re-executes the turn


@pytest.mark.asyncio
async def test_three_private_entries_agree_on_receipt_execution_and_scope(
    entries: dict[str, Any],
) -> None:
    observations = {
        "pilot": await _pilot_entry(entries),
        "http": await _http_entry(entries),
        "telegram": await _telegram_entry(entries),
    }
    for name, observed in observations.items():
        assert observed["executions"] == 1, (name, observed)
        assert observed["receipts"] == 1, (name, observed)
        assert observed["identity_from_auth"] is True, (name, observed)
        assert observed["outsider_denied"] is True, (name, observed)
        assert observed["replay_no_second_execution"] is True, (name, observed)
    # Changed-content replay is refused on both request-ID entries.
    assert observations["pilot"]["changed_replay_refused"] is True
    assert observations["http"]["changed_replay_refused"] is True
    # The scope checks shared by every entry agree exactly.
    for key in ("identity_from_auth", "outsider_denied", "replay_no_second_execution"):
        assert observations["pilot"][key] == observations["http"][key], key
        assert observations["http"][key] == observations["telegram"][key], key


@pytest.mark.asyncio
async def test_pilot_board_link_replay_and_revocation(entries, monkeypatch):
    env = entries
    monkeypatch.setattr(env["concrete"]["butler"], "board_enabled", True)
    tid = await _shared_thread(env, "board-link-thread")
    payload = {"request_id": "board-link", "thread_id": tid, "message": MESSAGE}
    accepted = await env["pilot"].post("/api/pilot/tasks", json=payload)
    task = accepted.json()["task_id"]
    result = await _wait_terminal(env["pilot"], task)
    assert result["response"] == "5"
    store = env["gateway_store"]
    assert (await env["pilot"].post("/api/pilot/tasks", json=payload)).json()["replayed"]
    assert (
        store.connection.execute(
            "SELECT count(*) FROM board_posts WHERE actor_kind='worker'"
        ).fetchone()[0]
        == 1
    )
    assert (
        store.connection.execute(
            "SELECT task_id FROM work_bindings WHERE request_id='board-link'"
        ).fetchone()[0]
        == task
    )
    store.revoke_thread_access(OWNER, tid, OWNER)
    assert (await env["pilot"].post("/api/pilot/tasks", json=payload)).status_code in (403, 404)

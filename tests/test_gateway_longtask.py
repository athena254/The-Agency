"""Long-task lifecycle over the Butler gateway (plan §1C.3 item 3).

Pins the production-readiness contract from
``docs/plans/2026-12-16-production-readiness.md``:

* a long turn leaves a reference the sender can reuse (``request_id``);
* status and cancellation are scoped to the verified sender — a foreign
  reference is indistinguishable from an unknown one;
* duplicate cancellation is idempotent and cancelling terminal work is a
  no-op that reports the terminal state;
* long Telegram replies are split on safe boundaries, delivered parts are
  tracked, and a failed part never re-runs the gateway job;
* an ambiguous send outcome is reported as uncertain.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway, project_forge_job
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
from agency.kernel.identity import Agent
from agency.orchestrator import AgencyOrchestrator
from agency.prototype.forge_api import ForgeGateway
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import (
    ButlerGatewayClient,
    ButlerGatewayUnavailable,
    ButlerTaskNotFound,
)
from agency.telegram.handler import (
    GATEWAY_UNAVAILABLE_NOTICE,
    TelegramHandler,
    split_for_delivery,
)

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
EVE_TOKEN = "sk-eve-token-with-at-least-24-char"
GATEWAY_TOKEN = "synthetic-gateway-token-0123456789abcdef"

# --------------------------------------------------------------------------- #
# Contract: durable cancel intent on the request ledger
# --------------------------------------------------------------------------- #


@pytest.fixture
def store(tmp_path: Path) -> GatewayStore:
    gateway = GatewayStore(str(tmp_path / "gateway.db"))
    try:
        yield gateway
    finally:
        gateway.close()


def _admit_store(store: GatewayStore, request_id: str = "req-1") -> None:
    store.admit_request(
        request_id=request_id,
        fingerprint="fp",
        owner_id="owner-1",
        platform="local",
        sender_id="owner-1",
        conversation_id="local",
        thread_id="thread-1",
        destination_id="local",
    )


def _cancel_events(store: GatewayStore, request_id: str) -> list[str]:
    return [
        event.text for event in store.events_since(request_id) if event.kind is EventKind.PROGRESS
    ]


def test_cancel_marks_nonterminal_request_and_is_idempotent(store: GatewayStore) -> None:
    _admit_store(store)
    first = store.request_cancel("req-1")
    assert first.cancel_requested is True
    assert first.state == "admitted"
    assert _cancel_events(store, "req-1") == ["Cancellation requested."]

    second = store.request_cancel("req-1")
    assert second == first
    assert _cancel_events(store, "req-1") == ["Cancellation requested."]  # no duplicate

    with pytest.raises(AuthorizationError):
        store.request_cancel("req-unknown")


def test_cancel_after_terminal_state_reports_it_and_changes_nothing(store: GatewayStore) -> None:
    _admit_store(store)
    store.update_request("req-1", state="completed", task_id="task-1")
    record = store.request_cancel("req-1")
    assert record.state == "completed"
    assert record.cancel_requested is False
    assert _cancel_events(store, "req-1") == []


def test_status_surfaces_cancel_requested(store: GatewayStore) -> None:
    _admit_store(store)
    assert store.status("req-1")["cancel_requested"] is False
    store.request_cancel("req-1")
    assert store.status("req-1")["cancel_requested"] is True


def test_pre_cancel_store_migrates_forward(tmp_path: Path) -> None:
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE gateway_requests ("
        " request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,"
        " owner_id TEXT NOT NULL, platform TEXT NOT NULL, sender_id TEXT NOT NULL,"
        " conversation_id TEXT NOT NULL, thread_id TEXT NOT NULL, destination TEXT NOT NULL,"
        " state TEXT NOT NULL, task_id TEXT, project_id TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()
    migrated = GatewayStore(str(db_path))
    try:
        _admit_store(migrated)
        assert migrated.get_request("req-1").cancel_requested is False
        assert migrated.request_cancel("req-1").cancel_requested is True
    finally:
        migrated.close()


# --------------------------------------------------------------------------- #
# Bridge: scoped cancel over the shared contract
# --------------------------------------------------------------------------- #


@dataclass
class _FakeTurn:
    text: str
    status: str
    agent: Agent
    task_id: str | None
    thread_id: str


class EchoButler:
    """Records every real execution; deterministic echo turn."""

    def __init__(self, status: str = "completed") -> None:
        self.status = status
        self.calls: list[dict[str, Any]] = []
        self.agent = Agent(id="worker-1", name="worker", domain="work")

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> _FakeTurn:
        self.calls.append({"message": message, "sender": sender, "context": context, **kwargs})
        return _FakeTurn(f"echo:{message}", self.status, self.agent, "task-1", context["thread_id"])


@pytest.fixture
def bridge_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    butler = EchoButler()
    gateway = ButlerGateway(store, butler, threads)  # type: ignore[arg-type]
    workspace1 = threads.create_workspace("owner-1", "Personal")
    thread1 = threads.create_thread("owner-1", workspace1.id, "Owner one thread")
    gateway.configure_local_owner("owner-1", thread1.id, "local-owner")
    workspace2 = threads.create_workspace("owner-2", "Personal")
    thread2 = threads.create_thread("owner-2", workspace2.id, "Owner two thread")
    gateway.configure_local_owner("owner-2", thread2.id, "local-owner-2")
    try:
        yield gateway, store, thread1, thread2, butler
    finally:
        store.close()
        threads.close()


def _admit_kwargs(thread_id: str, destination: str, request_id: str = "req-1") -> dict[str, Any]:
    return {
        "request_id": request_id,
        "fingerprint": "fp-1",
        "message": "scan the firewall",
        "thread_id": thread_id,
        "destination_id": destination,
        "conversation_id": destination,
    }


def _admit_pending(
    store: GatewayStore,
    thread_id: str,
    request_id: str = "req-1",
    owner: str = "owner-1",
    destination: str = "local-owner",
) -> None:
    """An admitted-but-not-yet-run request: the only state cancel can act on."""
    store.admit_request(
        request_id=request_id,
        fingerprint="fp-1",
        owner_id=owner,
        platform="local",
        sender_id=owner,
        conversation_id=destination,
        thread_id=thread_id,
        destination_id=destination,
        installation_id="local",
    )


@pytest.mark.asyncio
async def test_cancel_is_scoped_to_its_sender(bridge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, thread1, _thread2, _butler = bridge_env
    binding1 = gateway.resolve("local", "owner-1", "local")
    binding2 = gateway.resolve("local", "owner-2", "local")
    _admit_pending(store, thread1.id)

    with pytest.raises(AuthorizationError) as foreign:
        gateway.cancel(binding2, "req-1")
    assert foreign.value.code == "not_found"
    assert store.get_request("req-1").cancel_requested is False

    result = gateway.cancel(binding1, "req-1")
    assert result["request_id"] == "req-1"
    assert result["cancel_requested"] is True
    assert result["state"] == "admitted"
    assert result["status_link"] == "gateway://request/req-1"


@pytest.mark.asyncio
async def test_duplicate_cancel_is_idempotent(bridge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, thread1, _thread2, _butler = bridge_env
    binding = gateway.resolve("local", "owner-1", "local")
    _admit_pending(store, thread1.id)
    first = gateway.cancel(binding, "req-1")
    second = gateway.cancel(binding, "req-1")
    assert second == first
    assert _cancel_events(store, "req-1") == ["Cancellation requested."]


@pytest.mark.asyncio
async def test_cancel_after_completion_returns_terminal_state(bridge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, thread1, _thread2, _butler = bridge_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))
    result = gateway.cancel(binding, "req-1")
    assert result["state"] == "completed"
    assert result["cancel_requested"] is False
    assert store.get_request("req-1").state == "completed"


@pytest.mark.asyncio
async def test_cancel_rechecks_thread_access(bridge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, thread1, _thread2, _butler = bridge_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))
    store.revoke_thread_access("owner-1", thread1.id, "owner-1")
    with pytest.raises(AuthorizationError):
        gateway.cancel(binding, "req-1")
    assert store.get_request("req-1").cancel_requested is False


# --------------------------------------------------------------------------- #
# Cancellation lifecycle: before claim, during work, after completion, restart
# --------------------------------------------------------------------------- #


class CancellingButler:
    """A worker whose in-flight turn observes a cancellation request.

    It records what status the ledger shows before and after the cancel,
    then finishes its work anyway: this bridge has no way to stop an
    already-running turn, so the test can only require that the recorded
    facts stay truthful.
    """

    def __init__(self, store: GatewayStore, request_id: str) -> None:
        self._store = store
        self._request_id = request_id
        self.calls = 0
        self.observed: dict[str, Any] = {}
        self.agent = Agent(id="worker-1", name="worker", domain="work")

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> _FakeTurn:
        self.calls += 1
        before = self._store.status(self._request_id)
        self._store.request_cancel(self._request_id)
        during = self._store.status(self._request_id)
        self.observed = {
            "before_state": before["state"],
            "before_cancel": before["cancel_requested"],
            "during_state": during["state"],
            "during_cancel": during["cancel_requested"],
        }
        return _FakeTurn(f"echo:{message}", "completed", self.agent, "task-1", context["thread_id"])


def _standalone_bridge(tmp_path: Path):  # type: ignore[no-untyped-def]
    """An owner-configured bridge over real SQLite files (no pytest fixture)."""
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    butler = EchoButler()
    gateway = ButlerGateway(store, butler, threads)  # type: ignore[arg-type]
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Owner thread")
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    return gateway, store, threads, thread, butler


@pytest.mark.asyncio
async def test_pre_cancel_refuses_the_claim_and_never_executes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel that lands before the claim always wins: no worker call."""
    gateway, store, threads, thread, butler = _standalone_bridge(tmp_path)

    # Deterministic race: the cancel lands between the INSERT and the claim.
    original_admit = store.admit_request

    def admit_then_cancel(**kwargs: Any) -> Any:
        record, replayed = original_admit(**kwargs)
        if not replayed:
            store.request_cancel(record.request_id)
        return record, replayed

    monkeypatch.setattr(store, "admit_request", admit_then_cancel)
    try:
        binding = gateway.resolve("local", "owner-1", "local")
        receipt = await gateway.admit_turn(
            binding=binding, **_admit_kwargs(thread.id, "local-owner")
        )
        record = store.get_request("req-1")
    finally:
        store.close()
        threads.close()

    assert butler.calls == []  # no execution after pre-cancel
    assert receipt.state == "cancelled"
    assert record is not None
    assert record.state == "cancelled" and record.cancel_requested is True


@pytest.mark.asyncio
async def test_cancel_before_claim_is_durable_and_retry_never_executes(tmp_path: Path) -> None:
    """Intent survives restart; the dispatcher retry claims nothing."""
    gateway, store, threads, thread, butler = _standalone_bridge(tmp_path)
    binding = gateway.resolve("local", "owner-1", "local")
    _admit_pending(store, thread.id)
    first_cancel = gateway.cancel(binding, "req-1")
    assert first_cancel["state"] == "admitted"
    store.close()

    reopened = GatewayStore(str(tmp_path / "gateway.db"))
    try:
        restarted = ButlerGateway(reopened, butler, threads)  # type: ignore[arg-type]
        binding = restarted.resolve("local", "owner-1", "local")
        replay = await restarted.admit_turn(
            binding=binding, **_admit_kwargs(thread.id, "local-owner")
        )
        record = reopened.get_request("req-1")
        again = restarted.cancel(binding, "req-1")
        pending = restarted.pending_events(binding, "req-1", "local-owner")
    finally:
        reopened.close()
        threads.close()

    assert butler.calls == []  # a pre-cancelled retry never runs
    assert replay.replayed is True and replay.state == "cancelled"
    assert record is not None
    assert record.state == "cancelled" and record.cancel_requested is True
    assert again["state"] == "cancelled" and again["cancel_requested"] is True
    assert [event.text for event in pending] == ["Cancellation requested."]  # no duplicate


@pytest.mark.asyncio
async def test_cancel_during_work_is_truthful_and_does_not_stop_the_worker(
    bridge_env,
) -> None:  # type: ignore[no-untyped-def]
    """In-flight status is running; the request is durable; work is not stopped."""
    gateway, store, thread1, _thread2, _butler = bridge_env
    binding = gateway.resolve("local", "owner-1", "local")
    worker = CancellingButler(store, "req-1")
    gateway._butler = worker  # type: ignore[assignment]

    receipt = await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))

    assert worker.observed == {
        "before_state": "running",
        "before_cancel": False,
        "during_state": "running",
        "during_cancel": True,
    }
    assert worker.calls == 1
    # The turn finished before it could be stopped: report that, don't pretend.
    assert receipt.state == "completed"
    record = store.get_request("req-1")
    assert record is not None
    assert record.state == "completed" and record.cancel_requested is True
    status = store.status("req-1")
    assert status["state"] == "completed" and status["cancel_requested"] is True

    replay = await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))
    assert replay.replayed is True and worker.calls == 1  # no repeat work


@pytest.mark.asyncio
async def test_completed_request_survives_restart_and_cancel_is_terminal(bridge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, thread1, _thread2, butler = bridge_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))
    db_path = store.db_path
    store.close()

    reopened = GatewayStore(db_path)
    try:
        restarted = ButlerGateway(reopened, butler, gateway._threads)  # type: ignore[arg-type]
        binding = restarted.resolve("local", "owner-1", "local")
        assert restarted.status(binding, "req-1")["state"] == "completed"
        result = restarted.cancel(binding, "req-1")
        assert result["state"] == "completed" and result["cancel_requested"] is False
        replay = await restarted.admit_turn(
            binding=binding, **_admit_kwargs(thread1.id, "local-owner")
        )
        assert replay.replayed is True and replay.state == "completed"
        assert len(butler.calls) == 1  # terminal replay never executes again
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_delivery_retry_resumes_without_repeating_work_or_charge(bridge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, thread1, _thread2, butler = bridge_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))

    assert [
        event.sequence for event in gateway.pending_events(binding, "req-1", "local-owner")
    ] == [
        1,
        2,
    ]
    gateway.acknowledge_delivery(binding, "req-1", "local-owner", 1)
    retry = gateway.pending_events(binding, "req-1", "local-owner")
    assert [event.sequence for event in retry] == [2]  # acknowledged events never resend
    gateway.acknowledge_delivery(binding, "req-1", "local-owner", 2)
    assert gateway.pending_events(binding, "req-1", "local-owner") == []

    latency = store.status("req-1")["metrics"]["one_turn_latency_s"]
    assert latency is not None
    replay = await gateway.admit_turn(binding=binding, **_admit_kwargs(thread1.id, "local-owner"))
    assert replay.replayed is True and len(butler.calls) == 1  # one execution only
    metrics = store.status("req-1")["metrics"]
    assert metrics["repeated_submissions"] == 1  # the retry is counted, not re-run
    assert metrics["one_turn_latency_s"] == latency  # and never re-charged
    assert [event.sequence for event in store.events_since("req-1")] == [1, 2]


# --------------------------------------------------------------------------- #
# HTTP: bearer-scoped status/cancel routes
# --------------------------------------------------------------------------- #


def _tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps(
            [
                {"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"},
                {"token": EVE_TOKEN, "caller_id": "eve", "role": "owner"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))


@pytest.fixture
def http_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    _tokens(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(), orchestrator=orchestrator, thread_store=threads, llm=None
    )
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    app.state.orchestrator = orchestrator
    try:
        with TestClient(app) as client:
            yield client, app
    finally:
        threads.close()


def _post(client: TestClient, token: str, message: str, request_id: str) -> Any:
    return client.post(
        "/v1/message",
        json={"message": message, "context": {"request_id": request_id}},
        headers={"Authorization": f"Bearer {token}"},
    )


def _get(client: TestClient, token: str, request_id: str) -> Any:
    return client.get(f"/v1/requests/{request_id}", headers={"Authorization": f"Bearer {token}"})


def _cancel(client: TestClient, token: str, request_id: str) -> Any:
    return client.post(
        f"/v1/requests/{request_id}/cancel", headers={"Authorization": f"Bearer {token}"}
    )


def test_http_status_and_cancel_are_scoped_to_the_bearer(http_env) -> None:  # type: ignore[no-untyped-def]
    client, app = http_env
    posted = _post(client, OWNER_TOKEN, "build me a weather tool", "req-long-1")
    assert posted.status_code == 200, posted.text
    body = posted.json()
    assert body["request_id"] == "req-long-1"
    assert body["status_link"] == "gateway://request/req-long-1"

    status = _get(client, OWNER_TOKEN, "req-long-1")
    assert status.status_code == 200, status.text
    assert status.json()["request_id"] == "req-long-1"
    assert status.json()["state"] == "completed"

    # Terminal work: cancel reports the terminal state and changes nothing.
    cancelled = _cancel(client, OWNER_TOKEN, "req-long-1")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "completed"
    assert cancelled.json()["cancel_requested"] is False
    assert _cancel(client, OWNER_TOKEN, "req-long-1").json() == cancelled.json()

    # A still-open request (admitted, never run) accepts the durable intent.
    store = app.state.butler_gateway_store
    store.admit_request(
        request_id="req-long-2",
        fingerprint="fp-2",
        owner_id="danny",
        platform="local",
        sender_id="danny",
        conversation_id="danny",
        thread_id=body["thread_id"],
        destination_id="danny",
        installation_id="danny",
    )
    assert _get(client, OWNER_TOKEN, "req-long-2").json()["cancel_requested"] is False
    open_cancel = _cancel(client, OWNER_TOKEN, "req-long-2")
    assert open_cancel.status_code == 200, open_cancel.text
    assert open_cancel.json()["cancel_requested"] is True
    assert _cancel(client, OWNER_TOKEN, "req-long-2").json() == open_cancel.json()
    assert _get(client, OWNER_TOKEN, "req-long-2").json()["cancel_requested"] is True


def test_http_foreign_request_is_indistinguishable_from_unknown(http_env) -> None:  # type: ignore[no-untyped-def]
    client, _app = http_env
    assert _post(client, OWNER_TOKEN, "hello there", "req-owner-1").status_code == 200
    # Eve is bound by her own turn; Danny's request is still not hers.
    assert _post(client, EVE_TOKEN, "hello eve", "req-eve-1").status_code == 200
    for read in (_get(client, EVE_TOKEN, "req-owner-1"), _get(client, EVE_TOKEN, "req-nope")):
        assert read.status_code == 404
    assert (
        _get(client, EVE_TOKEN, "req-owner-1").json() == _get(client, EVE_TOKEN, "req-nope").json()
    )
    assert _cancel(client, EVE_TOKEN, "req-owner-1").status_code == 404
    assert _cancel(client, EVE_TOKEN, "req-nope").status_code == 404


def test_http_request_routes_require_a_bearer(http_env) -> None:  # type: ignore[no-untyped-def]
    client, _app = http_env
    anonymous = client.get("/v1/requests/req-1")
    assert anonymous.status_code == 503
    bad = client.get("/v1/requests/req-1", headers={"Authorization": "Bearer not-a-token"})
    assert bad.status_code == 401


# --------------------------------------------------------------------------- #
# Telegram gateway client: reference surfacing + status/cancel endpoints
# --------------------------------------------------------------------------- #


def _client(handler_fn: Any) -> ButlerGatewayClient:
    return ButlerGatewayClient(
        base_url="http://127.0.0.1:8001",
        token=GATEWAY_TOKEN,
        transport=httpx.MockTransport(handler_fn),
    )


@pytest.mark.asyncio
async def test_client_reply_carries_the_reference() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "response": "done",
                "request_id": "req-42",
                "task_id": "task-42",
                "status_link": "gateway://request/req-42",
                "state": "completed",
            },
        )

    client = _client(respond)
    try:
        reply = await client.handle_message("hello", "telegram:101", {})
    finally:
        await client.close()
    assert reply.startswith("done")
    assert "Ref: req-42" in reply


@pytest.mark.asyncio
async def test_client_reply_without_or_with_malformed_reference_stays_plain() -> None:
    for payload in (
        {"response": "hi"},
        {"response": "hi", "request_id": "bad id\n/status x"},
        {"response": "hi", "request_id": None},
    ):

        def respond(_request: httpx.Request, body: dict[str, Any] = payload) -> httpx.Response:
            return httpx.Response(200, json=body)

        client = _client(respond)
        try:
            reply = await client.handle_message("hello", "telegram:101", {})
        finally:
            await client.close()
        assert reply == "hi"


@pytest.mark.asyncio
async def test_client_status_and_cancel_hit_scoped_paths() -> None:
    seen: list[tuple[str, str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(
                200, json={"request_id": "req-42", "state": "running", "cancel_requested": False}
            )
        return httpx.Response(
            200,
            json={
                "request_id": "req-42",
                "state": "running",
                "cancel_requested": True,
                "task_id": None,
                "status_link": "gateway://request/req-42",
            },
        )

    client = _client(respond)
    try:
        status = await client.task_status("req-42")
        result = await client.cancel_task("req-42")
    finally:
        await client.close()
    assert status["state"] == "running"
    assert result["cancel_requested"] is True
    assert seen == [("GET", "/v1/requests/req-42"), ("POST", "/v1/requests/req-42/cancel")]


@pytest.mark.asyncio
async def test_client_404_is_a_not_found_unavailable_error() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Request not found."})

    client = _client(respond)
    try:
        with pytest.raises(ButlerTaskNotFound):
            await client.task_status("req-42")
        with pytest.raises(ButlerTaskNotFound):
            await client.cancel_task("req-42")
    finally:
        await client.close()
    assert issubclass(ButlerTaskNotFound, ButlerGatewayUnavailable)


# --------------------------------------------------------------------------- #
# Telegram handler: /status <ref>, /cancel <ref>, safe delivery
# --------------------------------------------------------------------------- #


def _config(**over: Any) -> TelegramConfig:
    args: dict[str, Any] = {
        "bot_token": "test",
        "beta_mode": False,
        "allowed_user_ids": [101],
    }
    args.update(over)
    return TelegramConfig(**args)


def _update(user_id: int, text: str) -> dict[str, Any]:
    return {
        "message": {
            "from": {"id": user_id},
            "chat": {"id": user_id, "type": "private"},
            "text": text,
        }
    }


def _handler(gateway: Any = None) -> tuple[TelegramHandler, Any]:
    gw = gateway
    if gw is None:
        gw = AsyncMock()
        gw.handle_message.return_value = "gateway reply"
    handler = TelegramHandler(_config(), butler=gw)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    return handler, gw


def _sent(handler: TelegramHandler) -> list[str]:
    return [call.args[1] for call in handler._adapter.send_message.await_args_list]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_status_with_reference_queries_gateway_not_model() -> None:
    gateway = AsyncMock()
    gateway.task_status.return_value = {
        "request_id": "req-1",
        "state": "running",
        "cancel_requested": True,
        "task_id": "task-1",
        "status_link": "gateway://request/req-1",
        "last_verified_step": "wrote the file",
        "decision_needed": None,
        "failures": [],
    }
    handler, _ = _handler(gateway)
    result = await handler.handle_update(_update(101, "/status req-1"))
    assert result["status"] == "ok"
    gateway.task_status.assert_awaited_once_with("req-1")
    gateway.handle_message.assert_not_awaited()
    sent = _sent(handler)[-1]
    assert "req-1" in sent and "running" in sent
    assert "Cancellation: requested" in sent
    assert "wrote the file" in sent
    await handler.close()


@pytest.mark.asyncio
async def test_cancel_with_reference_queries_gateway() -> None:
    gateway = AsyncMock()
    gateway.cancel_task.return_value = {
        "request_id": "req-1",
        "state": "running",
        "cancel_requested": True,
        "task_id": None,
        "status_link": "gateway://request/req-1",
    }
    handler, _ = _handler(gateway)
    result = await handler.handle_update(_update(101, "/cancel req-1"))
    assert result["status"] == "ok"
    gateway.cancel_task.assert_awaited_once_with("req-1")
    gateway.handle_message.assert_not_awaited()
    assert "Cancellation requested" in _sent(handler)[-1]
    await handler.close()


@pytest.mark.asyncio
async def test_cancel_without_reference_is_usage_not_model() -> None:
    handler, gateway = _handler()
    await handler.handle_update(_update(101, "/cancel"))
    gateway.handle_message.assert_not_awaited()
    gateway.cancel_task.assert_not_awaited()
    assert "/cancel <ref>" in _sent(handler)[-1]
    await handler.close()


@pytest.mark.asyncio
async def test_task_reference_errors_are_explicit_and_non_oracular() -> None:
    gateway = AsyncMock()
    gateway.task_status.side_effect = ButlerTaskNotFound("404")
    handler, _ = _handler(gateway)
    await handler.handle_update(_update(101, "/status nope"))
    assert _sent(handler)[-1] == "No task found for nope."

    gateway.task_status.side_effect = ButlerGatewayUnavailable("down")
    await handler.handle_update(_update(101, "/status nope"))
    assert _sent(handler)[-1] == GATEWAY_UNAVAILABLE_NOTICE
    await handler.close()


@pytest.mark.asyncio
async def test_gateway_reference_round_trips_to_status_command() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/message":
            return httpx.Response(
                200, json={"response": "done", "request_id": "req-42", "task_id": "task-42"}
            )
        if request.url.path == "/v1/requests/req-42":
            return httpx.Response(
                200,
                json={
                    "request_id": "req-42",
                    "state": "completed",
                    "cancel_requested": False,
                    "task_id": "task-42",
                    "status_link": "gateway://request/req-42",
                },
            )
        return httpx.Response(404)

    client = _client(respond)
    handler = TelegramHandler(_config(), butler=client)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    await handler.handle_update(_update(101, "hello"))
    assert "Ref: req-42" in _sent(handler)[-1]
    await handler.handle_update(_update(101, "/status req-42"))
    assert "completed" in _sent(handler)[-1]
    await handler.close()


# --- safe splitting -------------------------------------------------------- #


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def test_split_long_text_prefers_boundaries_and_fits_utf16() -> None:
    paragraph = "line " + "x" * 900
    text = "\n\n".join([paragraph] * 12)
    assert len(text) > 10_000
    parts = split_for_delivery(text, 4096)
    assert len(parts) > 1
    assert "".join(parts) == text  # nothing lost, nothing duplicated
    assert all(_utf16_len(part) <= 4096 for part in parts)
    assert all(part.endswith("\n\n") or index == len(parts) - 1 for index, part in enumerate(parts))


def test_split_never_breaks_emoji_sequences_combining_marks_or_crlf() -> None:
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466"
    text = ("a" * 4090) + family + ("b" * 10)
    parts = split_for_delivery(text, 4096)
    assert "".join(parts) == text
    assert any(family in part for part in parts)
    for part in parts:
        assert not part.endswith("\u200d")
        assert not part.startswith("\u200d")

    marked = ("a" * 4095) + "e\u0301" + "b"
    parts = split_for_delivery(marked, 4096)
    assert "".join(parts) == marked
    assert parts[0] == "a" * 4095  # the combining mark stays with its base
    assert parts[1].startswith("e\u0301")

    crlf = ("a" * 4095) + "\r\n" + "b"
    parts = split_for_delivery(crlf, 4096)
    assert "".join(parts) == crlf
    assert all(not part.endswith("\r") for part in parts[:-1])


@pytest.mark.asyncio
async def test_long_gateway_reply_is_delivered_in_safe_parts() -> None:
    gateway = AsyncMock()
    gateway.handle_message.return_value = ("y" * 5000) + "\n\n" + ("z" * 5000)
    handler, _ = _handler(gateway)
    result = await handler.handle_update(_update(101, "hello"))
    assert result["status"] == "ok"
    parts = _sent(handler)
    assert len(parts) == 3
    assert all(_utf16_len(part) <= handler._config.max_message_length for part in parts)
    assert "".join(parts) == gateway.handle_message.return_value
    await handler.close()


@pytest.mark.asyncio
async def test_failed_part_send_is_uncertain_and_never_reruns_the_job() -> None:
    gateway = AsyncMock()
    gateway.handle_message.return_value = "p" * 9000
    handler, _ = _handler(gateway)
    handler._adapter.send_message = AsyncMock(  # type: ignore[method-assign]
        side_effect=[None, RuntimeError("telegram send failed")]
    )
    result = await handler.handle_update(_update(101, "hello"))
    assert result["status"] == "uncertain"
    assert result["delivered_parts"] == 1
    assert result["total_parts"] == 3
    # One execution: the failed delivery never re-runs the gateway job.
    assert gateway.handle_message.await_count == 1
    await handler.close()


# --------------------------------------------------------------------------- #
# Forge-backed turn: progress, cancellation and delivery (F06)
# --------------------------------------------------------------------------- #


@pytest.fixture
def forge_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    """A real Butler gateway over a real Forge ledger (no worker dispatch)."""
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    repo = tmp_path / "repo"
    repo.mkdir()
    forge = ForgeGateway(tmp_path / "forge.db", repo)
    service = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        thread_store=threads,
    )
    butler = EchoButler()
    gateway = ButlerGateway(store, butler, threads)  # type: ignore[arg-type]
    service.attach_forge_gateway(gateway, forge)
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Weather tool")
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    try:
        yield gateway, store, forge, butler, service, binding, thread
    finally:
        forge.close()
        store.close()
        threads.close()


def _forge_turn_kwargs(thread_id: str, request_id: str = "req-forge") -> dict[str, Any]:
    return {
        "message": "build me a weather tool",
        "request_id": request_id,
        "fingerprint": f"fp-{request_id}",
        "thread_id": thread_id,
        "destination_id": "local-owner",
        "conversation_id": "local-owner",
    }


async def _queue_forge_turn(env: Any, request_id: str = "req-forge") -> str:
    """One Butler turn, an owner-approved draft and a queued Forge job."""
    gateway, _store, _forge, _butler, service, binding, thread = env
    await gateway.admit_turn(
        binding=binding, **_forge_turn_kwargs(thread.id, request_id=request_id)
    )
    service.begin_forge_draft(binding, request_id, "build me a weather tool", thread.id)
    result = service.confirm_forge_draft(binding, request_id)
    return str(result["job"]["job_id"])


@pytest.mark.asyncio
async def test_forge_progress_events_deliver_in_order_without_duplicates(forge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _forge, _butler, service, binding, _thread = forge_env
    await _queue_forge_turn(forge_env)

    first = gateway.pending_events(binding, "req-forge", "local-owner")
    second = gateway.pending_events(binding, "req-forge", "local-owner")
    sequences = [event.sequence for event in first]
    assert sequences == [1, 2, 3, 4]
    assert [event.sequence for event in second] == sequences  # a retry re-reads, never duplicates
    assert sequences == sorted(set(sequences))
    assert [event.kind for event in first] == [
        EventKind.ACKNOWLEDGED,
        EventKind.RESULT,
        EventKind.DECISION_NEEDED,
        EventKind.PROGRESS,
    ]

    gateway.acknowledge_delivery(binding, "req-forge", "local-owner", 2)
    assert [e.sequence for e in gateway.pending_events(binding, "req-forge", "local-owner")] == [
        3,
        4,
    ]
    # A stale ack for an already-delivered event never rewinds the stream.
    gateway.acknowledge_delivery(binding, "req-forge", "local-owner", 1)
    assert [e.sequence for e in gateway.pending_events(binding, "req-forge", "local-owner")] == [
        3,
        4,
    ]

    # The submission replay appends nothing: the queued event is recorded once.
    replay = service.confirm_forge_draft(binding, "req-forge")
    assert replay["replayed"] is True
    assert [event.sequence for event in store.events_since("req-forge")] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_forge_cancel_is_honoured_once_and_a_late_result_is_never_delivered(
    forge_env,
) -> None:  # type: ignore[no-untyped-def]
    gateway, store, forge, _butler, service, binding, _thread = forge_env
    await _queue_forge_turn(forge_env)

    first = gateway.cancel(binding, "req-forge")
    second = gateway.cancel(binding, "req-forge")
    assert first == second
    assert first["cancel_requested"] is True
    assert first["state"] == "queued"  # Forge still owns the work; only intent is recorded
    notes = [e for e in store.events_since("req-forge") if e.text == "Cancellation requested."]
    assert len(notes) == 1

    # The worker finishes anyway: the ledger keeps the fact, delivery never sends it.
    late = store.append_event(
        "req-forge", kind=EventKind.RESULT, text="weather tool built", published=True
    )
    pending = gateway.pending_events(binding, "req-forge", "local-owner")
    assert late.sequence not in [event.sequence for event in pending]
    assert [event.sequence for event in pending] == sorted(event.sequence for event in pending)
    assert pending[-1].text == "Cancellation requested."
    assert store.events_since("req-forge")[-1].kind is EventKind.RESULT  # suppressed, not erased

    status = gateway.status(binding, "req-forge")
    assert status["cancel_requested"] is True
    assert status["state"] == "queued"

    # A replay after cancel queues nothing new.
    replay = service.confirm_forge_draft(binding, "req-forge")
    assert replay["replayed"] is True
    jobs, _has_more = forge.list_jobs(None, 10)
    assert len(jobs) == 1


@pytest.mark.asyncio
async def test_forge_cancel_before_submission_wins_and_queues_nothing(forge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, forge, _butler, service, binding, thread = forge_env
    gateway._butler = EchoButler(status="queued")  # type: ignore[assignment]
    await gateway.admit_turn(binding=binding, **_forge_turn_kwargs(thread.id))
    service.begin_forge_draft(binding, "req-forge", "build me a weather tool", thread.id)
    cancelled = gateway.cancel(binding, "req-forge")
    assert cancelled["cancel_requested"] is True

    with pytest.raises(ValueError, match="cancelled"):
        service.confirm_forge_draft(binding, "req-forge")
    jobs, _has_more = forge.list_jobs(None, 10)
    assert jobs == []
    assert not any(
        event.text.startswith("Forge job queued:") for event in store.events_since("req-forge")
    )


@pytest.mark.asyncio
async def test_forge_delivery_retry_resumes_without_repeating_work_or_charge(forge_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, forge, butler, service, binding, thread = forge_env
    await _queue_forge_turn(forge_env)
    latency = store.status("req-forge")["metrics"]["one_turn_latency_s"]

    pending = gateway.pending_events(binding, "req-forge", "local-owner")
    gateway.acknowledge_delivery(binding, "req-forge", "local-owner", pending[1].sequence)
    resumed = gateway.pending_events(binding, "req-forge", "local-owner")
    assert [event.sequence for event in resumed] == [
        event.sequence for event in pending if event.sequence > pending[1].sequence
    ]

    # The retried update and the retried submission are replays: one
    # execution and one job, never a second charge.
    replay_turn = await gateway.admit_turn(binding=binding, **_forge_turn_kwargs(thread.id))
    assert replay_turn.replayed is True
    replay_submit = service.confirm_forge_draft(binding, "req-forge")
    assert replay_submit["replayed"] is True
    assert len(butler.calls) == 1
    jobs, _has_more = forge.list_jobs(None, 10)
    assert len(jobs) == 1

    metrics = store.status("req-forge")["metrics"]
    assert metrics["repeated_submissions"] == 1  # the retry is counted, not re-run
    assert metrics["one_turn_latency_s"] == latency  # and never re-charged


@pytest.mark.asyncio
async def test_forge_status_reads_the_live_job_state_instead_of_a_queued_receipt(
    forge_env, striker_on_path: None
) -> None:  # type: ignore[no-untyped-def]
    gateway, store, forge, _butler, service, binding, _thread = forge_env
    job_id = await _queue_forge_turn(forge_env)

    status = gateway.status(binding, "req-forge")
    assert status["state"] == "queued"
    assert status["forge"] == {
        "job_id": job_id,
        "state": "QUEUED",
        "requester_state": "queued",
        "approval_pending": False,
        "shipped": False,
    }

    # A code job with no approved contract blocks before any worker runs.
    forge._ops.dispatch_next()
    assert store.status("req-forge")["state"] == "queued"  # the stored receipt is stale...
    projected = gateway.status(binding, "req-forge")  # ...the read reconciles it
    assert projected["forge"]["state"] == "BLOCKED"
    assert projected["forge"]["requester_state"] == "blocked"
    assert projected["state"] == "blocked"
    progress = [
        event.text
        for event in store.events_since("req-forge")
        if event.text.startswith(f"Forge job {job_id}: ")
    ]
    assert progress == [f"Forge job {job_id}: BLOCKED."]

    gateway.status(binding, "req-forge")  # a second read observes no change
    assert (
        len(
            [
                event
                for event in store.events_since("req-forge")
                if event.text.startswith(f"Forge job {job_id}: ")
            ]
        )
        == 1
    )

    replay = service.confirm_forge_draft(binding, "req-forge")
    assert replay["replayed"] is True
    assert replay["job"]["state"] == "BLOCKED"  # live, never a hardcoded QUEUED
    assert replay["requester"]["requester_state"] == "blocked"


@pytest.mark.parametrize(
    "state,requester_state",
    [
        ("QUEUED", "queued"),
        ("DISPATCHED", "running"),
        ("BLOCKED", "blocked"),
        ("FAILED", "failed"),
        ("UNCERTAIN", "uncertain"),
        ("PASSED", "passed"),
        ("AWAITING_HUMAN", "approval_pending"),
    ],
)
def test_forge_job_projection_is_accurate_and_never_reports_a_ship(
    state: str, requester_state: str
) -> None:
    view = project_forge_job({"job_id": "job-1", "state": state})
    assert view["requester_state"] == requester_state
    assert view["approval_pending"] is (state == "AWAITING_HUMAN")
    assert view["shipped"] is False  # a gate pass or approval is never a delivery


def test_unknown_forge_state_is_uncertain_not_a_pass() -> None:
    view = project_forge_job({"job_id": "job-1", "state": "SOMETHING_NEW"})
    assert view["requester_state"] == "uncertain"
    assert view["shipped"] is False

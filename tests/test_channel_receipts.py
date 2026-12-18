"""Channel receipts: one durable intake before any work starts.

The 04 contract: the request, its acknowledgement and one unique inbox row
commit together (or not at all); the request key comes from the verified
route and provider event, replayed with the same fingerprint returns the
original reference and changed content conflicts; the receipt is returned
only after commit; and every status path re-resolves the installation, the
sender and the original conversation (topic), refusing missing and foreign
requests indistinguishably.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
    revoke_route,
)
from agency.orchestrator import AgencyOrchestrator

SECRET = b"fixture-secret"
TOKEN_A = "installation-token-bot-a-0000000001"
TOKEN_B = "installation-token-bot-b-0000000002"


def _payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "account": "42",
        "chat": "42",
        "topic": "root",
        "event_id": "evt-7",
        "text": "What did I tell you?",
    }
    data.update(overrides)
    return data


def _post(client: TestClient, token: str, body: dict[str, Any]) -> Any:
    return client.post(
        "/v1/channel/requests", json=body, headers={"Authorization": f"Bearer {token}"}
    )


def _get(client: TestClient, token: str, request_id: str) -> Any:
    return client.get(
        f"/v1/channel/requests/{request_id}", headers={"Authorization": f"Bearer {token}"}
    )


def _app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[FastAPI, GatewayStore, ThreadStore]:
    """Two Telegram installations owned by the same person, one Butler."""
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps(
            [
                {
                    "token": TOKEN_A,
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botA",
                },
                {
                    "token": TOKEN_B,
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botB",
                },
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BUTLER_CHANNEL_TOKENS", str(tokens_file))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        thread_store=threads,
        llm=None,
    )
    app = create_app()
    app.state.butler = service
    app.state.butler_gateway_store = store
    app.state.channel_secret = SECRET
    from agency.gateway.channel_ingress import InstallationCredential, InstallationRegistry

    app.state.channel_installation_registry = InstallationRegistry(
        [
            (
                TOKEN_A,
                InstallationCredential(org="o1", provider="telegram", installation="botA"),
            ),
            (
                TOKEN_B,
                InstallationCredential(org="o1", provider="telegram", installation="botB"),
            ),
        ]
    )

    private = threads.create_workspace("o1.p1", "Private")
    home = threads.create_thread("o1.p1", private.id, "Home")
    team = threads.create_workspace("o1.p1", "Team")
    office = threads.create_thread("o1.p1", team.id, "Office")
    register_workspace_thread(
        store, org="o1", workspace="private", owner_id="o1.p1", thread_id=home.id
    )
    register_workspace_thread(
        store, org="o1", workspace="team", owner_id="o1.p1", thread_id=office.id
    )
    for installation, thread in (("botA", home), ("botB", office)):
        store.bind_account(
            "o1.p1",
            "telegram",
            account_key(SECRET, "o1", "telegram", installation, "42"),
            installation,
        )
        approve_account(
            store,
            SECRET,
            org="o1",
            provider="telegram",
            installation=installation,
            account="42",
            owner_id="o1.p1",
            approved_by="operator",
        )
    config = ChannelConfigSpec.model_validate(
        {
            "profiles": (
                {
                    "id": "home",
                    "tone": "warm",
                    "purpose": "Personal",
                    "workspace": "private",
                    "agents": ("research",),
                },
                {
                    "id": "office",
                    "tone": "concise",
                    "purpose": "Work",
                    "workspace": "team",
                    "agents": ("research",),
                },
            ),
            "routes": (
                {
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botA",
                    "account": "42",
                    "chat": "42",
                    "topic": "root",
                    "profile": "home",
                    "owner": "o1.p1",
                    "thread": home.id,
                },
                {
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botB",
                    "account": "42",
                    "chat": "42",
                    "topic": "root",
                    "profile": "office",
                    "owner": "o1.p1",
                    "thread": office.id,
                },
            ),
        }
    )
    apply_channel_config(store, config, secret=SECRET, apply=True)
    return app, store, threads


@pytest.fixture
def ingress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, GatewayStore, ThreadStore]]:
    app, store, threads = _app(tmp_path, monkeypatch)
    try:
        yield TestClient(app), store, threads
    finally:
        threads.close()
        store.close()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[GatewayStore]:
    gateway = GatewayStore(str(tmp_path / "crash.db"))
    try:
        yield gateway
    finally:
        gateway.close()


def _count(store: GatewayStore, table: str) -> int:
    return int(store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_injected_crash_before_commit_leaves_none(store: GatewayStore) -> None:
    store.connection.execute(
        "CREATE TRIGGER inject_inbox_crash BEFORE INSERT ON channel_inbox"
        " WHEN NEW.request_id = 'req-injected'"
        " BEGIN SELECT RAISE(ABORT, 'injected crash'); END"
    )
    store.connection.commit()

    with pytest.raises(sqlite3.IntegrityError):
        store.admit_inbox_request(
            request_id="req-injected",
            fingerprint="fp",
            owner_id="o1.p1",
            platform="telegram",
            sender_id="ch.sender",
            conversation_id="ch.destination",
            thread_id="thread-1",
            destination_id="ch.destination",
            installation_id="botA",
            route_key="ch.route",
            generation=1,
            profile_version=1,
            event_key="evt-1",
            task_text="secret task text",
            deadline="2026-12-17T09:00:00+00:00",
        )
    # The request and its acknowledgement rolled back with the inbox row.
    assert _count(store, "gateway_requests") == 0
    assert _count(store, "gateway_events") == 0
    assert _count(store, "channel_inbox") == 0


def test_two_concurrent_submissions_create_one_row(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    barrier = threading.Barrier(2)

    def submit() -> Any:
        barrier.wait(timeout=10)
        return _post(client, TOKEN_A, _payload(event_id="evt-race"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        responses = [future.result(timeout=60) for future in futures]

    assert [response.status_code for response in responses] == [202, 202]
    assert len({response.json()["request_id"] for response in responses}) == 1
    # One request, one acknowledgement and one unique inbox row.
    assert _count(store, "gateway_requests") == 1
    assert _count(store, "gateway_events") == 1
    assert _count(store, "channel_inbox") == 1


def test_blocked_worker_does_not_delay_the_receipt(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, _threads = ingress
    calls: list[str] = []

    async def blocked(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("started")
        await asyncio.Event().wait()

    monkeypatch.setattr(ButlerService, "handle_message_turn", blocked)
    started = time.monotonic()
    response = _post(client, TOKEN_A, _payload(event_id="evt-blocked"))
    elapsed = time.monotonic() - started
    assert response.status_code == 202, response.text
    assert elapsed < 10
    assert calls == []  # the receipt never waited on (or started) the worker

    # A queued request replayed is the original receipt, never a start signal.
    request_id = response.json()["request_id"]
    store.update_request(request_id, state="queued")
    replay = _post(client, TOKEN_A, _payload(event_id="evt-blocked"))
    assert replay.status_code == 202, replay.text
    assert replay.json()["state"] == "queued"
    assert replay.json()["replayed"] is True
    assert calls == []


def test_second_bot_owned_by_the_same_person_cannot_read_it(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, threads = ingress
    created = _post(client, TOKEN_A, _payload(event_id="evt-private"))
    assert created.status_code == 202, created.text
    request_id = created.json()["request_id"]
    destination = store.get_request(request_id).destination  # type: ignore[union-attr]

    own = _get(client, TOKEN_A, request_id)
    assert own.status_code == 200, own.text
    foreign = _get(client, TOKEN_B, request_id)
    unknown = _get(client, TOKEN_B, "ch." + "0" * 64)
    # Bot B belongs to the same person but is a different installation:
    # foreign and unknown are the same refusal, byte for byte.
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json()

    # The owner-facing bridge paths apply the same scope. A second sender on
    # the same bot shares owner and installation, so the legacy
    # owner+installation-only artifact lookup must not leak either.
    gateway = ButlerGateway(store, client.app.state.butler, threads)  # type: ignore[attr-defined]
    bot_b = gateway.resolve("telegram", account_key(SECRET, "o1", "telegram", "botB", "42"), "botB")
    with pytest.raises(AuthorizationError):
        gateway.status(bot_b, request_id)

    store.bind_account("o1.p1", "telegram", "other-sender", "botA")
    other_sender = gateway.resolve("telegram", "other-sender", "botA")
    decision = store.append_event(request_id, kind=EventKind.DECISION_NEEDED, text="draft details")
    with pytest.raises(AuthorizationError):
        gateway.approve_draft(other_sender, request_id, decision.sequence)
    stored = next(
        event for event in store.events_since(request_id) if event.sequence == decision.sequence
    )
    assert stored.published is False
    with pytest.raises(AuthorizationError):
        gateway.acknowledge_delivery(other_sender, request_id, destination, 1)
    assert store.last_acknowledged(request_id, destination) == 0


def test_status_denies_after_the_route_is_revoked(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, threads = ingress
    created = _post(client, TOKEN_A, _payload(event_id="evt-revoke"))
    assert created.status_code == 202, created.text
    request_id = created.json()["request_id"]
    record = store.get_request(request_id)
    assert record is not None
    route = store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE thread_id = ? AND active = 1",
        (record.thread_id,),
    ).fetchone()
    assert revoke_route(store, route["route_key"]) is True

    # The connector status and the owner-facing bridge both re-resolve the
    # route now: a revoked binding is indistinguishable from unknown.
    denied = _get(client, TOKEN_A, request_id)
    unknown = _get(client, TOKEN_A, "ch." + "0" * 64)
    assert denied.status_code == unknown.status_code == 404
    assert denied.json() == unknown.json()
    gateway = ButlerGateway(store, client.app.state.butler, threads)  # type: ignore[attr-defined]
    binding = gateway.resolve(
        "telegram", account_key(SECRET, "o1", "telegram", "botA", "42"), "botA"
    )
    with pytest.raises(AuthorizationError):
        gateway.status(binding, request_id)
    with pytest.raises(AuthorizationError):
        gateway.pending_events(binding, request_id, record.destination)


def test_status_denies_after_the_sender_is_rebound(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    created = _post(client, TOKEN_A, _payload(event_id="evt-rebind"))
    assert created.status_code == 202, created.text
    request_id = created.json()["request_id"]

    # The same verified provider account is now linked to someone else.
    store.bind_account(
        "o1.p2", "telegram", account_key(SECRET, "o1", "telegram", "botA", "42"), "botA"
    )
    denied = _get(client, TOKEN_A, request_id)
    unknown = _get(client, TOKEN_A, "ch." + "0" * 64)
    assert denied.status_code == unknown.status_code == 404
    assert denied.json() == unknown.json()


def test_status_denies_when_the_topic_route_changed(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    created = _post(client, TOKEN_A, _payload(event_id="evt-topic"))
    assert created.status_code == 202, created.text
    request_id = created.json()["request_id"]
    record = store.get_request(request_id)
    assert record is not None
    route = store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE thread_id = ? AND active = 1",
        (record.thread_id,),
    ).fetchone()
    assert revoke_route(store, route["route_key"]) is True

    # The operator binds the same thread to a different topic: the original
    # conversation (topic included) no longer exists.
    rerouted = ChannelConfigSpec.model_validate(
        {
            "routes": (
                {
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botA",
                    "account": "42",
                    "chat": "42",
                    "topic": "topic-9",
                    "profile": "home",
                    "owner": "o1.p1",
                    "thread": record.thread_id,
                },
            )
        }
    )
    apply_channel_config(store, rerouted, secret=SECRET, apply=True)

    denied = _get(client, TOKEN_A, request_id)
    unknown = _get(client, TOKEN_A, "ch." + "0" * 64)
    assert denied.status_code == unknown.status_code == 404
    assert denied.json() == unknown.json()
    # The new topic is its own conversation and still admits work.
    fresh = _post(client, TOKEN_A, _payload(event_id="evt-topic", topic="topic-9"))
    assert fresh.status_code == 202, fresh.text
    assert fresh.json()["request_id"] != request_id
    assert fresh.json()["thread_id"] == record.thread_id


def test_receipt_commits_request_ack_and_inbox_before_the_202(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    response = _post(client, TOKEN_A, _payload(event_id="evt-atomic", text="plan the sprint"))
    assert response.status_code == 202, response.text
    body = response.json()
    request_id = body["request_id"]
    assert body["state"] == "admitted"
    assert body["replayed"] is False
    assert body["status_link"] == f"gateway://request/{request_id}"
    assert "plan the sprint" not in response.text  # protected task text is not echoed

    # A separate connection reads committed rows: the 202 is never returned
    # before the transaction (request + acknowledgement + inbox) committed.
    other = GatewayStore(store.db_path)
    try:
        request = other.get_request(request_id)
        events = other.events_since(request_id)
        inbox = other.connection.execute(
            "SELECT * FROM channel_inbox WHERE request_id = ?", (request_id,)
        ).fetchone()
    finally:
        other.close()
    assert request is not None and request.state == "admitted"
    assert [(event.kind, event.text) for event in events] == [
        (EventKind.ACKNOWLEDGED, "Request admitted.")
    ]
    assert inbox is not None
    route = store.connection.execute(
        "SELECT * FROM channel_routes WHERE thread_id = ? AND active = 1", (request.thread_id,)
    ).fetchone()
    assert route is not None
    assert inbox["route_key"] == route["route_key"]
    assert int(inbox["generation"]) == int(route["generation"])
    assert int(inbox["profile_version"]) == int(route["version"])
    assert inbox["event_key"] == "evt-atomic"
    assert inbox["task_text"] == "plan the sprint"
    assert inbox["state"] == "admitted"
    assert datetime.fromisoformat(inbox["deadline"]) > datetime.now(UTC)


def test_replay_returns_the_original_reference_and_changed_content_conflicts(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    first = _post(client, TOKEN_A, _payload(event_id="evt-replay"))
    second = _post(client, TOKEN_A, _payload(event_id="evt-replay"))
    assert first.status_code == second.status_code == 202
    assert first.json()["request_id"] == second.json()["request_id"]
    assert (first.json()["replayed"], second.json()["replayed"]) == (False, True)
    # A replay returns the original receipt: no second request, no second
    # acknowledgement and no second inbox row.
    assert _count(store, "gateway_requests") == 1
    assert _count(store, "gateway_events") == 1
    assert _count(store, "channel_inbox") == 1
    deadline = store.connection.execute("SELECT deadline FROM channel_inbox").fetchone()[0]

    changed = _post(client, TOKEN_A, _payload(event_id="evt-replay", text="changed content"))
    assert changed.status_code == 409, changed.text
    assert _count(store, "gateway_requests") == 1
    assert _count(store, "channel_inbox") == 1
    # The conflict never rewrites the original receipt.
    assert store.connection.execute("SELECT deadline FROM channel_inbox").fetchone()[0] == deadline

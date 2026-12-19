"""Channel ingress: installation identity is preserved end to end.

Two bots, one sender, one provider event: every layer (router registration,
credential authentication, route resolution, request ledger) is keyed by the
verified installation, never by platform alone.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from agency.butler import server as butler_server
from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.gateway import GatewayRouter, InboundMessage, OutboundMessage
from agency.gateway.bridge import ButlerGateway
from agency.gateway.channel_ingress import (
    InstallationAuthError,
    InstallationCredential,
    InstallationRegistry,
)
from agency.gateway.contract import GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
    revoke_route,
)
from agency.gateway.telegram import TelegramAdapter, channel_request_payload
from agency.orchestrator import AgencyOrchestrator

SECRET = b"fixture-secret"
TOKEN_A = "installation-token-bot-a-0000000001"
TOKEN_B = "installation-token-bot-b-0000000002"
TOKEN_C = "installation-token-bot-a-org-two-03"
OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"


class RecordingAdapter:
    """Minimal adapter: records outbound calls and echoes the raw payload."""

    platform = "telegram"

    def __init__(self, installation: str = "") -> None:
        self.installation = installation
        self.sent: list[OutboundMessage] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send(self, message: OutboundMessage) -> None:
        self.sent.append(message)

    def normalize(self, raw: dict[str, Any]) -> InboundMessage | None:
        return InboundMessage(self.platform, "sender", "channel", "text", raw=raw)


async def _unexpected_handler(_message: InboundMessage) -> OutboundMessage | None:
    pytest.fail("handler must not be called")


# ------------------------------------------------------------------ #
# Router and adapter identity
# ------------------------------------------------------------------ #


def test_router_registers_by_platform_and_installation() -> None:
    router = GatewayRouter(_unexpected_handler)
    personal = RecordingAdapter("botA")
    work = RecordingAdapter("botB")
    router.register(personal)
    router.register(work)

    assert router.get("telegram", "botA") is personal
    assert router.get("telegram", "botB") is work
    with pytest.raises(ValueError):
        router.get("telegram")  # platform-only is ambiguous


def test_router_rejects_duplicate_registration() -> None:
    router = GatewayRouter(_unexpected_handler)
    router.register(RecordingAdapter("botA"))
    with pytest.raises(ValueError):
        router.register(RecordingAdapter("botA"))
    assert router.platforms == ["telegram"]


@pytest.mark.asyncio
async def test_router_rejects_ambiguous_platform_only_send() -> None:
    router = GatewayRouter(_unexpected_handler)
    personal = RecordingAdapter("botA")
    work = RecordingAdapter("botB")
    router.register(personal)
    router.register(work)

    await router.send(OutboundMessage("telegram", "channel", "hello", installation="botA"))
    assert [message.text for message in personal.sent] == ["hello"]
    assert work.sent == []

    with pytest.raises(ValueError):
        await router.send(OutboundMessage("telegram", "channel", "hello"))


@pytest.mark.asyncio
async def test_router_preserves_legacy_single_adapter_calls() -> None:
    adapter = RecordingAdapter()  # no installation: the legacy single slot
    received: list[InboundMessage] = []

    async def handler(message: InboundMessage) -> OutboundMessage | None:
        received.append(message)
        return OutboundMessage(message.platform, message.channel_id, "reply")

    router = GatewayRouter(handler)
    router.register(adapter)

    assert router.get("telegram") is adapter
    assert await router.handle_raw("telegram", {"native": 1}) is not None
    assert len(received) == 1
    await router.send(OutboundMessage("telegram", "channel", "hello"))
    assert [message.text for message in adapter.sent] == ["reply", "hello"]


def test_telegram_normalize_rejects_missing_ids() -> None:
    adapter = TelegramAdapter()
    assert adapter.normalize({"update_id": 1, "message": {"text": "hi"}}) is None
    assert (
        adapter.normalize({"update_id": 1, "message": {"text": "hi", "chat": {"id": 42}}}) is None
    )
    assert adapter.normalize({"update_id": 1, "message": {"text": "hi", "from": {"id": 9}}}) is None
    inbound = adapter.normalize(
        {"update_id": 1, "message": {"text": "hi", "chat": {"id": 42}, "from": {"id": 9}}}
    )
    assert inbound is not None
    assert (inbound.sender_id, inbound.channel_id) == ("9", "42")


# ------------------------------------------------------------------ #
# HTTP ingress fixture: two Telegram bot credentials over one Butler
# ------------------------------------------------------------------ #


@pytest.fixture
def ingress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, GatewayStore, ThreadStore]]:
    """Fast HTTP client: no lifespan, for cases that never start the service."""
    app, store, threads = _ingress_app(tmp_path, monkeypatch)
    try:
        yield TestClient(app), store, threads
    finally:
        threads.close()
        store.close()


@pytest.fixture
def running_ingress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, GatewayStore, ThreadStore]]:
    """Lifespan-managed client: Butler starts and stops in one event loop."""
    app, store, threads = _ingress_app(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            yield client, store, threads
    finally:
        threads.close()
        store.close()


def _ingress_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[FastAPI, GatewayStore, ThreadStore]:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": "o1.p1", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        thread_store=threads,
        llm=None,
    )
    gateway = ButlerGateway(store, service, threads)
    app = create_app()
    app.state.butler = service
    app.state.butler_gateway = gateway
    app.state.butler_gateway_store = store
    app.state.channel_secret = SECRET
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
            (
                TOKEN_C,
                InstallationCredential(org="o2", provider="telegram", installation="botA"),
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
    for installation in ("botA", "botB"):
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


def test_two_bots_admit_the_same_sender_and_event_separately(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    home = _post(client, TOKEN_A, _payload())
    work = _post(client, TOKEN_B, _payload())
    assert home.status_code == 202, home.text
    assert work.status_code == 202, work.text
    home_ref, work_ref = home.json()["request_id"], work.json()["request_id"]
    assert home_ref != work_ref
    assert home.json()["thread_id"] != work.json()["thread_id"]

    home_record = store.get_request(home_ref)
    work_record = store.get_request(work_ref)
    assert home_record is not None and work_record is not None
    assert (home_record.installation_id, work_record.installation_id) == ("botA", "botB")
    assert home_record.owner_id == work_record.owner_id == "o1.p1"
    assert home_record.sender_id != work_record.sender_id
    assert home_record.thread_id != work_record.thread_id


def test_swapped_credentials_stay_inside_their_installation(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    created = _post(client, TOKEN_A, _payload())
    assert created.status_code == 202, created.text
    ref = created.json()["request_id"]

    # Bot B cannot read bot A's request: foreign and unknown look the same.
    foreign = client.get(
        f"/v1/channel/requests/{ref}", headers={"Authorization": f"Bearer {TOKEN_B}"}
    )
    assert foreign.status_code == 404
    own = client.get(f"/v1/channel/requests/{ref}", headers={"Authorization": f"Bearer {TOKEN_A}"})
    assert own.status_code == 200, own.text
    assert own.json()["request_id"] == ref

    # An owner bearer is not an installation credential.
    owner = client.get(
        f"/v1/channel/requests/{ref}", headers={"Authorization": f"Bearer {OWNER_TOKEN}"}
    )
    assert owner.status_code == 401

    # The same payload under bot B resolves bot B's own route, never bot A's.
    swapped = _post(client, TOKEN_B, _payload())
    assert swapped.status_code == 202, swapped.text
    assert swapped.json()["request_id"] != ref
    assert swapped.json()["thread_id"] != created.json()["thread_id"]
    swapped_record = store.get_request(swapped.json()["request_id"])
    assert swapped_record is not None and swapped_record.installation_id == "botB"


@pytest.mark.parametrize(
    "override",
    [
        {"owner": "o1.p2"},
        {"installation": "botB"},
        {"thread": "thread-other"},
        {"destination": "ch.deadbeef"},
        {"permissions": ("tasks:admin",)},
        {"callback": "https://evil.example"},
        {"style": "warm"},
        {"workspace": "team"},
        {"context": {"thread_id": "thread-other"}},
        {"raw": {"message": {}}},
    ],
    ids=[
        "owner",
        "installation",
        "thread",
        "destination",
        "permissions",
        "callback",
        "style",
        "workspace",
        "raw-context",
        "raw-payload",
    ],
)
def test_forged_override_fields_are_rejected(
    ingress: tuple[TestClient, GatewayStore, ThreadStore], override: dict[str, Any]
) -> None:
    client, store, _threads = ingress
    response = _post(client, TOKEN_A, _payload(**override))
    assert response.status_code == 422, response.text
    count = store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0]
    assert int(count) == 0


def test_revoked_route_is_denied_before_writes(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    created = _post(client, TOKEN_A, _payload(event_id="evt-before-revoke"))
    assert created.status_code == 202, created.text
    route = store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE thread_id = ?", (created.json()["thread_id"],)
    ).fetchone()
    assert revoke_route(store, route["route_key"]) is True

    denied = _post(client, TOKEN_A, _payload(event_id="evt-after-revoke"))
    assert denied.status_code == 403, denied.text
    count = store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0]
    assert int(count) == 1  # only the pre-revocation request exists


def test_unknown_bindings_are_denied_before_writes(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    # No route for this chat on bot A.
    assert _post(client, TOKEN_A, _payload(chat="99")).status_code == 403
    # No route for this topic on bot B.
    assert _post(client, TOKEN_B, _payload(topic="topic-9")).status_code == 403
    # Same installation name in another organization is a different route.
    assert _post(client, TOKEN_C, _payload()).status_code == 403
    count = store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0]
    assert int(count) == 0


def test_replay_is_stable_and_changed_content_conflicts(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress
    first = _post(client, TOKEN_A, _payload())
    second = _post(client, TOKEN_A, _payload())
    assert first.status_code == second.status_code == 202
    assert first.json()["request_id"] == second.json()["request_id"]
    assert (first.json()["replayed"], second.json()["replayed"]) == (False, True)

    events = store.events_since(first.json()["request_id"])
    assert [event.kind.value for event in events] == ["acknowledged"]  # exactly one

    # Same provider event, different text: a conflict, never a second job.
    changed = _post(client, TOKEN_A, _payload(text="Something else entirely"))
    assert changed.status_code == 409, changed.text
    assert store.get_request(first.json()["request_id"]) is not None
    count = store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0]
    assert int(count) == 1


def test_connector_topic_is_part_of_the_route_identity(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, _threads = ingress

    def update(topic: int | None) -> dict[str, Any]:
        message: dict[str, Any] = {
            "from": {"id": 42},
            "chat": {"id": 42, "type": "private"},
            "text": "hello",
        }
        if topic is not None:
            message["message_thread_id"] = topic
        return {"update_id": 7, "message": message}

    # The route is bound to the root topic: a forum topic from the verified
    # update is carried, and never widened to the root route.
    denied = _post(client, TOKEN_A, channel_request_payload(update(9)) or {})
    assert denied.status_code == 403, denied.text
    admitted = _post(client, TOKEN_A, channel_request_payload(update(None)) or {})
    assert admitted.status_code == 202, admitted.text
    inbox = store.connection.execute("SELECT event_key FROM channel_inbox").fetchone()
    assert inbox["event_key"] == "7"  # the Telegram update ID is the durable event key


def test_channel_intake_never_uses_the_local_self_binding_handler(
    ingress: tuple[TestClient, GatewayStore, ThreadStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, threads = ingress

    async def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the local self-binding handler must not run for a channel")

    monkeypatch.setattr(butler_server, "_admit_gateway_turn", forbidden)
    response = _post(client, TOKEN_A, _payload())
    assert response.status_code == 202, response.text
    # No local owner principal, binding or active thread was provisioned.
    assert store.resolve_principal("local", "o1.p1", "o1.p1") is None
    assert threads.get_active_thread("o1.p1") is None


def test_installation_credential_cannot_use_local_owner_api(
    running_ingress: tuple[TestClient, GatewayStore, ThreadStore],
) -> None:
    client, store, threads = running_ingress
    denied = client.post(
        "/v1/message", json={"message": "hello"}, headers={"Authorization": f"Bearer {TOKEN_A}"}
    )
    assert denied.status_code == 401

    # The legacy local owner path is unchanged: bearer-verified self-binding.
    owner = client.post(
        "/v1/message",
        json={"message": "hello there, status please"},
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
    )
    assert owner.status_code == 200, owner.text
    assert owner.json()["request_id"]
    assert store.resolve_principal("local", "o1.p1", "o1.p1") is not None
    assert threads.get_active_thread("o1.p1") is not None


# ------------------------------------------------------------------ #
# Credential configuration
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_channel_routes_are_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BUTLER_CHANNEL_TOKENS", raising=False)
    monkeypatch.delenv("BUTLER_CHANNEL_SECRET", raising=False)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/channel/requests",
            json=_payload(),
            headers={"Authorization": "Bearer unconfigured-token-0000000000"},
        )
    assert response.status_code == 503


def test_installation_registry_loads_and_rejects_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "channel-tokens.json"
    entry = {"token": TOKEN_A, "org": "o1", "provider": "telegram", "installation": "botA"}
    path.write_text(json.dumps([entry]), encoding="utf-8")
    registry = InstallationRegistry.load(path)
    assert registry.authenticate(f"Bearer {TOKEN_A}") == InstallationCredential(
        "o1", "telegram", "botA"
    )
    for bad in (None, "Bearer unknown-token-0000000000000000", f"Basic {TOKEN_A}"):
        with pytest.raises(InstallationAuthError):
            registry.authenticate(bad)

    # A second token for the same installation identity is ambiguous.
    path.write_text(json.dumps([entry, dict(entry, token=TOKEN_B)]), encoding="utf-8")
    with pytest.raises(ValueError):
        InstallationRegistry.load(path)

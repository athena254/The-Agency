"""Hermetic route tests for verified cross-channel thread bindings (MC-7)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import (
    MessageView,
    OwnerTaskRequest,
    OwnerTaskView,
    PilotError,
    PilotUsage,
    ThreadView,
)
from agency.prototype.channels_api import (
    ChannelBindingStore,
    _seal_cursor,
    channel_state,
    router,
)
from agency.prototype.workspaces_api import (
    COOKIE_NAME,
    WorkspaceStore,
    workspaces_error_handler,
)
from agency.prototype.workspaces_api import router as workspaces_router

OWNER_A_BEARER = "SYNTHETIC_OWNER_A_TOKEN_32_CHARACTERS"
OWNER_B_BEARER = "SYNTHETIC_OWNER_B_TOKEN_32_CHARACTERS"
CSRF = "synthetic-csrf-token-value"
ALICE_SECRET = "alice-long-secret-value"
CAROL_SECRET = "carol-long-secret-value"
DAVE_SECRET = "dave-long-secret-value"
ERIN_SECRET = "erin-long-secret-value"
TELEGRAM_REF = "telegram-private-chat-987654321-secret-ref"
BROWSER_REF_A = "browser-owner-a-session-alpha"

THREADS = "/api/pilot/channels/threads"


class FakePilot:
    """Store-free pilot double: durable receipts and no provider or network."""

    def __init__(self) -> None:
        self.threads: dict[str, ThreadView] = {}
        self.messages: dict[str, list[MessageView]] = {}
        self.receipts: dict[str, tuple[OwnerTaskView, str, str]] = {}

    def seed(self, thread_id: str, title: str, content: str) -> None:
        self.threads[thread_id] = ThreadView(
            id=thread_id,
            title=title,
            parent_thread_id=None,
            state="completed",
            created_at="2026-11-28T10:00:00+00:00",
            updated_at="2026-11-28T10:42:00+00:00",
        )
        self.messages[thread_id] = [
            MessageView(
                id=f"{thread_id}-m1",
                thread_id=thread_id,
                role="user",
                content=content,
                created_at="2026-11-28T10:41:00+00:00",
            )
        ]

    async def list_threads(self, principal: Any) -> list[ThreadView]:
        return list(self.threads.values())

    async def list_messages(self, principal: Any, thread_id: str) -> list[MessageView]:
        return list(self.messages.get(thread_id, []))

    async def submit(self, principal: Any, payload: OwnerTaskRequest) -> OwnerTaskView:
        existing = self.receipts.get(payload.request_id)
        if existing is not None:
            view, thread_id, message = existing
            if thread_id != payload.thread_id or message != payload.message:
                raise PilotError("conflict")
            return view.model_copy(update={"replayed": True})
        view = OwnerTaskView(
            request_id=payload.request_id,
            task_id=f"task-{payload.request_id}",
            thread_id=payload.thread_id,
            state="ADMITTED",
            replayed=False,
            cancel_requested=False,
            response=None,
            assessment=None,
            error_code=None,
            uncertain=False,
            usage=PilotUsage(model_attempts=0, tool_attempts=0),
            created_at="2026-11-28T10:42:00+00:00",
            updated_at="2026-11-28T10:42:00+00:00",
        )
        self.receipts[payload.request_id] = (view, payload.thread_id, payload.message)
        return view


class Harness:
    def __init__(self, app: FastAPI, store: ChannelBindingStore, pilot: FakePilot) -> None:
        self.app = app
        self.store = store
        self.workspaces: WorkspaceStore = app.state.workspaces_store
        self.pilot = pilot

    def client(self, *, bearer: str = OWNER_A_BEARER) -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://127.0.0.1")
        client.headers.update(
            {
                "Authorization": f"Bearer {bearer}",
                "X-Prototype-CSRF": CSRF,
                "Origin": "http://127.0.0.1",
            }
        )
        return client


@pytest.fixture
def harness() -> Harness:
    app = FastAPI()
    app.include_router(router)
    app.include_router(workspaces_router)
    app.add_exception_handler(PilotError, workspaces_error_handler)
    app.state.owner_authenticator = OwnerAuthenticator(
        owner_id="owner-a", subject_id="subject-a", bearer_secret=SecretStr(OWNER_A_BEARER)
    )
    app.state.csrf_token = CSRF
    app.state.pilot = FakePilot()
    app.state.channel_bindings_store = ChannelBindingStore()
    app.state.workspaces_store = WorkspaceStore()
    store = app.state.workspaces_store
    for human_id, secret, label in (
        ("alice", ALICE_SECRET, "Alice"),
        ("carol", CAROL_SECRET, "Carol"),
        ("dave", DAVE_SECRET, "Dave"),
        ("erin", ERIN_SECRET, "Erin"),
    ):
        store.add_human(human_id, secret, label)
    store.add_workspace("ws-alpha", "Alpha", "alice")
    store.add_workspace("ws-beta", "Beta", "carol")
    store.add_member("ws-alpha", "alice", "Administrator")
    store.add_member("ws-alpha", "dave", "Viewer")
    store.add_member("ws-beta", "carol", "Administrator")
    return Harness(app, app.state.channel_bindings_store, app.state.pilot)


@asynccontextmanager
async def signed_in(harness: Harness, human_id: str, secret: str) -> AsyncIterator[AsyncClient]:
    client = harness.client()
    try:
        response = await client.post(
            "/api/workspaces/session", json={"human_id": human_id, "secret": secret}
        )
        assert response.status_code == 200, response.text
        yield client
    finally:
        await client.aclose()


def seed_binding(
    harness: Harness,
    shared_id: str,
    thread_id: str,
    *,
    workspace_id: str = "ws-alpha",
    visibility: str = "private",
    human_id: str = "alice",
    with_resource: bool = True,
    telegram_ref: str = TELEGRAM_REF,
) -> None:
    pilot: FakePilot = harness.pilot
    pilot.seed(thread_id, f"Thread {thread_id}", "private transcript marker")
    telegram = harness.store.register_channel(
        "telegram", telegram_ref, owner_id="owner-a", workspace_id=workspace_id
    )
    browser = harness.store.register_channel(
        "browser",
        f"browser-owner-a-{workspace_id}",
        owner_id="owner-a",
        workspace_id=workspace_id,
    )
    if with_resource:
        harness.workspaces.add_resource(
            workspace_id,
            "thread",
            f"Thread {thread_id}",
            owner_human_id=human_id,
            visibility=visibility,
            payload={"pilot_id": thread_id},
        )
    harness.store.bind_thread(
        telegram.channel_id,
        shared_thread_id=shared_id,
        thread_id=thread_id,
        visibility=visibility,
        participant_names=("Alice",),
    )
    harness.store.bind_thread(
        browser.channel_id,
        shared_thread_id=shared_id,
        thread_id=thread_id,
        visibility=visibility,
        participant_names=("Alice",),
    )


async def test_browser_and_private_telegram_resume(harness: Harness) -> None:
    seed_binding(harness, "shared-resume", "thread-resume")
    async with harness.client() as client:
        directory = await client.get(THREADS)
        assert directory.status_code == 200, directory.text
        body = directory.json()
        assert body["count"] == 1 and body["next_cursor"] is None
        assert body["available"] is True and body["reason"] == "verified_channel_owner_mapping"
        row = body["threads"][0]
        assert row["shared_thread_id"] == "shared-resume"
        assert row["thread_id"] == row["id"] == "thread-resume"
        assert row["source_channel"] == "telegram"
        assert row["channels"] == ["browser", "telegram"]
        assert row["visibility"] == "private"
        assert row["participant_names"] == ["Alice"]
        assert row["verified_binding"] == "verified"
        assert all(
            channel["available"] and channel["verified"] for channel in body["channels"].values()
        )

        transcript = await client.get(f"{THREADS}/shared-resume/messages")
        assert transcript.status_code == 200, transcript.text
        transcript_body = transcript.json()
        assert transcript_body["shared_thread_id"] == "shared-resume"
        assert transcript_body["source_channel"] == "telegram"
        assert transcript_body["verified_binding"] == "verified"
        assert transcript_body["messages"][0]["content"] == "private transcript marker"
        assert transcript_body["next_cursor"] is None

        relayed = await client.post(
            f"{THREADS}/shared-resume/relay",
            json={"request_id": "relay-1", "message": "resume from browser"},
        )
        assert relayed.status_code == 202, relayed.text
        receipt = relayed.json()
        assert receipt["request"]["thread_id"] == "thread-resume"
        assert receipt["source_channel"] == "telegram"
        assert receipt["verified_binding"] == "verified"
        replay = await client.post(
            f"{THREADS}/shared-resume/relay",
            json={"request_id": "relay-1", "message": "resume from browser"},
        )
        assert replay.status_code == 200 and replay.json()["request"]["replayed"] is True


async def test_forged_sender_channel_and_foreign_owner_are_rejected(harness: Harness) -> None:
    seed_binding(harness, "shared-forged", "thread-forged")
    assert harness.store.resolve_channel("telegram", "forged-telegram-alice") is None
    async with harness.client() as client:
        forged = await client.post(
            f"{THREADS}/shared-forged/relay",
            json={
                "request_id": "forge-1",
                "message": "claim to be alice",
                "sender": "telegram:987654321",
                "channel": "telegram",
            },
        )
        assert forged.status_code == 422 and forged.json()["code"] == "invalid_request"
        assert "987654321" not in forged.text

        unbound = await client.post(
            f"{THREADS}/shared-missing/relay",
            json={"request_id": "forge-2", "message": "unbound"},
        )
        assert unbound.status_code == 404

        spoofed_read = await client.get(
            f"{THREADS}/shared-forged/messages",
            params={
                "sender": "telegram:987654321",
                "channel": "browser",
                "workspace_id": "ws-beta",
            },
        )
        assert spoofed_read.status_code == 200
        assert "987654321" not in spoofed_read.text
        assert spoofed_read.json()["source_channel"] == "telegram"

    original = harness.app.state.owner_authenticator
    harness.app.state.owner_authenticator = OwnerAuthenticator(
        owner_id="owner-b", subject_id="subject-b", bearer_secret=SecretStr(OWNER_B_BEARER)
    )
    try:
        async with harness.client(bearer=OWNER_B_BEARER) as other_owner:
            denied = await other_owner.post(
                f"{THREADS}/shared-forged/relay",
                json={"request_id": "forge-3", "message": "wrong owner"},
            )
            assert denied.status_code == 404
            assert (await other_owner.get(f"{THREADS}/shared-forged/messages")).status_code == 404
            assert (await other_owner.get(THREADS)).json()["threads"] == []
    finally:
        harness.app.state.owner_authenticator = original


async def test_revoked_binding_hides_transcript_without_a_cache(harness: Harness) -> None:
    seed_binding(harness, "shared-revoked", "thread-revoked")
    seed_binding(
        harness,
        "shared-channel-revoked",
        "thread-channel-revoked",
        telegram_ref="telegram-other-private-chat",
    )
    async with harness.client() as client:
        assert (await client.get(f"{THREADS}/shared-revoked/messages")).status_code == 200
        assert harness.store.revoke_thread("shared-revoked") is True
        assert (await client.get(f"{THREADS}/shared-revoked/messages")).status_code == 404
        assert (
            await client.post(
                f"{THREADS}/shared-revoked/relay",
                json={"request_id": "after-revoke", "message": "must not relay"},
            )
        ).status_code == 404
        assert [
            row["shared_thread_id"] for row in (await client.get(THREADS)).json()["threads"]
        ] == ["shared-channel-revoked"]

        identity = harness.store.resolve_channel("telegram", "telegram-other-private-chat")
        assert identity is not None
        assert harness.store.revoke_channel(identity.channel_id) is True
        assert harness.store.resolve_channel("telegram", "telegram-other-private-chat") is None
        assert harness.store.revoke_channel(identity.channel_id) is False
        state = channel_state(harness.app)
        assert state["channels"]["telegram"]["available"] is False
        assert state["channels"]["telegram"]["reason"] == "no_verified_channel_thread_binding"
        remaining = (await client.get(THREADS)).json()
        assert remaining["threads"][0]["channels"] == ["browser"]
        assert (await client.get(f"{THREADS}/shared-channel-revoked/messages")).status_code == 200


async def test_cross_workspace_and_thread_denial_in_lists_and_deep_links(harness: Harness) -> None:
    seed_binding(harness, "shared-alpha", "thread-alpha", visibility="workspace")
    seed_binding(
        harness,
        "shared-beta",
        "thread-beta",
        workspace_id="ws-beta",
        visibility="workspace",
        human_id="carol",
        telegram_ref="telegram-beta-private-chat",
    )
    async with (
        signed_in(harness, "alice", ALICE_SECRET) as alice,
        signed_in(harness, "carol", CAROL_SECRET) as carol,
        signed_in(harness, "dave", DAVE_SECRET) as dave,
        signed_in(harness, "erin", ERIN_SECRET) as outsider,
    ):
        alice_body = (await alice.get(THREADS)).json()
        assert [row["shared_thread_id"] for row in alice_body["threads"]] == ["shared-alpha"]
        assert alice_body["count"] == 1
        carol_body = (await carol.get(THREADS)).json()
        assert [row["shared_thread_id"] for row in carol_body["threads"]] == ["shared-beta"]
        assert [row["shared_thread_id"] for row in (await dave.get(THREADS)).json()["threads"]] == [
            "shared-alpha"
        ]
        outsider_body = (await outsider.get(THREADS)).json()
        assert outsider_body["threads"] == [] and outsider_body["count"] == 0

        assert (
            await dave.post(
                f"{THREADS}/shared-alpha/relay",
                json={"request_id": "viewer-relay", "message": "viewer cannot write"},
            )
        ).status_code == 403
        assert (await alice.get(f"{THREADS}/shared-beta/messages")).status_code == 404
        assert (await carol.get(f"{THREADS}/shared-alpha/messages")).status_code == 404
        assert (await outsider.get(f"{THREADS}/shared-alpha/messages")).status_code == 404
        assert (
            await alice.post(
                f"{THREADS}/shared-beta/relay",
                json={"request_id": "cross-ws", "message": "denied"},
            )
        ).status_code == 404

        wrong_cursor = _seal_cursor(harness.store, "owner-a", "alice", "shared-beta")
        rejected = await carol.get(THREADS, params={"cursor": wrong_cursor})
        assert rejected.status_code == 422 and rejected.json()["code"] == "invalid_request"
        assert "shared-alpha" not in (await carol.get(THREADS)).text


async def test_stable_ids_and_request_replay(harness: Harness) -> None:
    first = harness.store.register_channel(
        "browser", BROWSER_REF_A, owner_id="owner-a", workspace_id="ws-alpha"
    )
    repeated = harness.store.register_channel(
        "browser", BROWSER_REF_A, owner_id="owner-a", workspace_id="ws-alpha"
    )
    assert repeated.channel_id == first.channel_id
    with pytest.raises(PilotError) as conflict:
        harness.store.register_channel(
            "browser", BROWSER_REF_A, owner_id="owner-b", workspace_id="ws-beta"
        )
    assert conflict.value.code == "conflict"

    harness.pilot.seed("thread-stable", "Stable", "stable marker")
    harness.workspaces.add_resource(
        "ws-alpha",
        "thread",
        "Stable",
        owner_human_id="alice",
        payload={"pilot_id": "thread-stable"},
    )
    binding = harness.store.bind_thread(
        first.channel_id,
        shared_thread_id="shared-stable",
        thread_id="thread-stable",
        visibility="private",
    )
    assert (
        harness.store.bind_thread(
            first.channel_id,
            shared_thread_id="shared-stable",
            thread_id="thread-stable",
            visibility="private",
        )
        == binding
    )
    with pytest.raises(PilotError) as changed:
        harness.store.bind_thread(
            first.channel_id,
            shared_thread_id="shared-stable",
            thread_id="thread-other",
            visibility="private",
        )
    assert changed.value.code == "conflict"

    async with harness.client() as client:
        one = await client.post(
            f"{THREADS}/shared-stable/relay",
            json={"request_id": "stable-request", "message": "same body"},
        )
        two = await client.post(
            f"{THREADS}/shared-stable/relay",
            json={"request_id": "stable-request", "message": "same body"},
        )
        assert one.status_code == 202 and two.status_code == 200
        assert one.json()["request"]["task_id"] == two.json()["request"]["task_id"]
        changed_body = await client.post(
            f"{THREADS}/shared-stable/relay",
            json={"request_id": "stable-request", "message": "different body"},
        )
        assert changed_body.status_code == 409


async def test_unverified_channels_are_unavailable_and_never_merged(harness: Harness) -> None:
    harness.pilot.seed("thread-unbound", "Unbound", "must not leak")
    state = channel_state(harness.app)
    assert state["available"] is False
    assert state["verified_bindings"] == []
    assert state["reason"] == "no_verified_channel_owner_mapping"
    assert all(
        channel["available"] is False and channel["reason"] == "no_verified_channel_owner_mapping"
        for channel in state["channels"].values()
    )
    async with harness.client() as client:
        empty = (await client.get(THREADS)).json()
        assert empty["threads"] == [] and empty["count"] == 0 and empty["available"] is False

    harness.store.register_channel(
        "browser", BROWSER_REF_A, owner_id="owner-a", workspace_id="ws-alpha"
    )
    mapped = channel_state(harness.app)
    assert mapped["available"] is False
    assert mapped["channels"]["browser"]["reason"] == "no_verified_channel_thread_binding"

    identity = harness.store.resolve_channel("browser", BROWSER_REF_A)
    assert identity is not None
    harness.store.bind_thread(
        identity.channel_id,
        shared_thread_id="shared-unbound",
        thread_id="thread-unbound",
        visibility="private",
    )
    async with signed_in(harness, "alice", ALICE_SECRET) as alice:
        hidden = (await alice.get(THREADS)).json()
        assert hidden["threads"] == [] and hidden["count"] == 0
        assert (await alice.get(f"{THREADS}/shared-unbound/messages")).status_code == 404


async def test_no_secrets_in_responses_or_store_repr(harness: Harness) -> None:
    seed_binding(harness, "shared-secret", "thread-secret")
    async with signed_in(harness, "alice", ALICE_SECRET) as alice:
        texts = [
            (await alice.get(THREADS)).text,
            (await alice.get(f"{THREADS}/shared-secret/messages")).text,
            (
                await alice.post(
                    f"{THREADS}/shared-secret/relay",
                    json={"request_id": "secret-relay", "message": "safe text"},
                )
            ).text,
        ]
        session_token = str(alice.cookies[COOKIE_NAME])
    secrets_to_hide = (
        OWNER_A_BEARER,
        CSRF,
        ALICE_SECRET,
        TELEGRAM_REF,
        session_token,
    )
    for text in texts:
        for secret in secrets_to_hide:
            assert secret not in text
    assert TELEGRAM_REF not in repr(harness.store)
    assert TELEGRAM_REF not in str(harness.store.__dict__)
    assert ALICE_SECRET not in str(harness.workspaces.__dict__)
    identity = harness.store.resolve_channel("telegram", TELEGRAM_REF)
    assert identity is not None and identity.account_fingerprint != TELEGRAM_REF


def test_channel_state_is_additive_without_replacing_capabilities(harness: Harness) -> None:
    state = channel_state(harness.app)
    assert set(state) == {"available", "channels", "verified_bindings", "reason", "message", "fix"}
    assert state["message"] and "_" not in state["message"]
    assert state["reason"] not in state["message"]
    assert (state["fix"] is None) is state["available"]
    assert set(state["channels"]) == {"browser", "telegram"}
    for channel in state["channels"].values():
        assert set(channel) == {"channel", "available", "verified", "reason", "message", "fix"}
        assert channel["message"] and "_" not in channel["message"]
        assert (channel["fix"] is None) is channel["available"]
    capabilities: dict[str, Any] = {
        "direct_chat": True,
        "group_chat": True,
        "subsystems": {
            "channels": {"available": False, "reason": "no_verified_channel_owner_mapping"}
        },
    }
    channels = channel_state(harness.app)
    capabilities.update(channels)
    capabilities["subsystems"]["channels"] = {
        "available": channels["available"],
        "reason": channels["reason"],
        "message": channels["message"],
        "fix": channels["fix"],
    }
    assert capabilities["direct_chat"] is True and capabilities["group_chat"] is True
    entry = capabilities["subsystems"]["channels"]
    assert entry["reason"] == "no_verified_channel_owner_mapping"
    assert "channel" in entry["message"].lower() and "_" not in entry["message"]
    assert entry["fix"]

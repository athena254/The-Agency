"""Discord interactions: Ed25519-signed webhook, installation-scoped identity.

The 11 contract: the dedicated provider app (never the Butler app) verifies
Discord's Ed25519 signature over the timestamp and raw body before answering
even a PING, matches the payload's application against one installation, and
resolves guild-or-DM, channel and invoking user through the operator-bound
route. The interaction ID is the provider event identity, so a replay
converges on one request. Every command reply is ephemeral, mention-suppressed
and paged; the one-time interaction token is never stored, so a result that
finishes after its 15-minute lifetime is read through a fresh status
interaction. The webhook only persists - a slow worker never delays the ack.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from agency.butler.service import ButlerTurn
from agency.butler.threads import ThreadStore
from agency.gateway.channel_jobs import ChannelJobConsumer
from agency.gateway.contract import EventKind, GatewayStore
from agency.gateway.discord import (
    DiscordInstallation,
    DiscordInstallations,
    DiscordInteraction,
    DiscordInteractions,
    DiscordPayloadError,
    DiscordVerificationError,
    paginate_content,
    parse_interaction,
    verify_discord_request,
)
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
)
from agency.gateway.provider_http import create_provider_app
from agency.kernel.tasks import TaskManager

SECRET = b"fixture-channel-secret"
KEY_A = Ed25519PrivateKey.generate()
KEY_B = Ed25519PrivateKey.generate()
PUBLIC_A = KEY_A.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
PUBLIC_B = KEY_B.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

INSTALLATION_A = "discordA"
INSTALLATION_B = "discordB"
APP_A = "100000000000000001"
APP_B = "100000000000000002"
GUILD = "900000000000000001"
CHANNEL_A = "900000000000000010"
CHANNEL_B = "900000000000000011"
CHANNEL_C = "900000000000000012"
DM_CHANNEL = "900000000000000020"
USER_A = "200000000000000001"
USER_B = "200000000000000002"
USER_C = "200000000000000003"
OWNER_A = "o1.p1"
OWNER_B = "o1.p2"
INTERACTION_TOKEN = "CANARY-INTERACTION-TOKEN-NEVER-STORED"
TIMESTAMP = 1_700_000_000


@dataclass(frozen=True)
class _Env:
    store: GatewayStore
    threads: ThreadStore
    discord: DiscordInteractions
    app: FastAPI
    provider: TestClient
    guild_thread_a: str
    dm_thread_a: str
    guild_thread_b: str
    guild_thread_c: str


@pytest.fixture
def env(tmp_path: Path) -> Iterator[_Env]:
    """Two Discord applications, four routed contexts, one real SQLite ledger."""
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    try:
        private_a = threads.create_workspace(OWNER_A, "Private")
        guild_thread_a = threads.create_thread(OWNER_A, private_a.id, "Guild A").id
        dm_thread_a = threads.create_thread(OWNER_A, private_a.id, "DM A").id
        private_b = threads.create_workspace(OWNER_B, "Private")
        guild_thread_b = threads.create_thread(OWNER_B, private_b.id, "Guild B").id
        guild_thread_c = threads.create_thread(OWNER_A, private_a.id, "Guild C").id
        for owner, thread in (
            (OWNER_A, guild_thread_a),
            (OWNER_A, dm_thread_a),
            (OWNER_B, guild_thread_b),
            (OWNER_A, guild_thread_c),
        ):
            register_workspace_thread(
                store, org="o1", workspace="private", owner_id=owner, thread_id=thread
            )
        for installation, account, owner in (
            (INSTALLATION_A, USER_A, OWNER_A),
            (INSTALLATION_A, USER_B, OWNER_B),
            (INSTALLATION_B, USER_C, OWNER_A),
        ):
            store.bind_account(
                owner,
                "discord",
                account_key(SECRET, "o1", "discord", installation, account),
                installation,
            )
            approve_account(
                store,
                SECRET,
                org="o1",
                provider="discord",
                installation=installation,
                account=account,
                owner_id=owner,
                approved_by="operator",
            )
        config = ChannelConfigSpec.model_validate(
            {
                "profiles": (
                    {
                        "id": "home",
                        "tone": "playful",
                        "purpose": "Creative",
                        "workspace": "private",
                        "agents": ("research",),
                    },
                ),
                "routes": (
                    {
                        "org": "o1",
                        "provider": "discord",
                        "installation": INSTALLATION_A,
                        "account": USER_A,
                        "chat": CHANNEL_A,
                        "topic": GUILD,
                        "profile": "home",
                        "owner": OWNER_A,
                        "thread": guild_thread_a,
                    },
                    {
                        "org": "o1",
                        "provider": "discord",
                        "installation": INSTALLATION_A,
                        "account": USER_A,
                        "chat": DM_CHANNEL,
                        "topic": "dm",
                        "profile": "home",
                        "owner": OWNER_A,
                        "thread": dm_thread_a,
                    },
                    {
                        "org": "o1",
                        "provider": "discord",
                        "installation": INSTALLATION_A,
                        "account": USER_B,
                        "chat": CHANNEL_B,
                        "topic": GUILD,
                        "profile": "home",
                        "owner": OWNER_B,
                        "thread": guild_thread_b,
                    },
                    {
                        "org": "o1",
                        "provider": "discord",
                        "installation": INSTALLATION_B,
                        "account": USER_C,
                        "chat": CHANNEL_C,
                        "topic": GUILD,
                        "profile": "home",
                        "owner": OWNER_A,
                        "thread": guild_thread_c,
                    },
                ),
            }
        )
        apply_channel_config(store, config, secret=SECRET, apply=True)
        installations = DiscordInstallations(
            [
                DiscordInstallation(
                    org="o1",
                    installation=INSTALLATION_A,
                    application_id=APP_A,
                    public_key=PUBLIC_A,
                ),
                DiscordInstallation(
                    org="o1",
                    installation=INSTALLATION_B,
                    application_id=APP_B,
                    public_key=PUBLIC_B,
                ),
            ]
        )
        discord = DiscordInteractions(store, secret=SECRET, installations=installations)
        # Generous handling timeout: these tests pin usage errors, not the 2.5s
        # production backstop; under host load the default preempted the handler
        # and turned a private usage reply into a 504.
        app = create_provider_app(discord=discord, handling_timeout_s=60.0)
        yield _Env(
            store=store,
            threads=threads,
            discord=discord,
            app=app,
            provider=TestClient(app),
            guild_thread_a=guild_thread_a,
            dm_thread_a=dm_thread_a,
            guild_thread_b=guild_thread_b,
            guild_thread_c=guild_thread_c,
        )
    finally:
        threads.close()
        store.close()


# --------------------------------------------------------------------------- #
# Signed fixtures
# --------------------------------------------------------------------------- #


def _body(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode()


def _signed(key: Ed25519PrivateKey, body: bytes, timestamp: int = TIMESTAMP) -> dict[str, str]:
    stamp = str(timestamp)
    return {
        "X-Signature-Timestamp": stamp,
        "X-Signature-Ed25519": key.sign(stamp.encode() + body).hex(),
    }


def _guild_interaction(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "800000000000000001",
        "application_id": APP_A,
        "type": 2,
        "guild_id": GUILD,
        "channel_id": CHANNEL_A,
        "member": {"user": {"id": USER_A}},
        "token": INTERACTION_TOKEN,
        "data": {
            "name": "ask",
            "options": [{"name": "text", "type": 3, "value": "summarize the findings"}],
        },
    }
    for key, value in overrides.items():
        if value is None:
            payload.pop(key, None)
        else:
            payload[key] = value
    return payload


def _dm_interaction(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "guild_id": None,
        "member": None,
        "user": {"id": USER_A},
        "channel_id": DM_CHANNEL,
    }
    base.update(overrides)
    return _guild_interaction(**base)


def _ping() -> dict[str, Any]:
    return {"id": "800000000000000099", "application_id": APP_A, "type": 1}


def _post(
    env: _Env,
    payload: dict[str, Any] | None = None,
    *,
    body: bytes | None = None,
    key: Ed25519PrivateKey | None = None,
    installation: str = INSTALLATION_A,
    timestamp: int = TIMESTAMP,
    headers: dict[str, str] | None = None,
) -> Any:
    raw = body if body is not None else _body(payload or {})
    signed = _signed(key or KEY_A, raw, timestamp)
    return env.provider.post(
        f"/hooks/discord/{installation}",
        content=raw,
        headers=signed if headers is None else headers,
    )


def _reply(response: Any) -> dict[str, Any]:
    """Assert one private type-4 answer and return its data."""
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["type"] == 4
    data: dict[str, Any] = body["data"]
    assert data["flags"] == 64
    assert data["allowed_mentions"] == {"parse": []}
    return data


def _request_count(store: GatewayStore) -> int:
    return int(store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0])


def _only_request(store: GatewayStore) -> Any:
    rows = store.connection.execute("SELECT * FROM gateway_requests").fetchall()
    assert len(rows) == 1
    return rows[0]


def _status_command(reference: str, *, page: int | None = None) -> dict[str, Any]:
    options: list[dict[str, Any]] = [{"name": "reference", "type": 3, "value": reference}]
    if page is not None:
        options.append({"name": "page", "type": 4, "value": page})
    return {"name": "status", "options": options}


# --------------------------------------------------------------------------- #
# Signature verification
# --------------------------------------------------------------------------- #


def test_signed_ping_is_answered(env: _Env) -> None:
    response = _post(env, _ping())
    assert response.status_code == 200
    assert response.json() == {"type": 1}


def test_ping_with_an_invalid_signature_is_rejected(env: _Env) -> None:
    response = _post(env, _ping(), key=KEY_B)
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_changed_bytes_after_signing_are_rejected(env: _Env) -> None:
    body = _body(_guild_interaction())
    headers = _signed(KEY_A, body)
    tampered = body.replace(b"summarize", b"exfiltrate")
    assert tampered != body
    response = env.provider.post(
        f"/hooks/discord/{INSTALLATION_A}", content=tampered, headers=headers
    )
    assert response.status_code == 401
    assert _request_count(env.store) == 0


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Signature-Timestamp": str(TIMESTAMP)},
        {"X-Signature-Ed25519": "ab" * 64},
        {"X-Signature-Timestamp": "not-a-number", "X-Signature-Ed25519": "ab" * 64},
        {"X-Signature-Timestamp": str(TIMESTAMP), "X-Signature-Ed25519": "not-hex"},
        {"X-Signature-Timestamp": str(TIMESTAMP), "X-Signature-Ed25519": "abcd"},
    ],
    ids=["none", "timestamp-only", "signature-only", "bad-timestamp", "bad-hex", "short"],
)
def test_missing_or_malformed_signature_is_rejected(env: _Env, headers: dict[str, str]) -> None:
    response = _post(env, _guild_interaction(), headers=headers)
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_unknown_installation_path_is_not_an_oracle(env: _Env) -> None:
    response = _post(env, _guild_interaction(), installation="unknown")
    assert response.status_code == 404
    assert _request_count(env.store) == 0


def test_signature_from_another_installation_is_rejected(env: _Env) -> None:
    response = _post(env, _guild_interaction(), key=KEY_B, installation=INSTALLATION_A)
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_payload_application_must_match_the_installation(env: _Env) -> None:
    # Correctly signed by A's key, but the payload claims another application.
    response = _post(env, _guild_interaction(application_id=APP_B))
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_verification_units_reject_wrong_key_and_tampering() -> None:
    body = _body(_ping())
    stamp = str(TIMESTAMP)
    signature = KEY_A.sign(stamp.encode() + body).hex()
    verify_discord_request(public_key=PUBLIC_A, timestamp=stamp, signature=signature, raw_body=body)
    for kwargs in (
        {"public_key": PUBLIC_B, "timestamp": stamp, "signature": signature, "raw_body": body},
        {
            "public_key": PUBLIC_A,
            "timestamp": stamp,
            "signature": signature,
            "raw_body": body + b" ",
        },
        {"public_key": PUBLIC_A, "timestamp": None, "signature": signature, "raw_body": body},
        {"public_key": PUBLIC_A, "timestamp": stamp, "signature": None, "raw_body": body},
        {"public_key": PUBLIC_A, "timestamp": "1e9", "signature": signature, "raw_body": body},
        {"public_key": b"short", "timestamp": stamp, "signature": signature, "raw_body": body},
    ):
        with pytest.raises(DiscordVerificationError):
            verify_discord_request(**kwargs)


# ---------------------------------------------------------------------------
# Admission
# --------------------------------------------------------------------------- #


def test_valid_ask_is_admitted_durably(env: _Env) -> None:
    response = _post(env, _guild_interaction())
    data = _reply(response)
    assert "Accepted as" in data["content"]

    record = _only_request(env.store)
    assert record["platform"] == "discord"
    assert record["installation_id"] == INSTALLATION_A
    assert record["owner_id"] == OWNER_A
    assert record["thread_id"] == env.guild_thread_a
    assert record["state"] == "admitted"
    inbox = env.store.connection.execute("SELECT * FROM channel_inbox").fetchone()
    assert inbox["task_text"] == "summarize the findings"
    events = env.store.events_since(record["request_id"])
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED]

    # The one-time interaction token is a capability: it is never persisted.
    assert INTERACTION_TOKEN.encode() not in Path(env.store.db_path).read_bytes()


def test_replayed_interaction_is_one_request(env: _Env) -> None:
    first = _post(env, _guild_interaction())
    second = _post(env, _guild_interaction())
    assert first.status_code == second.status_code == 200
    assert "Accepted as" in _reply(first)["content"]
    assert "Already accepted as" in _reply(second)["content"]
    assert _request_count(env.store) == 1
    request_id = _only_request(env.store)["request_id"]
    events = env.store.events_since(request_id)
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED]


def test_changed_text_under_the_same_interaction_conflicts(env: _Env) -> None:
    _post(env, _guild_interaction())
    response = _post(
        env,
        _guild_interaction(
            data={
                "name": "ask",
                "options": [{"name": "text", "type": 3, "value": "something else entirely"}],
            }
        ),
    )
    assert "different text" in _reply(response)["content"]
    record = _only_request(env.store)
    inbox = env.store.connection.execute(
        "SELECT task_text FROM channel_inbox WHERE request_id = ?", (record["request_id"],)
    ).fetchone()
    assert inbox["task_text"] == "summarize the findings"


# --------------------------------------------------------------------------- #
# Context binding
# --------------------------------------------------------------------------- #


def test_guild_and_dm_are_separate_contexts(env: _Env) -> None:
    _post(env, _guild_interaction(id="800000000000000010"))
    _post(env, _dm_interaction(id="800000000000000011"))
    rows = env.store.connection.execute(
        "SELECT thread_id FROM gateway_requests ORDER BY thread_id"
    ).fetchall()
    assert {row["thread_id"] for row in rows} == {env.guild_thread_a, env.dm_thread_a}

    # The same channel under the other context is not authorized: the topic
    # (guild ID versus DM) is part of the verified binding, not decoration.
    wrong_dm = _post(env, _dm_interaction(id="800000000000000012", channel_id=CHANNEL_A))
    assert "not authorized" in _reply(wrong_dm)["content"]
    wrong_guild = _post(env, _guild_interaction(id="800000000000000013", channel_id=DM_CHANNEL))
    assert "not authorized" in _reply(wrong_guild)["content"]
    assert _request_count(env.store) == 2


def test_two_users_get_separate_route_scoped_requests(env: _Env) -> None:
    _post(env, _guild_interaction(id="800000000000000020"))
    _post(
        env,
        _guild_interaction(
            id="800000000000000021", member={"user": {"id": USER_B}}, channel_id=CHANNEL_B
        ),
    )
    rows = env.store.connection.execute(
        "SELECT owner_id, thread_id, request_id FROM gateway_requests ORDER BY owner_id"
    ).fetchall()
    assert len(rows) == 2
    assert {row["owner_id"] for row in rows} == {OWNER_A, OWNER_B}
    assert {row["thread_id"] for row in rows} == {env.guild_thread_a, env.guild_thread_b}
    assert rows[0]["request_id"] != rows[1]["request_id"]


def test_unrouted_context_is_denied_privately(env: _Env) -> None:
    response = _post(
        env,
        _guild_interaction(
            id="800000000000000030",
            member={"user": {"id": "200000000000000099"}},
            channel_id="900000000000000099",
        ),
    )
    assert "not authorized" in _reply(response)["content"]
    assert _request_count(env.store) == 0


# --------------------------------------------------------------------------- #
# Status and cancel
# --------------------------------------------------------------------------- #


def test_status_returns_the_private_result_in_a_fresh_interaction(env: _Env) -> None:
    _post(env, _guild_interaction(id="800000000000000040"))
    request_id = _only_request(env.store)["request_id"]
    env.store.append_event(
        request_id, kind=EventKind.RESULT, text="The private answer.", published=True
    )

    response = _post(
        env,
        _guild_interaction(id="800000000000000041", data=_status_command(request_id)),
    )
    content = _reply(response)["content"]
    assert "State: admitted" in content
    assert "The private answer." in content
    # A status command is a read: no second request and no public delivery job.
    assert _request_count(env.store) == 1
    events = env.store.events_since(request_id)
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED, EventKind.RESULT]


def test_status_after_the_interaction_token_lifetime(env: _Env) -> None:
    _post(env, _guild_interaction(id="800000000000000050"))
    request_id = _only_request(env.store)["request_id"]
    env.store.append_event(
        request_id, kind=EventKind.RESULT, text="Late private answer.", published=True
    )

    # 15 minutes and 1 second later the original token would be dead; a fresh
    # status interaction reads the durable store instead of the token.
    response = _post(
        env,
        _guild_interaction(id="800000000000000051", data=_status_command(request_id)),
        timestamp=TIMESTAMP + 15 * 60 + 1,
    )
    assert "Late private answer." in _reply(response)["content"]
    assert INTERACTION_TOKEN.encode() not in Path(env.store.db_path).read_bytes()


def test_another_members_reference_is_never_readable(env: _Env) -> None:
    _post(
        env,
        _guild_interaction(
            id="800000000000000060", member={"user": {"id": USER_B}}, channel_id=CHANNEL_B
        ),
    )
    request_id = _only_request(env.store)["request_id"]
    env.store.append_event(request_id, kind=EventKind.RESULT, text="CANARY-ONLY-B", published=True)

    other = _post(
        env, _guild_interaction(id="800000000000000061", data=_status_command(request_id))
    )
    content = _reply(other)["content"]
    assert content == "Unknown reference."
    assert "CANARY-ONLY-B" not in content

    cancelled = _post(
        env,
        _guild_interaction(
            id="800000000000000062",
            data={"name": "cancel", "options": [{"name": "reference", "value": request_id}]},
        ),
    )
    assert _reply(cancelled)["content"] == "Unknown reference."
    record = env.store.get_request(request_id)
    assert record is not None and record.cancel_requested is False

    # Another installation cannot read it either, even for the same owner.
    foreign = _post(
        env,
        _guild_interaction(
            id="800000000000000063",
            application_id=APP_B,
            channel_id=CHANNEL_C,
            member={"user": {"id": USER_C}},
            data=_status_command(request_id),
        ),
        key=KEY_B,
        installation=INSTALLATION_B,
    )
    assert _reply(foreign)["content"] == "Unknown reference."


def test_cancel_records_durable_intent_once(env: _Env) -> None:
    _post(env, _guild_interaction(id="800000000000000070"))
    request_id = _only_request(env.store)["request_id"]
    command = {
        "name": "cancel",
        "options": [{"name": "reference", "value": request_id}],
    }

    first = _post(env, _guild_interaction(id="800000000000000071", data=command))
    assert _reply(first)["content"] == "Cancellation requested."
    record = env.store.get_request(request_id)
    assert record is not None and record.cancel_requested is True
    progress = [
        event
        for event in env.store.events_since(request_id)
        if event.text == "Cancellation requested."
    ]
    assert len(progress) == 1

    second = _post(env, _guild_interaction(id="800000000000000072", data=command))
    assert _reply(second)["content"] == "Cancellation already requested."
    progress = [
        event
        for event in env.store.events_since(request_id)
        if event.text == "Cancellation requested."
    ]
    assert len(progress) == 1


def test_long_status_is_paged_privately(env: _Env) -> None:
    _post(env, _guild_interaction(id="800000000000000080"))
    request_id = _only_request(env.store)["request_id"]
    env.store.append_event(request_id, kind=EventKind.RESULT, text="R" * 2000, published=True)
    for index in range(8):
        env.store.append_event(
            request_id, kind=EventKind.BLOCKED, text=f"failure-{index} " + "F" * 200
        )

    first = _reply(
        _post(env, _guild_interaction(id="800000000000000081", data=_status_command(request_id)))
    )
    assert first["content"].startswith("Page 1/")
    assert len(first["content"]) <= 2000
    assert "Use the page option" in first["content"]
    second = _reply(
        _post(
            env,
            _guild_interaction(id="800000000000000082", data=_status_command(request_id, page=2)),
        )
    )
    assert second["content"].startswith("Page 2/")
    assert len(second["content"]) <= 2000


def test_pagination_prefers_line_boundaries() -> None:
    text = "\n".join(f"line {index} " + "x" * 40 for index in range(30))
    pages = paginate_content(text, limit=200)
    assert len(pages) > 1
    assert all(0 < len(page) <= 200 for page in pages)
    assert " ".join(pages).split() == text.split()
    assert paginate_content("") == ("",)


# --------------------------------------------------------------------------- #
# Command and payload validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "data",
    [
        {"name": "dance"},
        {"name": "ask"},
        {"name": "ask", "options": [{"name": "text", "value": "  "}]},
        {
            "name": "ask",
            "options": [{"name": "text", "value": "hi"}, {"name": "extra", "value": 1}],
        },
        {"name": "ask", "options": [{"name": "text", "value": "x" * 4001}]},
        {"name": "status"},
        {"name": "status", "options": [{"name": "reference", "value": "bad$ref"}]},
        {
            "name": "status",
            "options": [
                {"name": "reference", "value": "ch.abc"},
                {"name": "page", "value": 0},
            ],
        },
        {
            "name": "status",
            "options": [
                {"name": "reference", "value": "ch.abc"},
                {"name": "page", "value": "two"},
            ],
        },
        {
            "name": "cancel",
            "options": [{"name": "reference", "value": "ch.abc"}, {"name": "x", "value": 1}],
        },
    ],
    ids=[
        "unknown-command",
        "ask-no-text",
        "ask-blank",
        "ask-extra",
        "ask-too-long",
        "status-no-reference",
        "status-bad-reference",
        "status-page-zero",
        "status-page-text",
        "cancel-extra",
    ],
)
def test_usage_errors_are_private_and_create_nothing(env: _Env, data: dict[str, Any]) -> None:
    response = _post(env, _guild_interaction(id="800000000000000090", data=data))
    content = _reply(response)["content"]
    assert content.startswith("Usage:")
    assert _request_count(env.store) == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"member": None},
        {"channel_id": None},
        {"application_id": None},
        {"data": None},
        {"type": 3},
        {"data": {"name": "ask", "options": "nope"}},
        {"data": {"name": "ask", "options": [{"name": "text", "value": {"x": 1}}]}},
        {
            "data": {
                "name": "ask",
                "options": [
                    {"name": "text", "value": "a"},
                    {"name": "text", "value": "b"},
                ],
            }
        },
    ],
    ids=[
        "no-member",
        "no-channel",
        "no-application",
        "no-data",
        "unsupported-type",
        "options-not-list",
        "option-not-scalar",
        "duplicate-option",
    ],
)
def test_malformed_interactions_are_rejected(env: _Env, overrides: dict[str, Any]) -> None:
    response = _post(env, _guild_interaction(id="800000000000000095", **overrides))
    assert response.status_code == 400
    assert _request_count(env.store) == 0


def test_non_json_body_is_rejected_after_verification(env: _Env) -> None:
    response = _post(env, body=b"not json")
    assert response.status_code == 400


def test_parse_interaction_keeps_provider_identity_only() -> None:
    interaction = parse_interaction(_body(_guild_interaction()))
    assert isinstance(interaction, DiscordInteraction)
    assert interaction.application_id == APP_A
    assert interaction.guild_id == GUILD
    assert interaction.channel_id == CHANNEL_A
    assert interaction.user_id == USER_A
    assert interaction.topic == GUILD
    assert not hasattr(interaction, "token")
    assert parse_interaction(_body(_dm_interaction())).topic == "dm"
    with pytest.raises(DiscordPayloadError):
        parse_interaction(b"[]")


# --------------------------------------------------------------------------- #
# Provider app surface and bounds
# --------------------------------------------------------------------------- #


def test_provider_app_exposes_only_the_discord_hook(env: _Env) -> None:
    routes = {
        (getattr(route, "path", ""), tuple(sorted(getattr(route, "methods", ()) or ())))
        for route in env.app.routes
        if getattr(route, "path", "").startswith(("/hooks", "/v1"))
    }
    assert routes == {
        ("/hooks/slack/{installation}", ("POST",)),
        ("/hooks/discord/{installation}", ("POST",)),
    }
    assert env.provider.get("/v1/health").status_code == 404
    assert env.provider.post("/v1/message", json={"message": "hi"}).status_code == 404


def test_oversized_body_is_rejected_before_parsing(env: _Env) -> None:
    app = create_provider_app(discord=env.discord, max_body_bytes=64)
    body = _body(_guild_interaction())
    assert len(body) > 64
    with TestClient(app) as client:
        response = client.post(
            f"/hooks/discord/{INSTALLATION_A}", content=body, headers=_signed(KEY_A, body)
        )
    assert response.status_code == 413
    assert _request_count(env.store) == 0


def test_unconfigured_provider_app_refuses_requests() -> None:
    with TestClient(create_provider_app()) as client:
        response = client.post("/hooks/discord/x", content=b"{}")
    assert response.status_code == 503


# --------------------------------------------------------------------------- #
# Slow worker
# --------------------------------------------------------------------------- #


class _GatedButler:
    """A worker that blocks inside its turn; the webhook must not wait on it."""

    def __init__(self) -> None:
        self.orchestrator = SimpleNamespace(_task_manager=TaskManager())
        self.gate = asyncio.Event()
        self.entered = asyncio.Event()

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> ButlerTurn:
        self.entered.set()
        await self.gate.wait()
        return ButlerTurn(
            text="unavailable", status="unavailable", thread_id=context.get("thread_id")
        )


async def test_slow_worker_never_delays_the_private_ack(env: _Env) -> None:
    transport = ASGITransport(app=env.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = _body(_guild_interaction(id="800000000000000100"))
        response = await client.post(
            f"/hooks/discord/{INSTALLATION_A}", content=first, headers=_signed(KEY_A, first)
        )
        assert response.status_code == 200

        butler = _GatedButler()
        consumer = ChannelJobConsumer(env.store, butler)
        worker = asyncio.create_task(consumer.run_once())
        await butler.entered.wait()
        try:
            started = time.monotonic()
            second = _body(_guild_interaction(id="800000000000000101"))
            response = await client.post(
                f"/hooks/discord/{INSTALLATION_A}", content=second, headers=_signed(KEY_A, second)
            )
            elapsed = time.monotonic() - started
        finally:
            butler.gate.set()
            await worker
    assert response.status_code == 200
    assert "Accepted as" in response.json()["data"]["content"]
    assert elapsed < 3.0

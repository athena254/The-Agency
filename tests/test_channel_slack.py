"""Slack commands: signed webhook, installation-scoped identity, REF commands.

The 10 contract: the dedicated provider app (never the Butler app) verifies
Slack's signed raw body and timestamp, matches app/team/enterprise against one
installation, and resolves channel and user through the operator-bound route.
REF is the retry-stable identity: it is digested before use, so an exact
replay and a resubmission converge on one request while changed text under the
same REF conflicts. Every reply is ephemeral; ``response_url`` is never stored
and nothing is published to the room. The webhook only persists - a slow
worker never delays the acknowledgement.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from agency.butler.service import ButlerTurn
from agency.butler.threads import ThreadStore
from agency.gateway.channel_jobs import ChannelJobConsumer
from agency.gateway.contract import EventKind, GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
)
from agency.gateway.provider_http import create_provider_app
from agency.gateway.slack import (
    SlackCommands,
    SlackInstallation,
    SlackInstallations,
    SlackPayloadError,
    SlackVerificationError,
    parse_slack_command,
    verify_slack_request,
)
from agency.kernel.tasks import TaskManager

SECRET = b"fixture-channel-secret"
SLACK_SECRET_A = b"fixture-slack-signing-secret-A"
SLACK_SECRET_B = b"fixture-slack-signing-secret-B"

INSTALLATION_A = "slackA"
INSTALLATION_B = "slackB"
TEAM_A = "T0AAA"
TEAM_B = "T0BBB"
APP_A = "A0AAA"
APP_B = "A0BBB"
ENTERPRISE_B = "E0BBB"
CHANNEL_A = "C0AAA"
CHANNEL_B = "C0BBB"
CHANNEL_C = "C0CCC"
USER_A = "U0AAA"
USER_B = "U0BBB"
USER_C = "U0CCC"
OWNER_A = "o1.p1"
OWNER_B = "o1.p2"
RESPONSE_URL = "https://hooks.slack.com/commands/CANARY-RESPONSE-URL"


@dataclass(frozen=True)
class _Env:
    store: GatewayStore
    threads: ThreadStore
    slack: SlackCommands
    app: FastAPI
    provider: TestClient
    thread_a: str
    thread_b: str
    thread_c: str


@pytest.fixture
def env(tmp_path: Path) -> Iterator[_Env]:
    """Two Slack installations, three routed users, one real SQLite ledger."""
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    try:
        private_a = threads.create_workspace(OWNER_A, "Private")
        thread_a = threads.create_thread(OWNER_A, private_a.id, "Slack A").id
        private_b = threads.create_workspace(OWNER_B, "Private")
        thread_b = threads.create_thread(OWNER_B, private_b.id, "Slack B").id
        team = threads.create_workspace(OWNER_A, "Team")
        thread_c = threads.create_thread(OWNER_A, team.id, "Slack C").id
        for workspace, owner, thread in (
            ("private", OWNER_A, thread_a),
            ("private", OWNER_B, thread_b),
            ("team", OWNER_A, thread_c),
        ):
            register_workspace_thread(
                store, org="o1", workspace=workspace, owner_id=owner, thread_id=thread
            )
        for installation, account, owner in (
            (INSTALLATION_A, USER_A, OWNER_A),
            (INSTALLATION_A, USER_B, OWNER_B),
            (INSTALLATION_B, USER_C, OWNER_A),
        ):
            store.bind_account(
                owner,
                "slack",
                account_key(SECRET, "o1", "slack", installation, account),
                installation,
            )
            approve_account(
                store,
                SECRET,
                org="o1",
                provider="slack",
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
                        "provider": "slack",
                        "installation": INSTALLATION_A,
                        "account": USER_A,
                        "chat": CHANNEL_A,
                        "topic": "root",
                        "profile": "home",
                        "owner": OWNER_A,
                        "thread": thread_a,
                    },
                    {
                        "org": "o1",
                        "provider": "slack",
                        "installation": INSTALLATION_A,
                        "account": USER_B,
                        "chat": CHANNEL_B,
                        "topic": "root",
                        "profile": "home",
                        "owner": OWNER_B,
                        "thread": thread_b,
                    },
                    {
                        "org": "o1",
                        "provider": "slack",
                        "installation": INSTALLATION_B,
                        "account": USER_C,
                        "chat": CHANNEL_C,
                        "topic": "root",
                        "profile": "office",
                        "owner": OWNER_A,
                        "thread": thread_c,
                    },
                ),
            }
        )
        apply_channel_config(store, config, secret=SECRET, apply=True)
        installations = SlackInstallations(
            [
                SlackInstallation(
                    org="o1",
                    installation=INSTALLATION_A,
                    signing_secret=SLACK_SECRET_A,
                    app_id=APP_A,
                    team_id=TEAM_A,
                ),
                SlackInstallation(
                    org="o1",
                    installation=INSTALLATION_B,
                    signing_secret=SLACK_SECRET_B,
                    app_id=APP_B,
                    team_id=TEAM_B,
                    enterprise_id=ENTERPRISE_B,
                ),
            ]
        )
        slack = SlackCommands(store, secret=SECRET, installations=installations)
        app = create_provider_app(slack=slack)
        yield _Env(
            store=store,
            threads=threads,
            slack=slack,
            app=app,
            provider=TestClient(app),
            thread_a=thread_a,
            thread_b=thread_b,
            thread_c=thread_c,
        )
    finally:
        threads.close()
        store.close()


# --------------------------------------------------------------------------- #
# Signed fixtures
# --------------------------------------------------------------------------- #


def _sign(secret: bytes, body: bytes, timestamp: int) -> str:
    base = f"v0:{timestamp}:".encode() + body
    return "v0=" + hmac.new(secret, base, hashlib.sha256).hexdigest()


def _headers(secret: bytes, body: bytes, *, timestamp: int | None = None) -> dict[str, str]:
    stamp = int(time.time()) if timestamp is None else timestamp
    return {
        "X-Slack-Request-Timestamp": str(stamp),
        "X-Slack-Signature": _sign(secret, body, stamp),
    }


def _form(**overrides: Any) -> bytes:
    fields: dict[str, Any] = {
        "api_app_id": APP_A,
        "team_id": TEAM_A,
        "channel_id": CHANNEL_A,
        "channel_name": "general",
        "user_id": USER_A,
        "user_name": "alice",
        "command": "/agency",
        "text": "ask REF-1 summarize the findings",
        "response_url": RESPONSE_URL,
        "trigger_id": "trigger-1",
    }
    fields.update(overrides)
    return urlencode({key: value for key, value in fields.items() if value is not None}).encode()


def _form_b(**overrides: Any) -> bytes:
    """A command for installation B, including its required enterprise identity."""
    base: dict[str, Any] = {
        "api_app_id": APP_B,
        "team_id": TEAM_B,
        "enterprise_id": ENTERPRISE_B,
        "channel_id": CHANNEL_C,
        "user_id": USER_C,
    }
    base.update(overrides)
    return _form(**base)


def _post(
    env: _Env,
    body: bytes,
    *,
    secret: bytes = SLACK_SECRET_A,
    installation: str = INSTALLATION_A,
    timestamp: int | None = None,
) -> Any:
    return env.provider.post(
        f"/hooks/slack/{installation}",
        content=body,
        headers=_headers(secret, body, timestamp=timestamp),
    )


def _request_count(store: GatewayStore) -> int:
    return int(store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0])


def _only_request(store: GatewayStore) -> Any:
    rows = store.connection.execute("SELECT * FROM gateway_requests").fetchall()
    assert len(rows) == 1
    return rows[0]


# --------------------------------------------------------------------------- #
# Admission
# --------------------------------------------------------------------------- #


def test_valid_signed_command_is_admitted_durably(env: _Env) -> None:
    response = _post(env, _form())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["response_type"] == "ephemeral"
    assert "REF-1" in body["text"]
    assert "response_url" not in body

    record = _only_request(env.store)
    assert record["platform"] == "slack"
    assert record["installation_id"] == INSTALLATION_A
    assert record["owner_id"] == OWNER_A
    assert record["thread_id"] == env.thread_a
    assert record["state"] == "admitted"
    inbox = env.store.connection.execute("SELECT * FROM channel_inbox").fetchone()
    assert inbox["task_text"] == "summarize the findings"
    events = env.store.events_since(record["request_id"])
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED]

    # The one-time response URL is a capability: it is never persisted.
    assert RESPONSE_URL.encode() not in Path(env.store.db_path).read_bytes()


def test_stale_timestamp_is_rejected_before_writes(env: _Env) -> None:
    response = _post(env, _form(), timestamp=int(time.time()) - 301)
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_changed_bytes_after_signing_are_rejected(env: _Env) -> None:
    body = _form()
    headers = _headers(SLACK_SECRET_A, body)
    tampered = body.replace(b"summarize", b"exfiltrate")
    assert tampered != body
    response = env.provider.post(
        f"/hooks/slack/{INSTALLATION_A}", content=tampered, headers=headers
    )
    assert response.status_code == 401
    assert _request_count(env.store) == 0


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Slack-Request-Timestamp": str(int(time.time()))},
        {"X-Slack-Signature": "v0=deadbeef"},
        {"X-Slack-Request-Timestamp": "not-a-number", "X-Slack-Signature": "v0=deadbeef"},
    ],
    ids=["none", "timestamp-only", "signature-only", "bad-timestamp"],
)
def test_missing_or_malformed_signature_is_rejected(env: _Env, headers: dict[str, str]) -> None:
    response = env.provider.post(f"/hooks/slack/{INSTALLATION_A}", content=_form(), headers=headers)
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_unknown_installation_path_is_not_an_oracle(env: _Env) -> None:
    body = _form()
    response = env.provider.post(
        "/hooks/slack/unknown",
        content=body,
        headers=_headers(SLACK_SECRET_A, body),
    )
    assert response.status_code == 404
    assert _request_count(env.store) == 0


def test_signature_from_another_installation_is_rejected(env: _Env) -> None:
    body = _form()  # claims installation A's app/team
    response = _post(env, body, secret=SLACK_SECRET_B, installation=INSTALLATION_A)
    assert response.status_code == 401
    assert _request_count(env.store) == 0


@pytest.mark.parametrize(
    "override",
    [
        {"team_id": TEAM_B},
        {"api_app_id": APP_B},
        {"is_enterprise_install": "true"},
        {"enterprise_id": "E0OTHER"},
    ],
    ids=["team", "app", "enterprise-install", "enterprise"],
)
def test_payload_identity_must_match_the_installation(env: _Env, override: dict[str, str]) -> None:
    response = _post(env, _form(**override))
    assert response.status_code == 401
    assert _request_count(env.store) == 0


def test_enterprise_identity_is_matched_or_refused(env: _Env) -> None:
    accepted = _post(
        env,
        _form_b(),
        secret=SLACK_SECRET_B,
        installation=INSTALLATION_B,
    )
    assert accepted.status_code == 200, accepted.text
    assert "Accepted" in accepted.json()["text"]
    assert _request_count(env.store) == 1

    # Installation B declares an enterprise: omitting or changing it fails.
    for override in ({"enterprise_id": None}, {"enterprise_id": "E0OTHER"}):
        refused = _post(
            env,
            _form_b(**override),
            secret=SLACK_SECRET_B,
            installation=INSTALLATION_B,
        )
        assert refused.status_code == 401, override
    assert _request_count(env.store) == 1


# --------------------------------------------------------------------------- #
# REF semantics
# --------------------------------------------------------------------------- #


def test_repeated_ref_with_new_trigger_is_one_request(env: _Env) -> None:
    first = _post(env, _form(trigger_id="trigger-1"))
    second = _post(env, _form(trigger_id="trigger-2"))
    assert first.status_code == second.status_code == 200
    assert "Accepted as REF-1" in first.json()["text"]
    assert "Already accepted as REF-1" in second.json()["text"]
    assert _request_count(env.store) == 1
    request_id = _only_request(env.store)["request_id"]
    events = env.store.events_since(request_id)
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED]


def test_changed_text_under_same_ref_conflicts(env: _Env) -> None:
    _post(env, _form(text="ask REF-1 first text"))
    response = _post(env, _form(text="ask REF-1 second text"))
    assert response.status_code == 200
    assert "different text" in response.json()["text"]
    record = _only_request(env.store)
    inbox = env.store.connection.execute(
        "SELECT task_text FROM channel_inbox WHERE request_id = ?", (record["request_id"],)
    ).fetchone()
    assert inbox["task_text"] == "first text"


def test_two_users_get_separate_route_scoped_requests(env: _Env) -> None:
    _post(env, _form(user_id=USER_A, channel_id=CHANNEL_A, text="ask SHARED hello"))
    _post(env, _form(user_id=USER_B, channel_id=CHANNEL_B, text="ask SHARED hello"))
    rows = env.store.connection.execute(
        "SELECT * FROM gateway_requests ORDER BY owner_id"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0]["request_id"] != rows[1]["request_id"]
    assert {rows[0]["thread_id"], rows[1]["thread_id"]} == {env.thread_a, env.thread_b}
    assert {rows[0]["owner_id"], rows[1]["owner_id"]} == {OWNER_A, OWNER_B}


def test_status_returns_the_private_result_in_a_fresh_command(env: _Env) -> None:
    _post(env, _form())
    request_id = _only_request(env.store)["request_id"]
    env.store.append_event(
        request_id, kind=EventKind.RESULT, text="The private answer.", published=True
    )

    response = _post(env, _form(text="status REF-1"))
    assert response.status_code == 200
    body = response.json()
    assert body["response_type"] == "ephemeral"
    assert "State: admitted" in body["text"]
    assert "The private answer." in body["text"]
    # A status command is a read: no second request and no public delivery job.
    assert _request_count(env.store) == 1
    events = env.store.events_since(request_id)
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED, EventKind.RESULT]


def test_status_and_cancel_never_cross_routes(env: _Env) -> None:
    _post(env, _form(user_id=USER_A, channel_id=CHANNEL_A))
    request_id = _only_request(env.store)["request_id"]
    env.store.append_event(request_id, kind=EventKind.RESULT, text="CANARY-ONLY-A", published=True)

    other_user = _post(env, _form(user_id=USER_B, channel_id=CHANNEL_B, text="status REF-1"))
    assert "Unknown reference." in other_user.json()["text"]
    assert "CANARY-ONLY-A" not in other_user.json()["text"]

    other_installation = _post(
        env,
        _form_b(text="status REF-1"),
        secret=SLACK_SECRET_B,
        installation=INSTALLATION_B,
    )
    assert "Unknown reference." in other_installation.json()["text"]
    assert "CANARY-ONLY-A" not in other_installation.json()["text"]

    cancelled = _post(env, _form(user_id=USER_B, channel_id=CHANNEL_B, text="cancel REF-1"))
    assert "Unknown reference." in cancelled.json()["text"]
    record = env.store.get_request(request_id)
    assert record is not None and record.cancel_requested is False


def test_cancel_records_durable_intent_once(env: _Env) -> None:
    _post(env, _form())
    request_id = _only_request(env.store)["request_id"]

    first = _post(env, _form(text="cancel REF-1"))
    assert first.json()["text"] == "Cancellation requested."
    record = env.store.get_request(request_id)
    assert record is not None and record.cancel_requested is True
    progress = [
        event
        for event in env.store.events_since(request_id)
        if event.text == "Cancellation requested."
    ]
    assert len(progress) == 1

    second = _post(env, _form(text="cancel REF-1"))
    assert second.json()["text"] == "Cancellation already requested."
    progress = [
        event
        for event in env.store.events_since(request_id)
        if event.text == "Cancellation requested."
    ]
    assert len(progress) == 1


# --------------------------------------------------------------------------- #
# Provider app surface and bounds
# --------------------------------------------------------------------------- #


def test_provider_app_exposes_only_the_slack_hook(env: _Env) -> None:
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
    app = create_provider_app(slack=env.slack, max_body_bytes=64)
    body = _form()
    assert len(body) > 64
    with TestClient(app) as client:
        response = client.post(
            f"/hooks/slack/{INSTALLATION_A}",
            content=body,
            headers=_headers(SLACK_SECRET_A, body),
        )
    assert response.status_code == 413
    assert _request_count(env.store) == 0


def test_unconfigured_provider_app_refuses_requests() -> None:
    with TestClient(create_provider_app()) as client:
        response = client.post("/hooks/slack/x", content=b"command=%2Fagency")
    assert response.status_code == 503


@pytest.mark.parametrize(
    "overrides",
    [
        {"text": ""},
        {"text": "status"},
        {"text": "ask REF-1"},
        {"text": "dance REF-1"},
        {"text": "status REF-1 extra"},
        {"text": "ask bad$ref text"},
        {"command": "/other"},
    ],
    ids=["empty", "no-ref", "no-text", "unknown-verb", "extra", "bad-ref", "other-command"],
)
def test_usage_errors_are_private_and_create_nothing(env: _Env, overrides: dict[str, str]) -> None:
    response = _post(env, _form(**overrides))
    assert response.status_code == 200
    assert response.json()["response_type"] == "ephemeral"
    assert _request_count(env.store) == 0


def test_unrouted_user_is_denied_privately(env: _Env) -> None:
    response = _post(env, _form(user_id="U-UNKNOWN", channel_id="C-UNKNOWN"))
    assert response.status_code == 200
    assert "not authorized" in response.json()["text"]
    assert _request_count(env.store) == 0


# --------------------------------------------------------------------------- #
# Verification units
# --------------------------------------------------------------------------- #


def test_timestamp_window_is_two_sided() -> None:
    body = b"command=%2Fagency"
    stamp = 1_000_000
    signature = _sign(SLACK_SECRET_A, body, stamp)
    for now in (stamp - 300, stamp, stamp + 300):
        verify_slack_request(
            signing_secret=SLACK_SECRET_A,
            timestamp=str(stamp),
            signature=signature,
            raw_body=body,
            now=now,
        )
    for now in (stamp - 301, stamp + 301):
        with pytest.raises(SlackVerificationError):
            verify_slack_request(
                signing_secret=SLACK_SECRET_A,
                timestamp=str(stamp),
                signature=signature,
                raw_body=body,
                now=now,
            )
    with pytest.raises(SlackVerificationError):
        verify_slack_request(
            signing_secret=SLACK_SECRET_A,
            timestamp=None,
            signature=None,
            raw_body=body,
            now=stamp,
        )
    with pytest.raises(SlackVerificationError):
        verify_slack_request(
            signing_secret=SLACK_SECRET_A,
            timestamp=str(stamp),
            signature="v0=é",
            raw_body=body,
            now=stamp,
        )


def test_parse_rejects_ambiguous_fields_and_never_carries_response_url() -> None:
    command = parse_slack_command(_form())
    assert not hasattr(command, "response_url")
    with pytest.raises(SlackPayloadError):
        parse_slack_command(
            b"api_app_id=A&team_id=A&team_id=B&channel_id=C&user_id=U&command=%2Fagency"
        )
    with pytest.raises(SlackPayloadError):
        parse_slack_command(_form(is_enterprise_install="maybe"))
    with pytest.raises(SlackPayloadError):
        parse_slack_command(b"\xff\xfe")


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


@pytest.mark.asyncio
async def test_slow_worker_never_delays_the_private_ack(env: _Env) -> None:
    transport = ASGITransport(app=env.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = _form(text="ask SLOW-1 first")
        response = await client.post(
            f"/hooks/slack/{INSTALLATION_A}",
            content=first,
            headers=_headers(SLACK_SECRET_A, first),
        )
        assert response.status_code == 200

        butler = _GatedButler()
        consumer = ChannelJobConsumer(env.store, butler)
        worker = asyncio.create_task(consumer.run_once())
        await butler.entered.wait()
        try:
            started = time.monotonic()
            second = _form(text="ask FAST-1 second", trigger_id="trigger-fast")
            response = await client.post(
                f"/hooks/slack/{INSTALLATION_A}",
                content=second,
                headers=_headers(SLACK_SECRET_A, second),
            )
            elapsed = time.monotonic() - started
        finally:
            butler.gate.set()
            await worker
    assert response.status_code == 200
    assert "FAST-1" in response.json()["text"]
    assert elapsed < 3.0

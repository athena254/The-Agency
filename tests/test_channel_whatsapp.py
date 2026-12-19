"""WhatsApp Business fixtures: installation binding, raw signatures, batches.

No network and no live registration: every case runs against the dedicated
provider HTTP app, the real gateway ledger and synthetic Cloud API payloads.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agency.gateway.contract import GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
)
from agency.gateway.provider_http import create_provider_app
from agency.gateway.whatsapp import (
    MAX_TEXT_CHARS,
    WhatsAppConfig,
    WhatsAppInstallation,
    WhatsAppReplyPlan,
    create_whatsapp_router,
    plan_reply,
    verify_signature,
)

SECRET = b"fixture-channel-secret"
APP_SECRET = b"fixture-whatsapp-app-secret"
WORK_APP_SECRET = b"fixture-whatsapp-work-app-secret"
VERIFY_TOKEN = "fixture-verify-token"
WORK_VERIFY_TOKEN = "fixture-work-verify-token"
CUSTOMER = "15551230001"
OTHER_CUSTOMER = "15551230002"
OWNER = "o1.p1"
THREAD_HOME = "thread-home"
THREAD_WORK = "thread-work"

HOME = WhatsAppInstallation(
    org="o1",
    installation="bizHome",
    business_account_id="waba-home-1",
    phone_number_id="phone-home-1",
    app_secret=APP_SECRET,
    verify_token=VERIFY_TOKEN,
)
WORK = WhatsAppInstallation(
    org="o1",
    installation="bizWork",
    business_account_id="waba-work-1",
    phone_number_id="phone-work-1",
    app_secret=WORK_APP_SECRET,
    verify_token=WORK_VERIFY_TOKEN,
)
CONFIG = WhatsAppConfig((HOME, WORK))


@pytest.fixture
def channel(tmp_path: Path) -> Iterator[tuple[TestClient, GatewayStore]]:
    """Two WhatsApp business numbers over one real gateway ledger."""
    store = GatewayStore(str(tmp_path / "gateway.db"))
    register_workspace_thread(
        store, org="o1", workspace="private", owner_id=OWNER, thread_id=THREAD_HOME
    )
    register_workspace_thread(
        store, org="o1", workspace="team", owner_id=OWNER, thread_id=THREAD_WORK
    )
    for installation in (HOME, WORK):
        store.bind_account(
            OWNER,
            "whatsapp",
            account_key(SECRET, "o1", "whatsapp", installation.installation, CUSTOMER),
            installation.installation,
        )
        approve_account(
            store,
            SECRET,
            org="o1",
            provider="whatsapp",
            installation=installation.installation,
            account=CUSTOMER,
            owner_id=OWNER,
            approved_by="operator",
        )
    config = ChannelConfigSpec.model_validate(
        {
            "profiles": (
                {
                    "id": "home",
                    "tone": "warm",
                    "purpose": "Customer support",
                    "workspace": "private",
                    "agents": ("research",),
                },
                {
                    "id": "office",
                    "tone": "professional",
                    "purpose": "Support desk",
                    "workspace": "team",
                    "agents": ("research",),
                },
            ),
            "routes": (
                {
                    "org": "o1",
                    "provider": "whatsapp",
                    "installation": "bizHome",
                    "account": CUSTOMER,
                    "chat": CUSTOMER,
                    "topic": "root",
                    "profile": "home",
                    "owner": OWNER,
                    "thread": THREAD_HOME,
                },
                {
                    "org": "o1",
                    "provider": "whatsapp",
                    "installation": "bizWork",
                    "account": CUSTOMER,
                    "chat": CUSTOMER,
                    "topic": "root",
                    "profile": "office",
                    "owner": OWNER,
                    "thread": THREAD_WORK,
                },
            ),
        }
    )
    apply_channel_config(store, config, secret=SECRET, apply=True)
    app = create_provider_app()
    app.include_router(create_whatsapp_router(config=CONFIG, store=store, secret=SECRET))
    try:
        yield TestClient(app), store
    finally:
        store.close()


def _message(
    message_id: str,
    *,
    sender: str = CUSTOMER,
    text: str = "Hello",
    timestamp: int = 1_700_000_000,
    kind: str = "text",
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "from": sender,
        "id": message_id,
        "timestamp": str(timestamp),
        "type": kind,
    }
    if kind == "text":
        message["text"] = {"body": text}
    else:
        message[kind] = {"id": "media-1"}
    return message


def _status(
    message_id: str = "wamid.out-1",
    *,
    state: str = "delivered",
    recipient: str = CUSTOMER,
    timestamp: int = 1_700_000_000,
) -> dict[str, Any]:
    return {
        "id": message_id,
        "status": state,
        "timestamp": str(timestamp),
        "recipient_id": recipient,
    }


def _payload(
    installation: WhatsAppInstallation,
    *,
    messages: list[dict[str, Any]] | None = None,
    statuses: list[dict[str, Any]] | None = None,
    phone_number_id: str | None = None,
    business_account_id: str | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "metadata": {
            "display_phone_number": "15550000000",
            "phone_number_id": phone_number_id or installation.phone_number_id,
        },
    }
    if messages is not None:
        value["messages"] = messages
    if statuses is not None:
        value["statuses"] = statuses
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": business_account_id or installation.business_account_id,
                "changes": [{"field": "messages", "value": value}],
            }
        ],
    }


def _sign(installation: WhatsAppInstallation, body: bytes) -> str:
    return "sha256=" + hmac.new(installation.app_secret, body, hashlib.sha256).hexdigest()


def _post(
    client: TestClient,
    installation: WhatsAppInstallation,
    payload: dict[str, Any],
    *,
    body: bytes | None = None,
    signature: str | None = None,
) -> Any:
    raw = json.dumps(payload).encode() if body is None else body
    headers = {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": _sign(installation, raw) if signature is None else signature,
    }
    return client.post(f"/hooks/whatsapp/{installation.installation}", content=raw, headers=headers)


def _count(store: GatewayStore, table: str) -> int:
    row = store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    return int(row[0])


def test_subscription_challenge_is_echoed_only_for_the_configured_token(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, _store = channel
    valid = {
        "hub.mode": "subscribe",
        "hub.verify_token": VERIFY_TOKEN,
        "hub.challenge": "challenge-1",
    }
    echoed = client.get("/hooks/whatsapp/bizHome", params=valid)
    assert echoed.status_code == 200
    assert echoed.text == "challenge-1"

    for invalid in (
        dict(valid, **{"hub.verify_token": "wrong-token"}),
        dict(valid, **{"hub.mode": "unsubscribe"}),
        {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN},
    ):
        assert client.get("/hooks/whatsapp/bizHome", params=invalid).status_code == 403
    # Another installation's verify token is not this installation's.
    assert client.get("/hooks/whatsapp/bizWork", params=valid).status_code == 403
    assert client.get("/hooks/whatsapp/unknown", params=valid).status_code == 404


def test_forged_or_tampered_signature_is_rejected_before_parsing(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    payload = _payload(HOME, messages=[_message("wamid.forged")])
    body = json.dumps(payload).encode()

    forged = _post(client, HOME, payload, signature="sha256=" + "0" * 64)
    assert forged.status_code == 401
    tampered = _post(client, HOME, payload, body=body + b" ", signature=_sign(HOME, body))
    assert tampered.status_code == 401
    # Signature verification runs before JSON parsing: unsigned garbage is 401...
    unsigned = client.post(
        "/hooks/whatsapp/bizHome",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert unsigned.status_code == 401
    # ...and signed garbage is parsed (and refused) only after it verifies.
    signed_garbage = client.post(
        "/hooks/whatsapp/bizHome",
        content=b"{not json",
        headers={"X-Hub-Signature-256": _sign(HOME, b"{not json")},
    )
    assert signed_garbage.status_code == 400
    assert _count(store, "gateway_requests") == 0


def test_signature_is_over_the_exact_bytes() -> None:
    body = b'{"object": "whatsapp_business_account"}'
    assert verify_signature(HOME, body, _sign(HOME, body)) is True
    assert verify_signature(HOME, body + b"\n", _sign(HOME, body)) is False
    assert verify_signature(HOME, body, None) is False
    assert verify_signature(HOME, body, "sha256=\u00e9") is False


def test_two_numbers_with_the_same_user_stay_separate(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    for installation in (HOME, WORK):
        response = _post(
            client, installation, _payload(installation, messages=[_message("wamid.same")])
        )
        assert response.status_code == 200, response.text

    rows = store.connection.execute(
        "SELECT request_id, installation_id, thread_id FROM gateway_requests"
        " ORDER BY installation_id"
    ).fetchall()
    assert len(rows) == 2
    assert [row["installation_id"] for row in rows] == ["bizHome", "bizWork"]
    assert rows[0]["request_id"] != rows[1]["request_id"]
    assert {row["thread_id"] for row in rows} == {THREAD_HOME, THREAD_WORK}


def test_duplicate_batch_replays_instead_of_running_twice(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    payload = _payload(HOME, messages=[_message("wamid.dup", text="What did I tell you?")])
    first = _post(client, HOME, payload)
    second = _post(client, HOME, payload)
    assert first.status_code == second.status_code == 200
    assert _count(store, "gateway_requests") == 1
    assert _count(store, "channel_inbox") == 1
    request_id = store.connection.execute("SELECT request_id FROM gateway_requests").fetchone()[
        "request_id"
    ]
    events = store.events_since(request_id)
    assert [event.kind.value for event in events] == ["acknowledged"]


def test_status_only_event_is_a_delivery_update_never_a_task(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    response = _post(client, HOME, _payload(HOME, statuses=[_status()]))
    assert response.status_code == 200, response.text
    assert _count(store, "gateway_requests") == 0
    assert _count(store, "channel_inbox") == 0


def test_messages_are_bounded_and_typed(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    payload = _payload(
        HOME,
        messages=[
            _message("wamid.long", text="x" * (MAX_TEXT_CHARS + 500)),
            _message("wamid.image", kind="image"),
            _message("wamid.blank", text="   "),
            _message("wamid.long", text="the duplicate ID is processed once"),
        ],
    )
    assert _post(client, HOME, payload).status_code == 200
    rows = store.connection.execute("SELECT task_text FROM channel_inbox").fetchall()
    assert len(rows) == 1
    assert len(rows[0]["task_text"]) == MAX_TEXT_CHARS


def test_business_account_and_phone_number_must_match_the_installation(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    wrong_phone = _post(
        client,
        HOME,
        _payload(HOME, messages=[_message("wamid.wrong-phone")], phone_number_id="phone-work-1"),
    )
    assert wrong_phone.status_code == 403
    wrong_account = _post(
        client,
        HOME,
        _payload(
            HOME,
            messages=[_message("wamid.wrong-account")],
            business_account_id="waba-work-1",
        ),
    )
    assert wrong_account.status_code == 403
    wrong_object = _post(client, HOME, {"object": "page", "entry": []})
    assert wrong_object.status_code == 403
    assert _count(store, "gateway_requests") == 0


def test_partial_batch_retries_without_repeating_accepted_work(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    client, store = channel
    payload = _payload(
        HOME,
        messages=[
            _message("wamid.ok"),
            _message("wamid.no-route", sender=OTHER_CUSTOMER),
        ],
    )
    first = _post(client, HOME, payload)
    assert first.status_code == 503
    assert _count(store, "gateway_requests") == 1

    # The provider retries the whole batch: the accepted message replays.
    second = _post(client, HOME, payload)
    assert second.status_code == 503
    assert _count(store, "gateway_requests") == 1
    assert _count(store, "channel_inbox") == 1


def test_oversized_provider_body_is_rejected(
    channel: tuple[TestClient, GatewayStore],
) -> None:
    _client, store = channel
    tiny_app = create_provider_app(body_limit=64)
    tiny_app.include_router(create_whatsapp_router(config=CONFIG, store=store, secret=SECRET))
    body = json.dumps(_payload(HOME, messages=[_message("wamid.big")])).encode()
    assert len(body) > 64
    response = TestClient(tiny_app).post(
        "/hooks/whatsapp/bizHome",
        content=body,
        headers={"X-Hub-Signature-256": _sign(HOME, body)},
    )
    assert response.status_code == 413


def test_provider_handling_is_time_bounded() -> None:
    app = create_provider_app(handling_timeout_s=0.01)

    @app.get("/slow")
    async def slow() -> dict[str, str]:
        await asyncio.sleep(1)
        return {"status": "late"}

    response = TestClient(app).get("/slow")
    assert response.status_code == 504


NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_free_form_reply_is_allowed_just_inside_the_window() -> None:
    plan = plan_reply(
        "Here is your answer",
        last_customer_message_at=NOW - timedelta(hours=23, minutes=59),
        now=NOW,
    )
    assert plan == WhatsAppReplyPlan("send", "ok", "Here is your answer")


@pytest.mark.parametrize("elapsed", [timedelta(hours=24), timedelta(hours=25)])
def test_reply_is_held_at_and_after_24_hours(elapsed: timedelta) -> None:
    plan = plan_reply("Here is your answer", last_customer_message_at=NOW - elapsed, now=NOW)
    assert plan == WhatsAppReplyPlan("hold", "template_required", None)


def test_reply_is_held_without_a_genuine_customer_message() -> None:
    plan = plan_reply("Here is your answer", last_customer_message_at=None, now=NOW)
    assert plan == WhatsAppReplyPlan("hold", "template_required", None)


def test_opt_out_handoff_and_missing_consent_hold_inside_the_window() -> None:
    recent = NOW - timedelta(minutes=5)
    assert plan_reply(
        "x", last_customer_message_at=recent, now=NOW, opted_out=True
    ) == WhatsAppReplyPlan("hold", "opt_out", None)
    assert plan_reply(
        "x", last_customer_message_at=recent, now=NOW, human_handoff=True
    ) == WhatsAppReplyPlan("hold", "human_handoff", None)
    assert plan_reply(
        "x", last_customer_message_at=recent, now=NOW, consented=False
    ) == WhatsAppReplyPlan("hold", "no_consent", None)


def test_config_rejects_duplicate_installations_and_phone_numbers() -> None:
    with pytest.raises(ValueError):
        WhatsAppConfig((HOME, HOME))
    with pytest.raises(ValueError):
        WhatsAppConfig(
            (
                HOME,
                WhatsAppInstallation(
                    org="o1",
                    installation="bizOther",
                    business_account_id="waba-other-1",
                    phone_number_id=HOME.phone_number_id,
                    app_secret=APP_SECRET,
                    verify_token=VERIFY_TOKEN,
                ),
            )
        )

"""Telegram gateway adapter: platform-neutral base, structured receipt metadata."""

from __future__ import annotations

from typing import Any

import pytest

from agency.gateway import GatewayRouter, OutboundMessage
from agency.gateway.bridge import TurnReceipt
from agency.gateway.contract import EventKind, ProgressEvent
from agency.gateway.telegram import TelegramAdapter
from agency.gateway.webhook import WebhookAdapter


def _receipt() -> TurnReceipt:
    return TurnReceipt(
        request_id="req-1",
        status_link="gateway://request/req-1",
        state="uncertain",
        reply_text="Still working; task task-9",
        agent_id="worker-1",
        task_id="task-9",
        events=(
            ProgressEvent(
                "req-1",
                1,
                EventKind.ACKNOWLEDGED,
                "accepted",
                True,
                "task-9",
                (),
                "2026-01-01T00:00:00+00:00",
            ),
        ),
        replayed=False,
    )


def test_telegram_adapter_reuses_the_platform_neutral_contract() -> None:
    sent: list[dict[str, Any]] = []

    async def send(message: OutboundMessage) -> None:
        sent.append(dict(message.metadata))

    adapter = TelegramAdapter(send_hook=send)
    assert isinstance(adapter, WebhookAdapter)
    inbound = adapter.normalize(
        {"update_id": 7, "message": {"text": "hello", "chat": {"id": 42}, "from": {"id": 9}}}
    )
    assert inbound is not None
    assert (inbound.platform, inbound.sender_id, inbound.channel_id, inbound.text) == (
        "telegram",
        "9",
        "42",
        "hello",
    )
    assert inbound.metadata["update_id"] == 7
    assert adapter.normalize({"update_id": 8, "message": {"text": "  "}}) is None

    outbound = adapter.receipt_message(_receipt(), channel_id="42")
    assert outbound.text == "Still working; task task-9"
    assert outbound.metadata["request_id"] == "req-1"
    assert outbound.metadata["status_link"] == "gateway://request/req-1"
    assert outbound.metadata["state"] == "uncertain"
    assert outbound.metadata["task_id"] == "task-9"
    assert outbound.metadata["agent_id"] == "worker-1"
    assert "token" not in outbound.metadata


@pytest.mark.asyncio
async def test_router_delivers_structured_receipt_without_credentials() -> None:
    sent: list[OutboundMessage] = []

    async def send(message: OutboundMessage) -> None:
        sent.append(message)

    adapter = TelegramAdapter(send_hook=send)

    async def handler(inbound: Any) -> OutboundMessage:
        assert inbound.metadata.get("update_id") == 11
        return adapter.receipt_message(_receipt(), channel_id=inbound.channel_id)

    router = GatewayRouter(handler)
    router.register(adapter)
    reply = await router.handle_raw(
        "telegram",
        {"update_id": 11, "message": {"text": "go", "chat": {"id": 5}, "from": {"id": 9}}},
    )
    assert reply is not None and reply.metadata["task_id"] == "task-9"
    assert len(sent) == 1
    assert sent[0].metadata["state"] == "uncertain"

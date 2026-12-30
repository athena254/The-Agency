"""Only scoped reads retry. Neither work nor ambiguous Telegram sends are replayed."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import ButlerGatewayClient
from agency.telegram.handler import GATEWAY_UNAVAILABLE_NOTICE, TelegramHandler


@pytest.fixture
async def handler():
    gateway = AsyncMock(spec=ButlerGatewayClient)
    gateway.has_identity.return_value = True
    config = TelegramConfig(bot_token="test", beta_mode=False, allowed_user_ids=[101])
    bot = TelegramHandler(config, butler=gateway, bot_id="bot")
    bot._adapter.send_message = AsyncMock()
    try:
        yield bot
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_slow_read_does_not_hold_ready_result_or_repeat_work(handler):
    delivered = asyncio.Event()

    async def status(ref, *, sender):
        assert sender == "telegram:101"
        if ref == "slow" and not delivered.is_set():
            await delivered.wait()
            raise TimeoutError
        return {"request_id": ref, "state": "completed"}

    async def send(uid, text):
        assert uid == 101
        if "ready" in text:
            delivered.set()

    for reference in ("slow", "ready"):
        handler._profiles.track_reply("bot", 101, reference)
    handler._butler.task_status.side_effect = status
    handler._adapter.send_message.side_effect = send
    await asyncio.wait_for(handler.report_batch(), timeout=2)
    assert delivered.is_set()
    assert handler._profiles.pending_replies("bot", 0) == [(1, 101, "slow")]
    await handler.report_batch()
    assert handler._profiles.pending_replies("bot", 0) == []
    assert handler._adapter.send_message.await_count == 2
    handler._butler.submit_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_isolate_bad_receipt_never_repeat_ambiguous_send(handler):
    async def status(ref, *, sender):
        if ref == "bad":
            raise ValueError("malformed receipt")
        return {"request_id": ref, "state": "completed"}

    for reference in ("bad", "good"):
        handler._profiles.track_reply("bot", 101, reference)
    handler._butler.task_status.side_effect = status
    handler._adapter.send_message.side_effect = TimeoutError
    await handler.report_batch()
    await handler.report_batch()
    handler._adapter.send_message.assert_awaited_once()
    assert "good" in handler._adapter.send_message.await_args.args[1]
    assert handler._profiles.pending_replies("bot", 0) == [(1, 101, "bad")]
    handler._butler.submit_message.assert_not_awaited()


def test_outage_notice_does_not_claim_non_execution():
    assert "can't confirm" in GATEWAY_UNAVAILABLE_NOTICE
    assert "before resending" in GATEWAY_UNAVAILABLE_NOTICE


@pytest.mark.asyncio
async def test_shutdown_cancels_inflight_reads_and_retains_pending_receipts(handler):
    reading = asyncio.Event()
    release = asyncio.Event()

    async def status(ref, *, sender):
        if handler._butler.task_status.await_count == 4:
            reading.set()
        await release.wait()

    handler._butler.task_status.side_effect = status
    for i in range(16):
        handler._profiles.track_reply("bot", 101, f"task-{i}")
    batch = asyncio.create_task(handler.report_batch())
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        assert handler._butler.task_status.await_count == 4
    finally:
        batch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await batch
    assert len(handler._profiles.pending_replies("bot", 0)) == 16
    handler._adapter.send_message.assert_not_awaited()

"""Plan 1C: Telegram handler is a Butler gateway client, never a local executor.

Hermetic: gateway HTTP is faked with httpx.MockTransport / AsyncMock fakes,
Telegram transport is mocked at the adapter level. No live poller, no network,
no real tokens. The Butler gateway is the only execution surface: outage must
produce an explicit unavailable reply with zero local (demo/orchestrator)
execution.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from agency.telegram.adapter import TelegramAdapter
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import (
    ButlerGatewayClient,
    ButlerGatewayUnavailable,
    ChannelGatewayClient,
    ChannelReceipt,
)
from agency.telegram.handler import GATEWAY_UNAVAILABLE_NOTICE, TelegramHandler
from telegram_bot import TelegramBot

INVITED = [101]
TOKEN = "synthetic-gateway-token-0123456789abcdef"


def _config(**over: Any) -> TelegramConfig:
    args: dict[str, Any] = {
        "bot_token": "test",
        "beta_mode": False,
        "allowed_user_ids": INVITED,
    }
    args.update(over)
    return TelegramConfig(**args)


def _update(
    user_id: int,
    text: str,
    *,
    chat_id: int | None = None,
    chat_type: str = "private",
    update_id: int | None = None,
) -> dict[str, Any]:
    upd: dict[str, Any] = {
        "message": {
            "from": {"id": user_id},
            "chat": {
                "id": user_id if chat_id is None else chat_id,
                "type": chat_type,
            },
            "text": text,
        }
    }
    if update_id is not None:
        upd = {"update_id": update_id, **upd}
    return upd


def _handler(gateway: Any = None) -> tuple[TelegramHandler, Any]:
    gw = gateway
    if gw is None:
        gw = AsyncMock()
        gw.handle_message.return_value = "gateway reply"
    handler = TelegramHandler(_config(), butler=gw)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    return handler, gw


# --- pre-parse guards: group + unbound rejected before any parsing/work ---


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["hello", "/research planets", "/new Thread", "/status"])
async def test_group_chat_rejected_pre_parse(text: str) -> None:
    handler, gateway = _handler()
    profile_spy = Mock(return_value=None)
    handler._profiles.get_name = profile_spy  # type: ignore[method-assign]
    result = await handler.handle_update(_update(101, text, chat_id=-555, chat_type="group"))
    assert result["status"] == "rejected"
    assert result["reason"] == "private chat required"
    gateway.handle_message.assert_not_awaited()
    handler._adapter.send_message.assert_not_awaited()  # type: ignore[attr-defined]
    profile_spy.assert_not_called()
    await handler.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_type", ["supergroup", "channel"])
async def test_non_private_chat_types_rejected(chat_type: str) -> None:
    handler, gateway = _handler()
    result = await handler.handle_update(_update(101, "hello", chat_id=101, chat_type=chat_type))
    assert result["status"] == "rejected"
    gateway.handle_message.assert_not_awaited()
    handler._adapter.send_message.assert_not_awaited()  # type: ignore[attr-defined]
    await handler.close()


@pytest.mark.asyncio
async def test_unbound_sender_rejected_pre_parse() -> None:
    handler, gateway = _handler()
    profile_spy = Mock(return_value=None)
    handler._profiles.get_name = profile_spy  # type: ignore[method-assign]
    result = await handler.handle_update(_update(999, "/research planets"))
    assert result["status"] == "rejected"
    assert result["reason"] == "user not authorized"
    gateway.handle_message.assert_not_awaited()
    handler._adapter.send_message.assert_not_awaited()  # type: ignore[attr-defined]
    profile_spy.assert_not_called()
    await handler.close()


@pytest.mark.asyncio
async def test_private_type_with_mismatched_chat_id_rejected() -> None:
    handler, gateway = _handler()
    result = await handler.handle_update(_update(101, "hello", chat_id=777))
    assert result["status"] == "rejected"
    gateway.handle_message.assert_not_awaited()
    await handler.close()


@pytest.mark.asyncio
async def test_process_message_group_rejected_pre_parse() -> None:
    handler, gateway = _handler()
    with pytest.raises(ValueError, match="private"):
        await handler.process_message(
            _update(101, "hello", chat_id=-555, chat_type="group")["message"]
        )
    gateway.handle_message.assert_not_awaited()
    await handler.close()


# --- gateway outage: explicit unavailable, zero local execution ---


@pytest.mark.asyncio
async def test_gateway_outage_plain_chat_unavailable_no_local_fallback() -> None:
    gateway = AsyncMock()
    gateway.handle_message.side_effect = ButlerGatewayUnavailable("down")
    handler, _ = _handler(gateway)
    assert not hasattr(handler, "_demo")
    result = await handler.handle_update(_update(101, "hello"))
    assert result["status"] == "rejected"
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == GATEWAY_UNAVAILABLE_NOTICE
    await handler.close()


@pytest.mark.asyncio
async def test_no_gateway_configured_is_unavailable_not_demo() -> None:
    handler = TelegramHandler(_config(), butler=None)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    result = await handler.handle_update(_update(101, "hello"))
    assert result["status"] == "rejected"
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == GATEWAY_UNAVAILABLE_NOTICE
    await handler.close()


@pytest.mark.asyncio
async def test_gateway_outage_research_unavailable() -> None:
    gateway = AsyncMock()
    gateway.handle_message.side_effect = ButlerGatewayUnavailable("down")
    handler, _ = _handler(gateway)
    result = await handler.handle_update(_update(101, "/research planets"))
    assert result["status"] == "ok"
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == GATEWAY_UNAVAILABLE_NOTICE
    assert gateway.handle_message.await_count == 1
    await handler.close()


@pytest.mark.asyncio
async def test_gateway_outage_agents_and_status_unavailable() -> None:
    gateway = AsyncMock()
    gateway.list_agents.side_effect = ButlerGatewayUnavailable("down")
    gateway.health_check.side_effect = ButlerGatewayUnavailable("down")
    handler, _ = _handler(gateway)
    await handler.handle_update(_update(101, "/agents"))
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == GATEWAY_UNAVAILABLE_NOTICE
    await handler.handle_update(_update(101, "/status"))
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == GATEWAY_UNAVAILABLE_NOTICE
    await handler.close()


@pytest.mark.asyncio
async def test_research_goes_through_gateway_handle_message() -> None:
    gateway = AsyncMock()
    gateway.handle_message.return_value = "findings"
    handler, _ = _handler(gateway)
    result = await handler.handle_update(_update(101, "/research planets"))
    assert result["status"] == "ok"
    message, sender = gateway.handle_message.await_args.args[0:2]
    assert "planets" in message and "Research" in message
    assert sender == "telegram:101"
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert "findings" in sent
    assert "No independent verification" in sent
    await handler.close()


@pytest.mark.asyncio
async def test_lattice_proposals_explicitly_unavailable_via_gateway() -> None:
    handler, _gateway = _handler()
    text = await handler._list_proposals()
    assert "unavailable" in text.lower()
    assert "gateway" in text.lower()
    await handler.close()


@pytest.mark.asyncio
async def test_agents_rendered_from_gateway_list() -> None:
    gateway = AsyncMock()
    gateway.list_agents.return_value = [
        {"id": "a1", "name": "Researcher", "domain": "research"},
        SimpleNamespace(name="Coder", domain="coding"),
    ]
    handler, _ = _handler(gateway)
    await handler.handle_update(_update(101, "/agents"))
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert "Researcher" in sent and "research" in sent
    assert "Coder" in sent and "coding" in sent
    await handler.close()


# --- HTTP gateway client ---


def _client(handler_fn: Any, **kw: Any) -> ButlerGatewayClient:
    return ButlerGatewayClient(
        base_url="http://127.0.0.1:8001",
        token=TOKEN,
        transport=httpx.MockTransport(handler_fn),
        **kw,
    )


@pytest.mark.asyncio
async def test_client_posts_message_with_bearer_and_returns_reply() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"response": "hi there", "agent_id": "a1"})

    client = _client(respond)
    try:
        reply = await client.handle_message("hello", "telegram:101", {"assistant_name": "Atlas"})
    finally:
        await client.close()
    assert reply == "hi there"
    assert seen[0].url.path == "/v1/message"
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    body = json.loads(seen[0].content)
    assert body["message"] == "hello"
    assert body["sender"] == "telegram:101"
    assert body["context"]["assistant_name"] == "Atlas"
    assert TOKEN not in seen[0].content.decode()


@pytest.mark.asyncio
async def test_client_503_is_unavailable_without_token_or_body_leak() -> None:
    secret = "SYNTHETIC_PRIVATE_BODY"

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text=secret)

    client = _client(respond)
    try:
        with pytest.raises(ButlerGatewayUnavailable) as exc:
            await client.handle_message("hello", "telegram:101", {})
    finally:
        await client.close()
    assert TOKEN not in str(exc.value)
    assert secret not in str(exc.value)


@pytest.mark.asyncio
async def test_client_connect_error_is_unavailable() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = _client(respond)
    try:
        with pytest.raises(ButlerGatewayUnavailable):
            await client.handle_message("hello", "telegram:101", {})
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_client_without_token_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENCY_API_TOKEN", raising=False)
    monkeypatch.delenv("AGENCY_API_TOKENS", raising=False)
    client = ButlerGatewayClient(base_url="http://127.0.0.1:8001", token="")
    try:
        with pytest.raises(ButlerGatewayUnavailable):
            await client.handle_message("hello", "telegram:101", {})
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_client_resolves_token_from_tokens_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    narrowed = "synthetic-narrowed-token-0123456789"
    entries = [
        {"token": narrowed, "caller_id": "reader", "role": "agent", "scopes": ["tasks:read"]},
        {"token": TOKEN, "caller_id": "telegram", "role": "owner"},
    ]
    token_path = tmp_path / "tokens.json"
    token_path.write_text(json.dumps(entries), encoding="utf-8")
    monkeypatch.setenv("AGENCY_API_TOKENS", str(token_path))
    monkeypatch.delenv("AGENCY_API_TOKEN", raising=False)
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"response": "ok"})

    client = ButlerGatewayClient(
        base_url="http://127.0.0.1:8001",
        transport=httpx.MockTransport(respond),
    )
    try:
        assert await client.handle_message("hi", "telegram:101", {}) == "ok"
    finally:
        await client.close()
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.asyncio
async def test_client_agents_and_health() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/agents":
            return httpx.Response(
                200, json=[{"id": "a1", "name": "Researcher", "domain": "research"}]
            )
        return httpx.Response(
            200, json={"status": "ok", "version": "0.3.7", "butler": "running", "agents": 3}
        )

    client = _client(respond)
    try:
        agents = await client.list_agents()
        health = await client.health_check()
    finally:
        await client.close()
    assert agents[0]["name"] == "Researcher"
    assert health["agents"] == 3 and health["status"] == "ok"


# --- production wiring: TelegramBot constructs a gateway client, no in-process Butler ---


def test_bot_wires_gateway_client_not_inprocess_butler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    bot = TelegramBot(token="test", config=_config(), poll_db_path=str(tmp_path / "poll.db"))
    assert isinstance(bot._gateway_client, ButlerGatewayClient)
    assert bot._handler._butler is bot._gateway_client
    assert not hasattr(bot, "_orchestrator")
    assert not hasattr(bot._handler, "_demo")
    bot._handler._profiles.close()


def test_bot_wires_one_channel_client_from_its_own_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    monkeypatch.setenv("BUTLER_CHANNEL_TOKEN", "installation-token-0123456789abcdef")
    bot = TelegramBot(token="test", config=_config(), poll_db_path=str(tmp_path / "poll.db"))
    try:
        assert isinstance(bot._channel_client, ChannelGatewayClient)
        assert bot._handler._channel is bot._channel_client
        # The owner client is separate: the installation credential is never
        # an owner bearer and the poller's turns never use /v1/message.
        assert bot._handler._butler is bot._gateway_client
    finally:
        bot._handler._profiles.close()


@pytest.mark.asyncio
async def test_channel_mode_submits_instead_of_the_message_api() -> None:
    channel = AsyncMock()
    channel.submit_request.return_value = ChannelReceipt(
        request_id="ch.abc",
        state="admitted",
        status_link="gateway://request/ch.abc",
        thread_id="thread-1",
        replayed=False,
    )
    gateway = AsyncMock()
    handler = TelegramHandler(_config(), butler=gateway, channel=channel)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    result = await handler.handle_update(_update(101, "hello", update_id=10))
    assert result["status"] == "ok" and result["request_id"] == "ch.abc"
    direct = await handler.handle_update(_update(101, "Butler only: research solar", update_id=11))
    assert direct["status"] == "rejected"
    channel.submit_request.assert_awaited_once()
    gateway.handle_message.assert_not_awaited()
    await handler.close()


# --- durable poller: single-instance lock + (bot_id, update_id) idempotency ---


def _poll_bot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "poll.db"
) -> TelegramBot:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    return TelegramBot(token="test", config=_config(), poll_db_path=str(tmp_path / name))


def test_single_instance_lock_second_poller_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _poll_bot(tmp_path, monkeypatch)
    second = _poll_bot(tmp_path, monkeypatch)
    try:
        assert first._acquire_poll_lock() is True
        assert second._acquire_poll_lock() is False
        first._release_poll_lock()
        assert second._acquire_poll_lock() is True
    finally:
        first._release_poll_lock()
        second._release_poll_lock()
        first._handler._profiles.close()
        second._handler._profiles.close()


@pytest.mark.asyncio
async def test_duplicate_update_id_single_gateway_call_across_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = str(tmp_path / "poll.db")
    update = _update(101, "hello", update_id=10)

    bot = _poll_bot(tmp_path, monkeypatch)
    gateway = AsyncMock()
    gateway.handle_message.return_value = "ok"
    bot._handler._butler = gateway
    bot._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    bot._handler._adapter.get_updates = AsyncMock(return_value=[update])  # type: ignore[method-assign]
    bot._running = True
    assert await bot._poll_batch() == "ok"
    assert gateway.handle_message.await_count == 1
    # Durable claim recorded before the cursor advanced.
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT update_id FROM telegram_processed_updates").fetchall()
    assert [row[0] for row in rows] == [10]
    await bot.stop()

    restarted = _poll_bot(tmp_path, monkeypatch)
    gateway2 = AsyncMock()
    gateway2.handle_message.return_value = "ok"
    restarted._handler._butler = gateway2
    restarted._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    restarted._handler._adapter.get_updates = AsyncMock(return_value=[update])  # type: ignore[method-assign]
    # Simulate lost in-memory state after a crash between execution and
    # Telegram-side confirmation: only the durable store may prevent replay.
    restarted._offset = None
    restarted._seen.clear()
    restarted._running = True
    assert await restarted._poll_batch() == "ok"
    gateway2.handle_message.assert_not_awaited()
    assert restarted._offset == 11
    await restarted.stop()


# --- log privacy spot checks ---


@pytest.mark.asyncio
async def test_profile_read_failure_log_has_no_user_id() -> None:
    handler, _gateway = _handler()
    captured: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class _FakeLog:
        def error(self, *args: Any, **kwargs: Any) -> None:
            captured.append((args, kwargs))

        def exception(self, *args: Any, **kwargs: Any) -> None:
            captured.append((args, kwargs))

        def warning(self, *args: Any, **kwargs: Any) -> None:
            captured.append((args, kwargs))

    handler._log = _FakeLog()  # type: ignore[method-assign]
    handler._profiles.get_name = Mock(  # type: ignore[method-assign]
        side_effect=sqlite3.OperationalError("disk unavailable")
    )
    result = await handler.handle_update(_update(101, "hello"))
    assert result["status"] == "error"
    logged = repr(captured)
    assert "user_id" not in logged
    assert (
        "101" not in logged.split("error_class")[-1]
        if "error_class" in logged
        else "101" not in logged
    )
    await handler.close()


@pytest.mark.asyncio
async def test_adapter_parse_fallback_log_has_no_chat_id() -> None:
    adapter = TelegramAdapter(TelegramConfig(bot_token="FAKE_TOKEN"))
    captured: list[dict[str, Any]] = []

    class _FakeLog:
        def warning(self, _event: str, **kwargs: Any) -> None:
            captured.append(kwargs)

    adapter._log = _FakeLog()  # type: ignore[assignment]

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if "parse_mode" in payload:
            return httpx.Response(
                400,
                json={
                    "ok": False,
                    "description": "Bad Request: can't parse entities",
                },
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    adapter._client = httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        base_url="https://api.telegram.org/botFAKE_TOKEN",
    )
    try:
        await adapter.send_message(999999, "hello _world_ *bad")
    finally:
        await adapter.close()
    assert captured, "expected the parse-fallback warning"
    assert "999999" not in repr(captured)
    assert "chat_id" not in captured[0]


@pytest.mark.asyncio
async def test_sender_credentials_isolate_concurrent_requests(tmp_path, monkeypatch):
    import asyncio

    path = tmp_path / "registry.json"
    path.write_text(
        json.dumps(
            [{"role": "owner", "caller_id": "owner", "token": TOKEN}]
            + [
                {"role": "human", "caller_id": f"telegram:{i}", "token": TOKEN + str(i)}
                for i in (101, 202)
            ]
        )
    )
    monkeypatch.setenv("TELEGRAM_BUTLER_REGISTRY", str(path))
    monkeypatch.setenv("AGENCY_API_TOKEN", TOKEN)
    seen = []

    async def respond(request):
        await asyncio.sleep(0)
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json={"response": "ok"})

    client = ButlerGatewayClient(transport=httpx.MockTransport(respond))
    try:
        await asyncio.gather(
            *(client.handle_message("/current", f"telegram:{i}", {}) for i in (101, 202))
        )
        assert sorted(seen) == ["Bearer " + TOKEN + "101", "Bearer " + TOKEN + "202"]
        await client.task_status("request", sender="telegram:202")
        await client.cancel_task("request", sender="telegram:101")
        assert seen[-2:] == ["Bearer " + TOKEN + "202", "Bearer " + TOKEN + "101"]
        with pytest.raises(ButlerGatewayUnavailable):
            await client.handle_message("/current", "telegram:303", {})
        with pytest.raises(ButlerGatewayUnavailable):
            await client.task_status("request")
        assert len(seen) == 4
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_telegram_private_work_survives_restart(tmp_path, monkeypatch):
    from agency.telegram.profile_store import ProfileStore

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps([{"caller_id": "telegram:101", "role": "human", "token": TOKEN}])
    )
    monkeypatch.setenv("TELEGRAM_BUTLER_REGISTRY", str(registry))
    calls = []

    def handle(request):
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "response": "Queued",
                    "state": "queued",
                    "request_id": "work-1",
                    "task_id": "a",
                },
            )
        assert request.url.path == "/v1/requests/work-1"
        if len(calls) < 4:
            return httpx.Response(
                200,
                json={
                    "request_id": "work-1",
                    "state": "running",
                    "workboard_step": "Work started.",
                },
            )
        return httpx.Response(
            200,
            json={
                "state": "completed",
                "request_id": "work-1",
                "private_result": {"kind": "result", "text": "actual finding"},
            },
        )

    client = ButlerGatewayClient(transport=httpx.MockTransport(handle))

    def open_handler(config):
        handler = TelegramHandler(
            config,
            butler=client,
            bot_id="testbot",
            profile_store=ProfileStore(str(tmp_path / "bot.db")),
        )
        handler._adapter.send_message = AsyncMock()
        return handler

    handler = open_handler(_config())
    await handler.handle_update(_update(101, "/research planets"))
    assert "finished" not in handler._adapter.send_message.await_args.args[1]
    await handler.close()
    revoked = open_handler(_config(allowed_user_ids=[202]))
    await revoked.report_batch()
    revoked._adapter.send_message.assert_not_awaited()
    await revoked.close()
    handler = open_handler(_config())
    await handler.report_batch()
    await handler.report_batch()
    handler._adapter.send_message.assert_awaited_once()
    assert "Work started." in handler._adapter.send_message.await_args.args[1]
    await handler.close()
    handler = open_handler(_config())
    await handler.report_batch()
    await handler.report_batch()
    assert calls == ["POST", "GET", "GET", "GET"]
    handler._adapter.send_message.assert_awaited_once()
    chat, text = handler._adapter.send_message.await_args.args[:2]
    assert chat == 101 and "actual finding" in text
    await handler.close()
    await client.close()

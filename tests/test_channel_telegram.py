"""Task 08: the Telegram poller is a private channel connector.

Inbound turns leave through ``POST /v1/channel/requests`` with this
installation's own credential - never the owner ``/v1/message`` surface -
carrying only provider-verified fields (the update ID as the event key and
the forum topic included). The ingress commits one durable receipt/job per
event, so a crash after acceptance reuses the receipt instead of losing the
update, and the poller advances its cursor only after durable acceptance or
an explicit terminal rejection.

Live Telegram qualification is owner-only and is NOT run here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService, ButlerTurn
from agency.butler.threads import ThreadStore
from agency.gateway.channel_ingress import InstallationCredential, InstallationRegistry
from agency.gateway.channel_jobs import ChannelJobConsumer
from agency.gateway.contract import GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
)
from agency.gateway.telegram import channel_request_payload, message_topic
from agency.kernel.identity import Agent
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import (
    ButlerGatewayUnavailable,
    ChannelGatewayClient,
    ChannelReceipt,
    ChannelRequestRejected,
    ChannelRetryAfter,
)
from agency.telegram.handler import GATEWAY_UNAVAILABLE_NOTICE, TelegramHandler
from telegram_bot import TelegramBot

INVITED = [101]
SECRET = b"fixture-secret"
TOKEN_A = "installation-token-bot-a-0000000001"
TOKEN_B = "installation-token-bot-b-0000000002"


def _config(**over: Any) -> TelegramConfig:
    args: dict[str, Any] = {
        "bot_token": "test",
        "beta_mode": False,
        "allowed_user_ids": INVITED,
    }
    args.update(over)
    return TelegramConfig(**args)


def _update(
    user_id: int = 101,
    text: str = "hello",
    *,
    update_id: int | None = 10,
    topic: int | None = None,
    chat_id: int | None = None,
    chat_type: str = "private",
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "from": {"id": user_id},
        "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
        "text": text,
    }
    if topic is not None:
        message["message_thread_id"] = topic
    update: dict[str, Any] = {"message": message}
    if update_id is not None:
        update["update_id"] = update_id
    return update


def _handler(channel: Any = None, gateway: Any = None) -> TelegramHandler:
    handler = TelegramHandler(_config(), butler=gateway, channel=channel)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    return handler


def _receipt(request_id: str = "ch.abc", **over: Any) -> ChannelReceipt:
    data: dict[str, Any] = {
        "request_id": request_id,
        "state": "admitted",
        "status_link": f"gateway://request/{request_id}",
        "thread_id": "thread-1",
        "replayed": False,
    }
    data.update(over)
    return ChannelReceipt(**data)


# --------------------------------------------------------------------------- #
# Payload: update_id and topic are carried, nothing else
# --------------------------------------------------------------------------- #


def test_payload_carries_update_id_and_topic() -> None:
    payload = channel_request_payload(_update(update_id=77, topic=9, text="plan the sprint"))
    assert payload == {
        "account": "101",
        "chat": "101",
        "topic": "9",
        "event_id": "77",
        "text": "plan the sprint",
    }


def test_payload_topic_defaults_to_root() -> None:
    payload = channel_request_payload(_update(update_id=1))
    assert payload is not None and payload["topic"] == "root"


@pytest.mark.parametrize(
    ("update", "why"),
    [
        ({"message": {"from": {"id": 1}, "chat": {"id": 1}, "text": "hi"}}, "no update id"),
        (_update(update_id=True), "bool update id"),  # type: ignore[arg-type]
        (_update(update_id=0), "zero update id"),
        (_update(chat_id=-555, chat_type="group"), "group chat"),
        (_update(chat_id=777), "chat is not the sender"),
        (_update(topic=0), "zero topic"),
        (_update(topic="x"), "non-numeric topic"),  # type: ignore[arg-type]
        (_update(topic=True), "bool topic"),  # type: ignore[arg-type]
        ({**(_update()), "message": {"from": {}, "chat": {"id": 1}, "text": "hi"}}, "no sender"),
        ({**(_update()), "message": {"from": {"id": 1}, "chat": {}, "text": "hi"}}, "no chat"),
        ({**(_update()), "message": {**_update()["message"], "text": "  "}}, "blank text"),
        ({"update_id": 5, "edited_message": {}}, "not a message"),
    ],
)
def test_payload_rejects_unusable_updates(update: dict[str, Any], why: str) -> None:
    assert channel_request_payload(update) is None, why


def test_topic_rejects_malformed_thread_id() -> None:
    assert message_topic({}) == "root"
    assert message_topic({"message_thread_id": 3}) == "3"
    assert message_topic({"message_thread_id": 0}) is None
    assert message_topic({"message_thread_id": "3"}) is None


# --------------------------------------------------------------------------- #
# HTTP client: installation credential, exact fields, typed outcomes
# --------------------------------------------------------------------------- #


def _client(handler_fn: Any, token: str = TOKEN_A) -> ChannelGatewayClient:
    return ChannelGatewayClient(
        base_url="http://127.0.0.1:8001",
        token=token,
        transport=httpx.MockTransport(handler_fn),
    )


def _payload(**over: str) -> dict[str, str]:
    data = {
        "account": "101",
        "chat": "101",
        "topic": "root",
        "event_id": "10",
        "text": "hello",
    }
    data.update(over)
    return data


@pytest.mark.asyncio
async def test_client_posts_only_verified_fields_with_installation_bearer() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            202,
            json={
                "request_id": "ch.abc",
                "status_link": "gateway://request/ch.abc",
                "state": "admitted",
                "thread_id": "thread-1",
                "replayed": False,
            },
        )

    client = _client(respond)
    try:
        receipt = await client.submit_request(_payload())
    finally:
        await client.close()
    assert receipt == _receipt()
    request = seen[0]
    assert request.url.path == "/v1/channel/requests"
    assert request.headers["authorization"] == f"Bearer {TOKEN_A}"
    assert json.loads(request.content) == _payload()
    assert TOKEN_A not in request.content.decode()


@pytest.mark.asyncio
async def test_client_refuses_owner_override_fields_before_sending() -> None:
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(202, json={"request_id": "ch.abc", "state": "admitted"})

    client = _client(respond)
    try:
        with pytest.raises(ValueError, match="unsupported fields"):
            await client.submit_request(_payload(owner="o1.p1"))
        with pytest.raises(ValueError, match="unsupported fields"):
            await client.submit_request(_payload(context="{}"))
    finally:
        await client.close()
    assert calls == []  # nothing reached the ingress


@pytest.mark.asyncio
async def test_client_replay_returns_the_original_receipt() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202, json={"request_id": "ch.abc", "state": "admitted", "replayed": True}
        )

    client = _client(respond)
    try:
        assert (await client.submit_request(_payload())).replayed is True
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 409, 413, 422])
async def test_client_4xx_is_a_terminal_rejection(status: int) -> None:
    client = _client(lambda _request: httpx.Response(status, text="private detail"))
    try:
        with pytest.raises(ChannelRequestRejected) as exc:
            await client.submit_request(_payload())
    finally:
        await client.close()
    assert exc.value.status_code == status
    assert "private detail" not in str(exc.value)


@pytest.mark.asyncio
async def test_client_429_carries_the_provider_delay() -> None:
    client = _client(
        lambda _request: httpx.Response(429, headers={"Retry-After": "17"}, text="slow down")
    )
    try:
        with pytest.raises(ChannelRetryAfter) as exc:
            await client.submit_request(_payload())
    finally:
        await client.close()
    assert exc.value.retry_after == 17.0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 503])
async def test_client_5xx_is_unavailable(status: int) -> None:
    client = _client(lambda _request: httpx.Response(status))
    try:
        with pytest.raises(ButlerGatewayUnavailable):
            await client.submit_request(_payload())
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_client_network_error_is_unavailable() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = _client(respond)
    try:
        with pytest.raises(ButlerGatewayUnavailable):
            await client.submit_request(_payload())
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_client_without_installation_token_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BUTLER_CHANNEL_TOKEN", raising=False)
    client = ChannelGatewayClient(base_url="http://127.0.0.1:8001", token="")
    try:
        with pytest.raises(ButlerGatewayUnavailable):
            await client.submit_request(_payload())
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_read_request_is_installation_scoped() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/channel/requests/ch.abc":
            return httpx.Response(200, json={"request_id": "ch.abc", "state": "completed"})
        return httpx.Response(404, json={"detail": "Request not found."})

    client = _client(respond)
    try:
        assert (await client.read_request("ch.abc"))["state"] == "completed"
        with pytest.raises(ChannelRequestRejected) as exc:
            await client.read_request("ch.foreign")
    finally:
        await client.close()
    assert exc.value.status_code == 404


# --------------------------------------------------------------------------- #
# Handler: Butler-bound turns use the ingress, never /v1/message
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_plain_turn_goes_through_channel_not_message_api() -> None:
    channel = AsyncMock()
    channel.submit_request.return_value = _receipt()
    gateway = AsyncMock()
    handler = _handler(channel=channel, gateway=gateway)
    result = await handler.handle_update(_update(update_id=10, topic=9, text="hello"))
    assert result["status"] == "ok" and result["request_id"] == "ch.abc"
    channel.submit_request.assert_awaited_once_with(
        {
            "account": "101",
            "chat": "101",
            "topic": "9",
            "event_id": "10",
            "text": "hello",
        }
    )
    gateway.handle_message.assert_not_awaited()
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert "ch.abc" in sent
    await handler.close()


@pytest.mark.asyncio
async def test_research_turn_goes_through_channel() -> None:
    channel = AsyncMock()
    channel.submit_request.return_value = _receipt()
    gateway = AsyncMock()
    handler = _handler(channel=channel, gateway=gateway)
    result = await handler.handle_update(_update(update_id=11, text="/research planets"))
    assert result["status"] == "ok"
    assert channel.submit_request.await_args.args[0]["event_id"] == "11"
    gateway.handle_message.assert_not_awaited()
    await handler.close()


@pytest.mark.asyncio
async def test_group_and_uninvited_updates_never_reach_the_channel() -> None:
    channel = AsyncMock()
    handler = _handler(channel=channel)
    group = await handler.handle_update(_update(chat_id=-555, chat_type="group"))
    uninvited = await handler.handle_update(_update(user_id=999))
    assert group["status"] == uninvited["status"] == "rejected"
    channel.submit_request.assert_not_awaited()
    await handler.close()


@pytest.mark.asyncio
async def test_update_without_update_id_is_rejected_not_submitted() -> None:
    channel = AsyncMock()
    handler = _handler(channel=channel)
    result = await handler.handle_update(_update(update_id=None))
    assert result["status"] == "rejected"
    channel.submit_request.assert_not_awaited()
    await handler.close()


@pytest.mark.asyncio
async def test_rate_limited_turn_stays_pending() -> None:
    channel = AsyncMock()
    channel.submit_request.side_effect = ChannelRetryAfter(9)
    handler = _handler(channel=channel)
    result = await handler.handle_update(_update())
    assert result == {"status": "retry", "retry_after": 9}
    handler._adapter.send_message.assert_not_awaited()  # type: ignore[attr-defined]
    await handler.close()


@pytest.mark.asyncio
async def test_unavailable_ingress_is_an_error_not_a_success() -> None:
    channel = AsyncMock()
    channel.submit_request.side_effect = ButlerGatewayUnavailable("down")
    handler = _handler(channel=channel)
    result = await handler.handle_update(_update())
    assert result["status"] == "error"
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == GATEWAY_UNAVAILABLE_NOTICE
    await handler.close()


@pytest.mark.asyncio
async def test_terminal_rejection_is_reported_and_advances() -> None:
    channel = AsyncMock()
    channel.submit_request.side_effect = ChannelRequestRejected(403)
    handler = _handler(channel=channel)
    result = await handler.handle_update(_update())
    assert result["status"] == "rejected"
    handler._adapter.send_message.assert_awaited_once()  # type: ignore[attr-defined]
    await handler.close()


@pytest.mark.asyncio
async def test_status_reads_the_scoped_channel_receipt() -> None:
    channel = AsyncMock()
    channel.read_request.return_value = {
        "request_id": "ch.abc",
        "state": "completed",
        "last_verified_step": "the answer",
    }
    gateway = AsyncMock()
    handler = _handler(channel=channel, gateway=gateway)
    result = await handler.handle_update(_update(text="/status ch.abc"))
    assert result["status"] == "ok"
    channel.read_request.assert_awaited_once_with("ch.abc")
    gateway.task_status.assert_not_awaited()
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert "ch.abc" in sent and "completed" in sent and "the answer" in sent
    await handler.close()


@pytest.mark.asyncio
async def test_status_of_a_foreign_request_is_not_found() -> None:
    channel = AsyncMock()
    channel.read_request.side_effect = ChannelRequestRejected(404)
    handler = _handler(channel=channel)
    await handler.handle_update(_update(text="/status ch.foreign"))
    sent = handler._adapter.send_message.await_args.args[1]  # type: ignore[attr-defined]
    assert sent == "No task found for ch.foreign."
    await handler.close()


@pytest.mark.asyncio
async def test_thread_commands_are_disabled_on_a_channel() -> None:
    channel = AsyncMock()
    handler = _handler(channel=channel)
    result = await handler.handle_update(_update(text="/new Sprint"))
    assert result["status"] == "rejected"
    channel.submit_request.assert_not_awaited()
    await handler.close()


# --------------------------------------------------------------------------- #
# Poller: cursor moves only after durable acceptance/rejection
# --------------------------------------------------------------------------- #


@pytest.fixture
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return delays


def _poll_bot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: Any, **kwargs: Any
) -> TelegramBot:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    return TelegramBot(
        token="test",
        config=_config(),
        poll_db_path=str(tmp_path / "poll.db"),
        channel_client=channel,
        **kwargs,
    )


def _wire_poll(bot: TelegramBot, updates: list[dict[str, Any]]) -> None:
    bot._handler._adapter.get_updates = AsyncMock(return_value=updates)  # type: ignore[method-assign]
    bot._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    bot._running = True


@pytest.mark.asyncio
async def test_acceptance_advances_the_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast_sleep: list[float]
) -> None:
    channel = AsyncMock()
    channel.submit_request.return_value = _receipt()
    bot = _poll_bot(tmp_path, monkeypatch, channel)
    _wire_poll(bot, [_update(update_id=10)])
    try:
        assert await bot._poll_batch() == "ok"
        assert bot._offset == 11
        channel.submit_request.assert_awaited_once()
    finally:
        await bot.stop()


@pytest.mark.asyncio
async def test_unavailable_ingress_keeps_the_update_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast_sleep: list[float]
) -> None:
    channel = AsyncMock()
    channel.submit_request.side_effect = [ButlerGatewayUnavailable("down"), _receipt()]
    bot = _poll_bot(tmp_path, monkeypatch, channel)
    _wire_poll(bot, [_update(update_id=10)])
    try:
        assert await bot._poll_batch() == "transient"
        assert bot._offset is None  # nothing acknowledged
        assert await bot._poll_batch() == "ok"
        assert bot._offset == 11
        assert channel.submit_request.await_count == 2
    finally:
        await bot.stop()


@pytest.mark.asyncio
async def test_rate_limit_honours_the_provider_delay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast_sleep: list[float]
) -> None:
    channel = AsyncMock()
    channel.submit_request.side_effect = ChannelRetryAfter(17)
    bot = _poll_bot(tmp_path, monkeypatch, channel)
    _wire_poll(bot, [_update(update_id=10)])
    try:
        assert await bot._poll_batch() == "transient"
        assert bot._offset is None
        assert 17.0 in fast_sleep
    finally:
        await bot.stop()


@pytest.mark.asyncio
async def test_crash_after_acceptance_replays_the_same_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast_sleep: list[float]
) -> None:
    channel = AsyncMock()
    channel.submit_request.return_value = _receipt()
    bot = _poll_bot(tmp_path, monkeypatch, channel)
    _wire_poll(bot, [_update(update_id=10)])
    bot._persist_offset = Mock(side_effect=RuntimeError("disk unavailable"))  # type: ignore[method-assign]
    try:
        assert await bot._poll_batch() == "transient"
        assert bot._offset is None
        first = channel.submit_request.await_args.args[0]
        # The local claims table never suppresses the replay: the receipt is
        # the idempotency, so the same event is submitted again.
        rows = bot._poll_conn.execute("SELECT COUNT(*) FROM telegram_processed_updates")  # type: ignore[union-attr]
        assert int(rows.fetchone()[0]) == 0
    finally:
        bot._persist_offset = Mock()  # type: ignore[method-assign]
        await bot.stop()

    restarted_channel = AsyncMock()
    restarted_channel.submit_request.return_value = _receipt()
    restarted = _poll_bot(tmp_path, monkeypatch, restarted_channel)
    _wire_poll(restarted, [_update(update_id=10)])
    try:
        assert await restarted._poll_batch() == "ok"
        assert restarted._offset == 11
        second = restarted_channel.submit_request.await_args.args[0]
        assert second == first  # identical verified fields: same server receipt
    finally:
        await restarted.stop()


@pytest.mark.asyncio
async def test_get_me_must_match_the_expected_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    channel = AsyncMock()
    bot = TelegramBot(
        token="test",
        config=_config(),
        poll_db_path=str(tmp_path / "poll.db"),
        channel_client=channel,
        expected_bot_id="42",
    )
    adapter = bot._handler._adapter
    try:
        adapter.get_me = AsyncMock(return_value={"id": 42, "is_bot": True})  # type: ignore[method-assign]
        await bot._verify_installation()

        adapter.get_me = AsyncMock(return_value={"id": 41, "is_bot": True})  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="expected bot installation"):
            await bot._verify_installation()

        adapter.get_me = AsyncMock(return_value={"id": 42, "is_bot": False})  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="bot identity"):
            await bot._verify_installation()
    finally:
        await bot.stop()


@pytest.mark.asyncio
async def test_channel_mode_requires_an_expected_bot_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    bot = TelegramBot(
        token="test",
        config=_config(),
        poll_db_path=str(tmp_path / "poll.db"),
        channel_client=AsyncMock(),
    )
    bot._handler._adapter.get_me = AsyncMock(return_value={"id": 42, "is_bot": True})  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeError, match="TELEGRAM_EXPECTED_BOT_ID"):
            await bot._verify_installation()
    finally:
        await bot.stop()


# --------------------------------------------------------------------------- #
# End to end offline: real ingress app, real client, one durable job
# --------------------------------------------------------------------------- #


class _Butler:
    """Protocol-only Butler double: one dispatched task attributed to an agent."""

    def __init__(self) -> None:
        self.orchestrator = SimpleNamespace(_task_manager=TaskManager())
        self.calls = 0

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> ButlerTurn:
        self.calls += 1
        manager: TaskManager = self.orchestrator._task_manager
        task_id = "task-1"
        if await manager.get_task(task_id) is None:
            await manager.create_task(
                title="channel job",
                created_by="worker-1",
                input={"context": dict(context)},
                task_id=task_id,
            )
            await manager.update_status(task_id, TaskStatus.COMPLETED, output={"summary": "done"})
        scope = kwargs.get("channel_scope")
        if scope is not None and scope.on_submitted is not None:
            scope.on_submitted(task_id)
        return ButlerTurn(
            text="done",
            status="completed",
            agent=Agent(id="worker-1", name="worker", domain="research"),
            task_id=task_id,
            thread_id=context.get("thread_id"),
        )


@pytest.fixture
def ingress_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[FastAPI, GatewayStore, ThreadStore]]:
    tokens_file = tmp_path / "owner-tokens.json"
    tokens_file.write_text(
        json.dumps(
            [
                {
                    "token": "sk-owner-token-with-at-least-24-chars",
                    "caller_id": "o1.p1",
                    "role": "owner",
                }
            ]
        ),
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
    app = create_app()
    app.state.butler = service
    app.state.butler_gateway_store = store
    app.state.channel_secret = SECRET
    app.state.channel_installation_registry = InstallationRegistry(
        [
            (TOKEN_A, InstallationCredential(org="o1", provider="telegram", installation="botA")),
            (TOKEN_B, InstallationCredential(org="o1", provider="telegram", installation="botB")),
        ]
    )
    workspace = threads.create_workspace("o1.p1", "Private")
    home = threads.create_thread("o1.p1", workspace.id, "Home")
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
            account_key(SECRET, "o1", "telegram", installation, "101"),
            installation,
        )
        approve_account(
            store,
            SECRET,
            org="o1",
            provider="telegram",
            installation=installation,
            account="101",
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
                    "account": "101",
                    "chat": "101",
                    "topic": "9",
                    "profile": "home",
                    "owner": "o1.p1",
                    "thread": home.id,
                },
                {
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botB",
                    "account": "101",
                    "chat": "101",
                    "topic": "root",
                    "profile": "office",
                    "owner": "o1.p1",
                    "thread": office.id,
                },
            ),
        }
    )
    apply_channel_config(store, config, secret=SECRET, apply=True)
    try:
        yield app, store, threads
    finally:
        threads.close()
        store.close()


@pytest.mark.asyncio
async def test_poller_turn_becomes_one_durable_job(
    ingress_app: tuple[FastAPI, GatewayStore, ThreadStore],
) -> None:
    app, store, _threads = ingress_app
    client = ChannelGatewayClient(
        base_url="http://butler",
        token=TOKEN_A,
        transport=httpx.ASGITransport(app=app),
    )
    handler = _handler(channel=client)
    try:
        update = _update(update_id=10, topic=9, text="plan the sprint")
        first = await handler.handle_update(update)
        assert first["status"] == "ok", first
        request_id = first["request_id"]

        # A crash before the cursor commit replays the same update: the
        # ingress returns the original receipt and creates no second job.
        second = await handler.handle_update(update)
        assert second["request_id"] == request_id

        rows = store.connection.execute("SELECT * FROM channel_inbox").fetchall()
        assert len(rows) == 1
        assert rows[0]["event_key"] == "10"  # update_id carried
        assert rows[0]["task_text"] == "plan the sprint"

        # The durable job runs exactly once through the supervised consumer.
        butler = _Butler()
        consumer = ChannelJobConsumer(store, butler)
        assert await consumer.run_once() is True
        assert await consumer.run_once() is False
        assert butler.calls == 1
        finished = store.get_request(request_id)
        assert finished is not None and finished.state == "completed"
    finally:
        await client.close()
        await handler.close()


@pytest.mark.asyncio
async def test_two_bots_admit_the_same_sender_and_update_separately(
    ingress_app: tuple[FastAPI, GatewayStore, ThreadStore],
) -> None:
    app, store, _threads = ingress_app
    bot_a = ChannelGatewayClient(
        base_url="http://butler", token=TOKEN_A, transport=httpx.ASGITransport(app=app)
    )
    bot_b = ChannelGatewayClient(
        base_url="http://butler", token=TOKEN_B, transport=httpx.ASGITransport(app=app)
    )
    try:
        home = await bot_a.submit_request(
            channel_request_payload(_update(update_id=10, topic=9)) or {}
        )
        work = await bot_b.submit_request(channel_request_payload(_update(update_id=10)) or {})
        assert home.request_id != work.request_id
        assert home.thread_id != work.thread_id
        with pytest.raises(ChannelRequestRejected) as exc:
            await bot_a.read_request(work.request_id)
        assert exc.value.status_code == 404
    finally:
        await bot_a.close()
        await bot_b.close()
    records = [store.get_request(ref) for ref in (home.request_id, work.request_id)]
    assert [record.installation_id for record in records if record is not None] == [
        "botA",
        "botB",
    ]

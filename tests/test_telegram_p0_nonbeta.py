"""P0 nonbeta hardening: allowlist, durable offset, Markdown fallback.

Hermetic: Telegram transport is mocked at adapter/handler level, following
``test_beta_telegram_polling.py`` / ``test_telegram_error_privacy.py`` patterns.
No live poller, no network, no real token.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from agency.telegram.adapter import TelegramAdapter
from agency.telegram.config import TelegramConfig
from agency.telegram.handler import TelegramHandler
from telegram_bot import TelegramBot

INVITED = [101]


def _nonbeta_config(**over: Any) -> TelegramConfig:
    args: dict[str, Any] = {"bot_token": "test", "beta_mode": False, "allowed_user_ids": INVITED}
    args.update(over)
    return TelegramConfig(**args)


def _handler(
    config: TelegramConfig | None = None,
) -> tuple[TelegramHandler, Any]:
    butler = AsyncMock()
    butler.handle_message.return_value = "ok"
    handler = TelegramHandler(config or _nonbeta_config(), butler=butler)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    return handler, butler


def _update(
    user_id: int, text: str, *, chat_id: int | None = None, chat_type: str = "private"
) -> dict[str, Any]:
    return {
        "message": {
            "from": {"id": user_id},
            "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
            "text": text,
        }
    }


# --- config: TELEGRAM_ALLOWED_USER_IDS parsed in nonbeta too ---


def test_nonbeta_parses_env_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "101, 202")
    cfg = TelegramConfig(bot_token="t", beta_mode=False)
    assert cfg.allowed_user_ids == frozenset({101, 202})


def test_nonbeta_empty_env_allowlist_stays_empty_for_dev_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    cfg = TelegramConfig(bot_token="t", beta_mode=False)
    assert cfg.allowed_user_ids == frozenset()


def test_nonbeta_rejects_malformed_env_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "101,abc")
    with pytest.raises(ValueError, match="TELEGRAM_ALLOWED_USER_IDS"):
        TelegramConfig(bot_token="t", beta_mode=False)


def test_require_allowlist_flag_refuses_empty_nonbeta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENCY_REQUIRE_TELEGRAM_ALLOWLIST", "1")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    with pytest.raises(ValueError, match="TELEGRAM_ALLOWED_USER_IDS"):
        TelegramConfig(bot_token="t", beta_mode=False)
    cfg = TelegramConfig(bot_token="t", beta_mode=False, allowed_user_ids=INVITED)
    assert cfg.allowed_user_ids == frozenset(INVITED)


# --- handler: nonbeta allowlist enforced silently, before any side effect ---


@pytest.mark.asyncio
async def test_nonbeta_unauthorized_private_user_silently_dropped() -> None:
    handler, butler = _handler()
    profile_spy = Mock(return_value=None)
    handler._profiles.get_name = profile_spy  # type: ignore[method-assign]
    result = await handler.handle_update(_update(999, "hello"))
    assert result["status"] == "rejected"
    butler.handle_message.assert_not_awaited()
    handler._adapter.send_message.assert_not_awaited()  # type: ignore[attr-defined]
    profile_spy.assert_not_called()
    await handler.close()


@pytest.mark.asyncio
async def test_nonbeta_unauthorized_group_user_silently_dropped() -> None:
    handler, butler = _handler()
    result = await handler.handle_update(_update(999, "hello", chat_id=555, chat_type="group"))
    assert result["status"] == "rejected"
    butler.handle_message.assert_not_awaited()
    handler._adapter.send_message.assert_not_awaited()  # type: ignore[attr-defined]
    await handler.close()


@pytest.mark.asyncio
async def test_nonbeta_authorized_group_user_passes_with_group_scope() -> None:
    handler, butler = _handler()
    result = await handler.handle_update(_update(101, "hello", chat_id=555, chat_type="group"))
    assert result["status"] == "ok"
    assert butler.handle_message.await_args.args[1] == "telegram:chat:555:user:101"
    await handler.close()


@pytest.mark.asyncio
async def test_nonbeta_authorized_private_user_happy_path() -> None:
    handler, butler = _handler()
    result = await handler.handle_update(_update(101, "hello"))
    assert result["status"] == "ok"
    assert butler.handle_message.await_args.args[1] == "telegram:101"
    handler._adapter.send_message.assert_awaited_once_with(101, "ok")  # type: ignore[attr-defined]
    await handler.close()


@pytest.mark.asyncio
async def test_nonbeta_process_message_unauthorized_never_reaches_butler() -> None:
    handler, butler = _handler()
    with pytest.raises(ValueError, match="not authorized"):
        await handler.process_message(_update(999, "hello")["message"])
    butler.handle_message.assert_not_awaited()
    await handler.close()


# --- durable poll offset in nonbeta (same SQLite store as beta) ---


def _make_nonbeta_bot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, poll_db: str) -> TelegramBot:
    monkeypatch.setenv("REMEX_PROFILE_DB_PATH", str(tmp_path / "profiles.db"))
    cfg = _nonbeta_config()
    bot = TelegramBot(token="test", config=cfg, poll_db_path=poll_db)
    bot._butler = AsyncMock()  # type: ignore[method-assign]
    bot._butler.stop = AsyncMock()
    bot._orchestrator = AsyncMock()  # type: ignore[method-assign]
    bot._orchestrator.stop = AsyncMock()
    return bot


def _poll_state(db_path: str) -> int | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT next_offset FROM telegram_poll_state WHERE key='offset'"
        ).fetchone()
    return int(row[0]) if row else None


@pytest.mark.asyncio
async def test_nonbeta_offset_survives_restart_without_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = str(tmp_path / "poll.db")
    update10 = {"update_id": 10, **_update(101, "hello")}
    update11 = {"update_id": 11, **_update(101, "again")}

    bot = _make_nonbeta_bot(tmp_path, monkeypatch, db_path)
    butler = AsyncMock()
    butler.handle_message.return_value = "ok"
    bot._handler._butler = butler
    bot._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    bot._handler._adapter.get_updates = AsyncMock(return_value=[update10])  # type: ignore[method-assign]
    bot._running = True
    assert await bot._poll_batch() == "ok"
    assert butler.handle_message.await_count == 1
    assert bot._offset == 11
    assert _poll_state(db_path) == 11
    await bot.stop()

    restarted = _make_nonbeta_bot(tmp_path, monkeypatch, db_path)
    assert restarted._offset == 11
    butler2 = AsyncMock()
    butler2.handle_message.return_value = "ok"
    restarted._handler._butler = butler2
    restarted._handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]
    # Telegram redelivers the unconfirmed window after restart: update 10
    # must be a no-op (already < offset), update 11 handled exactly once.
    restarted._handler._adapter.get_updates = AsyncMock(return_value=[update10, update11])  # type: ignore[method-assign]
    restarted._running = True
    assert await restarted._poll_batch() == "ok"
    assert butler2.handle_message.await_count == 1
    assert restarted._offset == 12
    assert _poll_state(db_path) == 12
    await restarted.stop()


# --- Markdown poison-pill fallback in the adapter ---


def _adapter_with_transport(handler: Any) -> tuple[TelegramAdapter, list[dict[str, Any]]]:
    payloads: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return handler(request, payloads)

    adapter = TelegramAdapter(TelegramConfig(bot_token="FAKE_TOKEN"))
    adapter._client = httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        base_url="https://api.telegram.org/botFAKE_TOKEN",
    )
    return adapter, payloads


@pytest.mark.asyncio
@pytest.mark.parametrize("first_status", [400, 200])
async def test_send_message_markdown_parse_failure_retries_plain_once(first_status: int) -> None:
    def respond(_request: httpx.Request, payloads: list[dict[str, Any]]) -> httpx.Response:
        if len(payloads) == 1:
            return httpx.Response(
                first_status,
                json={
                    "ok": False,
                    "description": "Bad Request: can't parse entities: Character '_' is reserved",
                },
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    adapter, payloads = _adapter_with_transport(respond)
    try:
        result = await adapter.send_message(123, "hello _world_ *bad")
    finally:
        await adapter.close()
    assert result == {"message_id": 7}
    assert len(payloads) == 2  # exactly one user-visible reply (the plain retry)
    assert payloads[0].get("parse_mode") == "Markdown"
    assert "parse_mode" not in payloads[1]
    assert payloads[1]["text"] == payloads[0]["text"] == "hello _world_ *bad"
    assert payloads[1]["chat_id"] == payloads[0]["chat_id"] == "123"


@pytest.mark.asyncio
async def test_send_message_non_parse_400_does_not_retry_plain() -> None:
    def respond(_request: httpx.Request, _payloads: list[dict[str, Any]]) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

    adapter, payloads = _adapter_with_transport(respond)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await adapter.send_message(123, "hello")
    finally:
        await adapter.close()
    assert len(payloads) == 1


# --- launcher (scripts/run_telegram_bot.py) allowlist fail-fast ---


def _load_launcher() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / "run_telegram_bot.py"
    spec = importlib.util.spec_from_file_location("run_telegram_bot", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_launcher_refuses_empty_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher()
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    with pytest.raises(RuntimeError, match="TELEGRAM_ALLOWED_USER_IDS"):
        launcher.assert_allowlist_configured()


def test_launcher_accepts_nonempty_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher()
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "101, 202")
    launcher.assert_allowlist_configured()


def test_launcher_refuses_malformed_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher()
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "101,abc")
    with pytest.raises(RuntimeError, match="TELEGRAM_ALLOWED_USER_IDS"):
        launcher.assert_allowlist_configured()


# --- direct bot entry point honours AGENCY_REQUIRE_TELEGRAM_ALLOWLIST ---


@pytest.mark.asyncio
async def test_bot_main_refuses_empty_allowlist_when_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import telegram_bot

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic")
    monkeypatch.setenv("AGENCY_REQUIRE_TELEGRAM_ALLOWLIST", "1")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    monkeypatch.delenv("AGENCY_BETA_MODE", raising=False)
    # Belt and braces: even if construction unexpectedly succeeds, start/stop
    # are mocked so this test can never enter the real poll loop.
    monkeypatch.setattr(
        telegram_bot.TelegramBot,
        "start",
        AsyncMock(side_effect=KeyboardInterrupt),
    )
    monkeypatch.setattr(telegram_bot.TelegramBot, "stop", AsyncMock())
    with pytest.raises(SystemExit):
        await telegram_bot.main()

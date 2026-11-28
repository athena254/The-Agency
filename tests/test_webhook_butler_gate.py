"""B-12: beta webhook stays disabled; polling-only beta remains the safe path."""

from __future__ import annotations

import pytest

from agency.telegram.config import TelegramConfig
from agency.telegram.handler import TelegramHandler
from agency.telegram.server import create_app


def _beta_config() -> TelegramConfig:
    return TelegramConfig(
        bot_token="test",
        beta_mode=True,
        allowed_user_ids=[101],
        webhook_secret="test",
    )


def test_beta_webhook_refuses_startup_without_handler() -> None:
    with pytest.raises(ValueError, match="webhook"):
        create_app(_beta_config())


def test_beta_webhook_refuses_startup_without_butler() -> None:
    config = _beta_config()
    with pytest.raises(ValueError, match="webhook"):
        create_app(config, TelegramHandler(config))


def test_beta_webhook_refuses_startup_even_with_live_butler() -> None:
    """Polling-only beta must keep webhook disabled (docs/BETA_GAPS.md B-12)."""

    class _Butler:
        async def handle_message(self, *_args: object, **_kwargs: object) -> str:
            return "stub"

    config = _beta_config()
    handler = TelegramHandler(config, butler=_Butler())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="polling"):
        create_app(config, handler)


def test_nonbeta_webhook_without_butler_is_unchanged() -> None:
    config = TelegramConfig(bot_token="test", webhook_secret="test")
    app = create_app(config)
    assert any(route.path == "/telegram/webhook" for route in app.routes)

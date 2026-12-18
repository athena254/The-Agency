"""Telegram channel adapter over the platform-neutral webhook contract.

Credentials, token verification and delivery live in the owning channel
adapter; this module only normalizes raw updates and renders a structured
Butler receipt. Slack/WhatsApp/Discord can reuse the same contract later.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from agency.gateway import InboundMessage, OutboundMessage
from agency.gateway.bridge import TurnReceipt
from agency.gateway.webhook import WebhookAdapter

SendHook = Callable[[OutboundMessage], Awaitable[None]]


class TelegramAdapter(WebhookAdapter):
    """Telegram normalization + structured receipt rendering (no network)."""

    def __init__(
        self,
        *,
        send_hook: SendHook | None = None,
        normalize: Callable[[dict[str, Any]], InboundMessage | None] | None = None,
    ) -> None:
        super().__init__(
            "telegram", normalize=normalize or self._default_normalize, send_hook=send_hook
        )

    @staticmethod
    def _required_id(container: dict[str, Any]) -> str | None:
        """A provider ID as text, or None when it is absent or blank."""
        value = container.get("id")
        if value is None or isinstance(value, bool):
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _default_normalize(raw: dict[str, Any]) -> InboundMessage | None:
        message = raw.get("message") if isinstance(raw, dict) else None
        if not isinstance(message, dict):
            return None
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        raw_chat, raw_sender = message.get("chat"), message.get("from")
        chat: dict[str, Any] = raw_chat if isinstance(raw_chat, dict) else {}
        sender: dict[str, Any] = raw_sender if isinstance(raw_sender, dict) else {}
        sender_id = TelegramAdapter._required_id(sender)
        channel_id = TelegramAdapter._required_id(chat)
        if sender_id is None or channel_id is None:
            # A missing provider ID is not an identity: never substitute "unknown".
            return None
        return InboundMessage(
            platform="telegram",
            sender_id=sender_id,
            channel_id=channel_id,
            text=text.strip(),
            raw=raw,
            metadata={"update_id": raw.get("update_id")},
        )

    def receipt_message(self, receipt: TurnReceipt, *, channel_id: str) -> OutboundMessage:
        """Render one admitted turn; structured fields stay machine-readable."""
        return OutboundMessage(
            platform=self.platform,
            channel_id=channel_id,
            text=receipt.reply_text,
            metadata={
                "request_id": receipt.request_id,
                "status_link": receipt.status_link,
                "state": receipt.state,
                "task_id": receipt.task_id,
                "agent_id": receipt.agent_id,
                "replayed": receipt.replayed,
            },
        )


__all__ = ["TelegramAdapter"]

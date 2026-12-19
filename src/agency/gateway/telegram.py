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

__all__ = [
    "TelegramAdapter",
    "channel_request_payload",
    "message_topic",
]


def _positive_int(value: Any) -> int | None:
    """A Telegram ID as an int, or None when it is absent/bool/nonpositive."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def message_topic(message: dict[str, Any]) -> str | None:
    """Topic ID as text for one message: ``root`` when Telegram sent none.

    ``None`` means Telegram sent an unusable thread id; the caller rejects the
    update instead of silently routing it to the root topic.
    """
    raw = message.get("message_thread_id")
    if raw is None:
        return "root"
    topic = _positive_int(raw)
    return None if topic is None else str(topic)


def channel_request_payload(update: dict[str, Any]) -> dict[str, str] | None:
    """A verified private text update as private-channel-ingress fields.

    Returns exactly what Telegram itself verified - sender account, chat,
    topic, update ID and text - or None when the update is not a usable
    private text message (missing IDs are never replaced with "unknown").
    Owner, thread, style, workspace and destination are not part of this
    payload: the ingress derives them from the installation credential.
    """
    if not isinstance(update, dict):
        return None
    update_id = _positive_int(update.get("update_id"))
    message = update.get("message")
    if update_id is None or not isinstance(message, dict):
        return None
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    raw_sender, raw_chat = message.get("from"), message.get("chat")
    sender: dict[str, Any] = raw_sender if isinstance(raw_sender, dict) else {}
    chat: dict[str, Any] = raw_chat if isinstance(raw_chat, dict) else {}
    account = _positive_int(sender.get("id"))
    chat_id = _positive_int(chat.get("id"))
    if account is None or chat_id is None or chat_id != account:
        # Group/supergroup ids never match the sender; a private chat does.
        return None
    chat_type = chat.get("type")
    if chat_type is not None and chat_type != "private":
        return None
    topic = message_topic(message)
    if topic is None:
        return None
    return {
        "account": str(account),
        "chat": str(chat_id),
        "topic": topic,
        "event_id": str(update_id),
        "text": text,
    }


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

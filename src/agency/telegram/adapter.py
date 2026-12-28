"""Telegram Bot API adapter."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import structlog

from agency.telegram.config import TelegramConfig
from agency.telegram.formatting import markdown_to_telegram_html, split_html_for_delivery

logger = structlog.get_logger(__name__)


def _object_result(data: Any) -> dict[str, Any]:
    """Return ``data["result"]`` when it is a JSON object, else fail loudly.

    A malformed Bot API reply is a contract violation, not a programming
    error: raise ``ValueError`` so callers classify it as bad upstream data.
    The message never includes the response body (it can carry chat content).
    """
    result = data["result"]
    if not isinstance(result, dict):
        # ruff: TRY004 wants TypeError here, but a malformed Bot API reply is
        # bad upstream data, not a caller passing the wrong type.
        raise ValueError("Telegram API result must be an object")  # noqa: TRY004
    return result


def _is_parse_entities_failure(response: httpx.Response) -> bool:
    """True only for a Bot API parse-entities rejection (400 or ``ok: false``).

    The description is inspected solely for the parse/entities markers and is
    never logged or included in errors (it can quote message characters).
    """
    if response.status_code != 400 and not (200 <= response.status_code < 300):
        return False
    try:
        data = response.json()
    except (TypeError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if response.status_code < 300 and data.get("ok") is not False:
        return False
    description = data.get("description")
    if not isinstance(description, str):
        return False
    lowered = description.lower()
    return "parse" in lowered and "entit" in lowered


def _checked_data(response: httpx.Response) -> dict[str, Any]:
    """Validate a Bot API reply without exposing the token URL or body.

    Bot API URLs contain the token; an ordinary httpx status exception prints
    that URL. A sanitized response preserves the status for poller handling.
    """
    if response.status_code < 200 or response.status_code >= 300:
        safe_request = httpx.Request("GET", "https://api.telegram.org/")
        safe_response = httpx.Response(response.status_code, request=safe_request)
        raise httpx.HTTPStatusError(
            f"Telegram API HTTP status {response.status_code}",
            request=safe_request,
            response=safe_response,
        )
    try:
        data = response.json()
    except (TypeError, ValueError):
        raise ValueError("Telegram API response is invalid JSON") from None
    if not isinstance(data, dict):
        # Malformed upstream JSON is a protocol error, not a caller type error.
        raise ValueError("Telegram API response must be an object")  # noqa: TRY004
    return data


class TelegramAdapter:
    """Async adapter for the Telegram Bot API.

    Supports sending messages, getting updates, and managing webhooks.
    """

    def __init__(self, config: TelegramConfig) -> None:
        self._config = config
        self._client: httpx.AsyncClient | None = None
        self._log = structlog.get_logger(__name__)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._config.api_url,
                timeout=self._config.timeout,
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def get_me(self) -> dict[str, Any]:
        """Get bot info."""
        client = await self._get_client()
        resp = await client.get("/getMe")
        data = _checked_data(resp)
        if not data.get("ok"):
            raise RuntimeError("Telegram API request was rejected")
        return _object_result(data)

    async def set_my_commands(self, commands: list[dict[str, str]]) -> bool:
        """Register the bot's command menu (Telegram setMyCommands)."""
        client = await self._get_client()
        resp = await client.post("/setMyCommands", json={"commands": commands})
        data = _checked_data(resp)
        if not data.get("ok"):
            raise RuntimeError("Telegram API request was rejected")
        return data.get("result") is True

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        parse_mode: str | None = None,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        """Send a message to a chat.

        Legacy-Markdown poison pill (P0-3): if Telegram rejects a chunk with
        a parse-entities 400, retry that same chunk exactly once as plain
        text (``parse_mode`` omitted) so one malformed reply cannot wedge
        the poller offset forever. Other failures propagate unchanged.
        """
        effective_parse_mode = parse_mode or self._config.parse_mode
        # Format & split long messages
        if effective_parse_mode == "HTML":
            formatted = markdown_to_telegram_html(text)
            chunks = split_html_for_delivery(formatted, self._config.max_message_length)
            plain_chunks = self._split_message(text, self._config.max_message_length)
        else:
            chunks = self._split_message(text, self._config.max_message_length)
            plain_chunks = chunks
        results = []
        for idx, chunk in enumerate(chunks):
            client = await self._get_client()
            plain_retry = False
            while True:
                current_text = (
                    plain_chunks[idx] if plain_retry and idx < len(plain_chunks) else chunk
                )
                payload: dict[str, Any] = {
                    "chat_id": str(chat_id),
                    "text": current_text,
                    "disable_web_page_preview": disable_web_page_preview,
                }
                if effective_parse_mode and not plain_retry:
                    payload["parse_mode"] = effective_parse_mode

                resp = await client.post("/sendMessage", json=payload)
                if effective_parse_mode and not plain_retry and _is_parse_entities_failure(resp):
                    plain_retry = True
                    # Never log chat ids: they are recipient identifiers.
                    self._log.warning(
                        "telegram_send_parse_entities_fallback",
                        chunk_length=len(chunk),
                    )
                    continue
                data = _checked_data(resp)
                if not data.get("ok"):
                    raise RuntimeError("Telegram API request was rejected")
                results.append(data["result"])
                break
            # Small delay between chunks to avoid rate limits
            if len(chunks) > 1:
                await asyncio.sleep(0.5)

        return results[-1] if results else {}

    async def get_updates(
        self,
        offset: int | None = None,
        limit: int = 100,
        timeout: int = 30,
    ) -> list[dict[str, Any]]:
        """Poll for new updates."""
        client = await self._get_client()
        params: dict[str, Any] = {"limit": limit, "timeout": timeout}
        if offset is not None:
            params["offset"] = offset

        # Telegram may hold the request for the full long-poll interval.
        # Allow network/processing overhead beyond that interval, without
        # lengthening the timeouts for other Bot API methods.
        poll_timeout = httpx.Timeout(
            self._config.timeout,
            read=max(self._config.timeout, timeout + 15.0),
        )
        resp = await client.get("/getUpdates", params=params, timeout=poll_timeout)
        data = _checked_data(resp)
        if not data.get("ok"):
            raise RuntimeError("Telegram API request was rejected")
        results = data.get("result", [])
        # getUpdates must return a JSON array of update objects. Reject a
        # malformed payload (scalar, object, or non-object members) without
        # putting the response body in the error or any log line.
        if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
            raise ValueError("Telegram API result must be a list of objects")
        return results

    async def set_webhook(self, url: str, secret_token: str | None = None) -> bool:
        """Set webhook URL."""
        client = await self._get_client()
        payload: dict[str, Any] = {"url": url}
        if secret_token:
            payload["secret_token"] = secret_token

        resp = await client.post("/setWebhook", json=payload)
        data = _checked_data(resp)
        return data.get("ok") is True

    async def delete_webhook(self) -> bool:
        """Delete webhook."""
        client = await self._get_client()
        resp = await client.post("/deleteWebhook")
        data = _checked_data(resp)
        return data.get("ok") is True

    @staticmethod
    def _split_message(text: str, max_length: int) -> list[str]:
        """Split a long message into chunks."""
        if len(text) <= max_length:
            return [text]

        chunks = []
        while text:
            if len(text) <= max_length:
                chunks.append(text)
                break
            # Find a good break point
            break_at = text.rfind("\n", 0, max_length)
            if break_at < max_length // 2:
                break_at = max_length
            chunks.append(text[:break_at])
            text = text[break_at:].lstrip()
        return chunks

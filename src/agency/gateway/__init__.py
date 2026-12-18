"""Multi-platform gateway foundation for The Agency.

Agency's Butler already fronts HTTP/Telegram. This package adds a small,
platform-agnostic adapter/router layer so additional platforms (Discord,
Slack, WhatsApp, Matrix, ...) can be plugged in without touching Butler or
the orchestrator. Each adapter normalizes its native payload into the common
:class:`InboundMessage` shape; the router dispatches to a single handler.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class InboundMessage:
    """A normalized inbound message from any platform."""

    platform: str
    sender_id: str
    channel_id: str
    text: str
    raw: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class OutboundMessage:
    """A normalized outbound reply.

    ``installation`` names the bot/workspace/business number the reply must
    leave through; empty keeps the legacy single-adapter-per-platform call.
    """

    platform: str
    channel_id: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    installation: str = ""


MessageHandler = Callable[[InboundMessage], Awaitable[OutboundMessage | None]]


class GatewayAdapter(Protocol):
    """Contract every platform adapter implements."""

    platform: str

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def send(self, message: OutboundMessage) -> None: ...

    def normalize(self, raw: dict[str, Any]) -> InboundMessage | None: ...


class GatewayRouter:
    """Holds adapters keyed by (platform, installation) and routes messages.

    One platform can host several installations (two Telegram bots, a Slack
    workspace and its app), so an adapter is addressed by the pair. Legacy
    calls that name only a platform keep working while exactly one adapter is
    registered for it; with more than one, the platform-only call is
    ambiguous and is rejected instead of guessing.
    """

    def __init__(self, handler: MessageHandler) -> None:
        self._handler = handler
        self._adapters: dict[tuple[str, str], GatewayAdapter] = {}

    def register(self, adapter: GatewayAdapter, installation: str | None = None) -> None:
        """Register one adapter for its (platform, installation) identity.

        The installation comes from the explicit argument or the adapter's
        own ``installation`` attribute. A duplicate installation-scoped
        registration is rejected; an unscoped legacy registration keeps the
        historical replace-the-single-adapter behavior.
        """
        if installation is None:
            installation = getattr(adapter, "installation", "") or ""
        if not isinstance(installation, str):
            raise TypeError("installation must be a string")
        key = (adapter.platform, installation)
        if key in self._adapters and installation:
            raise ValueError(
                f"duplicate adapter registration for {adapter.platform}/{installation}"
            )
        self._adapters[key] = adapter

    def get(self, platform: str, installation: str | None = None) -> GatewayAdapter | None:
        """Resolve one adapter; platform-only lookup must be unambiguous."""
        if installation is not None:
            return self._adapters.get((platform, installation))
        matches = [adapter for (name, _), adapter in self._adapters.items() if name == platform]
        if len(matches) > 1:
            raise ValueError(f"ambiguous adapter for platform {platform}")
        return matches[0] if matches else None

    @property
    def platforms(self) -> list[str]:
        return sorted({platform for platform, _ in self._adapters})

    async def start_all(self) -> None:
        for adapter in self._adapters.values():
            await adapter.start()

    async def stop_all(self) -> None:
        for adapter in self._adapters.values():
            await adapter.stop()

    async def handle_raw(
        self, platform: str, raw: dict[str, Any], installation: str | None = None
    ) -> OutboundMessage | None:
        adapter = self.get(platform, installation)
        if adapter is None:
            return None
        inbound = adapter.normalize(raw)
        if inbound is None:
            return None
        reply = await self._handler(inbound)
        if reply is not None and reply.platform == platform:
            await adapter.send(reply)
        return reply

    async def send(self, message: OutboundMessage) -> None:
        adapter = self.get(message.platform, message.installation or None)
        if adapter is not None:
            await adapter.send(message)

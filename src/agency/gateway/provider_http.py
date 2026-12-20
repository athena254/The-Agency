"""Dedicated provider webhook HTTP app.

Only provider endpoints are mounted here - never the Butler application: a
provider webhook is unauthenticated-by-bearer input and must not share the
owner surface. Bodies are bounded before parsing and every request runs under
a deadline, so work that cannot finish inside the provider's acknowledgement
window is answered truthfully instead of hanging.

Two composition styles share this module:

* Slack and Discord hooks are mounted by this factory (their handlers verify
  the raw body against the installation's secret or public key);
* the WhatsApp router is mounted by its caller after ``create_provider_app``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Final, Protocol

import structlog
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from agency.gateway.discord import DiscordInteractions, DiscordReply
from agency.gateway.slack import SlackCommands, SlackReply

__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_REQUEST_TIMEOUT_S",
    "MAX_PROVIDER_BODY_BYTES",
    "PROVIDER_HANDLING_TIMEOUT_S",
    "create_provider_app",
    "read_bounded_body",
]

DEFAULT_MAX_BODY_BYTES = 64 * 1024
# Slack and Discord acknowledge within three seconds; leave margin.
DEFAULT_REQUEST_TIMEOUT_S = 2.5
MAX_PROVIDER_BODY_BYTES: Final = 1_000_000
PROVIDER_HANDLING_TIMEOUT_S: Final = 10.0

log = structlog.get_logger(__name__)


class _ProviderReply(Protocol):
    @property
    def body(self) -> dict[str, Any] | None: ...

    @property
    def status_code(self) -> int: ...


async def read_bounded_body(request: Request) -> bytes:
    """Read the exact raw body, bounded by the app limit; over-limit is 413.

    The declared length is checked first (fail fast), then the streamed body
    is counted chunk by chunk, so a missing or lying Content-Length cannot
    allocate more than the limit.
    """
    limit = int(getattr(request.app.state, "provider_body_limit", MAX_PROVIDER_BODY_BYTES))
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="invalid content length"
            ) from None
        if length < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="invalid content length"
            )
        if length > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="request body too large",
            )
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="request body too large",
            )
    return bytes(body)


def _response(reply: _ProviderReply) -> Response:
    if reply.body is None:
        return Response(status_code=reply.status_code)
    return JSONResponse(status_code=reply.status_code, content=reply.body)


def _slack_unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={
            "response_type": "ephemeral",
            "text": "The Agency is unavailable right now; try again.",
        },
    )


def _discord_unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={
            "type": 4,
            "data": {
                "content": "The Agency is unavailable right now; try again.",
                "flags": 64,
                "allowed_mentions": {"parse": []},
            },
        },
    )


def create_provider_app(
    *,
    slack: SlackCommands | None = None,
    discord: DiscordInteractions | None = None,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
    body_limit: int | None = None,
    handling_timeout_s: float | None = None,
) -> FastAPI:
    """Build the provider-only app; nothing is enabled unless passed in."""
    limit = body_limit if body_limit is not None else max_body_bytes
    timeout = handling_timeout_s if handling_timeout_s is not None else request_timeout_s
    if type(limit) is not int or limit < 1:
        raise ValueError("body limit must be a positive int")
    if not isinstance(timeout, int | float) or isinstance(timeout, bool) or not 0 < timeout <= 120:
        raise ValueError("handling timeout out of range")
    app = FastAPI(
        title="Agency provider webhooks",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.slack_commands = slack
    app.state.discord_interactions = discord
    app.state.max_body_bytes = limit
    app.state.request_timeout_s = float(timeout)
    app.state.provider_body_limit = limit
    app.state.provider_handling_timeout_s = float(timeout)

    @app.middleware("http")
    async def _bounded_handling(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            async with asyncio.timeout(float(timeout)):
                return await call_next(request)
        except TimeoutError:
            return JSONResponse(
                {"detail": "provider request timed out"},
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            )

    # Hooks get a slightly smaller budget than the middleware backstop so
    # their honest "unavailable" answer always wins the race.
    hook_timeout_s = max(0.05, float(timeout) * 0.8)

    @app.post("/hooks/slack/{installation}")
    async def slack_hook(installation: str, request: Request) -> Response:
        service = getattr(request.app.state, "slack_commands", None)
        if not isinstance(service, SlackCommands):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Provider webhooks are not initialised.",
            )
        try:
            async with asyncio.timeout(hook_timeout_s):
                raw_body = await read_bounded_body(request)
                reply: SlackReply = await asyncio.to_thread(
                    service.handle,
                    installation,
                    timestamp=request.headers.get("x-slack-request-timestamp"),
                    signature=request.headers.get("x-slack-signature"),
                    raw_body=raw_body,
                )
        except TimeoutError:
            # The provider retries; the REF makes a retry converge on one
            # request, so an honest "unavailable" is safer than hanging.
            log.warning("provider.slack_timeout", installation=installation)
            return _slack_unavailable()
        return _response(reply)

    @app.post("/hooks/discord/{installation}")
    async def discord_hook(installation: str, request: Request) -> Response:
        service = getattr(request.app.state, "discord_interactions", None)
        if not isinstance(service, DiscordInteractions):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Provider webhooks are not initialised.",
            )
        try:
            async with asyncio.timeout(hook_timeout_s):
                raw_body = await read_bounded_body(request)
                reply: DiscordReply = await asyncio.to_thread(
                    service.handle,
                    installation,
                    timestamp=request.headers.get("x-signature-timestamp"),
                    signature=request.headers.get("x-signature-ed25519"),
                    raw_body=raw_body,
                )
        except TimeoutError:
            # The provider retries; the interaction ID makes a retry converge
            # on one request, so an honest "unavailable" is safer than hanging.
            log.warning("provider.discord_timeout", installation=installation)
            return _discord_unavailable()
        return _response(reply)

    return app

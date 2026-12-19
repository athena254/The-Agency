"""Dedicated provider webhook HTTP app.

Only the provider endpoints are mounted here - never the Butler application:
a provider webhook is unauthenticated-by-bearer input and must not share the
owner surface. Bodies are bounded before parsing and every request runs under
a deadline, so a request that cannot finish inside the provider's
acknowledgement window (three seconds for Slack and Discord) is answered
truthfully instead of hanging.

The hook path selects a candidate verification key only: each handler
verifies the raw body against that installation's configured secret or
public key and then requires the payload's identity to match the same
installation.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

import structlog
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from agency.gateway.discord import DiscordInteractions, DiscordReply
from agency.gateway.slack import SlackCommands, SlackReply

__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_REQUEST_TIMEOUT_S",
    "create_provider_app",
]

DEFAULT_MAX_BODY_BYTES = 64 * 1024
# Slack and Discord acknowledge within three seconds; leave margin.
DEFAULT_REQUEST_TIMEOUT_S = 2.5

log = structlog.get_logger(__name__)


class _BodyTooLarge(Exception):
    """The request body exceeds the configured bound."""


class _MalformedBody(Exception):
    """The declared body length is not a usable number."""


class _ProviderReply(Protocol):
    body: dict[str, Any] | None
    status_code: int


async def _read_bounded_body(request: Request, limit: int) -> bytes:
    """Read the raw body, refusing more than ``limit`` bytes.

    The declared length is checked first (fail fast), then the streamed size
    is re-counted: a lying Content-Length cannot smuggle a larger body.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise _MalformedBody from None
        if length < 0:
            raise _MalformedBody
        if length > limit:
            raise _BodyTooLarge
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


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
) -> FastAPI:
    """Build the provider-only app; nothing is enabled unless passed in."""
    if type(max_body_bytes) is not int or max_body_bytes < 1:
        raise ValueError("max_body_bytes must be a positive int")
    if (
        not isinstance(request_timeout_s, int | float)
        or isinstance(request_timeout_s, bool)
        or request_timeout_s <= 0
    ):
        raise ValueError("request_timeout_s must be a positive number")
    app = FastAPI(title="Agency provider webhooks", version="0.1.0")
    app.state.slack_commands = slack
    app.state.discord_interactions = discord
    app.state.max_body_bytes = max_body_bytes
    app.state.request_timeout_s = float(request_timeout_s)

    @app.post("/hooks/slack/{installation}")
    async def slack_hook(installation: str, request: Request) -> Response:
        service = getattr(request.app.state, "slack_commands", None)
        if not isinstance(service, SlackCommands):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Provider webhooks are not initialised.",
            )
        try:
            async with asyncio.timeout(float(request.app.state.request_timeout_s)):
                raw_body = await _read_bounded_body(request, int(request.app.state.max_body_bytes))
                reply: SlackReply = await asyncio.to_thread(
                    service.handle,
                    installation,
                    timestamp=request.headers.get("x-slack-request-timestamp"),
                    signature=request.headers.get("x-slack-signature"),
                    raw_body=raw_body,
                )
        except _BodyTooLarge:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Request body too large.",
            ) from None
        except _MalformedBody:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed request body.",
            ) from None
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
            async with asyncio.timeout(float(request.app.state.request_timeout_s)):
                raw_body = await _read_bounded_body(request, int(request.app.state.max_body_bytes))
                reply: DiscordReply = await asyncio.to_thread(
                    service.handle,
                    installation,
                    timestamp=request.headers.get("x-signature-timestamp"),
                    signature=request.headers.get("x-signature-ed25519"),
                    raw_body=raw_body,
                )
        except _BodyTooLarge:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Request body too large.",
            ) from None
        except _MalformedBody:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Malformed request body.",
            ) from None
        except TimeoutError:
            # The provider retries; the interaction ID makes a retry converge
            # on one request, so an honest "unavailable" is safer than hanging.
            log.warning("provider.discord_timeout", installation=installation)
            return _discord_unavailable()
        return _response(reply)

    return app

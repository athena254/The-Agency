"""Dedicated provider webhook HTTP app: bounded bodies, bounded handling.

Provider webhooks (WhatsApp, Slack, Discord) are the only public surface, so
they get their own tiny FastAPI app instead of exposing the Butler server.
This module owns the shared limits; each provider module mounts its routes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

__all__ = [
    "MAX_PROVIDER_BODY_BYTES",
    "PROVIDER_HANDLING_TIMEOUT_S",
    "create_provider_app",
    "read_bounded_body",
]

MAX_PROVIDER_BODY_BYTES: Final = 1_000_000
PROVIDER_HANDLING_TIMEOUT_S: Final = 10.0


def create_provider_app(
    *,
    body_limit: int = MAX_PROVIDER_BODY_BYTES,
    handling_timeout_s: float = PROVIDER_HANDLING_TIMEOUT_S,
) -> FastAPI:
    """One provider-only app: no Butler routes, no docs, bounded work."""
    if type(body_limit) is not int or body_limit < 1:
        raise ValueError("body_limit must be a positive int")
    if type(handling_timeout_s) not in (int, float) or not 0 < handling_timeout_s <= 120:
        raise ValueError("handling_timeout_s out of range")
    app = FastAPI(
        title="Agency provider webhooks",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.provider_body_limit = body_limit
    app.state.provider_handling_timeout_s = float(handling_timeout_s)

    @app.middleware("http")
    async def _bounded_handling(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            async with asyncio.timeout(float(handling_timeout_s)):
                return await call_next(request)
        except TimeoutError:
            return JSONResponse(
                {"detail": "provider request timed out"},
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            )

    return app


async def read_bounded_body(request: Request) -> bytes:
    """Read the exact raw body, bounded by the app limit; over-limit is 413.

    The declared length is checked first, then the streamed body is counted
    chunk by chunk, so a missing or lying Content-Length cannot allocate more
    than the limit.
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

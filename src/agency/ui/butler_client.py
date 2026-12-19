"""Butler client for the unified UI (T04).

The TUI is a Butler client: it never talks to a model directly and never
sends to an unscoped API. A profile is resolved server-side to one principal,
installation, workspace and reply destination; if any of that is missing the
screen stays signed out.

Failure mapping is explicit:

* no token, connection refused, 5xx        -> signed out / ``ButlerUnavailable``
* 401/403                                  -> ``ButlerDenied`` (no retry)
* read timeout                             -> ``ButlerTimeout`` (uncertain outcome)
* 409 on a request id                      -> ``ButlerConflict`` (changed body replay)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


class ButlerUnavailable(Exception):
    """Butler cannot be reached or is not serving."""


class ButlerDenied(Exception):
    """The caller is not authenticated or not authorized."""


class ButlerTimeout(Exception):
    """The request may or may not have been executed; never retried blindly."""


class ButlerConflict(Exception):
    """The same request id was replayed with a different body."""


@dataclass(frozen=True)
class ButlerProfile:
    """One resolved identity scope; every field comes from the server."""

    principal: str
    installation: str
    workspace: str
    reply_destination: str


@dataclass(frozen=True)
class ButlerReply:
    """One attributed turn result."""

    text: str
    agent_name: str | None = None
    task_id: str | None = None
    request_id: str | None = None
    state: str | None = None


class ButlerClient:
    """Small async client over the Butler HTTP surface."""

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        transport: Any = None,
        timeout_s: float = 10.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token.strip()
        self._transport = transport
        self._timeout_s = timeout_s

    @property
    def authenticated(self) -> bool:
        return bool(self._token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    def _client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"base_url": self._base_url, "timeout": self._timeout_s}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def resolve_profile(self) -> ButlerProfile | None:
        """Server-resolved profile; ``None`` keeps the screen signed out."""
        if not self.authenticated:
            return None
        try:
            async with self._client() as client:
                resp = await client.get("/v1/profile", headers=self._headers())
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return None
        except httpx.TimeoutException as exc:
            raise ButlerTimeout("profile request timed out") from exc
        if resp.status_code in (401, 403):
            raise ButlerDenied("profile denied")
        if resp.status_code != 200:
            return None
        data = resp.json()
        principal = str(data.get("principal") or "")
        installation = str(data.get("installation") or "")
        if not principal or not installation:
            return None
        return ButlerProfile(
            principal=principal,
            installation=installation,
            workspace=str(data.get("workspace") or ""),
            reply_destination=str(data.get("reply_destination") or ""),
        )

    async def send(
        self, text: str, *, request_id: str, thread_id: str | None = None
    ) -> ButlerReply:
        """Admit one message and return its attributed receipt."""
        if not self.authenticated:
            raise ButlerDenied("missing authentication")
        context: dict[str, str] = {"request_id": request_id}
        if thread_id:
            context["thread_id"] = thread_id
        payload = {"message": text, "context": context}
        try:
            async with self._client() as client:
                resp = await client.post("/v1/message", json=payload, headers=self._headers())
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ButlerUnavailable("butler is not reachable") from exc
        except httpx.TimeoutException as exc:
            raise ButlerTimeout("message outcome is uncertain") from exc
        if resp.status_code in (401, 403):
            raise ButlerDenied("not authorized")
        if resp.status_code == 409:
            raise ButlerConflict(resp.text[:500])
        if resp.status_code != 200:
            raise ButlerUnavailable(f"butler returned {resp.status_code}")
        data = resp.json()
        return ButlerReply(
            text=str(data.get("response") or ""),
            agent_name=data.get("agent_name"),
            task_id=data.get("task_id"),
            request_id=data.get("request_id"),
            state=data.get("state"),
        )

    async def status(self, request_id: str) -> dict[str, Any]:
        """Caller-scoped status of one request; foreign ids read as missing."""
        if not self.authenticated:
            raise ButlerDenied("missing authentication")
        async with self._client() as client:
            resp = await client.get(f"/v1/requests/{request_id}", headers=self._headers())
        if resp.status_code == 404:
            return {}
        if resp.status_code in (401, 403):
            raise ButlerDenied("not authorized")
        if resp.status_code != 200:
            raise ButlerUnavailable(f"butler returned {resp.status_code}")
        payload: dict[str, Any] = resp.json()
        return payload

    async def cancel(self, request_id: str) -> dict[str, Any]:
        """Record cancellation intent for one request (idempotent)."""
        if not self.authenticated:
            raise ButlerDenied("missing authentication")
        async with self._client() as client:
            resp = await client.post(f"/v1/requests/{request_id}/cancel", headers=self._headers())
        if resp.status_code in (401, 403):
            raise ButlerDenied("not authorized")
        if resp.status_code != 200:
            raise ButlerUnavailable(f"butler returned {resp.status_code}")
        cancelled: dict[str, Any] = resp.json()
        return cancelled

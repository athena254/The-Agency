"""Authenticated HTTP client of the existing Butler gateway (127.0.0.1:8001).

The Telegram handler must never start a second in-process Butler/orchestrator
or call workers directly (plan 2026-12-16 §1C.1): every message, agent list
and health read goes through the running Butler service. This client mirrors
the repo's existing bearer patterns — ``AGENCY_API_TOKEN`` direct token
(``agency.cli.main._headers``), else the ``AGENCY_API_TOKENS`` JSON token file
(``agency.api.auth``) selecting the first entry whose effective scopes include
``chat:send`` (``scripts/live_probe_runbook`` pattern) — and the
``BUTLER_SERVER_URL`` base-URL env (``agency.butler.cli``). Tokens and message
bodies are never logged; failures raise :class:`ButlerGatewayUnavailable`
carrying only a status code / error class.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import structlog

from agency.api.auth import ROLE_SCOPES

logger = structlog.get_logger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:8001"
_DEFAULT_TIMEOUT = 120.0
_DEFAULT_CHANNEL_TIMEOUT = 30.0
_DEFAULT_RETRY_AFTER = 5.0
_MAX_RETRY_AFTER = 300.0
_CHANNEL_TOKEN_ENV = "BUTLER_CHANNEL_TOKEN"
# Same bounded identifier shape the gateway enforces server-side: a
# malformed reference from a gateway reply is never echoed into chat text.
_REFERENCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _extract_agent_labels(data: dict[str, Any]) -> list[str]:
    """Extract formatted agent attribution label(s) from a Butler message payload."""
    labels: list[str] = []
    raw_agents = data.get("agents")
    if isinstance(raw_agents, list) and raw_agents:
        for item in raw_agents:
            if isinstance(item, dict):
                name = item.get("agent_name") or item.get("name") or item.get("agent_id")
                domain = item.get("domain")
                if isinstance(name, str) and name.strip():
                    label = name.strip()
                    if isinstance(domain, str) and domain.strip():
                        label = f"{label} ({domain.strip()})"
                    if label not in labels:
                        labels.append(label)
            elif isinstance(item, str) and item.strip():
                label = item.strip()
                if label not in labels:
                    labels.append(label)
        if labels:
            return labels

    agent_name = data.get("agent_name")
    raw_label = agent_name.strip() if isinstance(agent_name, str) and agent_name.strip() else ""
    if not raw_label:
        return []
    domain = data.get("domain")
    if isinstance(domain, str) and domain.strip():
        return [f"{raw_label} ({domain.strip()})"]
    return [raw_label]


# The only fields a connector may send: the private ingress forbids extras.
_CHANNEL_FIELDS = ("account", "chat", "topic", "event_id", "text")


class ButlerGatewayUnavailable(RuntimeError):
    """The Butler gateway is unreachable, unauthenticated, or erroring."""


class ButlerTaskNotFound(ButlerGatewayUnavailable):
    """The referenced task is unknown to this caller (foreign == unknown)."""


class ChannelRequestRejected(ButlerGatewayUnavailable):
    """The private ingress refused this event terminally (HTTP 4xx but 429)."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"channel ingress rejected the request (HTTP {status_code})")


class ChannelRetryAfter(ButlerGatewayUnavailable):
    """The private ingress rate-limited this installation (HTTP 429)."""

    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        super().__init__(f"channel ingress rate limited for {retry_after:g}s")


def _resolve_base_url(base_url: str | None) -> str:
    return (base_url or os.environ.get("BUTLER_SERVER_URL", "") or DEFAULT_BASE_URL).rstrip("/")


def _token_from_tokens_file(path: str) -> str:
    """First ``chat:send``-capable token from an ``AGENCY_API_TOKENS`` file, else ''."""
    try:
        entries = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(entries, list):
        return ""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        scopes = ROLE_SCOPES.get(role, frozenset()) if isinstance(role, str) else frozenset()
        custom = entry.get("scopes")
        if isinstance(custom, list):
            scopes = scopes & frozenset(s for s in custom if isinstance(s, str))
        token = entry.get("token")
        if "chat:send" in scopes and isinstance(token, str) and token:
            return token
    return ""


def resolve_gateway_token(explicit: str | None = None) -> str:
    """Resolve the bearer token without ever logging it."""
    if explicit:
        return explicit
    direct = os.environ.get("AGENCY_API_TOKEN", "").strip()
    if direct:
        return direct
    tokens_path = os.environ.get("AGENCY_API_TOKENS", "").strip()
    if tokens_path:
        return _token_from_tokens_file(tokens_path)
    return ""


def sender_tokens(path: str) -> dict[str, str]:
    """Only dedicated human credentials qualify. Never substitute an owner."""
    entries = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    tokens: dict[str, str] = {}
    for row in entries:
        caller = row["caller_id"]
        if not re.fullmatch(r"telegram:[1-9][0-9]*", caller):
            continue
        if (
            row["role"] != "human"
            or caller in tokens
            or not row["token"]
            or row["token"] in tokens.values()
            or not {"chat:send", "tasks:read"} <= set(row.get("scopes", ROLE_SCOPES["human"]))
        ):
            raise ValueError("Invalid Telegram identity mapping")
        tokens[caller] = row["token"]
    return tokens


def resolve_channel_token(explicit: str | None = None) -> str:
    """This installation's own credential; never the first token in a file."""
    if explicit:
        return explicit
    return os.environ.get(_CHANNEL_TOKEN_ENV, "").strip()


def _retry_after_seconds(response: httpx.Response) -> float:
    """Provider-requested delay from Retry-After, bounded; never negative."""
    raw = response.headers.get("retry-after", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_RETRY_AFTER
    return min(max(value, 1.0), _MAX_RETRY_AFTER)


class ButlerGatewayClient:
    """Async Butler HTTP client with the handler's duck-typed gateway surface."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = _resolve_base_url(base_url)
        registry = os.environ.get("TELEGRAM_BUTLER_REGISTRY") if token is None else None
        self._senders = sender_tokens(registry) if registry else None
        self._token = "" if registry else resolve_gateway_token(token)
        self._timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _headers(self, sender: str = "") -> dict[str, str]:
        if self._senders is not None:
            credential = self._senders.get(sender)
            if not credential:
                raise ButlerGatewayUnavailable("unbound Telegram sender")
            return {"Authorization": "Bearer " + credential}
        self._token = self._token or resolve_gateway_token()
        if not self._token:
            raise ButlerGatewayUnavailable("butler gateway token not configured")
        return {"Authorization": f"Bearer {self._token}"}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # Lifecycle no-ops so compositions that start/stop a backend keep working.
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        await self.close()

    async def _request_json(self, method: str, path: str, *, sender: str = "", **kw: Any) -> Any:
        headers = self._headers(sender)
        client = await self._get_client()
        try:
            response = await client.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            logger.warning("telegram_gateway_unavailable", error_type=type(exc).__name__)
            raise ButlerGatewayUnavailable("butler gateway unavailable") from None
        if response.status_code == 404:
            logger.warning("telegram_gateway_unavailable", status=404)
            raise ButlerTaskNotFound("butler gateway request not found")
        if response.status_code < 200 or response.status_code >= 300:
            logger.warning("telegram_gateway_unavailable", status=response.status_code)
            raise ButlerGatewayUnavailable(f"butler gateway returned HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            logger.warning("telegram_gateway_unavailable", error_type="invalid_json")
            raise ButlerGatewayUnavailable("butler gateway returned invalid JSON") from None

    async def handle_message(
        self,
        message: str,
        sender: str,
        context: dict[str, Any],
        *,
        commands_enabled: bool = False,
    ) -> str:
        """POST /v1/message; the server binds sender to the verified caller.

        ``commands_enabled`` is accepted for handler-interface compatibility;
        the authenticated Butler route enables deterministic commands
        server-side, so the flag is never trusted from this client.
        """
        text, _ = await self.submit_message(message, sender, context)
        return text

    def has_identity(self, sender: str) -> bool:
        return self._senders is not None and sender in self._senders

    async def submit_message(
        self, message: str, sender: str, context: dict[str, Any]
    ) -> tuple[str, str | None]:
        """Return the display text and any pending worker reference separately."""
        payload = {
            "message": message,
            "sender": sender,
            "context": {k: v for k, v in dict(context).items() if k != "token"},
        }
        data = await self._request_json("POST", "/v1/message", sender=sender, json=payload)
        if not isinstance(data, dict) or not isinstance(data.get("response"), str):
            raise ButlerGatewayUnavailable("butler gateway returned a malformed reply")
        text = str(data["response"])
        footer_lines: list[str] = []
        agent_labels = _extract_agent_labels(data)
        task_id = data.get("task_id")
        has_task = isinstance(task_id, str) and bool(task_id.strip())
        if (
            not agent_labels
            and has_task
            and isinstance(data.get("agent_id"), str)
            and data["agent_id"].strip()
        ):
            agent_labels = [data["agent_id"].strip()]
        state = data.get("state")
        reports = {
            "queued": "Queued for",
            "running": "In progress with",
            "completed": "Result from",
            "blocked": "Work blocked for",
            "failed": "Task failed for",
            "cancelled": "Task cancelled for",
            "uncertain": "Outcome unconfirmed for",
        }
        if isinstance(state, str) and state in reports:
            if has_task and agent_labels:
                text = f"Butler · {reports[state]} {', '.join(agent_labels)}\n\n{text}"
            elif has_task:
                # Replays can retain the task without retaining the worker's identity.
                footer_lines.append(f"Butler · Task {state} · Agent unknown")
            elif state != "completed":
                text = f"Butler · Request {state} · No confirmed handoff\n\n{text}"
            elif agent_labels:
                text = f"Butler · No confirmed handoff\n\n{text}"
            elif "Butler · " not in text:
                text = f"Butler · Reply\n\n{text}"
        elif agent_labels:
            footer_lines.append(f"🤖 **Agent:** {', '.join(agent_labels)}")
        reference = data.get("request_id")
        if isinstance(reference, str) and _REFERENCE_RE.fullmatch(reference):
            # Surface the stable reference so /status and /cancel can reuse it.
            footer_lines.append(f"Ref: {reference}")
        if footer_lines:
            text = f"{text}\n\n" + "\n".join(footer_lines)
        pending = (
            reference
            if isinstance(reference, str)
            and _REFERENCE_RE.fullmatch(reference)
            and has_task
            and data.get("state") in ("queued", "uncertain", "running")
            else None
        )
        return text, pending

    async def task_status(self, request_id: str, *, sender: str = "") -> dict[str, Any]:
        """GET caller-scoped status of one task reference."""
        data = await self._request_json(
            "GET", f"/v1/requests/{quote(request_id, safe='')}", sender=sender
        )
        if not isinstance(data, dict):
            raise ButlerGatewayUnavailable("butler gateway returned a malformed status")
        return data

    async def cancel_task(self, request_id: str, *, sender: str = "") -> dict[str, Any]:
        """POST idempotent cancellation intent for one task reference."""
        data = await self._request_json(
            "POST", f"/v1/requests/{quote(request_id, safe='')}/cancel", sender=sender
        )
        if not isinstance(data, dict):
            raise ButlerGatewayUnavailable("butler gateway returned a malformed cancel receipt")
        return data

    async def list_agents(self, *, sender: str = "") -> list[Any]:
        data = await self._request_json("GET", "/v1/agents", sender=sender)
        if not isinstance(data, list):
            raise ButlerGatewayUnavailable("butler gateway returned a malformed agent list")
        return data

    async def health_check(self) -> dict[str, Any]:
        # /v1/health is public on the Butler app, but send the bearer anyway
        # when configured so a future scoped variant keeps working.
        try:
            headers = self._headers()
        except ButlerGatewayUnavailable:
            headers = {}
        client = await self._get_client()
        try:
            response = await client.get("/v1/health", headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("telegram_gateway_unavailable", error_type=type(exc).__name__)
            raise ButlerGatewayUnavailable("butler gateway unavailable") from None
        if response.status_code < 200 or response.status_code >= 300:
            raise ButlerGatewayUnavailable(f"butler gateway returned HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise ButlerGatewayUnavailable("butler gateway returned invalid JSON") from None
        if not isinstance(data, dict):
            raise ButlerGatewayUnavailable("butler gateway returned malformed health")
        return data


@dataclass(frozen=True)
class ChannelReceipt:
    """The private ingress's 202 receipt: an opaque ref, never task text."""

    request_id: str
    state: str
    status_link: str
    thread_id: str
    replayed: bool


class ChannelGatewayClient:
    """Installation-credential client of the private channel ingress.

    One instance names exactly one Telegram bot installation: the token is
    that installation's own credential (never an owner bearer, never the
    first token in a shared file), and it can only submit verified provider
    events and read back its own receipts. Owner APIs stay out of reach.
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = _DEFAULT_CHANNEL_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = _resolve_base_url(base_url)
        self._token = resolve_channel_token(token)
        self._timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        self._token = self._token or resolve_channel_token()
        if not self._token:
            raise ButlerGatewayUnavailable("channel installation token not configured")
        return {"Authorization": f"Bearer {self._token}"}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request_json(self, method: str, path: str, **kw: Any) -> Any:
        headers = self._headers()
        client = await self._get_client()
        try:
            response = await client.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            logger.warning("telegram_channel_unavailable", error_type=type(exc).__name__)
            raise ButlerGatewayUnavailable("channel ingress unavailable") from None
        if response.status_code == 429:
            retry_after = _retry_after_seconds(response)
            logger.warning("telegram_channel_rate_limited", retry_after=retry_after)
            raise ChannelRetryAfter(retry_after)
        if 400 <= response.status_code < 500:
            logger.warning("telegram_channel_rejected", status=response.status_code)
            raise ChannelRequestRejected(response.status_code)
        if response.status_code < 200 or response.status_code >= 300:
            logger.warning("telegram_channel_unavailable", status=response.status_code)
            raise ButlerGatewayUnavailable(f"channel ingress returned HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            logger.warning("telegram_channel_unavailable", error_type="invalid_json")
            raise ButlerGatewayUnavailable("channel ingress returned invalid JSON") from None

    async def submit_request(self, payload: dict[str, str]) -> ChannelReceipt:
        """POST one verified provider event; return the committed receipt.

        Only the five provider-verified fields are sent. Anything else in
        the mapping (owner, thread, context, destination, ...) is refused
        here instead of being silently dropped or forwarded.
        """
        extra = sorted(set(payload) - set(_CHANNEL_FIELDS))
        if extra:
            raise ValueError(f"channel payload carries unsupported fields: {', '.join(extra)}")
        missing = [name for name in _CHANNEL_FIELDS if not str(payload.get(name, "")).strip()]
        if missing:
            raise ValueError(f"channel payload is missing: {', '.join(missing)}")
        body = {name: str(payload[name]) for name in _CHANNEL_FIELDS}
        data = await self._request_json("POST", "/v1/channel/requests", json=body)
        if not isinstance(data, dict):
            raise ButlerGatewayUnavailable("channel ingress returned a malformed receipt")
        request_id = data.get("request_id")
        state = data.get("state")
        if (
            not isinstance(request_id, str)
            or _REFERENCE_RE.fullmatch(request_id) is None
            or not isinstance(state, str)
        ):
            raise ButlerGatewayUnavailable("channel ingress returned a malformed receipt")
        status_link = data.get("status_link")
        thread_id = data.get("thread_id")
        return ChannelReceipt(
            request_id=request_id,
            state=state,
            status_link=status_link if isinstance(status_link, str) else "",
            thread_id=thread_id if isinstance(thread_id, str) else "",
            replayed=data.get("replayed") is True,
        )

    async def read_request(self, request_id: str) -> dict[str, Any]:
        """GET one receipt/status; only this installation's requests resolve."""
        data = await self._request_json("GET", f"/v1/channel/requests/{quote(request_id, safe='')}")
        if not isinstance(data, dict):
            raise ButlerGatewayUnavailable("channel ingress returned a malformed status")
        return data


__all__ = [
    "DEFAULT_BASE_URL",
    "ButlerGatewayClient",
    "ButlerGatewayUnavailable",
    "ButlerTaskNotFound",
    "ChannelGatewayClient",
    "ChannelReceipt",
    "ChannelRequestRejected",
    "ChannelRetryAfter",
    "resolve_channel_token",
    "resolve_gateway_token",
]

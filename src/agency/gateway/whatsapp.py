"""WhatsApp Business Cloud API fixtures over the private channel ingress.

Fixture-only: no network and no live registration. The provider webhook is
the only surface. The GET subscription challenge and the POST raw-body
signature are verified before anything is parsed, then the payload is bound
to the configured business account and phone number and each text message is
admitted through the same private ingress as every other channel. Delivery
statuses are updates, never tasks. A free-form reply is only planned inside
the 24-hour customer service window, with consent and no opt-out or human
handoff; otherwise the result is held and never put into a template.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse

from agency.gateway.channel_ingress import (
    DEFAULT_RECEIPT_DEADLINE_S,
    ChannelIngressReceipt,
    ChannelRequestPayload,
    InstallationCredential,
    intake_channel_request,
)
from agency.gateway.channel_keys import channel_key
from agency.gateway.contract import AuthorizationError, GatewayStore
from agency.gateway.provider_http import read_bounded_body

__all__ = [
    "MAX_TEXT_CHARS",
    "SERVICE_WINDOW",
    "WhatsAppBatch",
    "WhatsAppBatchResult",
    "WhatsAppBindingError",
    "WhatsAppConfig",
    "WhatsAppInstallation",
    "WhatsAppMessage",
    "WhatsAppReplyPlan",
    "WhatsAppStatus",
    "WhatsAppVerificationError",
    "create_whatsapp_router",
    "handle_whatsapp_batch",
    "parse_whatsapp_payload",
    "plan_reply",
    "verify_challenge",
    "verify_signature",
]

PROVIDER: Final = "whatsapp"
# Cloud API text messages are capped at 4096 characters by the provider.
MAX_TEXT_CHARS: Final = 4096
# The customer service window: free-form replies only inside it.
SERVICE_WINDOW: Final = timedelta(hours=24)
_PROVIDER_OBJECT: Final = "whatsapp_business_account"
_MESSAGES_FIELD: Final = "messages"
_STATUSES: Final = frozenset({"sent", "delivered", "read", "failed", "deleted"})
_ID_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_CHALLENGE_CHARS: Final = 256

ReplyReason = Literal["ok", "opt_out", "human_handoff", "no_consent", "template_required"]


class WhatsAppVerificationError(Exception):
    """The subscription challenge or the raw-body signature did not verify."""


class WhatsAppBindingError(Exception):
    """The payload does not belong to the configured business number."""


@dataclass(frozen=True)
class WhatsAppInstallation:
    """One business number installation: business account plus phone number.

    ``installation`` is the operator-chosen name; the provider identity is the
    business account and phone number pair, and both must match the payload.
    """

    org: str
    installation: str
    business_account_id: str
    phone_number_id: str
    app_secret: bytes
    verify_token: str

    def __post_init__(self) -> None:
        for name in ("org", "installation", "business_account_id", "phone_number_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
                raise ValueError(f"{name} must be a bounded identifier")
        if not isinstance(self.app_secret, bytes) or not self.app_secret:
            raise ValueError("app_secret must be non-empty bytes")
        if not isinstance(self.verify_token, str) or not self.verify_token.strip():
            raise ValueError("verify_token must be non-blank")


class WhatsAppConfig:
    """Installation-scoped lookup; the URL path selects one candidate only."""

    def __init__(self, installations: Sequence[WhatsAppInstallation]) -> None:
        if not installations:
            raise ValueError("at least one WhatsApp installation is required")
        self._by_name: dict[str, WhatsAppInstallation] = {}
        seen_phones: set[str] = set()
        for item in installations:
            if not isinstance(item, WhatsAppInstallation):
                raise TypeError("installations must be WhatsAppInstallation values")
            if item.installation in self._by_name:
                raise ValueError(f"duplicate installation {item.installation}")
            if item.phone_number_id in seen_phones:
                raise ValueError(f"duplicate phone number {item.phone_number_id}")
            self._by_name[item.installation] = item
            seen_phones.add(item.phone_number_id)

    def for_installation(self, installation: str) -> WhatsAppInstallation | None:
        """The configured candidate named by the webhook path, or None."""
        return self._by_name.get(installation)


@dataclass(frozen=True)
class WhatsAppMessage:
    """One inbound text message bound to its installation."""

    installation: WhatsAppInstallation
    sender: str
    message_id: str
    text: str
    timestamp: datetime


@dataclass(frozen=True)
class WhatsAppStatus:
    """One delivery update for an outbound message; never a task."""

    installation: WhatsAppInstallation
    message_id: str
    recipient: str
    status: str
    timestamp: datetime | None


@dataclass(frozen=True)
class WhatsAppBatch:
    """One parsed batch: bounded work items, statuses and ignored entries."""

    messages: tuple[WhatsAppMessage, ...]
    statuses: tuple[WhatsAppStatus, ...]
    ignored: int


@dataclass(frozen=True)
class WhatsAppBatchResult:
    """What one handled batch durably produced."""

    receipts: tuple[ChannelIngressReceipt, ...]
    statuses: int
    ignored: int
    failed: int
    latest_customer_message_at: datetime | None


@dataclass(frozen=True)
class WhatsAppReplyPlan:
    """One send decision: only ``send`` carries free-form text."""

    action: Literal["send", "hold"]
    reason: ReplyReason
    text: str | None


def verify_challenge(
    *,
    mode: str | None,
    token: str | None,
    challenge: str | None,
    installation: WhatsAppInstallation,
) -> str:
    """Echo the challenge only for a subscribe request with the configured token."""
    if mode != "subscribe":
        raise WhatsAppVerificationError("unsupported subscription mode")
    if not isinstance(token, str) or not hmac.compare_digest(
        token.encode("utf-8", "surrogatepass"),
        installation.verify_token.encode("utf-8", "surrogatepass"),
    ):
        raise WhatsAppVerificationError("invalid verify token")
    if (
        not isinstance(challenge, str)
        or not challenge.strip()
        or len(challenge) > _MAX_CHALLENGE_CHARS
    ):
        raise WhatsAppVerificationError("invalid challenge")
    return challenge


def verify_signature(
    installation: WhatsAppInstallation, raw_body: bytes, signature: str | None
) -> bool:
    """Constant-time check of X-Hub-Signature-256 over the exact raw POST bytes."""
    if not isinstance(raw_body, bytes) or not raw_body or not isinstance(signature, str):
        return False
    expected = "sha256=" + hmac.new(installation.app_secret, raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(
        signature.strip().encode("utf-8", "surrogatepass"), expected.encode("ascii")
    )


def _timestamp(value: Any) -> datetime | None:
    """A provider epoch-seconds stamp as UTC time, or None when malformed."""
    if isinstance(value, bool):
        return None
    try:
        seconds = int(str(value))
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _bound_text(value: Any) -> str:
    """Provider text trimmed and capped at the Cloud API limit."""
    if not isinstance(value, str):
        return ""
    return value.strip()[:MAX_TEXT_CHARS]


def _message(raw: Any, installation: WhatsAppInstallation) -> WhatsAppMessage | None:
    if not isinstance(raw, dict):
        return None
    sender = raw.get("from")
    message_id = raw.get("id")
    if (
        not isinstance(sender, str)
        or _ID_RE.fullmatch(sender) is None
        or not isinstance(message_id, str)
        or not message_id.strip()
    ):
        return None
    if raw.get("type") != "text":
        return None
    body = raw.get("text")
    text = _bound_text(body.get("body") if isinstance(body, dict) else None)
    timestamp = _timestamp(raw.get("timestamp"))
    if not text or timestamp is None:
        return None
    return WhatsAppMessage(installation, sender, message_id, text, timestamp)


def _status(raw: Any, installation: WhatsAppInstallation) -> WhatsAppStatus | None:
    if not isinstance(raw, dict):
        return None
    message_id = raw.get("id")
    recipient = raw.get("recipient_id")
    state = raw.get("status")
    if (
        not isinstance(message_id, str)
        or not message_id.strip()
        or not isinstance(recipient, str)
        or _ID_RE.fullmatch(recipient) is None
        or not isinstance(state, str)
        or state not in _STATUSES
    ):
        return None
    return WhatsAppStatus(
        installation, message_id, recipient, state, _timestamp(raw.get("timestamp"))
    )


def parse_whatsapp_payload(
    payload: dict[str, Any], *, installation: WhatsAppInstallation
) -> WhatsAppBatch:
    """Bind one verified payload to its installation and split work from statuses.

    Every entry must carry the configured business account and every value the
    configured phone number; anything else raises :class:`WhatsAppBindingError`
    before a caller writes. Text messages become bounded work items keyed by
    their provider message ID; delivery statuses and unsupported message types
    are counted, never admitted.
    """
    if not isinstance(payload, dict) or payload.get("object") != _PROVIDER_OBJECT:
        raise WhatsAppBindingError("not a WhatsApp business account payload")
    entries = payload.get("entry")
    if not isinstance(entries, list) or not entries:
        raise WhatsAppBindingError("missing entries")
    messages: list[WhatsAppMessage] = []
    statuses: list[WhatsAppStatus] = []
    ignored = 0
    seen_message_ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or str(entry.get("id")) != installation.business_account_id:
            raise WhatsAppBindingError("business account mismatch")
        changes = entry.get("changes")
        if not isinstance(changes, list) or not changes:
            raise WhatsAppBindingError("missing changes")
        for change in changes:
            if not isinstance(change, dict):
                raise WhatsAppBindingError("invalid change")
            if change.get("field") != _MESSAGES_FIELD:
                ignored += 1
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                raise WhatsAppBindingError("missing value")
            metadata = value.get("metadata")
            phone = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
            if str(phone) != installation.phone_number_id:
                raise WhatsAppBindingError("phone number mismatch")
            raw_messages = value.get("messages", [])
            if not isinstance(raw_messages, list):
                raise WhatsAppBindingError("invalid messages")
            for raw in raw_messages:
                raw_id = raw.get("id") if isinstance(raw, dict) else None
                if isinstance(raw_id, str) and raw_id.strip():
                    if raw_id in seen_message_ids:
                        ignored += 1
                        continue
                    seen_message_ids.add(raw_id)
                parsed = _message(raw, installation)
                if parsed is None:
                    ignored += 1
                    continue
                messages.append(parsed)
            raw_statuses = value.get("statuses", [])
            if not isinstance(raw_statuses, list):
                raise WhatsAppBindingError("invalid statuses")
            for raw in raw_statuses:
                parsed_status = _status(raw, installation)
                if parsed_status is None:
                    ignored += 1
                    continue
                statuses.append(parsed_status)
    return WhatsAppBatch(tuple(messages), tuple(statuses), ignored)


def handle_whatsapp_batch(
    store: GatewayStore,
    *,
    secret: bytes,
    installation: WhatsAppInstallation,
    payload: dict[str, Any],
    deadline_s: int = DEFAULT_RECEIPT_DEADLINE_S,
) -> WhatsAppBatchResult:
    """Admit every text message in one verified batch through the ingress.

    Each message is keyed by an opaque installation-scoped event key derived
    from its provider message ID, so a retried batch replays accepted work
    instead of running it twice. One denied message does not roll back the
    others: the result reports ``failed`` and the caller should ask the
    provider to retry, which replays the accepted ones.
    """
    batch = parse_whatsapp_payload(payload, installation=installation)
    credential = InstallationCredential(installation.org, PROVIDER, installation.installation)
    receipts: list[ChannelIngressReceipt] = []
    failed = 0
    latest: datetime | None = None
    for message in batch.messages:
        event_id = channel_key(
            secret, "event", installation.org, installation.installation, message.message_id
        )
        try:
            receipt = intake_channel_request(
                store,
                secret=secret,
                credential=credential,
                payload=ChannelRequestPayload(
                    account=message.sender,
                    chat=message.sender,
                    topic="root",
                    event_id=event_id,
                    text=message.text,
                ),
                deadline_s=deadline_s,
            )
        except AuthorizationError:
            failed += 1
            continue
        receipts.append(receipt)
        if latest is None or message.timestamp > latest:
            latest = message.timestamp
    return WhatsAppBatchResult(
        receipts=tuple(receipts),
        statuses=len(batch.statuses),
        ignored=batch.ignored,
        failed=failed,
        latest_customer_message_at=latest,
    )


def plan_reply(
    text: str,
    *,
    last_customer_message_at: datetime | None,
    now: datetime,
    opted_out: bool = False,
    human_handoff: bool = False,
    consented: bool = True,
) -> WhatsAppReplyPlan:
    """Plan one free-form reply; outside the window the result is held.

    Free-form text is only allowed inside the 24-hour customer service window
    measured from the most recent genuine customer message. At 24 hours and
    later - or with no customer message - only an approved template is
    allowed, and this fixture never puts a result into one: the text is
    dropped and the result held. Opt-out, a human handoff and missing consent
    hold it even inside the window.
    """
    for name, value in (
        ("opted_out", opted_out),
        ("human_handoff", human_handoff),
        ("consented", consented),
    ):
        if type(value) is not bool:
            raise TypeError(f"{name} must be a bool")
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("now must be a timezone-aware datetime")
    if last_customer_message_at is not None and (
        not isinstance(last_customer_message_at, datetime)
        or last_customer_message_at.tzinfo is None
    ):
        raise ValueError("last_customer_message_at must be timezone-aware")
    bounded = _bound_text(text)
    if not bounded:
        raise ValueError("text must be non-blank")
    if opted_out:
        return WhatsAppReplyPlan("hold", "opt_out", None)
    if human_handoff:
        return WhatsAppReplyPlan("hold", "human_handoff", None)
    if not consented:
        return WhatsAppReplyPlan("hold", "no_consent", None)
    if last_customer_message_at is None:
        return WhatsAppReplyPlan("hold", "template_required", None)
    elapsed = now - last_customer_message_at
    elapsed = max(elapsed, timedelta(0))  # clock skew never extends the window
    if elapsed >= SERVICE_WINDOW:
        return WhatsAppReplyPlan("hold", "template_required", None)
    return WhatsAppReplyPlan("send", "ok", bounded)


def _candidate(config: WhatsAppConfig, installation: str) -> WhatsAppInstallation:
    candidate = config.for_installation(installation)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Unknown WhatsApp installation."
        )
    return candidate


def _json_object(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload."
        ) from None
    if not isinstance(value, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload.")
    return value


def create_whatsapp_router(
    *,
    config: WhatsAppConfig,
    store: GatewayStore,
    secret: bytes,
    deadline_s: int = DEFAULT_RECEIPT_DEADLINE_S,
) -> APIRouter:
    """Mount the WhatsApp GET challenge and POST webhook on the provider app.

    The path names a candidate installation only: the challenge token and the
    signed payload must still agree with it. Nothing is persisted for a
    rejected request, and a batch is acknowledged only after every message in
    it is durably admitted (or replayed).
    """
    if not isinstance(config, WhatsAppConfig):
        raise TypeError("config must be a WhatsAppConfig")
    if not isinstance(store, GatewayStore):
        raise TypeError("store must be a GatewayStore")
    if not isinstance(secret, bytes) or not secret:
        raise ValueError("secret must be non-empty bytes")
    router = APIRouter()

    @router.get("/hooks/whatsapp/{installation}", response_class=PlainTextResponse)
    async def verify_subscription(installation: str, request: Request) -> str:
        candidate = _candidate(config, installation)
        params = request.query_params
        try:
            return verify_challenge(
                mode=params.get("hub.mode"),
                token=params.get("hub.verify_token"),
                challenge=params.get("hub.challenge"),
                installation=candidate,
            )
        except WhatsAppVerificationError:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Verification failed."
            ) from None

    @router.post("/hooks/whatsapp/{installation}")
    async def receive_webhook(installation: str, request: Request) -> dict[str, str]:
        candidate = _candidate(config, installation)
        raw = await read_bounded_body(request)
        if not verify_signature(candidate, raw, request.headers.get("x-hub-signature-256")):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature."
            )
        payload = _json_object(raw)
        try:
            result = handle_whatsapp_batch(
                store,
                secret=secret,
                installation=candidate,
                payload=payload,
                deadline_s=deadline_s,
            )
        except WhatsAppBindingError:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Unknown WhatsApp installation.",
            ) from None
        if result.failed:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Retry the batch; accepted messages will not run twice.",
            )
        return {"status": "received"}

    return router

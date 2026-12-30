"""Telegram message handler."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import unicodedata
from typing import Any

import structlog

from agency.agents.assessment import assessed_output
from agency.gateway.telegram import channel_request_payload
from agency.system_knowledge import BUTLER_ONLY
from agency.telegram.adapter import TelegramAdapter
from agency.telegram.budget_store import BetaBudgetStore, BudgetUnavailable
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import (
    ButlerGatewayClient,
    ButlerGatewayUnavailable,
    ButlerTaskNotFound,
    ChannelGatewayClient,
    ChannelRequestRejected,
    ChannelRetryAfter,
)
from agency.telegram.profile_store import ProfileStore

logger = structlog.get_logger(__name__)

BETA_CREATION_DISABLED = "Agent creation is disabled until peer governance is available."
BETA_UNSUPPORTED_COMMAND = "Unsupported command in this beta."
BETA_MODEL_DISABLED = "Model requests are unavailable in this beta."
BETA_BUDGET_DENIED = "Request limit reached or budget unavailable."
BETA_REPLAY = "Request already received; status uncertain. Please do not resend it."
# These commands are deterministic and do not invoke a model or write a profile.
# Trusted polling still reserves request quota before sending their replies.
_BETA_EXEMPT_COMMANDS = frozenset({"/start", "/help", "/whoami", "/status", "/agents"})
# Deterministic thread commands served from private nonbeta Telegram.
# Suffix normalization applies only to this bot's own account
# (@RemexMemorybot); another bot's suffix is never treated as ours.
_THIS_BOT_USERNAME = "remexmemorybot"
_THREAD_COMMANDS = frozenset({"new", "threads", "switch", "current"})
# Slash-command stems answered deterministically in nonbeta mode (by the
# handler or by Butler via commands_enabled). Any other "/" text gets the
# shared unknown-command reply — never the LLM.
_KNOWN_NONBETA_COMMANDS = frozenset(
    {
        "start",
        "help",
        "whoami",
        "status",
        "cancel",
        "agents",
        "name",
        "research",
        "proposals",
        "propose-agent",
        "propose_agent",
        "new",
        "threads",
        "switch",
        "current",
    }
)
_THREAD_PRIVATE_ONLY = "Thread commands are available in a private chat with this bot."
_AUDIT_UNAVAILABLE_NOTICE = (
    "Audit unavailable; execution outcome unconfirmed. Do not automatically retry."
)
# Plan §1C.1: the handler is a client of the running Butler gateway. When it
# is unreachable/unconfigured the user gets this explicit notice — never a
# local demo/orchestrator fallback execution.
GATEWAY_UNAVAILABLE_NOTICE = (
    "Butler gateway unavailable. I can't confirm what happened. "
    "Check task status before resending a request."
)
# No Butler gateway endpoint exposes Lattice proposals, so there is no
# direct-import fallback (plan §1C.1).
LATTICE_UNAVAILABLE_NOTICE = "Lattice proposals are unavailable through the Butler gateway."
# Channel mode binds each installation to one route and thread already:
# thread commands would mutate owner state outside that scope.
_CHANNEL_THREAD_COMMANDS_DISABLED = (
    "Thread commands are unavailable on this channel; it is already bound to one thread."
)
_CHANNEL_CANCEL_UNAVAILABLE = (
    "Cancellation is unavailable on this channel; ask the owner or use the Butler admin surface."
)
# One honest line per terminal ingress refusal; never the server's detail text.
_CHANNEL_REJECTED_NOTICE = (
    "This channel request was refused. Check the bot binding or ask the owner."
)

_CREATION_ATTEMPT = re.compile(
    r"\b(create|make|build|spawn|add|set\s+up|spin\s+up|stand\s+up|launch)\b.*\b(agent|bot)\b"
    r"|\b(agent|bot)\b.*\b(create|make|build|spawn|add|new|set\s+up|spin\s+up|stand\s+up|launch)\b"
    r"|\bnew\s+(agent|bot)\b"
    r"|\b(create|make|build|spawn|add)\s+(?:(?:a|an|the|new)\s+)?one\s+(called|named|for)\b",
    re.IGNORECASE,
)

# The gateway's bounded identifier shape: a task reference echoed by a user
# is validated before it is queried or rendered back into chat text.
_TASK_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class TelegramDeliveryUncertain(RuntimeError):
    """A send failed after some parts may have been delivered.

    The outcome is ambiguous (a timeout can hide a delivered message), so the
    caller reports uncertainty and never retries the job that produced it.
    """

    def __init__(self, total_parts: int, delivered_parts: int) -> None:
        self.total_parts = total_parts
        self.delivered_parts = delivered_parts
        super().__init__(f"delivery uncertain after {delivered_parts}/{total_parts} parts")


def _utf16_len(text: str) -> int:
    """Telegram's message limit counts UTF-16 code units, not code points."""
    return len(text.encode("utf-16-le")) // 2


def _is_extension(char: str) -> bool:
    """True for a code point that must stay attached to its base character."""
    return (
        unicodedata.combining(char) != 0
        or unicodedata.category(char) in ("Mn", "Me")
        or char in ("\ufe0e", "\ufe0f")
        or "\U0001f3fb" <= char <= "\U0001f3ff"
    )


def _safe_cut(text: str, cut: int) -> int:
    """Move a hard cut left so no cluster or CRLF pair is split."""
    while 0 < cut < len(text) and (
        _is_extension(text[cut])
        or text[cut - 1] == "\u200d"
        or text[cut] == "\u200d"
        or (text[cut - 1] == "\r" and text[cut] == "\n")
    ):
        cut -= 1
    return max(cut, 1)


def split_for_delivery(text: str, limit: int) -> list[str]:
    """Split ``text`` into parts of at most ``limit`` UTF-16 units.

    Prefers paragraph, then line, then word boundaries; a hard cut never
    lands inside a CRLF pair, a combining sequence or a ZWJ emoji sequence.
    ``"".join(parts)`` reproduces the input exactly, so no character is lost
    and no part is sent twice.
    """
    if limit < 1:
        raise ValueError("limit must be positive")
    if not text:
        return []
    parts: list[str] = []
    remaining = text
    while _utf16_len(remaining) > limit:
        units = 0
        cut = 0
        for index, char in enumerate(remaining):
            width = _utf16_len(char)
            if units + width > limit:
                break
            units += width
            cut = index + 1
        cut = _safe_cut(remaining, cut)
        for separator in ("\n\n", "\n", " "):
            boundary = remaining.rfind(separator, 0, cut)
            if boundary >= cut // 2:
                cut = boundary + len(separator)
                break
        parts.append(remaining[:cut])
        remaining = remaining[cut:]
    parts.append(remaining)
    return parts


def unknown_command_text(command: str) -> str:
    # Avoid eager Butler -> orchestrator -> ToolDriver -> metering cycles.
    from agency.butler.commands import unknown_command_text as render

    return render(command)


def _normalize_thread_command(text: str) -> str | None:
    """Return Butler-ready ``/command args`` for this bot's thread commands.

    Strips an ``@RemexMemorybot`` suffix; returns None for non-commands,
    other bots' suffixes, and non-thread commands.
    """
    from agency.butler.commands import ThreadCommands

    parsed = ThreadCommands.parse(text.strip())
    if parsed is None:
        return None
    command, args = parsed
    base, sep, suffix = command.partition("@")
    if sep:
        if suffix != _THIS_BOT_USERNAME or base not in _THREAD_COMMANDS:
            return None
        command = base
    elif command not in _THREAD_COMMANDS:
        return None
    return f"/{command}" if not args else f"/{command} {args}"


def _unknown_command_name(text: str) -> str | None:
    """Return the unknown slash-command name, or None when not unknown.

    ``//`` escapes and known stems (handled by earlier deterministic
    branches or by Butler via commands_enabled) return None. Anything
    addressed to another bot is unknown to us: deterministic, never
    executed.
    """
    from agency.butler.commands import ThreadCommands

    parsed = ThreadCommands.parse(text.strip())
    if parsed is None:
        return None
    command, _args = parsed
    base, sep, suffix = command.partition("@")
    if sep and suffix != _THIS_BOT_USERNAME:
        return command
    stem = base if sep else command
    if stem in _KNOWN_NONBETA_COMMANDS:
        return None
    return stem


class TelegramHandler:
    """Handles incoming Telegram messages and routes them to the Butler."""

    def __init__(
        self,
        config: TelegramConfig,
        butler: Any = None,
        profile_store: ProfileStore | None = None,
        *,
        budget: BetaBudgetStore | None = None,
        bot_id: str | None = None,
        polling_marker: object | None = None,
        channel: ChannelGatewayClient | None = None,
    ) -> None:
        self._config = config
        self._budget = budget
        self._bot_id = bot_id
        self._polling_marker = polling_marker
        self._butler = butler
        # When configured, every Butler-bound turn is submitted to the private
        # channel ingress (installation identity, receipt, durable job) and the
        # /v1/message owner surface is never used for it.
        self._channel = channel
        self._adapter = TelegramAdapter(config)
        self._profiles = profile_store if profile_store is not None else ProfileStore(":memory:")
        self._log = structlog.get_logger(__name__)

    def _beta_rejection_reason(self, message: dict[str, Any]) -> str | None:
        """Shared beta preflight: invite/private/text boundary before any side effect."""
        from_field = message.get("from")
        from_map = from_field if isinstance(from_field, dict) else {}
        user_id = from_map.get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            return "missing Telegram user ID"
        chat_field = message.get("chat")
        chat_map = chat_field if isinstance(chat_field, dict) else {}
        if chat_map.get("type") != "private":
            return "beta requires private chat"
        chat_id = chat_map.get("id")
        if isinstance(chat_id, bool) or not isinstance(chat_id, int) or chat_id <= 0:
            return "missing Telegram chat ID"
        if chat_id != user_id:
            return "chat id mismatch"
        if self._config.allowed_chat_ids and chat_id not in self._config.allowed_chat_ids:
            return "chat not allowed"
        if user_id not in self._config.allowed_user_ids:
            return "user not invited"
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return "missing text"
        if len(text) > self._config.max_message_length:
            return "message too long"
        return None

    def _preparse_rejection_reason(self, message: dict[str, Any]) -> str | None:
        """Nonbeta pre-parse guard (plan §1C.2): private chat + bound sender.

        Runs before command parsing, profile reads, typing/task admission or
        any gateway call. Group/supergroup/channel chats and senders outside
        the configured allowlist are rejected silently. A missing chat
        ``type`` is tolerated only when the chat id equals the sender id
        (legacy synthetic updates); an explicit non-private type or a
        mismatched chat id is always rejected. An empty allowlist keeps the
        documented dev allow-all (the canonical launcher refuses to start
        with one).
        """
        from_field = message.get("from")
        from_map = from_field if isinstance(from_field, dict) else {}
        user_id = from_map.get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            return "missing Telegram user ID"
        if self._config.allowed_user_ids and user_id not in self._config.allowed_user_ids:
            return "user not authorized"
        chat_field = message.get("chat")
        chat_map = chat_field if isinstance(chat_field, dict) else {}
        # Type first: group/supergroup ids are legitimately negative, and any
        # explicit non-private chat is rejected regardless of id shape.
        chat_type = chat_map.get("type")
        if chat_type is not None and chat_type != "private":
            return "private chat required"
        chat_id = chat_map.get("id")
        if isinstance(chat_id, bool) or not isinstance(chat_id, int) or chat_id <= 0:
            return "missing Telegram chat ID"
        if self._config.allowed_chat_ids and chat_id not in self._config.allowed_chat_ids:
            return "chat not allowed"
        if chat_id != user_id:
            return "private chat required"
        return None

    def _nonbeta_unauthorized_reason(self, user_id: int) -> str | None:
        """P0-1: silent nonbeta allowlist gate (empty allowlist = dev allow-all).

        The canonical launcher refuses to start with an empty allowlist, and
        ``AGENCY_REQUIRE_TELEGRAM_ALLOWLIST=1`` refuses it at config time;
        this check is what makes a nonempty allowlist authoritative in every
        mode, before profile/Butler/LLM/memory work and with no reply.
        """
        if self._config.allowed_user_ids and user_id not in self._config.allowed_user_ids:
            return "user not authorized"
        return None

    def _is_agent_creation_attempt(self, text: str) -> bool:
        """Conservative plain-English creation check used only for the beta guard."""
        return bool(_CREATION_ATTEMPT.search(text))

    async def _handle_polled_update(
        self, update: dict[str, Any], update_id: int, marker: object
    ) -> dict[str, Any]:
        """Ingress from the poller only. JSON fields never supply the marker."""
        if not self._config.beta_mode:
            return await self.handle_update(update)
        if (
            self._polling_marker is None
            or marker is not self._polling_marker
            or type(update_id) is not int
            or update_id < 0
            or type(update.get("update_id")) is not int
            or update["update_id"] != update_id
        ):
            return {"status": "rejected", "reason": "trusted polling required"}
        message = update.get("message")
        if not isinstance(message, dict) or (reason := self._beta_rejection_reason(message)):
            return {
                "status": "rejected",
                "reason": reason if isinstance(message, dict) else "no message",
            }
        text = message["text"]
        token = text.strip().lower().split(None, 1)[0]
        # Every trusted update consumes request quota, including deterministic
        # replies and disabled model paths. The model itself remains unreachable.
        deterministic = (
            token in _BETA_EXEMPT_COMMANDS
            or token == "/name"
            or token in ("/proposals", "/propose-agent", "/propose_agent")
            or self._is_agent_creation_attempt(text)
            or (token.startswith("/") and token != "/research")
        )
        if self._budget is None or self._bot_id is None:
            return {"status": "rejected", "reason": "budget unavailable"}
        user_id = message["from"]["id"]
        try:
            await self._budget.initialize()
            reservation = await self._budget.reserve_request(self._bot_id, update_id, user_id)
            if not reservation.allowed:
                if reservation.duplicate:
                    await self._adapter.send_message(message["chat"]["id"], BETA_REPLAY)
                    return {"status": "rejected", "reason": "duplicate update"}
                await self._adapter.send_message(message["chat"]["id"], BETA_BUDGET_DENIED)
                return {"status": "rejected", "reason": "budget denied"}
            await self._budget.mark_running(
                self._bot_id, update_id, user_id, capability=reservation.capability
            )
            # A send failure leaves RUNNING; replay cannot repeat the profile write.
            if deterministic:
                result = await self._handle_update(
                    update, marker=marker, quota_capability=reservation.capability
                )
            else:
                await self._adapter.send_message(message["chat"]["id"], BETA_MODEL_DISABLED)
                result = {"status": "rejected", "reason": "beta model path disabled"}
            await self._budget.finish_request(
                self._bot_id,
                update_id,
                user_id,
                success=result["status"] == "ok",
                capability=reservation.capability,
            )
            return result
        except (BudgetUnavailable, ValueError, TypeError):
            return {"status": "rejected", "reason": "budget unavailable"}

    async def handle_update(self, update: dict[str, Any]) -> dict[str, Any]:
        """Public dict path has no transport provenance or beta capability."""
        return await self._handle_update(update, marker=None)

    async def _handle_update(
        self,
        update: dict[str, Any],
        *,
        marker: object | None,
        quota_capability: str | None = None,
    ) -> dict[str, Any]:
        """Handle a single Telegram update after optional trusted admission."""
        if not isinstance(update, dict):
            if self._config.beta_mode:
                return {"status": "rejected", "reason": "invalid update"}
            return {"status": "ignored", "reason": "no message"}
        message = update.get("message", {})
        if self._config.beta_mode:
            if not isinstance(message, dict) or not message:
                return {"status": "rejected", "reason": "no message"}
            beta_reason = self._beta_rejection_reason(message)
            if beta_reason is not None:
                return {"status": "rejected", "reason": beta_reason}
            beta_text = message["text"]
            beta_token = beta_text.strip().lower().split(None, 1)[0]
            if beta_token not in _BETA_EXEMPT_COMMANDS:
                if marker is not self._polling_marker or marker is None:
                    return {"status": "rejected", "reason": "trusted polling required"}
                if beta_token == "/name" and (
                    self._budget is None
                    or self._bot_id is None
                    or type(update.get("update_id")) is not int
                    or not self._budget._owns(
                        self._bot_id,
                        update["update_id"],
                        message["from"]["id"],
                        quota_capability,
                    )
                ):
                    return {"status": "rejected", "reason": "budget unavailable"}
                # Model-bearing work remains blocked until every provider
                # attempt and its audit completion are wired end to end.
                if beta_token == "/research" or (
                    beta_token != "/name"
                    and not self._is_agent_creation_attempt(beta_text)
                    and beta_token not in ("/proposals", "/propose-agent", "/propose_agent")
                    and not beta_token.startswith("/")
                ):
                    return {"status": "rejected", "reason": "beta model path disabled"}
        if not message:
            return {"status": "ignored", "reason": "no message"}

        if not self._config.beta_mode and (reason := self._preparse_rejection_reason(message)):
            # Silent drop before command parsing/profile/gateway work: no
            # reply, no profile read, no Butler/LLM/memory work (plan §1C.2).
            return {"status": "rejected", "reason": reason}

        chat_id = message.get("chat", {}).get("id")
        text = message.get("text", "")
        user_id = message.get("from", {}).get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            return {"status": "rejected", "reason": "missing Telegram user ID"}
        sender = f"telegram:{user_id}"
        conversation_sender = sender

        if not text:
            return {"status": "ignored", "reason": "empty text"}

        # Both modes reach here only for a validated private chat (beta via
        # _beta_rejection_reason above, nonbeta via the pre-parse guard).
        private = True
        try:
            display_name = self._profiles.get_name(user_id) or "Remex"
        except sqlite3.Error as exc:
            # Never log user/chat ids or exception text (may quote DB paths).
            self._log.error("telegram.name_read_failed", error_class=type(exc).__name__)
            if chat_id:
                await self._adapter.send_message(chat_id, "Profile unavailable. Please try again.")
            return {"status": "error", "reason": "profile unavailable"}

        # Bot commands are answered deterministically from real system
        # state — never through the LLM, so no fiction is possible.
        command = text.strip().lower()
        command_token = command.split(None, 1)[0] if command else ""
        command_base = command_token.split("@", 1)[0]
        if self._channel is not None and BUTLER_ONLY.match(text):
            if chat_id:
                await self._adapter.send_message(
                    chat_id, "Butler only is unavailable in this mode. No task submitted."
                )
            return {"status": "rejected", "reason": "direct chat unavailable"}
        if command_base in ("/proposals", "/propose-agent", "/propose_agent"):
            if chat_id:
                await self._adapter.send_message(chat_id, BETA_CREATION_DISABLED)
            return {"status": "rejected", "reason": "agent creation disabled"}
        if self._is_agent_creation_attempt(text):
            if chat_id:
                await self._adapter.send_message(chat_id, BETA_CREATION_DISABLED)
            return {"status": "rejected", "reason": "agent creation disabled"}
        if (
            self._config.beta_mode
            and command_token.startswith("/")
            and command_token
            not in (
                "/start",
                "/help",
                "/whoami",
                "/status",
                "/agents",
                "/name",
                "/research",
            )
        ):
            if chat_id:
                await self._adapter.send_message(chat_id, BETA_UNSUPPORTED_COMMAND)
            return {"status": "rejected", "reason": "unsupported command"}
        effective_command = command_token if self._config.beta_mode else command
        if effective_command == "/name" or command.startswith("/name "):
            response, saved = self._name_command(
                user_id, text.strip()[len("/name") :].strip(), private
            )
            if chat_id:
                await self._adapter.send_message(chat_id, response)
            # Legacy polling advances after delivering a failure reply. Only
            # beta must expose the failed write to its durable request ledger.
            status = "error" if self._config.beta_mode and not saved else "ok"
            return {"status": status, "chat_id": chat_id, "command": "/name"}
        # Task reference commands: /status <ref> and /cancel <ref> are served
        # by the Butler gateway (caller-scoped server-side), never the model.
        # Beta keeps its constrained one-word /status (system health) only.
        if not self._config.beta_mode and command_base in ("/status", "/cancel"):
            argument = text.strip().split(None, 1)[1].strip() if " " in text.strip() else ""
            if command_base == "/cancel" and not argument:
                if chat_id:
                    await self._adapter.send_message(
                        chat_id,
                        "Usage: /cancel <ref> - cancel a task you started "
                        "(the ref is shown on every gateway reply).",
                    )
                return {"status": "ok", "chat_id": chat_id, "command": "/cancel"}
            if argument:
                response = await self._task_command(command_base, argument, sender)
                if chat_id:
                    await self._adapter.send_message(chat_id, response)
                return {"status": "ok", "chat_id": chat_id, "command": command_base}
        if effective_command in ("/agents", "/status", "/whoami", "/proposals", "/start", "/help"):
            response = await self._system_answer(effective_command, display_name, sender)
            if not self._config.beta_mode and response != GATEWAY_UNAVAILABLE_NOTICE:
                response = "Butler · No agent contacted\n\n" + response
            if chat_id:
                await self._adapter.send_message(chat_id, response)
            return {"status": "ok", "chat_id": chat_id, "command": effective_command}

        # /research <topic> — run the research agent's tool loop
        # (web search → fetch → synthesize → cite → store).
        research_command = (
            command_token == "/research"
            if self._config.beta_mode
            else command.startswith("/research")
        )
        if research_command:
            if self._channel is not None:
                # The routed installation submits the turn; no owner bypass.
                return await self._channel_turn(update, chat_id)
            args = text.strip()[len("/research") :].strip()
            response = await self._handle_research(args, conversation_sender, display_name)
            if chat_id:
                uncertain = await self._deliver(chat_id, response)
                if uncertain is not None:
                    return uncertain
            return {"status": "ok", "chat_id": chat_id, "command": "/research"}

        # Creation is refused before the Butler/LLM path until peer governance exists.

        # Thread commands (/new, /threads, /switch, /current) are
        # deterministic and owner-scoped. Only validated private nonbeta
        # traffic with a stable numeric sender reaches Butler with
        # commands_enabled; every other channel gets a deterministic
        # reply with zero state change and zero model calls. Beta never
        # reaches this block (unsupported-command guard above).
        if not self._config.beta_mode:
            normalized = _normalize_thread_command(text)
            if normalized is not None:
                if self._channel is not None:
                    # Channel turns bind their own thread: no owner-side
                    # thread mutation from a routed installation.
                    if chat_id:
                        await self._adapter.send_message(chat_id, _CHANNEL_THREAD_COMMANDS_DISABLED)
                    return {"status": "rejected", "reason": "thread commands unavailable"}
                if private:
                    if self._butler is not None:
                        response, audit_acknowledged = await self._call_butler(
                            normalized,
                            conversation_sender,
                            {"chat_id": chat_id, "assistant_name": display_name},
                            commands_enabled=True,
                        )
                    else:
                        response = GATEWAY_UNAVAILABLE_NOTICE
                        audit_acknowledged = False
                    if chat_id:
                        await self._adapter.send_message(chat_id, response)
                    if not audit_acknowledged:
                        return {"status": "rejected", "reason": "audit unavailable"}
                    thread_command = normalized.split(None, 1)[0]
                    return {"status": "ok", "chat_id": chat_id, "command": thread_command}
                if chat_id:
                    await self._adapter.send_message(chat_id, _THREAD_PRIVATE_ONLY)
                return {"status": "rejected", "reason": "thread commands require private chat"}
            unknown = _unknown_command_name(text)
            if unknown is not None:
                if chat_id:
                    await self._adapter.send_message(chat_id, unknown_command_text(unknown))
                return {"status": "ok", "chat_id": chat_id, "command": f"/{unknown}"}

        # Process via the Butler gateway only; no local execution fallback.
        if self._channel is not None:
            # Routed installation: durable channel acceptance, not /v1/message.
            return await self._channel_turn(update, chat_id)
        audit_acknowledged = True
        if self._butler is not None:
            response, audit_acknowledged = await self._call_butler(
                text,
                conversation_sender,
                {"chat_id": chat_id, "assistant_name": display_name},
                commands_enabled=(private and not self._config.beta_mode),
            )
        else:
            response = GATEWAY_UNAVAILABLE_NOTICE
            audit_acknowledged = False

        # Send response
        if chat_id:
            uncertain = await self._deliver(chat_id, response)
            if uncertain is not None:
                return uncertain

        if not audit_acknowledged:
            return {"status": "rejected", "reason": "audit unavailable"}
        return {"status": "ok", "chat_id": chat_id, "response_length": len(response)}

    async def _call_butler(
        self,
        message: str,
        sender: str,
        context: dict[str, Any],
        *,
        commands_enabled: bool = False,
    ) -> tuple[str, bool]:
        """Return reply and audit acknowledgement, never retry or use a fallback."""
        # Import lazily: eager Butler imports introduce metering/ToolDriver cycles.
        from agency.butler.service import ButlerAuditError

        try:
            if isinstance(self._butler, ButlerGatewayClient) and not self._config.beta_mode:
                response, pending = await self._butler.submit_message(message, sender, context)
                if pending and self._bot_id and self._butler.has_identity(sender):
                    try:
                        self._profiles.track_reply(self._bot_id, int(sender.split(":")[1]), pending)
                    except sqlite3.Error:
                        self._log.warning("telegram.reply_tracking_unavailable")
                        response += f"\nCheck /status {pending} for the result."
                return response, True
            response = await self._butler.handle_message(
                message, sender, context, commands_enabled=commands_enabled
            )
        except ButlerAuditError:
            self._log.warning("telegram.audit_unavailable")
            return _AUDIT_UNAVAILABLE_NOTICE, False
        except ButlerGatewayUnavailable:
            self._log.warning("telegram.gateway_unavailable")
            return GATEWAY_UNAVAILABLE_NOTICE, False
        return response, True

    async def _handle_research(self, args: str, sender: str, display_name: str = "Remex") -> str:
        """Run research through the Butler gateway's message surface only.

        The gateway routes the turn to its research agent server-side; this
        handler never touches an orchestrator, task store, or worker directly.
        """
        topic = args.strip()
        if not topic:
            return "Usage: /research <topic>"
        if self._butler is None:
            return GATEWAY_UNAVAILABLE_NOTICE
        response, acknowledged = await self._call_butler(
            f"Research: {topic}",
            sender,
            {"assistant_name": display_name},
            commands_enabled=True,
        )
        if not acknowledged or isinstance(self._butler, ButlerGatewayClient):
            return response
        output = assessed_output(
            response,
            assessment=None,
            task_id="gateway",
            execution_status="completed",
        )
        return f"🔍 *Research execution finished*\n\n{output}"

    async def _send_long(self, chat_id: int, text: str, limit: int | None = None) -> int:
        """Send text in safe parts; return how many parts were delivered.

        Each part fits the Telegram limit in UTF-16 units, so the adapter's
        own splitter never re-cuts it. A failure after earlier parts raises
        :class:`TelegramDeliveryUncertain` with the delivered count.
        """
        effective_limit = limit if limit is not None else self._config.max_message_length
        parts = split_for_delivery(text, effective_limit)
        delivered = 0
        for part in parts:
            try:
                await self._adapter.send_message(chat_id, part)
            except Exception as exc:
                raise TelegramDeliveryUncertain(len(parts), delivered) from exc
            delivered += 1
        return delivered

    async def _deliver(self, chat_id: int, text: str) -> dict[str, Any] | None:
        """Send one reply; return an uncertain result dict instead of raising.

        The producing job already ran exactly once, so a delivery failure is
        reported as uncertain and is never turned into a retry of that job.
        """
        try:
            await self._send_long(chat_id, text)
        except TelegramDeliveryUncertain as exc:
            self._log.warning(
                "telegram.delivery_uncertain",
                delivered_parts=exc.delivered_parts,
                total_parts=exc.total_parts,
            )
            return {
                "status": "uncertain",
                "reason": "delivery uncertain",
                "delivered_parts": exc.delivered_parts,
                "total_parts": exc.total_parts,
            }
        return None

    async def report_work(self) -> None:
        """Monitor existing user-scoped receipts without submitting any work."""
        cursor = 0
        while True:
            await asyncio.sleep(3)
            try:
                cursor = await self.report_batch(cursor)
            except sqlite3.Error:
                self._log.warning("telegram.reply_store_unavailable")

    async def report_batch(self, cursor: int = 0) -> int:
        if (
            not self._bot_id
            or self._config.beta_mode
            or self._channel is not None
            or not isinstance(self._butler, ButlerGatewayClient)
        ):
            return 0
        rows = self._profiles.pending_replies(self._bot_id, cursor)
        # A slow receipt must not block unrelated results for the full
        # message-submission timeout. Serialize sends so long replies stay intact.
        reads = asyncio.Semaphore(4)
        sends = asyncio.Lock()

        async def report(uid: int, ref: str) -> None:
            try:
                await self._report_reply(uid, ref, reads, sends)
            except Exception as exc:  # noqa: BLE001 - isolate each receipt, never log content
                self._log.warning("telegram.reply_unavailable", error_type=type(exc).__name__)

        async with asyncio.TaskGroup() as batch:
            for _, uid, ref in rows:
                batch.create_task(report(uid, ref))
        return rows[-1][0] if len(rows) == 16 else 0

    async def _report_reply(
        self, uid: int, ref: str, reads: asyncio.Semaphore, sends: asyncio.Lock
    ) -> None:
        sender = f"telegram:{uid}"
        if (
            not self._bot_id
            or uid not in self._config.allowed_user_ids
            or (self._config.allowed_chat_ids and uid not in self._config.allowed_chat_ids)
            or not self._butler.has_identity(sender)
        ):
            return
        try:
            async with reads, asyncio.timeout(10):
                result = await self._butler.task_status(ref, sender=sender)
        except ButlerTaskNotFound:
            self._profiles.claim_reply(self._bot_id, uid, ref)
            return
        except (ButlerGatewayUnavailable, TimeoutError):
            return  # Keep the receipt for the next poll. Never resubmit the job.
        if result.get("request_id") != ref:
            return
        state = result.get("state")
        step = result.get("workboard_step")
        async with sends:
            if (
                state == "running"
                and isinstance(step, str)
                and step
                and not result.get("cancel_requested")
            ):
                if self._profiles.claim_step(self._bot_id, uid, ref, step):
                    await self._deliver(uid, f"Butler · Workboard · {ref}\n{step[:300]}")
            elif state in ("completed", "blocked", "failed", "cancelled"):
                text = self._render_task("/status", ref, result)
                if self._profiles.claim_reply(self._bot_id, uid, ref):
                    await self._deliver(uid, text)

    async def _task_command(self, command: str, reference: str, sender: str = "") -> str:
        """Task status/cancel through scoped operations; no model, no retry."""
        if _TASK_REF_RE.fullmatch(reference) is None:
            return f"No task found for {reference[:64]}."
        if command == "/status" and self._channel is not None:
            # Installation-scoped read: another bot's request is not found.
            return await self._channel_status(reference)
        if command == "/cancel" and self._channel is not None and self._butler is None:
            # No installation-scoped cancel route exists in this tree.
            return _CHANNEL_CANCEL_UNAVAILABLE
        if self._butler is None:
            return GATEWAY_UNAVAILABLE_NOTICE
        identity = {"sender": sender} if isinstance(self._butler, ButlerGatewayClient) else {}
        try:
            if command == "/status":
                result = await self._butler.task_status(reference, **identity)
            else:
                result = await self._butler.cancel_task(reference, **identity)
        except ButlerTaskNotFound:
            # Foreign and unknown references are deliberately identical.
            return f"No task found for {reference}."
        except ButlerGatewayUnavailable:
            self._log.warning("telegram.gateway_unavailable")
            return GATEWAY_UNAVAILABLE_NOTICE
        if not isinstance(result, dict):
            return GATEWAY_UNAVAILABLE_NOTICE
        return self._render_task(command, reference, result)

    async def _channel_status(self, reference: str) -> str:
        """Status of one request inside this installation's own scope."""
        assert self._channel is not None
        try:
            result = await self._channel.read_request(reference)
        except ChannelRequestRejected as exc:
            # Foreign, revoked and unknown are the same 404 server-side.
            if exc.status_code == 404:
                return f"No task found for {reference}."
            return GATEWAY_UNAVAILABLE_NOTICE
        except ButlerGatewayUnavailable:
            self._log.warning("telegram.channel_unavailable")
            return GATEWAY_UNAVAILABLE_NOTICE
        return self._render_task("/status", reference, result)

    async def _channel_turn(self, update: dict[str, Any], chat_id: Any) -> dict[str, Any]:
        """Submit one Butler-bound turn to the private channel ingress.

        The installation credential names the bot, the provider-verified
        update supplies account/chat/topic/event, and the returned receipt is
        the only thing this poller may act on. A transient failure keeps the
        update pending (never a local fallback, never a fake success).
        """
        assert self._channel is not None
        payload = channel_request_payload(update)
        if payload is None:
            return {"status": "rejected", "reason": "unsupported update for channel ingress"}
        try:
            receipt = await self._channel.submit_request(payload)
        except ChannelRetryAfter as exc:
            # The poller owns the wait: do not advance the cursor.
            return {"status": "retry", "retry_after": exc.retry_after}
        except ChannelRequestRejected as exc:
            self._log.warning("telegram.channel_rejected", status=exc.status_code)
            if chat_id:
                await self._adapter.send_message(chat_id, _CHANNEL_REJECTED_NOTICE)
            return {"status": "rejected", "reason": "channel rejected"}
        except ButlerGatewayUnavailable:
            self._log.warning("telegram.channel_unavailable")
            if chat_id:
                await self._adapter.send_message(chat_id, GATEWAY_UNAVAILABLE_NOTICE)
            return {"status": "error", "reason": "channel ingress unavailable"}
        if chat_id:
            # A short reference, never the worker's eventual answer.
            await self._adapter.send_message(chat_id, f"Accepted. Ref: {receipt.request_id}")
        return {"status": "ok", "request_id": receipt.request_id}

    @staticmethod
    def _render_task(command: str, reference: str, result: dict[str, Any]) -> str:
        """Bounded, structured rendering of one gateway task receipt."""
        request_id = str(result.get("request_id") or reference)
        state = str(result.get("state") or "unknown")
        if state == "cancelled":
            return f"Task `{request_id}` was cancelled."
        if command == "/cancel":
            if result.get("cancel_requested") is True:
                return f"Cancellation requested for `{request_id}`. Current state: **{state}**."
            return f"Task `{request_id}` is already **{state}**; nothing to cancel."
        private = result.get("private_result")
        if isinstance(private, dict) and not result.get("cancel_requested"):
            body = private.get("text")
            if isinstance(body, str) and body.strip():
                if state == "completed" and private.get("kind") == "result":
                    agent = private.get("agent_name") or private.get("agent_id")
                    source = f"Result from {agent}" if agent else "Agent response"
                    return f"Butler · {source} · {request_id} (delivery unverified)\n\n{body}"
                if state in ("failed", "blocked") and private.get("kind") == "partial":
                    return f"Butler · Work {state} · {request_id} · Partial response\n\n{body}"
        lines = [f"📋 **Task** `{request_id}`", f"• **State:** {state}"]
        task_id = result.get("task_id")
        if isinstance(task_id, str) and task_id:
            lines.append(f"• **Worker task:** `{task_id}`")
        if result.get("cancel_requested") is True:
            lines.append("• **Cancellation: requested**")
        step = result.get("workboard_step") or result.get("last_verified_step")
        if isinstance(step, str) and step:
            lines.append(f"• **Last step:** {step[:300]}")
        decision = result.get("decision_needed")
        if isinstance(decision, str) and decision:
            lines.append(f"• **Decision needed:** {decision[:300]}")
        failures = result.get("failures")
        if isinstance(failures, list) and failures:
            lines.append("• **Failures:**")
            for f in failures[:3]:
                lines.append(f"  - {str(f)[:200]}")
        link = result.get("status_link")
        if isinstance(link, str) and link:
            lines.append(f"• **Link:** {link}")
        return "\n".join(lines)

    def _name_command(self, user_id: int, value: str, private: bool) -> tuple[str, bool]:
        """Return a reply and whether profile storage completed without error."""
        if not private:
            return "Please use /name in a private chat with this bot.", True
        if not value:
            current = self._profiles.get_name(user_id) or "Remex"
            return f"My name here is {current}. Use /name <nickname> or /name reset.", True
        try:
            if value.lower() == "reset":
                self._profiles.reset_name(user_id)
                return "Name reset to Remex for your conversations.", True
            self._profiles.set_name(user_id, value)
        except ValueError:
            return "Name must be 1–32 characters: letters, digits, spaces or hyphens.", True
        except Exception as exc:  # noqa: BLE001 — never claim a failed database write succeeded.
            # SQLite/driver errors can contain private input; log only the class.
            self._log.error("telegram.name_save_failed", error_class=type(exc).__name__)
            return "Could not save your name. Please try again.", False
        return f"You can call me {value.strip()} in your conversations.", True

    async def _system_answer(
        self, command: str, display_name: str = "Remex", sender: str = ""
    ) -> str:
        """Deterministic answers built from real gateway system state."""
        if command == "/agents":
            if self._butler is None:
                return GATEWAY_UNAVAILABLE_NOTICE
            try:
                identity = (
                    {"sender": sender} if isinstance(self._butler, ButlerGatewayClient) else {}
                )
                agents = await self._butler.list_agents(**identity)
            except ButlerGatewayUnavailable:
                self._log.warning("telegram.gateway_unavailable")
                return GATEWAY_UNAVAILABLE_NOTICE
            if not isinstance(agents, (list, tuple)):
                agents = []
            grouped: dict[str, list[str]] = {}
            for agent in agents:
                if isinstance(agent, dict):
                    name = str(agent.get("name", "?"))
                    domain = str(agent.get("domain", "?"))
                else:
                    name = str(getattr(agent, "name", "?"))
                    domain = str(getattr(agent, "domain", "?"))
                grouped.setdefault(domain, []).append(name)
            lines = [
                f"• **{domain}** ({len(names)}): {', '.join(names)}"
                for domain, names in grouped.items()
            ]
            header = f"🤖 **Registered agents ({len(agents)} live from the registry)**"
            return f"{header}\n\n" + "\n".join(lines)
        if command == "/status":
            if self._butler is None:
                return GATEWAY_UNAVAILABLE_NOTICE
            try:
                health = await self._butler.health_check()
            except ButlerGatewayUnavailable:
                self._log.warning("telegram.gateway_unavailable")
                return GATEWAY_UNAVAILABLE_NOTICE
            if not isinstance(health, dict):
                health = {}
            lines = ["🤖 *System status (live)*", ""]
            for key, label in (
                ("status", "Butler status"),
                ("butler", "Butler"),
                ("agents", "Agents"),
                ("version", "Version"),
                ("lattice", "Lattice"),
            ):
                if key in health:
                    lines.append(f"• {label}: {health[key]}")
            return "\n".join(lines)
        if command == "/whoami":
            return (
                f"🤖 I am *{display_name}* — your assistant and the gateway of The Agency, a real "
                "multi-agent system running on this machine. As Butler, I handle simple "
                "conversation myself and report who handles delegated work. "
                "Use /agents to see them, /status for system health. "
                "The Telegram bot account is shared; this name is private to your conversations."
            )
        if command in ("/start", "/help"):
            chat_help = (
                "I handle greetings, system questions and progress checks myself. "
                "For delegated work, I report the task state and agent when known. "
                "Start a message with ‘Butler only’ to prevent delegation.\n"
                if self._channel is None and not self._config.beta_mode
                else ""
            )
            thread_lines = (
                "• /new <title> — Start a thread\n"
                "• /threads — List your threads\n"
                "• /switch <title or id> — Continue a thread\n"
                "• /current — Show the active thread\n"
                if not self._config.beta_mode
                else ""
            )
            return (
                f"🤖 *The Agency — {display_name}*\n\n"
                "Commands:\n"
                "• /research <topic> — Web research with cited sources\n"
                "• /agents — List registered agents\n"
                "• /status [ref] — Live system health, or one task's status\n"
                "• /cancel <ref> — Cancel a task you started\n"
                "• /whoami — What this bot is\n"
                "• /name <nickname> — Your private name for me (/name reset to undo)\n"
                f"{thread_lines}\n"
                f"{chat_help}"
                "The Telegram bot account is shared; this name is private to your conversations."
            )
        return "Unknown command."

    async def _handle_propose_agent(self, args: str, sender: str) -> str:
        """Reject legacy creation until affected-peer governance exists."""
        _ = args, sender
        return BETA_CREATION_DISABLED

    async def _list_proposals(self) -> str:
        """Lattice proposals have no Butler gateway endpoint: explicit unavailable."""
        return LATTICE_UNAVAILABLE_NOTICE

    def _detect_agent_creation_intent(self, text: str) -> dict[str, Any] | None:
        """Detect if the user wants to create a new agent.

        Parses plain English and returns structured intent, or None.
        Examples:
            "create a new agent" → {}
            "make a bot called X" → {"name": "X"}
            "new agent named Y that does Z" → {"name": "Y", "description": "Z"}
            "spawn agent for finance" → {"domain": "finance"}
        """

        lower = text.lower().strip()
        # Remove common filler words
        lower = re.sub(
            r"^(hey|hi|hello|please|can you|could you|i want|i'd like|i need)\s*", "", lower
        )
        lower = re.sub(
            r"^(create|make|build|spawn|add|new)\s+(a|an|the)\s+(new\s+)?(agent|bot|one)\s*",
            "",
            lower,
        )
        lower = re.sub(r"^(create|make|build|spawn|add|new)\s+(agent|bot)\s*", "", lower)
        lower = re.sub(r"^(agent|bot)\s*", "", lower)

        if not lower or lower in ("agent", "a agent", "an agent", "the agent"):
            # User just said "create agent" without details
            return {}

        result = {}

        # Extract name: "called X", "named X", "name is X"
        name_match = re.search(
            r"(?:called|named|name is|name)\s+[\"']?([a-zA-Z][a-zA-Z0-9_-]*)", text, re.IGNORECASE
        )
        if name_match:
            result["name"] = name_match.group(1)

        # Extract domain: "for Y", "in Y", "that does Y"
        domain_match = re.search(
            r"(?:for|in|domain|specializ(?:e|es?)\s+in)\s+[\"']?([a-zA-Z][a-zA-Z0-9_-]*)",
            text,
            re.IGNORECASE,
        )
        if domain_match:
            result["domain"] = domain_match.group(1)

        # Extract capabilities BEFORE purpose (so "that does X" doesn't get consumed by purpose)
        cap_match = re.search(
            r"(?:that\s+(?:does|can)|can\s+do|with\s+capabilities?|capable\s+of)\s+(.+?)(?:\.|$)",
            text,
            re.IGNORECASE,
        )
        if cap_match:
            caps_text = cap_match.group(1)
            # Replace " and " with "," then split on ","
            caps_text = re.sub(r"\s+and\s+", ",", caps_text)
            caps = [c.strip().replace(" ", "_") for c in caps_text.split(",") if c.strip()]
            result["capabilities"] = caps

        # Extract purpose/description (after capabilities to avoid overlap)
        purpose_match = re.search(r"(?:to|so\s+it|that|which)\s+(.+?)(?:\.|$)", text, re.IGNORECASE)
        if purpose_match:
            # Don't override capabilities with purpose text
            existing_caps = result.get("capabilities")
            new_purpose = purpose_match.group(1).strip()
            if not existing_caps:
                result["purpose"] = new_purpose

        return result if result else {}

    async def _handle_plain_english_agent_creation(
        self, intent: dict[str, Any], sender: str
    ) -> str:
        """Reject legacy natural-language creation without synthetic votes."""
        _ = intent, sender
        return BETA_CREATION_DISABLED

    async def process_message(self, message: dict[str, Any]) -> str:
        """Process a message and return the response text."""
        if self._config.beta_mode:
            if not isinstance(message, dict) or not message:
                raise ValueError("no message")
            beta_reason = self._beta_rejection_reason(message)
            if beta_reason is not None:
                raise ValueError(beta_reason)
            beta_text = message.get("text", "")
            normalized = beta_text.strip().lower()
            token = normalized.split(None, 1)[0] if normalized else ""
            if token == "/proposals" or token in ("/propose-agent", "/propose_agent"):
                return BETA_CREATION_DISABLED
            if self._is_agent_creation_attempt(beta_text):
                return BETA_CREATION_DISABLED
            if token.startswith("/") and token not in (
                "/start",
                "/help",
                "/whoami",
                "/status",
                "/agents",
                "/name",
                "/research",
            ):
                return BETA_UNSUPPORTED_COMMAND
            # This API accepts caller-supplied dictionaries, not Telegram
            # transport evidence. Even deterministic commands route through
            # Butler here, so deny rather than create a principal from from.id.
            raise ValueError("trusted polling required")
        text = message.get("text", "")
        user_id = message.get("from", {}).get("id")
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("missing Telegram user ID")
        if reason := self._nonbeta_unauthorized_reason(user_id):
            raise ValueError(reason)
        sender = f"telegram:{user_id}"
        chat = message.get("chat", {})
        if not isinstance(chat, dict):
            chat = {}
        # Pre-parse private-chat guard (§1C.2). A missing chat (legacy
        # synthetic callers) is tolerated as private; any explicit
        # non-private type or mismatched chat id is rejected before parsing.
        if chat:
            chat_type = chat.get("type")
            if chat_type is not None and chat_type != "private":
                raise ValueError("private chat required")
            if chat.get("id") is not None and chat.get("id") != user_id:
                raise ValueError("private chat required")
        command_token = text.strip().lower().split(maxsplit=1)[0] if text.strip() else ""
        command_base = command_token.split("@", 1)[0]
        if command_base in (
            "/proposals",
            "/propose-agent",
            "/propose_agent",
        ) or self._is_agent_creation_attempt(text):
            return BETA_CREATION_DISABLED
        private = True
        display_name = self._profiles.get_name(user_id) or "Remex"
        # Legacy entry point mirrors the update path: this bot's thread
        # commands run owner-scoped via commands_enabled only in private
        # chats; anything else slash-shaped is deterministic. (Beta raises
        # before reaching here.)
        normalized = _normalize_thread_command(text)
        if normalized is not None:
            if not private:
                return _THREAD_PRIVATE_ONLY
            if self._butler is not None:
                response, _audit_acknowledged = await self._call_butler(
                    normalized, sender, {"assistant_name": display_name}, commands_enabled=True
                )
                return str(response)
            return GATEWAY_UNAVAILABLE_NOTICE
        unknown = _unknown_command_name(text)
        if unknown is not None:
            return unknown_command_text(unknown)
        if self._butler is not None:
            response, _audit_acknowledged = await self._call_butler(
                text, sender, {"assistant_name": display_name}, commands_enabled=private
            )
            return str(response)
        return GATEWAY_UNAVAILABLE_NOTICE

    async def send_response(self, chat_id: int, text: str) -> dict[str, Any]:
        """Send a response to a Telegram chat."""
        return await self._adapter.send_message(chat_id, text)

    async def close(self) -> None:
        """Close transport/profile resources, not injected backend services."""
        try:
            await self._adapter.close()
        except BaseException as primary:
            try:
                self._profiles.close()
            except BaseException:  # noqa: BLE001 - preserve primary failure/cancellation
                primary.add_note("Telegram profile cleanup also failed")
            raise
        else:
            self._profiles.close()

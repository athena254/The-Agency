"""Telegram bot entry point."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, ClassVar

import httpx
import structlog

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

# Load .env before importing config
from dotenv import load_dotenv

load_dotenv()

from agency.telegram.budget_store import BetaBudgetStore
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import (
    ButlerGatewayClient,
    ChannelGatewayClient,
    resolve_channel_token,
)
from agency.telegram.handler import TelegramHandler
from agency.telegram.profile_store import ProfileStore
from agency.workflows.recovery import RecoverableLock

logger = structlog.get_logger(__name__)

_POLL_STATE_TABLE = "telegram_poll_state"
_POLL_STATE_KEY = "offset"
# Terminal handler outcomes: safe to advance past. A non-terminal status
# ("error", unknown) stays pending for retry. Handler exceptions differ by
# mode (see _poll_batch): beta stays pending for ledger-mediated replay,
# nonbeta dead-letters past the poison update.
_ADVANCING_STATUSES = frozenset({"ok", "ignored", "rejected"})
# Hidden until peer governance can verify affected-consumer participation.
_DISABLED_GOVERNANCE_COMMANDS = frozenset({"propose_agent", "proposals"})
# Thread commands run only on the private nonbeta path; the beta menu must
# not advertise what beta cannot execute.
_THREAD_MENU_COMMANDS = frozenset({"new", "threads", "switch", "current"})
_MAX_SEEN_IDS = 1000
_MAX_BACKOFF_SECONDS = 30.0
# Provider-requested waits (HTTP 429 Retry-After) are honoured but bounded.
_MAX_PROVIDER_DELAY_SECONDS = 300.0
# A persisted offset far ahead of this bot's real update stream is corrupt
# (e.g. copied from a different bot/DB): getUpdates(offset=<huge>) then
# starves every newer update, while any unconfirmed tail is redelivered
# into duplicate-skip forever. Detection is NON-EMPTY batches only: after
# _OFFSET_REGRESSION_STREAK consecutive batches whose newest delivered
# update_id lags the offset by more than _OFFSET_REGRESSION_MARGIN, step
# the persisted offset back to newest+1. Empty batches NEVER count —
# Telegram update ids are a global sparse sequence, so an empty batch at a
# healthy offset looks identical to starvation, and stepping back on
# empties would regress a good offset forever (live-verified bug). The
# corrupt-future case still heals: Telegram redelivers the unconfirmed
# tail (< offset) as non-empty batches, which trip the guard. The margin
# absorbs id-ordering slack for healthy pollers; any non-lagging batch
# resets the streak, and a successful regression disarms until the next
# lagging streak.
_OFFSET_REGRESSION_MARGIN = 1_000_000
_OFFSET_REGRESSION_STREAK = 2


def _extract_update_id(update: Any) -> int | None:
    """Return a valid Telegram update ID, or None for malformed updates."""
    if not isinstance(update, dict):
        return None
    update_id = update.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        return None
    if update_id <= 0:
        return None
    return update_id


def _is_poll_conflict(error: Exception) -> bool:
    """Detect a 409 competing-poller conflict without leaking tokens."""
    if isinstance(error, httpx.HTTPStatusError):
        response = error.response
        if response is not None and response.status_code == 409:
            return True
    message = str(error).lower()
    return "409" in message and "conflict" in message


class TelegramBot:
    """Telegram bot that connects to the Agency."""

    # The command menu registered with Telegram (setMyCommands).
    COMMANDS: ClassVar[list[dict[str, str]]] = [
        {"command": "start", "description": "Show welcome and command list"},
        {"command": "status", "description": "Live system health, or /status <ref> for a task"},
        {"command": "cancel", "description": "Cancel a task: /cancel <ref>"},
        {"command": "agents", "description": "List registered agents"},
        {"command": "research", "description": "Research a topic: /research <topic>"},
        {"command": "whoami", "description": "What this bot is"},
        {"command": "name", "description": "Set your private name for this assistant"},
        {"command": "new", "description": "Create a thread: /new <title>"},
        {"command": "threads", "description": "List your threads"},
        {"command": "switch", "description": "Switch thread: /switch <title or id>"},
        {"command": "current", "description": "Show the active thread"},
    ]

    def __init__(
        self,
        token: str,
        webhook_url: str | None = None,
        *,
        config: TelegramConfig | None = None,
        poll_db_path: str | None = None,
        beta_budget_db_path: str | None = None,
        gateway_client: ButlerGatewayClient | None = None,
        channel_client: ChannelGatewayClient | None = None,
        expected_bot_id: str | int | None = None,
    ) -> None:
        self._config = (
            config
            if config is not None
            else TelegramConfig(bot_token=token, webhook_url=webhook_url)
        )
        if self._config.beta_mode and self._config.webhook_url:
            raise ValueError("beta webhook is disabled until Butler lifecycle and audit are wired")
        self._polling_marker = object()
        budget_path = (
            beta_budget_db_path
            if beta_budget_db_path is not None
            else os.environ.get("TELEGRAM_BETA_BUDGET_DB_PATH", "")
        )
        if self._config.beta_mode and (
            not budget_path.strip() or budget_path.strip() == ":memory:"
        ):
            raise ValueError("beta requires persistent TELEGRAM_BETA_BUDGET_DB_PATH")
        self._budget = BetaBudgetStore(budget_path) if self._config.beta_mode else None
        # The token is never persisted in the ledger; its digest separates bot
        # namespaces if a ledger path is accidentally shared.
        self._budget_bot_id = hashlib.sha256(token.encode()).hexdigest()
        # Plan §1C.1: the bot is a client of the already-running Butler
        # gateway (127.0.0.1:8001) — it never starts a second in-process
        # Butler/orchestrator and has no local execution fallback.
        self._gateway_client = gateway_client or ButlerGatewayClient()
        # Channel mode (plan 08): one installation credential for this poller.
        # The credential is never chosen from a shared file's first entry.
        self._channel_client: ChannelGatewayClient | None = (
            channel_client
            if channel_client is not None
            else (ChannelGatewayClient() if resolve_channel_token() else None)
        )
        self._expected_bot_id = (
            str(expected_bot_id).strip()
            if expected_bot_id is not None
            else os.environ.get("TELEGRAM_EXPECTED_BOT_ID", "").strip()
        )
        self._handler = TelegramHandler(
            self._config,
            butler=self._gateway_client,
            budget=self._budget,
            bot_id=self._budget_bot_id,
            polling_marker=self._polling_marker,
            channel=self._channel_client,
            profile_store=ProfileStore(
                os.environ.get("REMEX_PROFILE_DB_PATH", "data/remex_profiles.db")
            ),
        )
        self._running = False
        self._offset: int | None = None
        self._offset_regression_streak = 0
        self._seen: set[int] = set()
        self._poll_db_path: str | None = None
        self._poll_conn: sqlite3.Connection | None = None
        self._consecutive_failures = 0
        # P0-2: durable poll offset in every mode, same SQLite store as beta.
        # Beta requires an explicit path. Nonbeta opens the store whenever a
        # path is supplied (argument or TELEGRAM_POLL_DB_PATH) — the canonical
        # launcher supplies a default under data/ — while bare dev/test
        # construction without a path stays in-memory so unit tests remain
        # hermetic and never share a poller cursor.
        resolved = (
            poll_db_path
            if poll_db_path is not None
            else os.environ.get("TELEGRAM_POLL_DB_PATH", "")
        ).strip()
        if self._config.beta_mode and not resolved:
            raise ValueError(
                "beta mode requires a nonempty TELEGRAM_POLL_DB_PATH "
                "(explicit user-managed absolute path preferred)"
            )
        # Single-instance lock for the durable poller (acquired in start()).
        self._poll_lock: RecoverableLock | None = (
            RecoverableLock(resolved) if resolved and resolved != ":memory:" else None
        )
        if resolved:
            self._poll_db_path = resolved
            self._open_poll_db()

    def commands_for_mode(self) -> list[dict[str, str]]:
        """Hide governance commands until peer voting is actually available."""
        return [
            c
            for c in self.COMMANDS
            if c["command"] not in _DISABLED_GOVERNANCE_COMMANDS
            and (not self._config.beta_mode or c["command"] not in _THREAD_MENU_COMMANDS)
        ]

    def _open_poll_db(self) -> None:
        """Open the poll-state DB and resume the persisted offset. Safe to retry."""
        assert self._poll_db_path
        try:
            parent = os.path.dirname(os.path.abspath(self._poll_db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            conn = sqlite3.connect(self._poll_db_path)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {_POLL_STATE_TABLE}"
                    "(key TEXT PRIMARY KEY, next_offset INTEGER NOT NULL)"
                )
                # Durable idempotency claims keyed (bot_id, update_id): an
                # update is claimed (committed) before the handler/gateway
                # executes it, so a crash/redelivery can never re-execute.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS telegram_processed_updates"
                    "(bot_id TEXT NOT NULL, update_id INTEGER NOT NULL,"
                    " PRIMARY KEY (bot_id, update_id))"
                )
                conn.commit()
                row = conn.execute(
                    f"SELECT next_offset FROM {_POLL_STATE_TABLE} WHERE key = ?",
                    (_POLL_STATE_KEY,),
                ).fetchone()
                if row is not None and int(row[0]) > 0:
                    self._offset = int(row[0])
                self._poll_conn = conn
            except Exception:
                conn.close()
                raise
        except Exception as exc:
            self._poll_conn = None
            raise RuntimeError("telegram poll state unavailable; refusing start") from exc

    def _acquire_poll_lock(self) -> bool:
        """Take the single-instance poller lock; False when another poller holds it."""
        if self._poll_lock is None:
            return True
        return self._poll_lock.acquire()

    def _release_poll_lock(self) -> None:
        if self._poll_lock is not None:
            self._poll_lock.release()

    def _claim_update(self, update_id: int) -> bool:
        """Durably claim ``(bot_id, update_id)`` before execution.

        Returns True when this poller newly claimed the update, False when
        it was already claimed (replay: caller must not re-execute). With no
        poll DB open (hermetic dev construction) there is no durable store,
        so every update claims — in-memory ``_seen``/offset still dedupe.
        Raises on persist failure (fail-closed: caller backs off).
        """
        if self._poll_conn is None:
            return True
        try:
            cursor = self._poll_conn.execute(
                "INSERT OR IGNORE INTO telegram_processed_updates(bot_id, update_id) VALUES (?, ?)",
                (self._budget_bot_id, update_id),
            )
            self._poll_conn.commit()
        except sqlite3.Error as exc:
            logger.error("telegram_poll_claim_failed")
            raise RuntimeError("telegram poll claim failed") from exc
        return cursor.rowcount == 1

    def _persist_offset(self, next_offset: int) -> None:
        """Persist next_offset durably when a poll DB is open; raise on failure.

        At-least-once only: a local commit can never atomically include the
        Telegram send, so a crash between send and commit may redeliver
        (a duplicate reply is unavoidable); handler commands stay idempotent.
        """
        if self._poll_conn is None:
            return
        try:
            self._poll_conn.execute(
                f"INSERT OR REPLACE INTO {_POLL_STATE_TABLE}(key, next_offset) VALUES (?, ?)",
                (_POLL_STATE_KEY, next_offset),
            )
            self._poll_conn.commit()
        except sqlite3.Error as exc:
            logger.error("telegram_poll_persist_failed")
            raise RuntimeError("telegram poll state persist failed") from exc

    def _confirm_offset(self, update_id: int) -> None:
        """Persist-before-advance the offset past ``update_id``. Monotonic.

        Telegram confirms an update only when a later getUpdates call passes
        offset=update_id+1, so every terminal path for an update (handled,
        duplicate, dead-lettered) must confirm it here or Telegram redelivers
        it forever. Never regresses: an offset already past the update is a
        no-op. Raises when the durable persist fails; callers then back off
        without advancing in-memory state (fail-closed, P0 semantics).
        """
        next_offset = update_id + 1
        if self._offset is not None and next_offset <= self._offset:
            return
        self._persist_offset(next_offset)
        self._offset = next_offset

    def _maybe_regress_corrupt_offset(self, batch_max_update_id: int | None) -> bool:
        """Detect a corrupt persisted offset starving the poller; regress once.

        ``batch_max_update_id`` is None for empty batches. Empty batches
        never count: with sparse global update ids, an idle poller at a
        healthy offset receives empty batches forever, indistinguishable
        from starvation — stepping back on empties regresses a good offset
        without bound (live-verified). Only non-empty batches whose newest
        id lags the offset by more than _OFFSET_REGRESSION_MARGIN count;
        after _OFFSET_REGRESSION_STREAK consecutive such batches the stored
        offset cannot belong to this bot's stream (copied DB, token swap):
        regress persist-before-advance to newest+1 — confirming the whole
        redelivered tail — and clear _seen so the tail replays through the
        normal handler paths (allowlist/idempotency still apply) instead
        of being duplicate-skipped. The corrupt-future case still heals:
        Telegram redelivers the unconfirmed tail below the offset as
        non-empty batches. A successful regression disarms (streak reset);
        a fresh lagging streak is required to regress again. Returns True
        only when this call regressed, so the caller treats this batch's
        updates as the replay (their ids are < the new offset and would
        otherwise be offset-skipped). Raises on persist failure; caller
        backs off fail-closed.
        """
        assert self._offset is not None
        if batch_max_update_id is None:
            return False
        if batch_max_update_id >= self._offset - _OFFSET_REGRESSION_MARGIN:
            self._offset_regression_streak = 0
            return False
        self._offset_regression_streak += 1
        if self._offset_regression_streak < _OFFSET_REGRESSION_STREAK:
            return False
        regressed_to = batch_max_update_id + 1
        self._persist_offset(regressed_to)
        logger.error(
            "telegram_poll_offset_regressed",
            from_offset=self._offset,
            to_offset=regressed_to,
            batch_max_update_id=batch_max_update_id,
        )
        self._offset = regressed_to
        self._seen.clear()
        self._offset_regression_streak = 0
        return True

    def _remember_seen(self, update_id: int) -> None:
        """Record update_id in the bounded replay window."""
        self._seen.add(update_id)
        if len(self._seen) > _MAX_SEEN_IDS:
            cutoff = self._offset or 0
            self._seen = {i for i in self._seen if i >= cutoff}
            if len(self._seen) > _MAX_SEEN_IDS:
                self._seen = set(sorted(self._seen)[-_MAX_SEEN_IDS:])

    async def _verify_installation(self) -> None:
        """Refuse to poll unless getMe is exactly the configured bot.

        A poller owns one installation: its own credential, lock, cursor and
        claims database. A token that answers as another bot is never used.
        """
        if self._channel_client is None:
            return
        me = await self._handler._adapter.get_me()
        bot_id = me.get("id")
        if (
            me.get("is_bot") is not True
            or isinstance(bot_id, bool)
            or not isinstance(bot_id, int)
            or bot_id <= 0
        ):
            raise RuntimeError("telegram getMe did not return a bot identity")
        if not self._expected_bot_id:
            raise RuntimeError("channel mode requires TELEGRAM_EXPECTED_BOT_ID")
        if str(bot_id) != self._expected_bot_id:
            raise RuntimeError("telegram getMe does not match the expected bot installation")

    async def start(self) -> None:
        """Start the bot."""
        logger.info("telegram_bot_starting")
        await self._verify_installation()
        if not self._acquire_poll_lock():
            raise RuntimeError(
                "another telegram poller already holds this poll database; refusing to start"
            )
        if self._config.beta_mode:
            if self._budget is None:
                raise RuntimeError("beta budget unavailable")
            await self._budget.initialize()
        self._running = True

        # Register the command menu so Telegram's autocomplete matches
        # what the handler actually supports (beta hides disabled creation).
        commands = self.commands_for_mode()
        try:
            await self._handler._adapter.set_my_commands(commands)
            logger.info("telegram_commands_registered", count=len(commands))
        except Exception as exc:  # noqa: BLE001 — menu is cosmetic, never fatal
            # Error class only: transport exceptions can embed the token URL.
            logger.warning("telegram_commands_register_failed", error_type=type(exc).__name__)

        if self._config.webhook_url:
            await self._handler._adapter.set_webhook(
                self._config.webhook_url,
                secret_token=self._config.webhook_secret,
            )
            logger.info("telegram_webhook_set", url=self._config.webhook_url)
        else:
            logger.info("telegram_polling_started")
            reporter = None
            if not self._config.beta_mode and self._channel_client is None:
                reporter = asyncio.create_task(self._handler.report_work())
            try:
                await self._poll()
            finally:
                if reporter is not None:
                    reporter.cancel()
                    await asyncio.gather(reporter, return_exceptions=True)

    async def stop(self) -> None:
        """Stop the bot."""
        logger.info("telegram_bot_stopping")
        self._running = False
        try:
            if self._poll_conn is not None:
                self._poll_conn.close()
        except Exception:  # noqa: BLE001 — shutdown must stay safe.
            logger.warning("telegram_poll_close_failed")
        finally:
            self._poll_conn = None
        await self._handler.close()
        if self._budget is not None:
            await self._budget.close()
        await self._gateway_client.close()
        if self._channel_client is not None:
            await self._channel_client.close()
        self._release_poll_lock()
        logger.info("telegram_bot_stopped")

    def _backoff_delay(self) -> float:
        return min(2.0 ** min(self._consecutive_failures, 5), _MAX_BACKOFF_SECONDS)

    async def _poll_batch(self) -> str:
        """Fetch and handle one batch. Returns 'ok', 'transient', or 'conflict'."""
        try:
            updates = await self._handler._adapter.get_updates(
                offset=self._offset,
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001 — classify transport failures.
            if _is_poll_conflict(exc):
                # 409 competing poller: stop instead of retrying invisibly.
                # Never include tokens or update bodies in the escalation.
                logger.error(
                    "telegram_poll_conflict",
                    error="polling conflict (409): another poller holds this bot; stopping",
                )
                self._running = False
                return "conflict"
            self._consecutive_failures += 1
            delay = self._backoff_delay()
            logger.warning(
                "telegram_poll_transient",
                error_type=type(exc).__name__,
                backoff=delay,
                attempt=self._consecutive_failures,
            )
            await asyncio.sleep(delay)
            return "transient"
        valid_ids = [uid for uid in (_extract_update_id(u) for u in updates) if uid is not None]
        # Empty batches pass None and never trigger regression (see helper):
        # sparse global update ids make idle-empty indistinguishable from
        # starvation. The corrupt-future case heals via the non-empty
        # redelivered tail Telegram sends below a future offset. When this
        # batch itself regressed the offset, its updates are the replay:
        # skip the offset-based duplicate check for them (their ids are
        # below the new offset by construction) — _seen was just cleared.
        batch_is_replay = False
        if self._offset is not None:
            try:
                batch_is_replay = self._maybe_regress_corrupt_offset(
                    max(valid_ids) if valid_ids else None
                )
            except Exception as exc:  # noqa: BLE001 — durable commit failed.
                self._consecutive_failures += 1
                delay = self._backoff_delay()
                logger.warning(
                    "telegram_poll_persist_retry",
                    error_type=type(exc).__name__,
                    backoff=delay,
                    attempt=self._consecutive_failures,
                )
                await asyncio.sleep(delay)
                return "transient"
        for update in updates:
            update_id = _extract_update_id(update)
            if update_id is None:
                logger.warning("telegram_poll_malformed_update")
                continue
            if not batch_is_replay and (
                update_id in self._seen or (self._offset is not None and update_id < self._offset)
            ):
                logger.info("telegram_poll_duplicate_skipped", update_id=update_id)
                # Offset IS the acknowledgement: confirm past the duplicate
                # or Telegram redelivers it on every poll (immediately, no
                # long-poll wait) and newer updates starve in a tight loop.
                # _confirm_offset is monotonic, so an already-confirmed
                # update is a no-op here and the offset never regresses.
                try:
                    self._confirm_offset(update_id)
                except Exception as exc:  # noqa: BLE001 — durable commit failed.
                    self._consecutive_failures += 1
                    delay = self._backoff_delay()
                    logger.warning(
                        "telegram_poll_persist_retry",
                        error_type=type(exc).__name__,
                        backoff=delay,
                        attempt=self._consecutive_failures,
                        update_id=update_id,
                    )
                    await asyncio.sleep(delay)
                    return "transient"
                continue
            if not self._config.beta_mode and self._channel_client is None:
                # Durable idempotency (§1C.3): claim (bot_id, update_id)
                # committed BEFORE execution/cursor advance. A replay after
                # crash/restart (or corrupt-offset regression) hits this
                # claim and is confirmed past without re-executing. Beta
                # already claims durably in its budget ledger reserve.
                # Channel mode skips the local short-circuit: the ingress
                # receipt keyed by (route, provider event) is the durable
                # idempotency, so a crash after acceptance reuses it instead
                # of losing the pending update to a local claim.
                try:
                    claimed = self._claim_update(update_id)
                except Exception as exc:  # noqa: BLE001 — durable commit failed.
                    self._consecutive_failures += 1
                    delay = self._backoff_delay()
                    logger.warning(
                        "telegram_poll_persist_retry",
                        error_type=type(exc).__name__,
                        backoff=delay,
                        attempt=self._consecutive_failures,
                        update_id=update_id,
                    )
                    await asyncio.sleep(delay)
                    return "transient"
                if not claimed:
                    logger.info("telegram_poll_duplicate_skipped", update_id=update_id)
                    try:
                        self._confirm_offset(update_id)
                    except Exception as exc:  # noqa: BLE001 — durable commit failed.
                        self._consecutive_failures += 1
                        delay = self._backoff_delay()
                        logger.warning(
                            "telegram_poll_persist_retry",
                            error_type=type(exc).__name__,
                            backoff=delay,
                            attempt=self._consecutive_failures,
                            update_id=update_id,
                        )
                        await asyncio.sleep(delay)
                        return "transient"
                    self._remember_seen(update_id)
                    continue
            try:
                if self._config.beta_mode:
                    result = await self._handler._handle_polled_update(
                        update, update_id, self._polling_marker
                    )
                else:
                    result = await self._handler.handle_update(update)
            except Exception as exc:  # noqa: BLE001 — classified by mode below.
                if self._channel_client is not None and not self._config.beta_mode:
                    # Channel mode: neither durable acceptance nor an explicit
                    # terminal rejection happened, so the update stays pending
                    # (no dead-letter, no local claim to hide the replay). The
                    # next submission reuses the server-side receipt.
                    self._consecutive_failures += 1
                    delay = self._backoff_delay()
                    logger.error(
                        "telegram_poll_channel_error",
                        error_type=type(exc).__name__,
                        update_id=update_id,
                        backoff=delay,
                        attempt=self._consecutive_failures,
                    )
                    await asyncio.sleep(delay)
                    return "transient"
                if self._config.beta_mode:
                    # Beta unchanged (P0): back off, keep offset — Telegram
                    # redelivers and the budget ledger converts the replay
                    # into a terminal duplicate rejection, so a failed send
                    # after execution cannot wedge beta or repeat its write.
                    self._consecutive_failures += 1
                    delay = self._backoff_delay()
                    logger.error(
                        "telegram_poll_handler_error",
                        error_type=type(exc).__name__,
                        update_id=update_id,
                        backoff=delay,
                        attempt=self._consecutive_failures,
                    )
                    await asyncio.sleep(delay)
                    return "transient"
                # Nonbeta poison dead-letter. Nonbeta has no budget ledger
                # and the poller cannot cleanly distinguish a transient send
                # failure from a deterministic handler bug, so retrying
                # forever would re-execute this update on every redelivery
                # and wedge the bot. Prefer losing this one message (the
                # owner can resend) over wedging: log identifiers only (no
                # message content/secrets), confirm past it, keep polling.
                logger.error(
                    "telegram_poll_handler_dead_letter",
                    error_type=type(exc).__name__,
                    update_id=update_id,
                )
                try:
                    self._confirm_offset(update_id)
                except Exception as confirm_exc:  # noqa: BLE001 — commit failed.
                    self._consecutive_failures += 1
                    delay = self._backoff_delay()
                    logger.warning(
                        "telegram_poll_persist_retry",
                        error_type=type(confirm_exc).__name__,
                        backoff=delay,
                        attempt=self._consecutive_failures,
                        update_id=update_id,
                    )
                    await asyncio.sleep(delay)
                    return "transient"
                self._remember_seen(update_id)
                continue
            status = result.get("status") if isinstance(result, dict) else None
            if status == "retry":
                # The ingress answered 429: honour the provider delay and keep
                # the cursor where it is, so the same update is retried.
                retry_after = result.get("retry_after") if isinstance(result, dict) else None
                self._consecutive_failures += 1
                delay = self._backoff_delay()
                if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                    delay = max(delay, min(float(retry_after), _MAX_PROVIDER_DELAY_SECONDS))
                logger.warning(
                    "telegram_poll_retry_after",
                    update_id=update_id,
                    backoff=delay,
                    attempt=self._consecutive_failures,
                )
                await asyncio.sleep(delay)
                return "transient"
            # "uncertain" means the job already ran exactly once and only the
            # reply delivery is ambiguous. Nonbeta dead-letters it (confirmed
            # past, never re-executed) exactly like the handler-exception path
            # above; beta keeps the offset for ledger-mediated replay.
            uncertain_delivery = status == "uncertain"
            if status in _ADVANCING_STATUSES or (uncertain_delivery and not self._config.beta_mode):
                if uncertain_delivery:
                    logger.error(
                        "telegram_poll_delivery_uncertain_dead_letter",
                        update_id=update_id,
                    )
                try:
                    self._confirm_offset(update_id)
                except Exception as exc:  # noqa: BLE001 — durable commit failed.
                    self._consecutive_failures += 1
                    delay = self._backoff_delay()
                    logger.warning(
                        "telegram_poll_persist_retry",
                        error_type=type(exc).__name__,
                        backoff=delay,
                        attempt=self._consecutive_failures,
                        update_id=update_id,
                    )
                    await asyncio.sleep(delay)
                    return "transient"
                self._remember_seen(update_id)
            else:
                # Non-terminal handler status: back off, keep offset — the
                # update stays pending for retry, never dropped.
                self._consecutive_failures += 1
                delay = self._backoff_delay()
                logger.warning(
                    "telegram_poll_not_advanced",
                    status=status,
                    update_id=update_id,
                    backoff=delay,
                    attempt=self._consecutive_failures,
                )
                await asyncio.sleep(delay)
                return "transient"
        self._consecutive_failures = 0
        return "ok"

    async def _poll(self) -> None:
        """Poll for updates."""
        while self._running:
            try:
                outcome = await self._poll_batch()
            except Exception as e:  # noqa: BLE001 — keep polling after a failed update.
                self._consecutive_failures += 1
                delay = self._backoff_delay()
                # Error class only: transport exceptions can embed token URLs.
                logger.error("telegram_poll_error", error_type=type(e).__name__)
                await asyncio.sleep(delay)
                continue
            if outcome == "conflict":
                return


async def main() -> None:
    """Main entry point."""

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        print("Error: TELEGRAM_BOT_TOKEN environment variable not set")
        print("Set it with: export TELEGRAM_BOT_TOKEN=your_token_here")
        sys.exit(1)

    webhook_url = os.environ.get("TELEGRAM_WEBHOOK_URL")
    # Durable poller by default on the direct entry point too (the canonical
    # launcher sets the same default); bare library construction in tests
    # stays in-memory and hermetic.
    os.environ.setdefault(
        "TELEGRAM_POLL_DB_PATH",
        str(Path(__file__).resolve().parent.parent / "data" / "telegram_poll.db"),
    )

    try:
        bot = TelegramBot(token=token, webhook_url=webhook_url)
    except ValueError as exc:
        # Config fail-fast (e.g. AGENCY_REQUIRE_TELEGRAM_ALLOWLIST=1 with an
        # empty allowlist): clear message, nonzero exit, no poller started.
        print(f"Error: {exc}")
        sys.exit(1)
    try:
        await bot.start()
    except KeyboardInterrupt:
        await bot.stop()


if __name__ == "__main__":
    asyncio.run(main())

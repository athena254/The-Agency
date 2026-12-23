"""Forge Phase 6 cost helper: record token usage and aggregate costs.

Records per-run token usage (model, tokens, cost) into a SQLite store and
produces bounded aggregate reports. Capture-only: does not call any provider.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.admission.spending import SpendingError, SpendingLedger
from agency.core.sqlite_store import open_store

logger = structlog.get_logger(__name__)

MAX_RUN_ID_CHARS = 128
MAX_MODEL_CHARS = 128
MAX_ENTRIES = 100_000

CostGate = Literal["PASS", "FAIL"]

CAVEATS: tuple[str, ...] = (
    "cost_capture_only",
    "no_provider_call",
    "release_not_authorized",
)


CostStatus = Literal["success", "failed", "timeout", "unknown"]


class CostEntry(BaseModel):
    """A single recorded cost entry for one attempt.

    ``metered`` says whether a real cost was reported: an unmetered entry's
    ``cost`` stays 0.0 for numeric compatibility but means UNKNOWN, never a
    known zero. ``idempotency_key`` makes a replayed report count once.
    Every new field is defaulted so legacy rows still validate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str = Field(min_length=1)
    created_at: datetime
    run_id: str = Field(min_length=1, max_length=MAX_RUN_ID_CHARS)
    model: str = Field(min_length=1, max_length=MAX_MODEL_CHARS)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cost: float = Field(default=0.0, ge=0)
    attempt: int = Field(default=0, ge=0)
    status: CostStatus = "unknown"
    metered: bool = False
    idempotency_key: str = Field(default="", max_length=MAX_RUN_ID_CHARS)

    @property
    def cost_usd(self) -> float:
        return self.cost

    @property
    def tokens(self) -> int:
        return self.total_tokens


class CostReport(BaseModel):
    """Immutable bounded aggregate cost report."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    entries: tuple[CostEntry, ...] = ()
    total_tokens: int = Field(default=0, ge=0)
    total_cost: float = Field(default=0.0, ge=0)
    by_model: dict[str, dict[str, float]] = Field(default_factory=dict)
    by_model_cost: dict[str, float] = Field(default_factory=dict)
    by_model_tokens: dict[str, int] = Field(default_factory=dict)
    # Coverage: a numeric total alone cannot say whether it is complete.
    metered_entries: int = Field(default=0, ge=0)
    unmetered_entries: int = Field(default=0, ge=0)
    unknown_cost: bool = False
    coverage: Literal["complete", "partial", "unknown"] = "unknown"
    gate: CostGate = "PASS"
    caveats: tuple[str, ...] = CAVEATS
    note: str = "Bounded cost capture; does not call providers or authorize release."

    @property
    def entry(self) -> CostEntry | None:
        return self.entries[-1] if self.entries else None

    @property
    def latest_entry(self) -> CostEntry | None:
        return self.entry


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_cost_entries (
    entry_id   TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    run_id     TEXT NOT NULL,
    model      TEXT NOT NULL,
    dedupe_key TEXT NOT NULL DEFAULT '',
    document   TEXT NOT NULL
);
"""

_DEDUPE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS forge_cost_dedupe "
    "ON forge_cost_entries(dedupe_key) WHERE dedupe_key <> ''"
)


class CostStore:
    """Synchronous SQLite persistence for cost entries."""

    def __init__(self, db_path: str | Path = "forge_cost.db") -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)
        # Migrate an existing table in place; the partial unique index tolerates
        # pre-existing rows (all of them have an empty dedupe key).
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(forge_cost_entries)")}
        if "dedupe_key" not in columns:
            self._conn.execute(
                "ALTER TABLE forge_cost_entries ADD COLUMN dedupe_key TEXT NOT NULL DEFAULT ''"
            )
        self._conn.execute(_DEDUPE_INDEX)
        self._conn.commit()

    def _existing(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT entry_id FROM forge_cost_entries WHERE dedupe_key = ?", (key,)
        ).fetchone()
        return str(row[0]) if row is not None else None

    def save(self, entry: CostEntry) -> str:
        """Persist one entry; a replayed idempotency key returns the first row."""
        if not isinstance(entry, CostEntry):
            raise TypeError("entry must be a CostEntry")
        key = entry.idempotency_key[:MAX_RUN_ID_CHARS]
        if key:
            existing = self._existing(key)
            if existing is not None:
                return existing
        try:
            self._conn.execute(
                "INSERT INTO forge_cost_entries "
                "(entry_id, created_at, run_id, model, dedupe_key, document) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    entry.entry_id,
                    entry.created_at.isoformat(),
                    entry.run_id,
                    entry.model,
                    key,
                    entry.model_dump_json(),
                ),
            )
        except sqlite3.IntegrityError:
            # A concurrent replay won the insert; the unique index decides.
            self._conn.rollback()
            existing = self._existing(key) if key else None
            if existing is not None:
                return existing
            raise
        self._conn.commit()
        logger.info("forge.cost_saved", entry_id=entry.entry_id, model=entry.model)
        return entry.entry_id

    def list_entries(self) -> list[CostEntry]:
        cursor = self._conn.execute("SELECT document FROM forge_cost_entries ORDER BY created_at")
        return [CostEntry.model_validate_json(row[0]) for row in cursor.fetchall()]

    def entries(self) -> list[CostEntry]:
        return self.list_entries()

    def aggregate(self) -> CostReport:
        entries = self.list_entries()
        if len(entries) > MAX_ENTRIES:
            entries = entries[-MAX_ENTRIES:]
        total_tokens = sum(e.total_tokens for e in entries)
        total_cost = sum(e.cost for e in entries)
        by_cost: dict[str, float] = {}
        by_tokens: dict[str, int] = {}
        by_model: dict[str, dict[str, float]] = {}
        for e in entries:
            by_cost[e.model] = by_cost.get(e.model, 0.0) + e.cost
            by_tokens[e.model] = by_tokens.get(e.model, 0) + e.total_tokens
            by_model[e.model] = {
                "cost": by_cost[e.model],
                "tokens": float(by_tokens[e.model]),
            }
        report_id = str(uuid4())
        created_at = datetime.now(UTC)
        metered = sum(1 for e in entries if e.metered)
        unmetered = len(entries) - metered
        if metered == 0:
            coverage: Literal["complete", "partial", "unknown"] = "unknown"
        elif unmetered:
            coverage = "partial"
        else:
            coverage = "complete"
        return CostReport(
            report_id=report_id,
            created_at=created_at,
            entries=tuple(entries),
            total_tokens=total_tokens,
            total_cost=total_cost,
            by_model=by_model,
            by_model_cost=by_cost,
            by_model_tokens=by_tokens,
            metered_entries=metered,
            unmetered_entries=unmetered,
            unknown_cost=unmetered > 0,
            coverage=coverage,
            gate="PASS",
            caveats=CAVEATS,
        )

    def record(
        self,
        *,
        run_id: str,
        model: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int | None = None,
        cost: float | None = None,
        cost_usd: float | None = None,
        attempt: int = 0,
        status: CostStatus = "unknown",
        idempotency_key: str = "",
    ) -> CostEntry:
        """Record one attempt; an omitted cost stays UNKNOWN, never a fake zero."""
        reported = cost_usd if cost_usd is not None else cost
        if total_tokens is None:
            total_tokens = int(prompt_tokens) + int(completion_tokens)
        entry = CostEntry(
            entry_id=str(uuid4()),
            created_at=datetime.now(UTC),
            run_id=run_id,
            model=model,
            prompt_tokens=int(prompt_tokens),
            completion_tokens=int(completion_tokens),
            total_tokens=int(total_tokens),
            cost=float(reported) if reported is not None else 0.0,
            metered=reported is not None,
            attempt=int(attempt),
            status=status,
            idempotency_key=idempotency_key[:MAX_RUN_ID_CHARS],
        )
        stored_id = self.save(entry)
        if stored_id != entry.entry_id:
            # A replay returns the first stored entry, not a new duplicate object.
            row = self._conn.execute(
                "SELECT document FROM forge_cost_entries WHERE entry_id = ?", (stored_id,)
            ).fetchone()
            if row is not None:
                return CostEntry.model_validate_json(row[0])
        return entry

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _coerce_store(store_or_db: CostStore | str | Path) -> tuple[CostStore, bool]:
    if isinstance(store_or_db, CostStore):
        return store_or_db, False
    store = CostStore(store_or_db)
    return store, True


def record_cost(
    store_or_db: CostStore | str | Path,
    *,
    run_id: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int | None = None,
    cost: float | None = None,
    cost_usd: float | None = None,
    attempt: int = 0,
    status: CostStatus = "unknown",
    idempotency_key: str = "",
) -> CostReport:
    store, owned = _coerce_store(store_or_db)
    try:
        store.record(
            run_id=run_id,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cost=cost,
            cost_usd=cost_usd,
            attempt=attempt,
            status=status,
            idempotency_key=idempotency_key,
        )
        report = store.aggregate()
    finally:
        if owned:
            store.close()
    logger.info("forge.cost_recorded", run_id=run_id, model=model)
    return report


class SpendDecision(BaseModel):
    """Whether one paid launch may start, and why not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool
    reason: str = ""
    reservation_id: str = ""


def reserve_spend(
    ledger: SpendingLedger | None,
    *,
    call_id: str,
    input_bytes: int,
    max_tokens: int,
) -> SpendDecision:
    """Reserve budget from the existing spending ledger before a paid launch.

    Fail closed: without an enforceable hard limit (no ledger configured) no
    automatic paid work is started. The reservation is a durable, serialized
    check, so two concurrent launches against one limit cannot overspend.
    """
    if ledger is None:
        return SpendDecision(allowed=False, reason="hard_spend_limit_unavailable")
    try:
        ledger.reserve(call_id, input_bytes, max_tokens)
    except SpendingError as exc:
        return SpendDecision(allowed=False, reason=str(exc)[:200])
    return SpendDecision(allowed=True, reservation_id=call_id)

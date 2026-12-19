"""Durable owner briefing: one persisted occurrence, admitted at most once.

The scheduler owns only the durable schedule/occurrence record (SQLite). The
briefing itself runs through the existing admitted owner path, keyed by the
occurrence identity, so a restart or a retry replays the same admission
request instead of creating a second task. Missed windows are recorded and
reported, never silently skipped and never fired late.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agency.admission.models import OwnerPrincipal, OwnerTaskRequest, PilotError
from agency.core.sqlite_store import open_store
from agency.forge.scheduler import cron_next

#: The single allowlisted read-only briefing. It can read, never change state.
BRIEFING_MESSAGE = (
    "Owner briefing (read-only): report the current UTC time, summarize anything "
    "outstanding in this thread, and name one next action. Do not change files, "
    "memory, or external systems."
)

SubmitBriefing = Callable[[OwnerPrincipal, OwnerTaskRequest], Awaitable[str]]
Clock = Callable[[], datetime]

_SCHEDULE_ID = "owner-briefing"
_MAX_SLOTS_PER_TICK = 10_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS briefing_schedules (
 schedule_id TEXT PRIMARY KEY,
 owner_id TEXT NOT NULL,
 transport TEXT NOT NULL,
 subject_id TEXT NOT NULL,
 thread_id TEXT NOT NULL,
 time_zone TEXT NOT NULL,
 cron TEXT,
 one_off_at TEXT,
 next_run_at TEXT,
 state TEXT NOT NULL CHECK(state IN ('active','paused','cancelled')),
 grace_s INTEGER NOT NULL,
 message TEXT NOT NULL,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS briefing_occurrences (
 occurrence_id TEXT PRIMARY KEY,
 schedule_id TEXT NOT NULL REFERENCES briefing_schedules(schedule_id),
 planned_at TEXT NOT NULL,
 state TEXT NOT NULL CHECK(
  state IN ('pending','claimed','running','failed','missed','uncertain')),
 request_id TEXT NOT NULL,
 task_id TEXT,
 error_code TEXT,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE(schedule_id, planned_at)
);
"""


def _utc(value: datetime) -> datetime:
    if type(value) is not datetime:
        raise PilotError("invalid_request")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _at(value: datetime, zone: tzinfo) -> datetime:
    """A one-off instant: an aware value is converted, a naive one is local."""
    if type(value) is not datetime:
        raise PilotError("invalid_request")
    if value.tzinfo is None:
        return value.replace(tzinfo=zone).astimezone(UTC)
    return value.astimezone(UTC)


def _zone(name: str) -> ZoneInfo:
    if type(name) is not str or not name.strip() or len(name) > 64:
        raise PilotError("invalid_request")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise PilotError("invalid_request") from None


def _next_after(cron: str, moment: datetime, zone: tzinfo) -> datetime:
    """Next cron firing in the owner's wall clock, returned as UTC."""
    local = moment.astimezone(zone)
    following = cron_next(cron, local.replace(tzinfo=UTC))
    return following.replace(tzinfo=zone).astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: object) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value)).astimezone(UTC)


def _occurrence_id(schedule_id: str, planned: datetime) -> str:
    stamp = planned.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"briefing:{schedule_id}:{stamp}"


@dataclass(frozen=True)
class BriefingProfile:
    """The one authorized owner, channel and delivery thread for the briefing."""

    owner_id: str
    transport: Literal["local", "telegram"]
    subject_id: str
    thread_id: str

    def __post_init__(self) -> None:
        OwnerPrincipal(self.owner_id, self.transport, self.subject_id)
        if (
            type(self.thread_id) is not str
            or not self.thread_id.strip()
            or len(self.thread_id) > 128
        ):
            raise PilotError("invalid_request")

    def principal(self) -> OwnerPrincipal:
        return OwnerPrincipal(self.owner_id, self.transport, self.subject_id)


@dataclass(frozen=True)
class BriefingSchedule:
    owner_id: str
    transport: str
    subject_id: str
    thread_id: str
    time_zone: str
    cron: str | None
    one_off_at: datetime | None
    next_run_at: datetime | None
    state: str
    grace_s: int
    message: str


@dataclass(frozen=True)
class BriefingOccurrence:
    occurrence_id: str
    planned_at: datetime
    state: str
    task_id: str | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class BriefingTick:
    """What one tick did: fired, honestly missed and blocked occurrences."""

    fired: tuple[BriefingOccurrence, ...] = ()
    missed: tuple[BriefingOccurrence, ...] = ()
    failed: tuple[BriefingOccurrence, ...] = ()
    next_run_at: datetime | None = None


class BriefingScheduler:
    """Persist one briefing schedule and admit each occurrence at most once."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        profile: BriefingProfile | None,
        submit: SubmitBriefing,
        clock: Clock | None = None,
        interval_s: float = 30.0,
    ) -> None:
        if profile is not None and type(profile) is not BriefingProfile:
            raise PilotError("invalid_request")
        if not callable(submit):
            raise PilotError("invalid_request")
        path = Path(db_path)
        if str(path) == ":memory:":
            raise PilotError("invalid_request")
        if type(interval_s) is not float and type(interval_s) is not int:
            raise PilotError("invalid_request")
        if not 0 < float(interval_s) <= 3600:
            raise PilotError("invalid_request")
        self._profile = profile
        self._submit = submit
        self._clock = clock or (lambda: datetime.now(UTC))
        self._interval_s = float(interval_s)
        self._conn = open_store(path, _SCHEMA)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._lock = threading.RLock()
        self._closed = False
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._last_error: str | None = None

    # ------------------------------------------------------------- lifecycle
    @property
    def last_error(self) -> str | None:
        return self._last_error

    async def start(self) -> None:
        if self._task is not None:
            return
        if self._closed:
            raise PilotError("disabled")
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, stop_event = self._task, self._stop_event
        self._task, self._stop_event = None, None
        if task is None or stop_event is None:
            return
        stop_event.set()
        await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        stop_event = self._stop_event
        if stop_event is None:  # pragma: no cover - start() always sets it
            return
        try:
            await self.startup_tick()
        except PilotError as exc:
            # Fail closed: an unauthorized or blocked profile never retries.
            self._last_error = exc.code
            return
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self._interval_s)
            except TimeoutError:
                try:
                    await self.tick()
                except PilotError as exc:
                    self._last_error = exc.code
                    return
                except Exception:  # noqa: BLE001 - the loop records and keeps its schedule
                    self._last_error = "uncertain"

    # -------------------------------------------------------------- schedule
    def configure(
        self,
        *,
        cron: str | None = None,
        one_off_at: datetime | None = None,
        time_zone: str = "UTC",
        grace_s: int = 3600,
    ) -> BriefingSchedule:
        """Persist the schedule once; an identical later call is idempotent."""
        profile = self._profile
        if profile is None:
            raise PilotError("unauthorized")
        if (cron is None) == (one_off_at is None):
            raise PilotError("invalid_request")
        zone = _zone(time_zone)
        if type(grace_s) is not int or not 0 <= grace_s <= 86400:
            raise PilotError("invalid_request")
        if cron is not None:
            if type(cron) is not str or not cron.strip() or len(cron) > 200:
                raise PilotError("invalid_request")
            cron = " ".join(cron.split())
            _next_after(cron, self._now(None), zone)  # reject an unusable expression
        one_off = _at(one_off_at, zone) if one_off_at is not None else None
        now = self._now(None)
        next_run = _next_after(cron, now, zone) if cron is not None else one_off
        with self._txn() as conn:
            row = conn.execute(
                "SELECT * FROM briefing_schedules WHERE schedule_id = ?", (_SCHEDULE_ID,)
            ).fetchone()
            if row is not None:
                existing = self._schedule_from_row(row)
                identity = (
                    existing.owner_id,
                    existing.transport,
                    existing.subject_id,
                    existing.thread_id,
                    existing.time_zone,
                    existing.cron,
                    existing.one_off_at,
                    existing.grace_s,
                )
                requested = (
                    profile.owner_id,
                    profile.transport,
                    profile.subject_id,
                    profile.thread_id,
                    time_zone,
                    cron,
                    one_off,
                    grace_s,
                )
                if identity != requested:
                    raise PilotError("conflict")
                return existing
            conn.execute(
                "INSERT INTO briefing_schedules (schedule_id, owner_id, transport, subject_id,"
                " thread_id, time_zone, cron, one_off_at, next_run_at, state, grace_s, message,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                (
                    _SCHEDULE_ID,
                    profile.owner_id,
                    profile.transport,
                    profile.subject_id,
                    profile.thread_id,
                    time_zone,
                    cron,
                    _iso(one_off) if one_off is not None else None,
                    _iso(next_run) if next_run is not None else None,
                    grace_s,
                    BRIEFING_MESSAGE,
                    _iso(now),
                    _iso(now),
                ),
            )
            row = conn.execute(
                "SELECT * FROM briefing_schedules WHERE schedule_id = ?", (_SCHEDULE_ID,)
            ).fetchone()
            assert row is not None
            return self._schedule_from_row(row)

    def schedule(self) -> BriefingSchedule | None:
        with self._lock:
            if self._closed:
                raise PilotError("disabled")
            row = self._conn.execute(
                "SELECT * FROM briefing_schedules WHERE schedule_id = ?", (_SCHEDULE_ID,)
            ).fetchone()
        return self._schedule_from_row(row) if row is not None else None

    def history(self, limit: int = 50) -> tuple[BriefingOccurrence, ...]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise PilotError("invalid_request")
        with self._lock:
            if self._closed:
                raise PilotError("disabled")
            rows = self._conn.execute(
                "SELECT * FROM briefing_occurrences ORDER BY planned_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return tuple(self._occurrence_from_row(row) for row in rows)

    # ----------------------------------------------------------------- ticks
    async def tick(self, now: datetime | None = None) -> BriefingTick:
        """Claim due windows, then admit each claimed occurrence once."""
        claimed, missed, next_run = await asyncio.to_thread(self._claim, now)
        fired, failed = await self._drive(claimed)
        return BriefingTick(
            fired=tuple(fired),
            missed=tuple(missed),
            failed=tuple(failed),
            next_run_at=next_run,
        )

    async def startup_tick(self, now: datetime | None = None) -> BriefingTick:
        """Reconcile a claimed-but-undriven occurrence, then tick normally."""
        interrupted = await asyncio.to_thread(self._reconcile)
        fired, failed = await self._drive(interrupted)
        report = await self.tick(now)
        return BriefingTick(
            fired=tuple(fired) + report.fired,
            missed=report.missed,
            failed=tuple(failed) + report.failed,
            next_run_at=report.next_run_at,
        )

    async def _drive(
        self, occurrences: list[BriefingOccurrence]
    ) -> tuple[list[BriefingOccurrence], list[BriefingOccurrence]]:
        profile = self._profile
        if profile is None:
            raise PilotError("unauthorized")
        fired: list[BriefingOccurrence] = []
        failed: list[BriefingOccurrence] = []
        principal = profile.principal()
        for occurrence in occurrences:
            try:
                request = OwnerTaskRequest(
                    request_id=occurrence.occurrence_id,
                    thread_id=profile.thread_id,
                    message=BRIEFING_MESSAGE,
                )
            except Exception:  # noqa: BLE001 - a tampered occurrence row fails closed
                await asyncio.to_thread(
                    self._settle, occurrence.occurrence_id, "failed", None, "invalid_request"
                )
                failed.append(replace(occurrence, state="failed", error_code="invalid_request"))
                continue
            try:
                task_id = await self._submit(principal, request)
                if type(task_id) is not str or not task_id.strip():
                    raise PilotError("disabled")
            except PilotError as exc:
                state = "uncertain" if exc.uncertain or exc.code == "uncertainty" else "failed"
                await asyncio.to_thread(
                    self._settle, occurrence.occurrence_id, state, None, exc.code
                )
                failed.append(replace(occurrence, state=state, error_code=exc.code))
            except Exception:  # noqa: BLE001 - an interrupted admission is recorded, not rerun
                # Keep the occurrence claimed: a restart reconciles it with the
                # same request identity (a replay, never a fresh submission).
                await asyncio.to_thread(
                    self._settle, occurrence.occurrence_id, "claimed", None, "interrupted"
                )
                failed.append(replace(occurrence, state="claimed", error_code="interrupted"))
            else:
                await asyncio.to_thread(
                    self._settle, occurrence.occurrence_id, "running", task_id, None
                )
                fired.append(replace(occurrence, state="running", task_id=task_id))
        return fired, failed

    # ------------------------------------------------------------ claim/settle
    def _claim(
        self, now: datetime | None
    ) -> tuple[list[BriefingOccurrence], list[BriefingOccurrence], datetime | None]:
        moment = self._now(now)
        now_text = _iso(moment)
        claimed: list[BriefingOccurrence] = []
        missed: list[BriefingOccurrence] = []
        with self._txn() as conn:
            row = conn.execute(
                "SELECT * FROM briefing_schedules WHERE schedule_id = ?", (_SCHEDULE_ID,)
            ).fetchone()
            self._authorize(row)
            if row is None:
                return claimed, missed, None
            schedule = self._schedule_from_row(row)
            if schedule.state != "active":
                return claimed, missed, schedule.next_run_at
            zone = _zone(schedule.time_zone)
            next_at = schedule.next_run_at
            slots = 0
            while next_at is not None and next_at <= moment and slots < _MAX_SLOTS_PER_TICK:
                slots += 1
                occurrence_id = _occurrence_id(_SCHEDULE_ID, next_at)
                existing = conn.execute(
                    "SELECT * FROM briefing_occurrences WHERE occurrence_id = ?",
                    (occurrence_id,),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        "INSERT INTO briefing_occurrences (occurrence_id, schedule_id,"
                        " planned_at, state, request_id, task_id, error_code, created_at,"
                        " updated_at) VALUES (?, ?, ?, 'pending', ?, NULL, NULL, ?, ?)",
                        (
                            occurrence_id,
                            _SCHEDULE_ID,
                            _iso(next_at),
                            occurrence_id,
                            now_text,
                            now_text,
                        ),
                    )
                    existing = conn.execute(
                        "SELECT * FROM briefing_occurrences WHERE occurrence_id = ?",
                        (occurrence_id,),
                    ).fetchone()
                    assert existing is not None
                occurrence = self._occurrence_from_row(existing)
                if occurrence.state == "pending":
                    age = (moment - next_at).total_seconds()
                    if age > schedule.grace_s:
                        conn.execute(
                            "UPDATE briefing_occurrences SET state = 'missed', updated_at = ?"
                            " WHERE occurrence_id = ? AND state = 'pending'",
                            (now_text, occurrence_id),
                        )
                        missed.append(replace(occurrence, state="missed"))
                    else:
                        conn.execute(
                            "UPDATE briefing_occurrences SET state = 'claimed', updated_at = ?"
                            " WHERE occurrence_id = ? AND state = 'pending'",
                            (now_text, occurrence_id),
                        )
                        claimed.append(replace(occurrence, state="claimed"))
                advance = (
                    _next_after(schedule.cron, next_at, zone) if schedule.cron is not None else None
                )
                conn.execute(
                    "UPDATE briefing_schedules SET next_run_at = ?, updated_at = ?"
                    " WHERE schedule_id = ?",
                    (_iso(advance) if advance is not None else None, now_text, _SCHEDULE_ID),
                )
                next_at = advance
        return claimed, missed, next_at

    def _reconcile(self) -> list[BriefingOccurrence]:
        with self._txn() as conn:
            row = conn.execute(
                "SELECT * FROM briefing_schedules WHERE schedule_id = ?", (_SCHEDULE_ID,)
            ).fetchone()
            self._authorize(row)
            if row is None:
                return []
            rows = conn.execute(
                "SELECT * FROM briefing_occurrences WHERE state = 'claimed'"
                " ORDER BY planned_at, rowid"
            ).fetchall()
        return [self._occurrence_from_row(row) for row in rows]

    def _settle(
        self, occurrence_id: str, state: str, task_id: str | None, error_code: str | None
    ) -> None:
        with self._txn() as conn:
            conn.execute(
                "UPDATE briefing_occurrences SET state = ?, task_id = ?, error_code = ?,"
                " updated_at = ? WHERE occurrence_id = ? AND state = 'claimed'",
                (state, task_id, error_code, _iso(self._now(None)), occurrence_id),
            )

    # ---------------------------------------------------------------- helpers
    def _now(self, now: datetime | None) -> datetime:
        return _utc(now) if now is not None else _utc(self._clock())

    def _authorize(self, row: sqlite3.Row | None) -> None:
        profile = self._profile
        if profile is None:
            raise PilotError("unauthorized")
        if row is None:
            return
        schedule = self._schedule_from_row(row)
        if (
            schedule.owner_id,
            schedule.transport,
            schedule.subject_id,
            schedule.thread_id,
        ) != (profile.owner_id, profile.transport, profile.subject_id, profile.thread_id):
            raise PilotError("unauthorized")

    @staticmethod
    def _schedule_from_row(row: sqlite3.Row) -> BriefingSchedule:
        message = str(row["message"])
        if message != BRIEFING_MESSAGE:
            raise PilotError("forbidden")
        return BriefingSchedule(
            owner_id=str(row["owner_id"]),
            transport=str(row["transport"]),
            subject_id=str(row["subject_id"]),
            thread_id=str(row["thread_id"]),
            time_zone=str(row["time_zone"]),
            cron=str(row["cron"]) if row["cron"] else None,
            one_off_at=_parse(row["one_off_at"]),
            next_run_at=_parse(row["next_run_at"]),
            state=str(row["state"]),
            grace_s=int(row["grace_s"]),
            message=message,
        )

    @staticmethod
    def _occurrence_from_row(row: sqlite3.Row) -> BriefingOccurrence:
        planned = _parse(row["planned_at"])
        assert planned is not None
        return BriefingOccurrence(
            occurrence_id=str(row["occurrence_id"]),
            planned_at=planned,
            state=str(row["state"]),
            task_id=str(row["task_id"]) if row["task_id"] else None,
            error_code=str(row["error_code"]) if row["error_code"] else None,
        )

    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise PilotError("disabled")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.commit()
            self._conn.close()

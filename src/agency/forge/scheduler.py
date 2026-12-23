"""Forge Phase 6 scheduler helper: generate (never run) scheduling artifacts.

Produces systemd user service+timer text and a cron line for running the
factory on a schedule, plus halt instructions. Capture-only: nothing is
scheduled or executed on the host.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Self, cast
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.llm.cron_model import cron_model

logger = structlog.get_logger(__name__)

MAX_COMMAND_CHARS = 2000
MAX_SCHEDULE_CHARS = 200
MAX_NAME_CHARS = 64
MAX_PATH_CHARS = 512
MAX_DESC_CHARS = 200

SchedulerGate = Literal["PASS", "FAIL"]

CAVEATS: tuple[str, ...] = (
    "schedule_not_applied",
    "capture_only",
    "release_not_authorized",
)


class SchedulerConfig(BaseModel):
    """Bounded configuration for generated scheduling artifacts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str = Field(min_length=1, max_length=MAX_COMMAND_CHARS)
    schedule: str = Field(min_length=1, max_length=MAX_SCHEDULE_CHARS)
    description: str = Field(default="The Agency Forge factory run", max_length=MAX_DESC_CHARS)
    service_name: str = Field(default="agency-forge", min_length=1, max_length=MAX_NAME_CHARS)
    working_directory: str = Field(default=".", max_length=MAX_PATH_CHARS)
    on_calendar: str | None = Field(default=None, max_length=MAX_SCHEDULE_CHARS)
    model: str = Field(
        default_factory=cron_model,
        description="Model used by Agency-scheduled cron jobs (AGENCY_CRON_MODEL).",
    )


class SchedulerReport(BaseModel):
    """Immutable bounded scheduling artifact outcome."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    config: SchedulerConfig
    service: str = Field(min_length=1)
    timer: str = Field(min_length=1)
    cron_line: str = Field(min_length=1)
    halt_instructions: str = Field(min_length=1)
    gate: SchedulerGate = "PASS"
    caveats: tuple[str, ...] = CAVEATS
    note: str = "Generated scheduling artifacts only; nothing is scheduled or run."

    # Convenience aliases for callers/tests that expect other field names.
    @property
    def service_text(self) -> str:
        return self.service

    @property
    def timer_text(self) -> str:
        return self.timer

    @property
    def cron(self) -> str:
        return self.cron_line

    @property
    def halt(self) -> str:
        return self.halt_instructions


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_scheduler_reports (
    report_id  TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    gate       TEXT NOT NULL,
    document   TEXT NOT NULL
);
"""


class SchedulerStore:
    """Synchronous SQLite persistence for :class:`SchedulerReport`."""

    def __init__(self, db_path: str | Path = "forge_scheduler.db") -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)

    def save(self, report: SchedulerReport) -> str:
        self._conn.execute(
            "INSERT INTO forge_scheduler_reports (report_id, created_at, gate, document) "
            "VALUES (?, ?, ?, ?)",
            (
                report.report_id,
                report.created_at.isoformat(),
                report.gate,
                report.model_dump_json(),
            ),
        )
        self._conn.commit()
        logger.info("forge.scheduler_saved", report_id=report.report_id, gate=report.gate)
        return report.report_id

    def load(self, report_id: str) -> SchedulerReport | None:
        cursor = self._conn.execute(
            "SELECT document FROM forge_scheduler_reports WHERE report_id = ?", (report_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return SchedulerReport.model_validate_json(row[0])

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def generate_timer(config: SchedulerConfig | dict[str, Any]) -> SchedulerReport:
    if isinstance(config, dict):
        config = SchedulerConfig(**config)

    report_id = str(uuid4())
    created_at = datetime.now(UTC)

    service_name = config.service_name
    service_unit_name = f"{service_name}.service"
    timer_unit_name = f"{service_name}.timer"
    on_calendar = config.on_calendar or config.schedule

    service = (
        f"[Unit]\n"
        f"Description={config.description}\n"
        f"\n"
        f"[Service]\n"
        f"Type=oneshot\n"
        f"WorkingDirectory={config.working_directory}\n"
        f"ExecStart={config.command}\n"
        f"\n"
        f"[Install]\n"
        f"WantedBy=default.target\n"
    )

    timer = (
        f"[Unit]\n"
        f"Description={config.description} (timer)\n"
        f"\n"
        f"[Timer]\n"
        f"OnCalendar={on_calendar}\n"
        f"Persistent=true\n"
        f"Unit={service_unit_name}\n"
        f"\n"
        f"[Install]\n"
        f"WantedBy=timers.target\n"
    )

    cron_line = f"{config.schedule} {config.command}"

    halt_instructions = (
        "To halt/disable the schedule (run as the owning user, no host changes made by this tool):\n"
        f"  systemctl --user disable --now {timer_unit_name}\n"
        f"  systemctl --user stop {service_unit_name}\n"
        "  # Remove the cron line from your crontab if used:\n"
        f"  crontab -l | grep -v {config.command!r} | crontab -\n"
        "  # Or edit with: crontab -e\n"
    )

    logger.info("forge.scheduler_generated", service=service_name)
    return SchedulerReport(
        report_id=report_id,
        created_at=created_at,
        config=config,
        service=service,
        timer=timer,
        cron_line=cron_line,
        halt_instructions=halt_instructions,
        gate="PASS",
        caveats=CAVEATS,
    )


NO_INSTALL_GUARANTEE = (
    "GENERATE-ONLY GUARANTEE: this bundle is text for human review. "
    "generate_schedule never installs, enables, starts, disables or modifies any "
    "cron job, systemd unit or scheduler, and performs no network access."
)

PROVENANCE_GENERATOR = "agency.forge.scheduler.generate_schedule"


class ScheduleBundle(BaseModel):
    """Reviewable scheduling text plus its provenance and no-install promise."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    generated_at: datetime
    config: SchedulerConfig
    service: str = Field(min_length=1)
    timer: str = Field(min_length=1)
    cron_line: str = Field(min_length=1)
    halt_instructions: str = Field(min_length=1)
    generator: str = PROVENANCE_GENERATOR
    input_digest: str = Field(min_length=1)
    provenance: str = Field(min_length=1)
    no_install: str = NO_INSTALL_GUARANTEE
    caveats: tuple[str, ...] = CAVEATS

    def render(self) -> str:
        """Return one reviewable document containing the text and its promise."""
        return (
            f"# {self.provenance}\n"
            f"# {self.no_install}\n"
            "\n"
            "## systemd service\n"
            f"{self.service}\n"
            "## systemd timer\n"
            f"{self.timer}\n"
            "## cron line\n"
            f"{self.cron_line}\n"
            "\n"
            f"Halt instructions (manual):\n{self.halt_instructions}"
        )


def generate_schedule(config: SchedulerConfig | dict[str, Any]) -> ScheduleBundle:
    """Render cron/systemd text without installing or running any scheduler."""
    normalized = SchedulerConfig(**config) if isinstance(config, dict) else config
    report = generate_timer(normalized)
    digest = hashlib.sha256(normalized.model_dump_json().encode("utf-8")).hexdigest()[:16]
    provenance = (
        f"generated by {PROVENANCE_GENERATOR} from SchedulerConfig "
        f"(sha256:{digest}) at {report.created_at.isoformat()}; "
        "capture-only, no host scheduler read or modified"
    )
    logger.info("forge.schedule_generated", digest=digest)
    return ScheduleBundle(
        generated_at=report.created_at,
        config=normalized,
        service=report.service,
        timer=report.timer,
        cron_line=report.cron_line,
        halt_instructions=report.halt_instructions,
        input_digest=digest,
        provenance=provenance,
        caveats=report.caveats,
    )


# --------------------------------------------------------------------------- #
# R-2 durable scheduler: restart-surviving schedules + occurrence claims.
#
# Missed-run default (owner decision D8 pending): policy ``skip`` with a
# 3600s grace window. An occurrence due more than grace_s ago is recorded
# ``missed`` and never creates work; ``run_once`` instead creates exactly one
# catch-up job for the earliest missed slot per tick. Work is created only
# through ``BlacksmithOps.submit_once(request_key=occurrence_id)`` (or an
# injected typed handler) — target kinds are typed, never shell strings.
# --------------------------------------------------------------------------- #

DEFAULT_MISSED_POLICY = "skip"
DEFAULT_GRACE_S = 3600
#: A claimed-but-undriven occurrence older than this is settled (failed),
#: never dispatched: restart recovery is bounded by age, not unbounded.
RECOVERY_BOUND_S = DEFAULT_GRACE_S
TARGET_KINDS: frozenset[str] = frozenset({"forge_job_template", "briefing", "ci_ingest"})
MISSED_POLICIES: frozenset[str] = frozenset({"skip", "run_once"})
_MAX_SLOTS_PER_TICK = 10000

_DURABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_schedules (
    schedule_id    TEXT PRIMARY KEY,
    target_kind    TEXT NOT NULL,
    target_ref     TEXT NOT NULL,
    cron           TEXT,
    one_off_at     TEXT,
    next_run_at    TEXT,
    state          TEXT NOT NULL,
    missed_policy  TEXT NOT NULL,
    grace_s        INTEGER NOT NULL,
    created_by     TEXT NOT NULL,
    target_payload TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forge_schedule_occurrences (
    occurrence_id TEXT PRIMARY KEY,
    schedule_id   TEXT NOT NULL REFERENCES forge_schedules(schedule_id),
    planned_at    TEXT NOT NULL,
    state         TEXT NOT NULL,
    job_id        TEXT,
    lease_gen     INTEGER NOT NULL DEFAULT 0,
    manual        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (schedule_id, planned_at)
);
"""


class ForgeSchedule(BaseModel):
    """One durable schedule row (see gaps.md R-2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedule_id: str = Field(min_length=1)
    target_kind: str = Field(min_length=1)
    target_ref: str = Field(min_length=1)
    cron: str | None = None
    one_off_at: datetime | None = None
    next_run_at: datetime | None = None
    state: str = "active"
    missed_policy: str = DEFAULT_MISSED_POLICY
    grace_s: int = Field(default=DEFAULT_GRACE_S, ge=0)
    created_by: str = Field(min_length=1)
    target_payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ForgeScheduleOccurrence(BaseModel):
    """One planned firing of a schedule; claimed at most once (CAS)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    occurrence_id: str = Field(min_length=1)
    schedule_id: str = Field(min_length=1)
    planned_at: datetime
    state: str = "pending"
    job_id: str | None = None
    lease_gen: int = Field(default=0, ge=0)
    manual: bool = False


ScheduleHandler = Callable[[ForgeScheduleOccurrence, ForgeSchedule], object]
"""Typed submit path for one target kind; returns a job id or job object."""


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return _as_utc(parsed)


def _cron_field(spec: str, lo: int, hi: int) -> set[int]:
    values: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"invalid cron field {spec!r}")
        step = 1
        base = part
        if "/" in part:
            base, _, step_text = part.partition("/")
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(f"invalid cron step {part!r}") from exc
            if step < 1:
                raise ValueError(f"invalid cron step {part!r}")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            lo_text, _, hi_text = base.partition("-")
            try:
                start, end = int(lo_text), int(hi_text)
            except ValueError as exc:
                raise ValueError(f"invalid cron range {part!r}") from exc
        else:
            try:
                start = end = int(base)
            except ValueError as exc:
                raise ValueError(f"invalid cron value {part!r}") from exc
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron value out of range [{lo},{hi}]: {part!r}")
        values.update(range(start, end + 1, step))
    return values


def cron_next(expression: str, after: datetime) -> datetime:
    """Next UTC firing strictly after ``after`` for a 5-field cron expression."""
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("cron expression must have exactly 5 fields")
    minutes = sorted(_cron_field(fields[0], 0, 59))
    hours = sorted(_cron_field(fields[1], 0, 23))
    doms = _cron_field(fields[2], 1, 31)
    months = _cron_field(fields[3], 1, 12)
    dows = _cron_field(fields[4], 0, 7)
    dows = {0 if d == 7 else d for d in dows}
    dom_restricted = fields[2] != "*"
    dow_restricted = fields[4] != "*"
    start = _as_utc(after)
    day = start.date()
    for offset in range(366 * 4 + 2):
        current = day + timedelta(days=offset)
        if current.month not in months:
            continue
        dom_match = current.day in doms
        dow_match = ((current.weekday() + 1) % 7) in dows
        if dom_restricted and dow_restricted:
            day_match = dom_match or dow_match
        else:
            day_match = dom_match and dow_match
        if not day_match:
            continue
        for hour in hours:
            for minute in minutes:
                candidate = datetime(
                    current.year, current.month, current.day, hour, minute, tzinfo=UTC
                )
                if candidate > start:
                    return candidate
    raise ValueError(f"cron expression has no firing within 4 years: {expression!r}")


class DurableScheduler:
    """Restart-surviving schedule store with CAS occurrence claims.

    ``claim_due`` runs one ``BEGIN IMMEDIATE`` transaction (mirroring
    ``BlacksmithOps._claim_job``): due occurrences flip pending -> claimed
    with a bumped lease generation, missed slots are recorded, and the next
    slot is advanced — all atomically. Job creation happens after that
    commit, only for claimed rows, only via ``submit_once`` keyed by the
    occurrence id, so a duplicate tick (even from a second process sharing
    the file) can never create a second job: the CAS admits one claimer and
    ``submit_once`` dedups by request key as a backstop.
    """

    def __init__(
        self,
        db_path: str | Path = "forge_durable_scheduler.db",
        *,
        ops: Any = None,
        handlers: Mapping[str, ScheduleHandler] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _DURABLE_SCHEMA)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._tx_lock = threading.RLock()
        self._ops = ops
        self._handlers = dict(handlers or {})
        self._clock = clock or (lambda: datetime.now(UTC))

    # -------------------------------------------------------------- helpers
    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        with self._tx_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def _now(self, now: datetime | None) -> datetime:
        return _as_utc(now if now is not None else self._clock())

    @staticmethod
    def _schedule_from_row(row: sqlite3.Row) -> ForgeSchedule:
        try:
            payload = json.loads(str(row["target_payload"] or "{}"))
        except (TypeError, ValueError):
            payload = {}
        return ForgeSchedule(
            schedule_id=str(row["schedule_id"]),
            target_kind=str(row["target_kind"]),
            target_ref=str(row["target_ref"]),
            cron=row["cron"],
            one_off_at=_parse_dt(row["one_off_at"]),
            next_run_at=_parse_dt(row["next_run_at"]),
            state=str(row["state"]),
            missed_policy=str(row["missed_policy"]),
            grace_s=int(row["grace_s"]),
            created_by=str(row["created_by"]),
            target_payload=payload if isinstance(payload, dict) else {},
            created_at=_parse_dt(row["created_at"]),
            updated_at=_parse_dt(row["updated_at"]),
        )

    @staticmethod
    def _occurrence_from_row(row: sqlite3.Row) -> ForgeScheduleOccurrence:
        planned = _parse_dt(row["planned_at"])
        assert planned is not None
        return ForgeScheduleOccurrence(
            occurrence_id=str(row["occurrence_id"]),
            schedule_id=str(row["schedule_id"]),
            planned_at=planned,
            state=str(row["state"]),
            job_id=str(row["job_id"]) if row["job_id"] else None,
            lease_gen=int(row["lease_gen"]),
            manual=bool(row["manual"]),
        )

    def get_schedule(self, schedule_id: str) -> ForgeSchedule:
        row = self._conn.execute(
            "SELECT * FROM forge_schedules WHERE schedule_id = ?", (schedule_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown schedule {schedule_id!r}")
        return self._schedule_from_row(row)

    def list_schedules(self) -> tuple[ForgeSchedule, ...]:
        rows = self._conn.execute(
            "SELECT * FROM forge_schedules ORDER BY created_at, rowid"
        ).fetchall()
        return tuple(self._schedule_from_row(r) for r in rows)

    def list_occurrences(
        self, schedule_id: str | None = None
    ) -> tuple[ForgeScheduleOccurrence, ...]:
        if schedule_id is None:
            rows = self._conn.execute(
                "SELECT * FROM forge_schedule_occurrences ORDER BY planned_at, rowid"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM forge_schedule_occurrences WHERE schedule_id = ?"
                " ORDER BY planned_at, rowid",
                (schedule_id,),
            ).fetchall()
        return tuple(self._occurrence_from_row(r) for r in rows)

    # --------------------------------------------------------------- create
    def create_schedule(
        self,
        *,
        target_kind: str,
        target_ref: str,
        created_by: str,
        cron: str | None = None,
        one_off_at: datetime | str | None = None,
        missed_policy: str = DEFAULT_MISSED_POLICY,
        grace_s: int = DEFAULT_GRACE_S,
        target_payload: Mapping[str, Any] | None = None,
        schedule_id: str | None = None,
    ) -> ForgeSchedule:
        if target_kind not in TARGET_KINDS:
            raise ValueError(
                f"target_kind must be one of {sorted(TARGET_KINDS)}, got {target_kind!r}"
            )
        if bool(cron) == (one_off_at is not None):
            raise ValueError("exactly one of cron / one_off_at is required")
        if missed_policy not in MISSED_POLICIES:
            raise ValueError(f"missed_policy must be one of {sorted(MISSED_POLICIES)}")
        if not isinstance(grace_s, int) or isinstance(grace_s, bool) or grace_s < 0:
            raise ValueError("grace_s must be a non-negative integer")
        if not str(target_ref or "").strip():
            raise ValueError("target_ref must be a nonblank string")
        if not str(created_by or "").strip():
            raise ValueError("created_by must be a nonblank string")
        now = self._now(None)
        one_off: datetime | None = None
        if isinstance(one_off_at, str):
            one_off = _parse_dt(one_off_at)
            if one_off is None:
                raise ValueError(f"invalid one_off_at {one_off_at!r}")
        elif one_off_at is not None:
            one_off = _as_utc(one_off_at)
        next_run = cron_next(cron, now) if cron else one_off
        payload: dict[str, Any] = dict(target_payload or {})
        try:
            payload_json = json.dumps(payload)
        except (TypeError, ValueError) as exc:
            raise ValueError("target_payload must be JSON-serializable") from exc
        sid = str(schedule_id or uuid4())
        if not sid or len(sid) > 128:
            raise ValueError("schedule_id must be 1..128 chars")
        with self._txn() as conn:
            conn.execute(
                "INSERT INTO forge_schedules (schedule_id, target_kind, target_ref, cron,"
                " one_off_at, next_run_at, state, missed_policy, grace_s, created_by,"
                " target_payload, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    target_kind,
                    str(target_ref).strip(),
                    cron,
                    one_off.isoformat() if one_off else None,
                    next_run.isoformat() if next_run else None,
                    missed_policy,
                    grace_s,
                    str(created_by).strip(),
                    payload_json,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
        return self.get_schedule(sid)

    add_schedule = create_schedule

    # ------------------------------------------------------------ lifecycle
    def _set_state(self, schedule_id: str, new_state: str) -> ForgeSchedule:
        current = self.get_schedule(schedule_id)
        if current.state == new_state:
            return current
        if current.state == "cancelled":
            raise ValueError(f"schedule {schedule_id!r} is cancelled")
        if new_state == "active" and current.state != "paused":
            raise ValueError(f"cannot resume schedule in state {current.state!r}")
        now = self._now(None)
        with self._txn() as conn:
            # Future-only: rows already claimed/running are never touched;
            # pending rows of a cancelled schedule simply never claim.
            conn.execute(
                "UPDATE forge_schedules SET state = ?, updated_at = ?"
                " WHERE schedule_id = ? AND state = ?",
                (new_state, now.isoformat(), schedule_id, current.state),
            )
        return self.get_schedule(schedule_id)

    def pause_schedule(self, schedule_id: str) -> ForgeSchedule:
        return self._set_state(schedule_id, "paused")

    def resume_schedule(self, schedule_id: str) -> ForgeSchedule:
        return self._set_state(schedule_id, "active")

    def cancel_schedule(self, schedule_id: str) -> ForgeSchedule:
        return self._set_state(schedule_id, "cancelled")

    def run_now(self, schedule_id: str, *, now: datetime | None = None) -> ForgeScheduleOccurrence:
        """Insert a manual occurrence for ``now`` and drive it immediately."""
        schedule = self.get_schedule(schedule_id)
        if schedule.state == "cancelled":
            raise ValueError(f"schedule {schedule_id!r} is cancelled; run_now refused")
        planned = self._now(now)
        occurrence_id = ""
        with self._txn() as conn:
            for bump in range(1000):
                candidate = planned + timedelta(microseconds=bump)
                occurrence_id = str(uuid4())
                try:
                    conn.execute(
                        "INSERT INTO forge_schedule_occurrences"
                        " (occurrence_id, schedule_id, planned_at, state, job_id, lease_gen, manual)"
                        " VALUES (?, ?, ?, 'pending', NULL, 0, 1)",
                        (occurrence_id, schedule_id, candidate.isoformat()),
                    )
                    break
                except sqlite3.IntegrityError:
                    continue
            else:  # pragma: no cover - 1000 collisions at one instant
                raise ValueError("could not allocate a manual occurrence slot")
        fired = self.claim_due(planned + timedelta(microseconds=1000))
        for occ in fired:
            if occ.occurrence_id == occurrence_id:
                return occ
        for occ in self.list_occurrences(schedule_id):
            if occ.occurrence_id == occurrence_id:
                return occ
        raise RuntimeError("manual occurrence vanished")  # pragma: no cover

    # ---------------------------------------------------------------- claim
    def _insert_or_get_occurrence(
        self, conn: sqlite3.Connection, schedule_id: str, planned: datetime, manual: bool
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM forge_schedule_occurrences WHERE schedule_id = ? AND planned_at = ?",
            (schedule_id, planned.isoformat()),
        ).fetchone()
        if row is not None:
            return cast(sqlite3.Row, row)
        occurrence_id = str(uuid4())
        conn.execute(
            "INSERT INTO forge_schedule_occurrences"
            " (occurrence_id, schedule_id, planned_at, state, job_id, lease_gen, manual)"
            " VALUES (?, ?, ?, 'pending', NULL, 0, ?)",
            (occurrence_id, schedule_id, planned.isoformat(), 1 if manual else 0),
        )
        fetched = conn.execute(
            "SELECT * FROM forge_schedule_occurrences WHERE occurrence_id = ?",
            (occurrence_id,),
        ).fetchone()
        assert fetched is not None
        return cast(sqlite3.Row, fetched)

    def claim_due(
        self, now: datetime | None = None, *, limit: int = 100
    ) -> tuple[ForgeScheduleOccurrence, ...]:
        """Claim every due occurrence once; create work only for winners.

        Returns the occurrences that transitioned to ``running`` with a job.
        Missed/failed occurrences are recorded durably and not returned.
        """
        moment = self._now(now)
        now_text = moment.isoformat()
        stop_switch = getattr(self, "_stop_switch", None)
        if stop_switch is not None and Path(stop_switch).exists():
            # Stop checks BEFORE any claim, not only after one.
            return ()
        claimed: list[ForgeScheduleOccurrence] = []
        with self._txn() as conn:
            # Pre-existing pending rows (manual run_now): paused schedules
            # still fire manual rows; cancelled schedules never fire.
            pending_rows = conn.execute(
                "SELECT o.*, s.state AS sched_state, s.missed_policy AS policy,"
                " s.grace_s AS grace FROM forge_schedule_occurrences o"
                " JOIN forge_schedules s ON s.schedule_id = o.schedule_id"
                " WHERE o.state = 'pending' AND o.planned_at <= ?"
                " ORDER BY o.planned_at, o.rowid",
                (now_text,),
            ).fetchall()
            for row in pending_rows:
                if len(claimed) >= limit:
                    break
                if row["sched_state"] == "cancelled":
                    continue
                if row["sched_state"] == "paused" and not row["manual"]:
                    continue
                planned = _parse_dt(row["planned_at"])
                assert planned is not None
                age = (moment - planned).total_seconds()
                if not row["manual"] and age > int(row["grace"]):
                    conn.execute(
                        "UPDATE forge_schedule_occurrences SET state = 'missed'"
                        " WHERE occurrence_id = ? AND state = 'pending'",
                        (row["occurrence_id"],),
                    )
                    continue
                written = conn.execute(
                    "UPDATE forge_schedule_occurrences"
                    " SET state = 'claimed', lease_gen = lease_gen + 1"
                    " WHERE occurrence_id = ? AND state = 'pending'",
                    (row["occurrence_id"],),
                )
                if written.rowcount == 1:
                    claimed.append(
                        self._occurrence_from_row(
                            conn.execute(
                                "SELECT * FROM forge_schedule_occurrences WHERE occurrence_id = ?",
                                (row["occurrence_id"],),
                            ).fetchone()
                        )
                    )
            # Regular slots from active schedules: materialise, apply the
            # missed rule, advance next_run_at — all in this transaction.
            if len(claimed) < limit:
                schedule_rows = conn.execute(
                    "SELECT * FROM forge_schedules WHERE state = 'active'"
                    " AND next_run_at IS NOT NULL AND next_run_at <= ?"
                    " ORDER BY next_run_at, rowid",
                    (now_text,),
                ).fetchall()
                for srow in schedule_rows:
                    if len(claimed) >= limit:
                        break
                    schedule = self._schedule_from_row(srow)
                    next_at = schedule.next_run_at
                    catchup_used = False
                    slots = 0
                    while (
                        next_at is not None
                        and next_at <= moment
                        and slots < _MAX_SLOTS_PER_TICK
                        and len(claimed) < limit
                    ):
                        slots += 1
                        occ_row = self._insert_or_get_occurrence(
                            conn, schedule.schedule_id, next_at, manual=False
                        )
                        occ = self._occurrence_from_row(occ_row)
                        age = (moment - next_at).total_seconds()
                        advance = cron_next(schedule.cron, next_at) if schedule.cron else None
                        if occ.state == "pending":
                            if age > schedule.grace_s:
                                if schedule.missed_policy == "run_once" and not catchup_used:
                                    catchup_used = True
                                    written = conn.execute(
                                        "UPDATE forge_schedule_occurrences SET state = 'claimed',"
                                        " lease_gen = lease_gen + 1 WHERE occurrence_id = ?"
                                        " AND state = 'pending'",
                                        (occ.occurrence_id,),
                                    )
                                    if written.rowcount == 1:
                                        claimed.append(
                                            occ.model_copy(
                                                update={
                                                    "state": "claimed",
                                                    "lease_gen": occ.lease_gen + 1,
                                                }
                                            )
                                        )
                                else:
                                    conn.execute(
                                        "UPDATE forge_schedule_occurrences SET state = 'missed'"
                                        " WHERE occurrence_id = ? AND state = 'pending'",
                                        (occ.occurrence_id,),
                                    )
                            else:
                                written = conn.execute(
                                    "UPDATE forge_schedule_occurrences SET state = 'claimed',"
                                    " lease_gen = lease_gen + 1 WHERE occurrence_id = ?"
                                    " AND state = 'pending'",
                                    (occ.occurrence_id,),
                                )
                                if written.rowcount == 1:
                                    claimed.append(
                                        occ.model_copy(
                                            update={
                                                "state": "claimed",
                                                "lease_gen": occ.lease_gen + 1,
                                            }
                                        )
                                    )
                        conn.execute(
                            "UPDATE forge_schedules SET next_run_at = ?, updated_at = ?"
                            " WHERE schedule_id = ?",
                            (
                                advance.isoformat() if advance else None,
                                moment.isoformat(),
                                schedule.schedule_id,
                            ),
                        )
                        next_at = advance
        return self._drive_claimed(claimed)

    def startup_tick(
        self, now: datetime | None = None, *, limit: int = 100
    ) -> tuple[ForgeScheduleOccurrence, ...]:
        """Recover claimed-but-undriven rows, then claim whatever is due."""
        moment = self._now(now)
        recovered: list[ForgeScheduleOccurrence] = []
        rows = self._conn.execute(
            "SELECT * FROM forge_schedule_occurrences WHERE state = 'claimed'"
            " ORDER BY planned_at, rowid"
        ).fetchall()
        if rows:
            fresh: list[ForgeScheduleOccurrence] = []
            for row in rows:
                occ = self._occurrence_from_row(row)
                planned = (
                    occ.planned_at
                    if isinstance(occ.planned_at, datetime)
                    else _parse_dt(str(occ.planned_at))
                )
                age = (moment - planned).total_seconds() if planned is not None else None
                if age is not None and age > RECOVERY_BOUND_S:
                    # Too old to trust: settle it without dispatching.
                    self._release_occurrence(occ, state="failed", reason="recovered_stale_claim")
                    continue
                fresh.append(occ)
            recovered.extend(self._drive_claimed(fresh))
        return (*recovered, *self.claim_due(moment, limit=limit))

    tick = startup_tick

    # ------------------------------------------------------------ job submit
    def _drive_claimed(
        self, claimed: list[ForgeScheduleOccurrence]
    ) -> tuple[ForgeScheduleOccurrence, ...]:
        running: list[ForgeScheduleOccurrence] = []
        for occ in claimed:
            # Recheck the stop conditions AFTER the claim: a schedule paused,
            # cancelled or a stop switch engaged in between must not dispatch.
            schedule = self.get_schedule(occ.schedule_id)
            if schedule.state == "cancelled":
                self._release_occurrence(
                    occ, state="missed", reason="schedule_cancelled_after_claim"
                )
                continue
            if schedule.state == "paused":
                self._release_occurrence(occ, state="pending", reason="schedule_paused_after_claim")
                continue
            stop_switch = getattr(self, "_stop_switch", None)
            if stop_switch is not None and Path(stop_switch).exists():
                self._release_occurrence(occ, state="pending", reason="stop_switch_present")
                continue
            try:
                job_id = self._resolve_job(occ, schedule)
            except Exception as exc:  # noqa: BLE001 - record honestly, keep ticking
                logger.warning(
                    "forge.durable_schedule_submit_failed",
                    occurrence_id=occ.occurrence_id,
                    error_type=type(exc).__name__,
                )
                with self._txn() as conn:
                    conn.execute(
                        "UPDATE forge_schedule_occurrences SET state = 'failed'"
                        " WHERE occurrence_id = ? AND state = 'claimed' AND lease_gen = ?",
                        (occ.occurrence_id, occ.lease_gen),
                    )
                continue
            with self._txn() as conn:
                written = conn.execute(
                    "UPDATE forge_schedule_occurrences SET state = 'running', job_id = ?"
                    " WHERE occurrence_id = ? AND state = 'claimed' AND lease_gen = ?",
                    (job_id, occ.occurrence_id, occ.lease_gen),
                )
            if written.rowcount == 1:
                running.append(occ.model_copy(update={"state": "running", "job_id": job_id}))
        return tuple(running)

    def set_stop_switch(self, path: Path | None) -> None:
        """Engage the stop switch: a present marker holds post-claim dispatch."""
        self._stop_switch = Path(path) if path is not None else None

    def _release_occurrence(self, occ: ForgeScheduleOccurrence, *, state: str, reason: str) -> bool:
        """Give a claimed occurrence back (CAS on lease_gen); never dispatches."""
        with self._txn() as conn:
            written = conn.execute(
                "UPDATE forge_schedule_occurrences SET state = ?, lease_gen = lease_gen + 1"
                " WHERE occurrence_id = ? AND state = 'claimed' AND lease_gen = ?",
                (state, occ.occurrence_id, occ.lease_gen),
            )
        if written.rowcount == 1:
            logger.info(
                "forge.durable_schedule_released",
                occurrence_id=occ.occurrence_id,
                state=state,
                reason=reason,
            )
            return True
        return False

    def _resolve_job(self, occ: ForgeScheduleOccurrence, schedule: ForgeSchedule) -> str:
        handler = self._handlers.get(schedule.target_kind)
        if handler is not None:
            result = handler(occ, schedule)
            job_id = getattr(result, "job_id", result)
            if not job_id:
                raise RuntimeError(f"handler for {schedule.target_kind!r} returned no job id")
            return str(job_id)
        if self._ops is None:
            raise RuntimeError("no BlacksmithOps configured for durable scheduler")
        payload = schedule.target_payload
        if schedule.target_kind == "briefing":
            title = str(payload.get("title") or f"Scheduled briefing: {schedule.target_ref}")
            task = str(
                payload.get("task") or f"Produce the scheduled briefing {schedule.target_ref!r}."
            )
        elif schedule.target_kind == "ci_ingest":
            title = str(payload.get("title") or f"Scheduled CI ingest: {schedule.target_ref}")
            task = str(payload.get("task") or "Ingest CI failures and propose candidate jobs.")
        else:
            title = str(payload.get("title") or f"Scheduled job: {schedule.target_ref}")
            task = str(
                payload.get("task") or f"Run scheduled job template {schedule.target_ref!r}."
            )
        repo = str(payload.get("repo") or Path.cwd())
        fingerprint = hashlib.sha256(
            f"{schedule.target_kind}:{schedule.target_ref}:{occ.occurrence_id}".encode()
        ).hexdigest()[:32]
        acceptance = payload.get("acceptance")
        test_paths = payload.get("test_paths")
        scope = payload.get("scope")
        job, _created = self._ops.submit_once(
            request_key=occ.occurrence_id,
            fingerprint=fingerprint,
            title=title[:200],
            task=task[:8000],
            repo=repo,
            acceptance=tuple(str(a) for a in acceptance) if isinstance(acceptance, list) else (),
            test_paths=tuple(str(p) for p in test_paths) if isinstance(test_paths, list) else (),
            scope=scope if scope in ("docs", "code") else None,
        )
        return str(job.job_id)

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

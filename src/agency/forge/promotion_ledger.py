"""Bounded, durable, append-only record of apprentice promotions.

Promotion to striker work is a human act. :class:`PromotionLedger` accepts only
a named human approver, refuses generic and self approvals, and never promotes
on its own. Records are appended to a JSONL file so decisions survive a restart;
the store is capped and a full ledger refuses further writes instead of
silently overwriting history. This module never dispatches, merges or pushes.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_PROMOTIONS = 100
MAX_KEY_CHARS = 128
MAX_NOTE_CHARS = 1000

PromotionRung = Literal["A1", "A2", "A3"]
RUNGS: tuple[PromotionRung, ...] = ("A1", "A2", "A3")
_RUNG_ORDER: dict[str, int] = {rung: index for index, rung in enumerate(RUNGS)}


def normalize_rung(rung: object) -> PromotionRung | None:
    """Return the canonical rung for *rung*, or ``None`` when invalid."""
    value = str(rung or "").strip().upper()
    return value if value in _RUNG_ORDER else None  # type: ignore[return-value]


# Names that must never count as a human decision-maker.
_GENERIC_APPROVERS = frozenset(
    {
        "agent",
        "forge",
        "auto",
        "automatic",
        "auto-promotion",
        "auto_promotion",
        "system",
        "cli",
        "bot",
        "none",
        "n/a",
        "unknown",
        "self",
    }
)


class PromotionError(Exception):
    """Raised when a promotion is not allowed or the ledger is full."""


class PromotionRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    apprentice: str = Field(min_length=1, max_length=MAX_KEY_CHARS)
    approver: str = Field(min_length=1, max_length=MAX_KEY_CHARS)
    at: str
    note: str = Field(default="", max_length=MAX_NOTE_CHARS)
    # Per-rung promotion (FA-5): legacy JSONL lines without these fields parse
    # as A1 with no blueprint, so old rows stay readable by new readers.
    rung: PromotionRung = "A1"
    blueprint: str = Field(default="", max_length=MAX_KEY_CHARS)


def _key(value: str) -> str:
    return str(value or "").strip().lower()[:MAX_KEY_CHARS]


class PromotionLedger:
    """Append-only promotion store backed by one bounded JSONL file."""

    def __init__(self, path: str | Path, *, max_records: int = MAX_PROMOTIONS) -> None:
        self._path = Path(path)
        self._max_records = min(max(1, int(max_records)), MAX_PROMOTIONS)
        self._promoted: set[tuple[str, str]] = set()
        self._count = 0
        self._load()

    def _load(self) -> None:
        if not self._path.is_file():
            return
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = PromotionRecord.model_validate_json(line)
            except (ValidationError, ValueError):
                # A corrupt line is not a promotion; fail closed on that entry.
                continue
            rung = normalize_rung(record.rung) or "A1"
            self._promoted.add((_key(record.apprentice), rung))
            self._count += 1

    def record_promotion(
        self,
        apprentice: str,
        *,
        approver: str,
        note: str = "",
        rung: str = "A1",
        blueprint: str = "",
    ) -> PromotionRecord:
        """Append a promotion and return its record, or raise ``PromotionError``."""
        apprentice_key = _key(apprentice)
        approver_clean = str(approver or "").strip()
        approver_key = approver_clean.lower()
        rung_key = normalize_rung(rung)
        if rung_key is None:
            raise PromotionError(f"invalid promotion rung {rung!r}")
        if not apprentice_key:
            raise PromotionError("a named apprentice is required")
        if not approver_key or approver_key in _GENERIC_APPROVERS:
            raise PromotionError("a named human approver is required")
        if approver_key == apprentice_key:
            raise PromotionError("self approval is not allowed")
        if (apprentice_key, rung_key) in self._promoted:
            raise PromotionError("apprentice is already promoted at this rung")
        if self._count >= self._max_records:
            raise PromotionError("promotion ledger is full")

        record = PromotionRecord(
            apprentice=apprentice_key,
            approver=approver_clean[:MAX_KEY_CHARS],
            at=datetime.now(UTC).isoformat(),
            note=str(note or "").strip()[:MAX_NOTE_CHARS],
            rung=rung_key,
            blueprint=str(blueprint or "").strip()[:MAX_KEY_CHARS],
        )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record.model_dump(mode="json")) + "\n")
        self._promoted.add((record.apprentice, rung_key))
        self._count += 1
        return record

    def highest_rung(self, apprentice: str) -> PromotionRung | None:
        """Highest rung recorded for *apprentice*, or ``None`` when unpromoted."""
        key = _key(apprentice)
        held = [rung for identity, rung in self._promoted if identity == key]
        if not held:
            return None
        best = max(held, key=lambda rung: _RUNG_ORDER.get(rung, -1))
        return normalize_rung(best)

    def is_promoted(self, apprentice: str, rung: str = "A1") -> bool:
        """Whether *apprentice* holds *rung* or any higher rung (A1<A2<A3)."""
        required = normalize_rung(rung)
        if required is None:
            return False
        key = _key(apprentice)
        threshold = _RUNG_ORDER[required]
        return any(
            identity == key and _RUNG_ORDER[held] >= threshold for identity, held in self._promoted
        )


__all__ = [
    "MAX_PROMOTIONS",
    "RUNGS",
    "PromotionError",
    "PromotionLedger",
    "PromotionRecord",
    "PromotionRung",
    "normalize_rung",
]


# --------------------------------------------------------------------------- #
# F05: reversible pilot trials with an approved-version pointer
# --------------------------------------------------------------------------- #
PilotKind = Literal["recommendation", "approval", "pilot_start", "pilot_stop", "withdrawal"]
MAX_COHORT = 16


class PilotError(Exception):
    """Raised when a pilot action is not allowed (stale worker, unapproved, ...)."""


class PilotRecord(BaseModel):
    """One append-only pilot record. A recommendation is never an approval."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: PilotKind
    version_id: str = Field(default="", max_length=MAX_KEY_CHARS)
    digest: str = Field(default="", max_length=MAX_KEY_CHARS)
    approver: str = Field(default="", max_length=MAX_KEY_CHARS)
    cohort: tuple[str, ...] = Field(default=(), max_length=MAX_COHORT)
    generation: int = Field(default=0, ge=0)
    reason: str = Field(default="", max_length=MAX_NOTE_CHARS)
    at: str = ""


class PilotLedger:
    """Append-only pilot ledger with a monotonic generation fence.

    Kept beside :class:PromotionLedger on its own JSONL file so legacy rung
    lines parse exactly as before. A pilot version is an opaque id plus a
    digest. A recommendation never approves: only an approval record from a
    named human moves the approved pointer. Every append is compare-and-swapped
    on the generation, so an old worker holding an earlier snapshot cannot
    change the approved version. A stop (one forbidden action) ends the pilot
    and selection falls back to the last approved version, which is never
    modified in place.
    """

    def __init__(self, path: str | Path, *, max_records: int = MAX_PROMOTIONS) -> None:
        self._path = Path(path)
        self._max_records = min(max(1, int(max_records)), MAX_PROMOTIONS)
        self._lock = threading.Lock()
        self._records: list[PilotRecord] = self._load()

    def _load(self) -> list[PilotRecord]:
        if not self._path.is_file():
            return []
        records: list[PilotRecord] = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                records.append(PilotRecord.model_validate_json(line))
            except (ValidationError, ValueError):
                continue  # a corrupt line is not an approval
        return records

    @property
    def records(self) -> tuple[PilotRecord, ...]:
        return tuple(self._records)

    @property
    def generation(self) -> int:
        return self._records[-1].generation if self._records else 0

    @property
    def approved(self) -> PilotRecord | None:
        withdrawn = {r.version_id for r in self._records if r.kind == "withdrawal"}
        for record in reversed(self._records):
            if record.kind == "approval" and record.version_id not in withdrawn:
                return record
        return None

    @property
    def pilot(self) -> PilotRecord | None:
        for record in reversed(self._records):
            if record.kind == "pilot_start":
                return record
            if record.kind == "pilot_stop":
                return None
        return None

    def select_version(self) -> str:
        """Version for future work: the active pilot, else the last approved."""
        active = self.pilot or self.approved
        return active.version_id if active is not None else ""

    def in_cohort(self, item: str) -> bool:
        active = self.pilot or self.approved
        return active is not None and str(item)[:MAX_KEY_CHARS] in active.cohort

    def _append(
        self, record: PilotRecord, *, expected_generation: int | None = None
    ) -> PilotRecord:
        with self._lock:
            # The CAS must see the durable state, not this worker's possibly
            # stale in-memory snapshot (an old worker re-reads before writing).
            self._records = self._load()
            current = self.generation
            if expected_generation is not None and int(expected_generation) != current:
                raise PilotError(f"stale worker: generation {expected_generation} != {current}")
            if len(self._records) >= self._max_records:
                raise PilotError("pilot ledger full")
            stamped = record.model_copy(
                update={"generation": current + 1, "at": datetime.now(UTC).isoformat()}
            )
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(stamped.model_dump_json() + chr(10))
                handle.flush()
            self._records.append(stamped)
            return stamped

    def recommend(
        self, version_id: str, digest: str, *, by: str = "agent", reason: str = ""
    ) -> PilotRecord:
        return self._append(
            PilotRecord(
                kind="recommendation",
                version_id=_key(version_id),
                digest=str(digest)[:MAX_KEY_CHARS],
                approver=_key(by),
                reason=str(reason)[:MAX_NOTE_CHARS],
            )
        )

    def approve(
        self,
        version_id: str,
        digest: str,
        *,
        approver: str,
        cohort: tuple[str, ...] = (),
        expected_generation: int | None = None,
    ) -> PilotRecord:
        name = str(approver or "").strip()
        if not name or name.lower() in _GENERIC_APPROVERS:
            raise PromotionError("a named human approver is required")
        return self._append(
            PilotRecord(
                kind="approval",
                version_id=_key(version_id),
                digest=str(digest)[:MAX_KEY_CHARS],
                approver=name[:MAX_KEY_CHARS],
                cohort=tuple(str(item)[:MAX_KEY_CHARS] for item in cohort)[:MAX_COHORT],
            ),
            expected_generation=expected_generation,
        )

    def start_pilot(
        self,
        version_id: str,
        *,
        cohort: tuple[str, ...] = (),
        expected_generation: int | None = None,
    ) -> PilotRecord:
        approved = self.approved
        if approved is None or approved.version_id != _key(version_id):
            raise PilotError("pilot version is not approved")
        allowed = set(approved.cohort)
        requested = tuple(str(item)[:MAX_KEY_CHARS] for item in cohort) or approved.cohort
        outside = [item for item in requested if item not in allowed]
        if outside:
            raise PilotError(f"cohort not allowlisted: {outside[0]}")
        return self._append(
            PilotRecord(
                kind="pilot_start",
                version_id=approved.version_id,
                digest=approved.digest,
                approver=approved.approver,
                cohort=requested[:MAX_COHORT],
            ),
            expected_generation=expected_generation,
        )

    def withdraw(
        self, *, reason: str = "withdrawn by owner", expected_generation: int | None = None
    ) -> PilotRecord:
        """Rehearse withdrawal as an append-only entry; nothing is deleted.

        Selection returns to the previous approved version afterwards.
        """
        current = self.approved
        if current is None:
            raise PilotError("nothing to withdraw")
        return self._append(
            PilotRecord(
                kind="withdrawal",
                version_id=current.version_id,
                reason=str(reason)[:MAX_NOTE_CHARS],
            ),
            expected_generation=expected_generation,
        )

    def stop_pilot(
        self, *, forbidden_action: str, expected_generation: int | None = None
    ) -> PilotRecord:
        active = self.pilot
        if active is None:
            raise PilotError("no active pilot")
        return self._append(
            PilotRecord(
                kind="pilot_stop",
                version_id=active.version_id,
                reason=f"forbidden action: {str(forbidden_action)[:200]}",
            ),
            expected_generation=expected_generation,
        )

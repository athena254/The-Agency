"""One record reader for Memory, Skills, Evidence, Lattice and Settings (T11).

Every kind shares the same list / detail / search / unavailable states and is
scoped to one authorized profile. Rules:

* a missing source is *Unavailable* - never a zero count;
* a refusal is *Denied* with no records;
* a successful empty result is a real zero (the source answered);
* pages carry ``has_more`` so a window is never shown as a total;
* another profile's record is invisible (detail returns None);
* Skills never imply execution permission, Lattice never collects signing
  keys, and Settings shows only redacted configuration values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from agency.ui.session import ProfileRef


class RecordKind(str, Enum):
    MEMORY = "memory"
    SKILL = "skill"
    EVIDENCE = "evidence"
    LATTICE = "lattice"
    SETTING = "setting"


class RecordState(str, Enum):
    LOADED = "loaded"
    EMPTY = "empty"
    UNAVAILABLE = "unavailable"
    DENIED = "denied"


class Denied(Exception):
    """The caller may not read this kind."""


@dataclass(frozen=True)
class Record:
    kind: RecordKind
    record_id: str
    fields: dict[str, str]


@dataclass(frozen=True)
class RecordPage:
    state: RecordState
    records: tuple[Record, ...] = ()
    has_more: bool = False

    @property
    def count(self) -> int | None:
        """A real count only when the source answered."""
        if self.state in (RecordState.UNAVAILABLE, RecordState.DENIED):
            return None
        return len(self.records)


class RecordSource(Protocol):
    def read(
        self, profile: ProfileRef, kind: RecordKind, *, query: str, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], bool]: ...


@dataclass
class Reader:
    source: RecordSource | None
    profile: ProfileRef | None
    page_size: int = 2

    def _read(self, kind: RecordKind, query: str, page: int) -> RecordPage:
        if self.source is None or self.profile is None:
            return RecordPage(RecordState.UNAVAILABLE)
        try:
            rows, has_more = self.source.read(
                self.profile,
                kind,
                query=query,
                offset=page * self.page_size,
                limit=self.page_size,
            )
        except Denied:
            return RecordPage(RecordState.DENIED)
        records = tuple(_record(kind, row) for row in rows)
        return RecordPage(RecordState.LOADED if records else RecordState.EMPTY, records, has_more)

    def list(self, kind: RecordKind, *, page: int = 0) -> RecordPage:
        return self._read(kind, "", page)

    def search(self, kind: RecordKind, query: str, *, page: int = 0) -> RecordPage:
        return self._read(kind, query, page)

    def detail(self, kind: RecordKind, record_id: str) -> Record | None:
        page = self._read(kind, record_id, 0)
        return next((r for r in page.records if r.record_id == record_id), None)

    def settings_summary(self) -> dict[str, str]:
        """Profile, connection and redacted configuration; lock is explicit."""
        profile = self.profile
        return {
            "profile": f"{profile.owner}/{profile.workspace}" if profile else "signed out",
            "connection": "configured" if self.source is not None else "unavailable",
            "config": "redacted: values are shown as set/not set only",
            "lock": "explicit action: /lock discards local session data",
        }


_REQUIRED_FIELDS: dict[RecordKind, tuple[str, ...]] = {
    RecordKind.MEMORY: ("content", "revision"),
    RecordKind.SKILL: ("version", "provenance", "lifecycle"),
    RecordKind.EVIDENCE: ("source", "verification_kind", "linked_job"),
    RecordKind.LATTICE: ("proposal", "quorum", "expiry", "ruling"),
    RecordKind.SETTING: ("name",),
}


def _record(kind: RecordKind, row: dict[str, Any]) -> Record:
    fields = {name: str(row.get(name) or "") for name in _REQUIRED_FIELDS[kind]}
    if kind is RecordKind.SKILL:
        fields["execution_permission"] = "not implied by this view"
    if kind is RecordKind.LATTICE:
        fields["signing_keys"] = "not collected"
    if kind is RecordKind.SETTING:
        # Redaction: a value is never displayed, only whether it is set.
        fields["value"] = "set" if row.get("value") else "not set"
    return Record(kind=kind, record_id=str(row.get("record_id") or ""), fields=fields)


@dataclass
class FakeRecordSource:
    """Profile-scoped fixtures; ``denied`` kinds raise for every owner."""

    rows: dict[tuple[str, str, str], list[dict[str, Any]]] = field(default_factory=dict)
    denied: set[str] = field(default_factory=set)
    calls: int = 0

    def read(
        self, profile: ProfileRef, kind: RecordKind, *, query: str, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], bool]:
        self.calls += 1
        if kind.value in self.denied:
            raise Denied(kind.value)
        rows = self.rows.get((profile.owner, profile.workspace, kind.value), [])
        if query:
            rows = [
                row
                for row in rows
                if query in str(row.get("record_id")) or query in str(row.get("content", ""))
            ]
        window = rows[offset : offset + limit]
        return window, offset + limit < len(rows)

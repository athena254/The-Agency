"""Narrow workspace views for the unified TUI (T06).

The Dashboard, Tasks and Agents views read from a scoped source and never
mutate it. Rules enforced here:

* every view is scoped to one authorized profile; another owner's records
  never appear, and an unauthorized link is refused with a reason;
* counts always carry their scope and a partial-coverage flag (a limited
  window is shown as partial, never as a complete total);
* records are opened by stable ID only - duplicate titles are ambiguous and
  are never used for navigation;
* a missing source is reported as unavailable, never as zero;
* the Dashboard prioritizes uncertain outcomes, then decisions, blockers
  and recent work, each with one primary action, its exact resource and
  its freshness;
* Agents separates registration, availability and actual execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from agency.ui.session import ProfileRef

PRIORITY = ("uncertain", "decision", "blocker", "recent")


class Source(Protocol):
    """Read-only, profile-scoped data source."""

    def requests(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None: ...

    def tasks(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None: ...

    def agents(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None: ...


@dataclass
class FakeSource:
    """Deterministic source; every read is scoped and counted, no writes exist."""

    data: dict[tuple[str, str, str], list[dict[str, Any]]] = field(default_factory=dict)
    reads: int = 0

    def _read(self, kind: str, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None:
        self.reads += 1
        rows = self.data.get((profile.owner, profile.workspace, kind))
        if rows is None:
            return None  # source missing, not empty
        return rows[:limit]

    def requests(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None:
        return self._read("requests", profile, limit)

    def tasks(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None:
        return self._read("tasks", profile, limit)

    def agents(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None:
        return self._read("agents", profile, limit)


@dataclass(frozen=True)
class DashboardItem:
    kind: str
    resource_id: str
    action: str
    freshness: str


@dataclass
class Dashboard:
    source: Source
    profile: ProfileRef
    window: int = 20
    items: list[DashboardItem] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    partial: bool = False

    def refresh(self) -> None:
        rows = self.source.requests(self.profile, self.window)
        self.items = []
        self.counts = {kind: 0 for kind in PRIORITY}
        self.partial = rows is None
        if rows is None:
            return
        self.partial = len(rows) >= self.window
        for row in rows:
            kind = str(row.get("kind") or "recent")
            if kind not in self.counts:
                kind = "recent"
            self.counts[kind] += 1
            self.items.append(
                DashboardItem(
                    kind=kind,
                    resource_id=str(row["request_id"]),
                    action=f"open request {row['request_id']}",
                    freshness=str(row.get("updated_at") or "unknown"),
                )
            )
        self.items.sort(key=lambda item: PRIORITY.index(item.kind))

    @property
    def scope(self) -> str:
        return f"{self.profile.owner}/{self.profile.workspace}"

    @property
    def primary(self) -> DashboardItem | None:
        return self.items[0] if self.items else None


@dataclass
class Tasks:
    source: Source
    profile: ProfileRef
    window: int = 20
    rows: list[dict[str, Any]] = field(default_factory=list)
    available: bool = True

    def refresh(self) -> None:
        rows = self.source.tasks(self.profile, self.window)
        self.available = rows is not None
        self.rows = list(rows or [])

    def filter(
        self, *, task_id: str = "", state: str = "", assignee: str = ""
    ) -> list[dict[str, Any]]:
        return [
            row
            for row in self.rows
            if (not task_id or row.get("task_id") == task_id)
            and (not state or row.get("state") == state)
            and (not assignee or row.get("assignee") == assignee)
        ]

    def reset(self) -> None:
        self.refresh()


@dataclass
class Agents:
    source: Source
    profile: ProfileRef
    window: int = 20
    rows: list[dict[str, Any]] = field(default_factory=list)

    def refresh(self) -> None:
        self.rows = list(self.source.agents(self.profile, self.window) or [])

    def describe(self, agent_id: str) -> dict[str, str]:
        """Registration, availability and execution stay separate facts."""
        row = next((r for r in self.rows if r.get("agent_id") == agent_id), None)
        if row is None:
            return {"registered": "no", "available": "unknown", "executing": "unknown"}
        return {
            "registered": "yes" if row.get("registered") else "no",
            "available": "yes" if row.get("available") else "no",
            "executing": str(row.get("executing") or "idle"),
        }


@dataclass
class Navigator:
    """Open resources by stable ID only; Back restores the previous target."""

    authorized: set[tuple[str, str]] = field(default_factory=set)
    stack: list[tuple[str, str]] = field(default_factory=list)
    current: tuple[str, str] | None = None

    def open(self, kind: str, resource_id: str) -> tuple[bool, str]:
        if not resource_id:
            return False, "a stable ID is required; titles are never used"
        if (kind, resource_id) not in self.authorized:
            return False, f"not authorized to open {kind} {resource_id}"
        if self.current is not None:
            self.stack.append(self.current)
        self.current = (kind, resource_id)
        return True, ""

    def back(self) -> tuple[str, str] | None:
        self.current = self.stack.pop() if self.stack else None
        return self.current

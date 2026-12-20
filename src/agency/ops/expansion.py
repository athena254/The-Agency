"""Typed, bounded expansion table for the single-host daily driver.

Section 8 of ``docs/plans/2026-11-29-single-host-daily-driver.md`` expands the
shared Lattice integration one action at a time. Prose cannot enforce "one at a
time", so the table is encoded here as data: every entry names the slice, its
first acceptance case, the capacity signal that must be recorded before it
expands and the guard that refuses the expansion.

The capacity signal for these integration slices is sequenced acceptance
evidence. Load, channel and workspace metrics measure host resources, not
whether a Lattice integration action is ready, so none is invented here. The
guard refuses with a specific reason while an earlier acceptance is missing,
while the slice is already expanded, or while the bounded record ledger is
full; the ledger records every allowed expansion.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "EXPANSION_TABLE",
    "MAX_EXPANSION_ENTRIES",
    "MAX_EXPANSION_RECORDS",
    "ExpansionDecision",
    "ExpansionEntry",
    "ExpansionLedger",
    "ExpansionRecord",
    "ExpansionSlice",
    "entry_for",
]

# The table is bounded: section 8 lists exactly four ordered slices and one
# more would need a plan change before it can be expanded.
MAX_EXPANSION_ENTRIES = 4
# The ledger is bounded too: at most one record per slice can ever be allowed.
MAX_EXPANSION_RECORDS = MAX_EXPANSION_ENTRIES


class ExpansionSlice(str, Enum):
    """The ordered integration slices of section 8."""

    AGENT_HIERARCHY = "agent_hierarchy"
    SKILLS_WORKFLOWS_TOOLS = "skills_workflows_tools"
    FORGE_INSPECTION = "forge_inspection"
    ADDITIONAL_AUTONOMOUS_ACTIONS = "additional_autonomous_actions"


@dataclass(frozen=True)
class ExpansionEntry:
    """One row of the expansion table, mirrored in the plan document."""

    order: int
    slice: ExpansionSlice
    integration: str
    first_acceptance: str
    capacity_signal: str
    guard: str


EXPANSION_TABLE: tuple[ExpansionEntry, ...] = (
    ExpansionEntry(
        order=1,
        slice=ExpansionSlice.AGENT_HIERARCHY,
        integration="Agent hierarchy and external intake",
        first_acceptance=(
            "Implement the linked Agent Factory plan. Test a Domain Agent delegating to its "
            "Specialized Agent and a short-lived Subagent inheriting a narrower grant. An "
            "authorized external machine client submits through scoped intake and receives its "
            "own receipt. Client or worker registration alone provides zero validator power."
        ),
        capacity_signal="none:first_slice",
        guard="already_expanded",
    ),
    ExpansionEntry(
        order=2,
        slice=ExpansionSlice.SKILLS_WORKFLOWS_TOOLS,
        integration="Skills, workflows and approved tools",
        first_acceptance=(
            "Resolve exact versions and use the admitted task context. Verify that one read-only "
            "workflow with a published skill can pause for a field grant and resume once. Run "
            "the boundary check for tool calls within a workflow, including MCP calls, because "
            "workflow admission alone cannot authorize them."
        ),
        capacity_signal="accepted:agent_hierarchy",
        guard="prerequisite_not_accepted:<earliest_missing>",
    ),
    ExpansionEntry(
        order=3,
        slice=ExpansionSlice.FORGE_INSPECTION,
        integration="Forge inspection and read-only evidence",
        first_acceptance=(
            "Have Blacksmith accept an approved work order and request narrowly scoped access "
            "to an evidence record. Show actual assignment, quality check, application decision "
            "and result separately. Keep existing ship/merge authority for this slice."
        ),
        capacity_signal="accepted:agent_hierarchy,skills_workflows_tools",
        guard="prerequisite_not_accepted:<earliest_missing>",
    ),
    ExpansionEntry(
        order=4,
        slice=ExpansionSlice.ADDITIONAL_AUTONOMOUS_ACTIONS,
        integration="Additional autonomous actions",
        first_acceptance=(
            "For each proposed action such as a repo write or release, require the standing "
            "policy to name the exact allowed operation, limits and rollback requirements. Add "
            "service-side enforcement, independent tests and a separate release record. Only "
            "switch an existing human gate over after the replacement acceptance passes."
        ),
        capacity_signal=("accepted:agent_hierarchy,skills_workflows_tools,forge_inspection"),
        guard="prerequisite_not_accepted:<earliest_missing>",
    ),
)


def _validate_table(table: tuple[ExpansionEntry, ...]) -> None:
    """Fail at import when the table stops being typed, ordered and bounded."""

    if not 1 <= len(table) <= MAX_EXPANSION_ENTRIES:
        raise ValueError(f"expansion table must hold 1..{MAX_EXPANSION_ENTRIES} entries")
    if tuple(entry.order for entry in table) != tuple(range(1, len(table) + 1)):
        raise ValueError("expansion order must be contiguous from 1")
    if len({entry.slice for entry in table}) != len(table):
        raise ValueError("every expansion slice must appear once")
    for entry in table:
        for name in ("integration", "first_acceptance", "capacity_signal", "guard"):
            if not getattr(entry, name).strip():
                raise ValueError(f"expansion entry {entry.order} has an empty {name}")


_validate_table(EXPANSION_TABLE)


def entry_for(target: ExpansionSlice | str) -> ExpansionEntry | None:
    """Return the table entry for ``target``, or ``None`` when it is unknown."""

    if isinstance(target, ExpansionSlice):
        wanted = target
    else:
        try:
            wanted = ExpansionSlice(target)
        except ValueError:
            return None
    return next((entry for entry in EXPANSION_TABLE if entry.slice is wanted), None)


@dataclass(frozen=True)
class ExpansionRecord:
    """One allowed expansion, kept in the bounded ledger."""

    sequence: int
    slice: ExpansionSlice
    order: int
    capacity_signal: str


@dataclass(frozen=True)
class ExpansionDecision:
    """The guard's verdict: a specific reason, and a record only when allowed."""

    allowed: bool
    reason: str
    entry: ExpansionEntry | None
    record: ExpansionRecord | None = None


class ExpansionLedger:
    """Bounded record of allowed expansions, with the one-at-a-time guard."""

    def __init__(self, max_records: int = MAX_EXPANSION_RECORDS) -> None:
        if type(max_records) is not int or not 1 <= max_records <= MAX_EXPANSION_RECORDS:
            raise ValueError(f"max_records must be 1..{MAX_EXPANSION_RECORDS}")
        self._max_records = max_records
        self._records: tuple[ExpansionRecord, ...] = ()

    @property
    def max_records(self) -> int:
        return self._max_records

    @property
    def records(self) -> tuple[ExpansionRecord, ...]:
        return self._records

    def expanded(self) -> frozenset[ExpansionSlice]:
        return frozenset(record.slice for record in self._records)

    def plan(
        self,
        target: ExpansionSlice | str,
        *,
        accepted: Collection[ExpansionSlice] = (),
    ) -> ExpansionDecision:
        """Allow and record one expansion, or refuse it with a specific reason.

        ``accepted`` is the recorded acceptance of earlier slices (for example
        from the qualifying test named in the first acceptance case). Nothing
        is recorded when the guard refuses.
        """

        entry = entry_for(target)
        if entry is None:
            return ExpansionDecision(False, f"unknown_expansion:{target}", None)
        if entry.slice in self.expanded():
            return ExpansionDecision(False, f"already_expanded:{entry.slice.value}", entry)
        missing = next(
            (
                earlier
                for earlier in EXPANSION_TABLE
                if earlier.order < entry.order and earlier.slice not in accepted
            ),
            None,
        )
        if missing is not None:
            return ExpansionDecision(
                False, f"prerequisite_not_accepted:{missing.slice.value}", entry
            )
        if len(self._records) >= self._max_records:
            return ExpansionDecision(False, f"expansion_ledger_full:{self._max_records}", entry)
        record = ExpansionRecord(
            sequence=len(self._records) + 1,
            slice=entry.slice,
            order=entry.order,
            capacity_signal=entry.capacity_signal,
        )
        self._records = (*self._records, record)
        return ExpansionDecision(True, f"expanded:{entry.slice.value}", entry, record)

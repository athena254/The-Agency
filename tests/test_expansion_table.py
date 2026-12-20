"""Honesty tests for the section 8 expansion table.

Section 8 of the single-host plan is documentation-only: an ordered list of
Lattice integration slices with no executable table behind it. The typed table
lives in ``agency.ops.expansion``; these tests keep the plan document and the
code table identical, and prove that the guard refuses an over-bound expansion
with a specific reason while an allowed expansion is recorded.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.ops.expansion import (
    EXPANSION_TABLE,
    MAX_EXPANSION_ENTRIES,
    MAX_EXPANSION_RECORDS,
    ExpansionLedger,
    ExpansionSlice,
    entry_for,
)

PLAN = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "plans"
    / "2026-11-29-single-host-daily-driver.md"
)
HEADER = [
    "Order",
    "Integration",
    "First acceptance case",
    "Capacity signal",
    "Guard that refuses expansion",
]


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _section_8_table() -> tuple[list[str], list[list[str]]]:
    text = PLAN.read_text(encoding="utf-8")
    _, rest = text.split("## 8. ", 1)
    section, _ = rest.split("\n## 9.", 1)
    lines = [line for line in section.splitlines() if line.lstrip().startswith("|")]
    assert lines, "section 8 has no table"
    return _cells(lines[0]), [_cells(line) for line in lines[2:]]


def test_table_is_typed_ordered_and_bounded() -> None:
    assert len(EXPANSION_TABLE) == MAX_EXPANSION_ENTRIES
    assert MAX_EXPANSION_RECORDS == MAX_EXPANSION_ENTRIES
    assert [entry.order for entry in EXPANSION_TABLE] == [1, 2, 3, 4]
    assert len({entry.slice for entry in EXPANSION_TABLE}) == len(EXPANSION_TABLE)
    assert entry_for("agent_hierarchy") is EXPANSION_TABLE[0]
    assert entry_for("teleport") is None
    for entry in EXPANSION_TABLE:
        assert entry.integration.strip()
        assert entry.first_acceptance.strip()
        assert entry.capacity_signal.strip()
        assert entry.guard.strip()


def test_capacity_signals_name_only_earlier_slices() -> None:
    for entry in EXPANSION_TABLE:
        earlier = [other.slice.value for other in EXPANSION_TABLE if other.order < entry.order]
        if not earlier:
            assert entry.capacity_signal == "none:first_slice"
        else:
            assert entry.capacity_signal == "accepted:" + ",".join(earlier)


def test_plan_section_8_matches_the_code_table() -> None:
    header, rows = _section_8_table()
    assert header == HEADER
    assert len(rows) == len(EXPANSION_TABLE)
    for row, entry in zip(rows, EXPANSION_TABLE, strict=True):
        assert row == [
            str(entry.order),
            entry.integration,
            entry.first_acceptance,
            entry.capacity_signal,
            entry.guard,
        ]


def test_expansion_is_refused_with_a_specific_reason_when_prerequisite_missing() -> None:
    ledger = ExpansionLedger()
    decision = ledger.plan(ExpansionSlice.SKILLS_WORKFLOWS_TOOLS)
    assert decision.allowed is False
    assert decision.reason == "prerequisite_not_accepted:agent_hierarchy"
    assert decision.entry is not None and decision.entry.order == 2
    assert ledger.records == ()

    # A skipped slice names the earliest missing acceptance, not the last one.
    skipped = ledger.plan(
        ExpansionSlice.ADDITIONAL_AUTONOMOUS_ACTIONS,
        accepted={ExpansionSlice.AGENT_HIERARCHY, ExpansionSlice.FORGE_INSPECTION},
    )
    assert skipped.allowed is False
    assert skipped.reason == "prerequisite_not_accepted:skills_workflows_tools"


def test_expansion_is_refused_when_the_ledger_is_over_its_bound() -> None:
    ledger = ExpansionLedger(max_records=1)
    assert ledger.plan(ExpansionSlice.AGENT_HIERARCHY).allowed is True
    decision = ledger.plan(
        ExpansionSlice.SKILLS_WORKFLOWS_TOOLS,
        accepted={ExpansionSlice.AGENT_HIERARCHY},
    )
    assert decision.allowed is False
    assert decision.reason == "expansion_ledger_full:1"
    assert len(ledger.records) == 1


def test_allowed_expansion_is_recorded_once() -> None:
    ledger = ExpansionLedger()
    first = ledger.plan(ExpansionSlice.AGENT_HIERARCHY)
    assert first.allowed is True
    assert first.reason == "expanded:agent_hierarchy"
    assert first.record is not None
    assert (first.record.sequence, first.record.order, first.record.capacity_signal) == (
        1,
        1,
        "none:first_slice",
    )

    second = ledger.plan(
        ExpansionSlice.SKILLS_WORKFLOWS_TOOLS,
        accepted={ExpansionSlice.AGENT_HIERARCHY},
    )
    assert second.allowed is True
    assert [record.slice for record in ledger.records] == [
        ExpansionSlice.AGENT_HIERARCHY,
        ExpansionSlice.SKILLS_WORKFLOWS_TOOLS,
    ]

    repeat = ledger.plan(ExpansionSlice.AGENT_HIERARCHY)
    assert repeat.allowed is False
    assert repeat.reason == "already_expanded:agent_hierarchy"
    assert len(ledger.records) == 2


def test_unknown_expansion_is_refused_and_records_nothing() -> None:
    ledger = ExpansionLedger()
    decision = ledger.plan("teleport")
    assert decision.allowed is False
    assert decision.reason == "unknown_expansion:teleport"
    assert decision.entry is None
    assert ledger.records == ()


@pytest.mark.parametrize("bad", [0, MAX_EXPANSION_RECORDS + 1])
def test_ledger_bound_is_bounded(bad: int) -> None:
    with pytest.raises(ValueError):
        ExpansionLedger(max_records=bad)

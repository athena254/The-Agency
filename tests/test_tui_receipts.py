"""T05 receipt book tests: delayed and duplicate events, restart, late results.

No server, model or file is involved: events are scripted and the book is
the unit under test.
"""

from __future__ import annotations

import pytest

from agency.ui.receipts import STOP_REQUESTED, ReceiptBook
from agency.ui.session import ProfileRef

ALICE = ProfileRef(owner="alice", workspace="w1")
BOB = ProfileRef(owner="bob", workspace="w1")


def _book() -> ReceiptBook:
    book = ReceiptBook(ALICE)
    book.admit("req-a")
    return book


def test_duplicate_and_out_of_order_events_are_dropped() -> None:
    book = _book()
    assert book.record_event("req-a", sequence=2, kind="running", text="started")
    assert not book.record_event("req-a", sequence=2, kind="running", text="started")
    assert not book.record_event("req-a", sequence=1, kind="progress", text="late old")
    assert book.record_event("req-a", sequence=3, kind="progress", text="halfway")
    view = book.recent()[0]
    assert [seq for seq, _kind, _text in view.events] == [2, 3]


def test_two_outstanding_requests_stay_separate_and_attributed() -> None:
    book = _book()
    book.admit("req-b")
    book.record_event(
        "req-a", sequence=1, kind="running", text="a", task_id="t-a", agent_name="alpha"
    )
    book.record_event(
        "req-b", sequence=1, kind="running", text="b", task_id="t-b", agent_name="beta"
    )
    views = {v.request_id: v for v in book.outstanding()}
    assert views["req-a"].task_id == "t-a" and views["req-a"].agent_name == "alpha"
    assert views["req-b"].task_id == "t-b" and views["req-b"].agent_name == "beta"
    # Attribution never changes mid-request.
    assert not book.record_event("req-a", sequence=2, kind="progress", text="x", agent_name="beta")
    assert views["req-a"].agent_name == "alpha"


def test_connection_loss_after_admission_is_uncertain_not_lost() -> None:
    book = _book()
    book.record_event("req-a", sequence=1, kind="running", text="started", task_id="t-a")
    book.admit_lost("req-a")
    view = book.recent()[0]
    assert view.state == "uncertain"
    assert view.task_id == "t-a"  # the durable task is still known
    # A late event after reconnect is still applied once.
    assert book.record_event("req-a", sequence=2, kind="completed", text="done")
    assert view.state == "completed"


def test_restart_rebuilds_the_scoped_recent_view() -> None:
    book = _book()
    book.admit("req-b")
    book.record_event("req-a", sequence=1, kind="running", text="a", task_id="t-a")
    book.record_event("req-b", sequence=1, kind="running", text="b", task_id="t-b")
    data = book.snapshot()

    restored = ReceiptBook.restore(data, profile=ALICE)
    assert {v.request_id for v in restored.recent()} == {"req-a", "req-b"}
    other = ReceiptBook.restore(data, profile=BOB)
    assert other.recent() == []  # nothing leaks across profiles


def test_cancel_requires_confirmation_shows_target_and_is_idempotent() -> None:
    book = _book()
    book.record_event(
        "req-a", sequence=1, kind="running", text="x", task_id="t-a", agent_name="alpha"
    )
    confirmation = book.confirm_cancel("req-a")
    assert "req-a" in confirmation and "t-a" in confirmation and "alpha" in confirmation
    with pytest.raises(PermissionError):
        book.request_cancel("req-a")
    assert book.request_cancel("req-a", confirmed=True) == STOP_REQUESTED
    assert book.request_cancel("req-a", confirmed=True) == STOP_REQUESTED
    assert book.cancel_calls == ["req-a"]  # a repeated cancel sends nothing


def test_stop_requested_until_a_final_state_arrives() -> None:
    book = _book()
    book.record_event("req-a", sequence=1, kind="running", text="x")
    book.request_cancel("req-a", confirmed=True)
    view = book.recent()[0]
    assert view.label == STOP_REQUESTED
    book.record_event("req-a", sequence=2, kind="progress", text="still working")
    assert view.label == STOP_REQUESTED  # progress does not clear intent
    book.record_event("req-a", sequence=3, kind="cancelled", text="stopped")
    assert view.label == "cancelled"


def test_late_terminal_result_is_applied_once_after_cancel() -> None:
    book = _book()
    book.record_event("req-a", sequence=1, kind="running", text="x")
    book.request_cancel("req-a", confirmed=True)
    assert book.apply_cancel_receipt("req-a", state="completed") is True
    assert book.apply_cancel_receipt("req-a", state="failed") is False
    view = book.recent()[0]
    assert view.state == "completed"
    assert not book.record_event("req-a", sequence=2, kind="progress", text="after terminal")


def test_panel_or_profile_switch_never_cancels_work() -> None:
    book = _book()
    book.record_event("req-a", sequence=1, kind="running", text="x")
    book.set_profile(BOB)
    assert book.cancel_calls == []
    assert book.recent() == []  # hidden, not cancelled
    book.set_profile(ALICE)
    assert [v.request_id for v in book.outstanding()] == ["req-a"]


def test_permission_loss_stops_applying_events() -> None:
    book = _book()
    book.record_event("req-a", sequence=1, kind="running", text="x")
    book.set_profile(None)  # signed out / permission lost
    assert not book.record_event("req-a", sequence=2, kind="completed", text="y")
    assert book.recent() == []
    assert book.outstanding() == []

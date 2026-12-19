"""T06 workspace view tests: duplicates, missing sources, windows, scope.

All data is seeded; no server, model or file is involved. Reads are counted
and the source exposes no write surface, so navigation and refresh cannot
mutate server state.
"""

from __future__ import annotations

from agency.ui.session import ProfileRef
from agency.ui.workspaces import (
    Agents,
    Dashboard,
    FakeSource,
    Navigator,
    Tasks,
)

ALICE = ProfileRef(owner="alice", workspace="w1")
BOB = ProfileRef(owner="bob", workspace="w1")


def _source() -> FakeSource:
    return FakeSource(
        data={
            ("alice", "w1", "requests"): [
                {"request_id": "req-recent", "kind": "recent", "updated_at": "10:00"},
                {"request_id": "req-blocked", "kind": "blocker", "updated_at": "10:01"},
                {"request_id": "req-decision", "kind": "decision", "updated_at": "10:02"},
                {"request_id": "req-uncertain", "kind": "uncertain", "updated_at": "10:03"},
            ],
            ("alice", "w1", "tasks"): [
                {"task_id": "t-1", "title": "same title", "state": "running", "assignee": "a"},
                {"task_id": "t-2", "title": "same title", "state": "blocked", "assignee": "b"},
            ],
            ("alice", "w1", "agents"): [
                {"agent_id": "ag-1", "registered": True, "available": False, "executing": "idle"},
            ],
            ("bob", "w1", "requests"): [{"request_id": "req-bob", "kind": "recent"}],
        }
    )


def test_dashboard_prioritizes_and_always_states_scope_and_freshness() -> None:
    dash = Dashboard(_source(), ALICE)
    dash.refresh()
    assert [item.kind for item in dash.items] == ["uncertain", "decision", "blocker", "recent"]
    assert dash.counts == {"uncertain": 1, "decision": 1, "blocker": 1, "recent": 1}
    assert dash.scope == "alice/w1"
    assert dash.primary is not None
    assert dash.primary.kind == "uncertain"
    assert "req-uncertain" in dash.primary.action
    assert dash.primary.freshness == "10:03"
    assert dash.partial is False


def test_limited_window_is_partial_not_a_complete_total() -> None:
    dash = Dashboard(_source(), ALICE, window=2)
    dash.refresh()
    assert dash.partial is True
    assert len(dash.items) == 2


def test_missing_source_is_unavailable_never_zero() -> None:
    carol = ProfileRef(owner="carol", workspace="w1")
    dash = Dashboard(_source(), carol, window=5)
    dash.refresh()
    assert dash.items == []
    assert dash.partial is True  # unknown coverage, never a claimed total
    source = FakeSource()
    tasks = Tasks(source, ALICE)
    tasks.refresh()
    assert tasks.available is False
    assert tasks.rows == []


def test_tasks_filter_by_id_state_assignee_and_reset() -> None:
    tasks = Tasks(_source(), ALICE)
    tasks.refresh()
    assert len(tasks.filter()) == 2  # duplicate titles are both listed
    assert [r["task_id"] for r in tasks.filter(task_id="t-2")] == ["t-2"]
    assert [r["task_id"] for r in tasks.filter(state="running")] == ["t-1"]
    assert [r["task_id"] for r in tasks.filter(assignee="b")] == ["t-2"]
    tasks.reset()
    assert len(tasks.rows) == 2


def test_agents_keep_registration_availability_and_execution_separate() -> None:
    agents = Agents(_source(), ALICE)
    agents.refresh()
    assert agents.describe("ag-1") == {"registered": "yes", "available": "no", "executing": "idle"}
    assert agents.describe("missing") == {
        "registered": "no",
        "available": "unknown",
        "executing": "unknown",
    }


def test_navigation_uses_stable_ids_and_refuses_unauthorized_links() -> None:
    nav = Navigator(authorized={("task", "t-1"), ("task", "t-2")})
    ok, reason = nav.open("task", "")
    assert ok is False and "stable ID" in reason
    ok, reason = nav.open("task", "t-9")
    assert ok is False and "not authorized" in reason
    assert nav.open("task", "t-1") == (True, "")
    assert nav.open("task", "t-2") == (True, "")
    assert nav.current == ("task", "t-2")
    assert nav.back() == ("task", "t-1")
    assert nav.back() is None


def test_two_owners_never_see_each_other() -> None:
    source = _source()
    alice_dash = Dashboard(source, ALICE)
    bob_dash = Dashboard(source, BOB)
    alice_dash.refresh()
    bob_dash.refresh()
    assert [i.resource_id for i in bob_dash.items] == ["req-bob"]
    assert all("bob" not in i.resource_id for i in alice_dash.items)
    assert bob_dash.scope == "bob/w1"


def test_refresh_and_navigation_never_write() -> None:
    source = _source()
    dash, tasks, agents = Dashboard(source, ALICE), Tasks(source, ALICE), Agents(source, ALICE)
    nav = Navigator(authorized={("request", "req-uncertain")})
    dash.refresh()
    tasks.refresh()
    agents.refresh()
    nav.open("request", "req-uncertain")
    nav.back()
    assert source.reads == 3  # exactly one read per refresh, nothing else
    # The fake source has no write methods at all: mutation is impossible.
    assert not any(name.startswith(("set", "write", "update", "delete")) for name in dir(source))

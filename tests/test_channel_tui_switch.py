"""T03 session switching tests: two owners, two processes, stale callbacks.

Two ``Session`` instances share one fake client, standing in for two
processes. A delayed A -> B -> A answer must never modify the new screen.
No server is contacted and no file is written.
"""

from __future__ import annotations

import asyncio

import pytest

from agency.ui.session import FakeClient, ProfileRef, Reference, Session, SessionState


def _client() -> FakeClient:
    a = ProfileRef(owner="alice", workspace="w1")
    b = ProfileRef(owner="bob", workspace="w1")
    return FakeClient(profiles={("alice", "w1"): a, ("bob", "w1"): b})


@pytest.mark.asyncio
async def test_two_owners_two_processes_never_share_history() -> None:
    client = _client()
    process_a, process_b = Session(client), Session(client)

    assert await process_a.connect("alice", "w1") is True
    assert await process_b.connect("bob", "w1") is True
    assert process_a.profile != process_b.profile

    process_a.apply_result(process_a.begin_request(), process_a.profile, "alice secret")
    assert process_b.history == []
    assert process_a.history == ["alice secret"]


@pytest.mark.asyncio
async def test_delayed_a_b_a_response_cannot_modify_the_new_screen() -> None:
    client = _client()
    session = Session(client)
    assert await session.connect("alice", "w1")
    stale_generation = session.begin_request()
    stale_profile = session.profile

    assert await session.switch("bob", "w1")
    assert session.history == []
    # The old A response arrives late.
    assert session.apply_result(stale_generation, stale_profile, "late A result") is False
    assert session.history == []
    # A fresh B response is applied.
    assert session.apply_result(session.begin_request(), session.profile, "B result") is True
    assert session.history == ["B result"]


@pytest.mark.asyncio
async def test_failed_refresh_degrades_but_never_authorizes() -> None:
    client = _client()
    session = Session(client)
    assert await session.connect("alice", "w1")
    client.revoked.add(("alice", "w1"))
    assert await session.refresh() is False
    assert session.state is SessionState.DEGRADED
    assert session.profile is None
    with pytest.raises(PermissionError):
        session.begin_request()


@pytest.mark.asyncio
async def test_revoke_during_request_fences_the_result() -> None:
    client = _client()
    session = Session(client)
    assert await session.connect("alice", "w1")
    generation = session.begin_request()
    profile = session.profile
    await session.revoke_current()
    assert session.apply_result(generation, profile, "must not land") is False
    assert session.state is SessionState.SIGNED_OUT
    assert session.history == []


@pytest.mark.asyncio
async def test_reconnect_after_failure_can_reach_ready() -> None:
    client = _client()
    session = Session(client)
    client.revoked.add(("alice", "w1"))
    assert await session.connect("alice", "w1") is False
    assert session.state is SessionState.SIGNED_OUT
    client.revoked.discard(("alice", "w1"))
    assert await session.connect("alice", "w1") is True
    assert session.state is SessionState.READY


@pytest.mark.asyncio
async def test_health_is_separate_from_authorization() -> None:
    session = Session(_client())
    session.set_service_health(True)
    assert session.state is SessionState.SIGNED_OUT
    assert session.profile is None


@pytest.mark.asyncio
async def test_lock_discards_sensitive_history_and_selection() -> None:
    client = _client()
    session = Session(client)
    assert await session.connect("alice", "w1")
    session.apply_result(session.begin_request(), session.profile, "sensitive text")
    session.restore_selection("rec-1", {"rec-1"})
    session.lock()
    assert session.history == []
    assert session.selection is None
    assert session.profile is None


@pytest.mark.asyncio
async def test_selection_restores_only_within_permitted_scope() -> None:
    session = Session(_client())
    assert await session.connect("alice", "w1")
    assert session.restore_selection("rec-1", {"rec-2"}) is False
    assert session.selection is None
    assert session.restore_selection("rec-2", {"rec-2"}) is True
    assert session.selection == "rec-2"


@pytest.mark.asyncio
async def test_references_and_notifications_are_scope_limited_and_bounded() -> None:
    client = _client()
    session = Session(client, notification_limit=2)
    alice = ProfileRef(owner="alice", workspace="w1")
    bob = ProfileRef(owner="bob", workspace="w1")
    assert session.visible_references([Reference(alice, "r1"), Reference(bob, "r2")]) == []
    assert await session.connect("alice", "w1")
    visible = session.visible_references([Reference(alice, "r1"), Reference(bob, "r2")])
    assert [ref.record_id for ref in visible] == ["r1"]

    assert session.notify("one") is True
    assert session.notify("one") is False
    assert session.notify("two") is True
    assert session.notify("three") is True
    assert session.notifications == ["two", "three"]


@pytest.mark.asyncio
async def test_clear_keeps_scope_and_quit_discards_everything() -> None:
    session = Session(_client())
    assert await session.connect("alice", "w1")
    session.apply_result(session.begin_request(), session.profile, "line")
    session.clear()
    assert session.history == []
    assert session.state is SessionState.READY
    assert session.profile is not None
    session.quit()
    assert session.history == []
    assert session.profile is None
    assert session.state is SessionState.SIGNED_OUT


@pytest.mark.asyncio
async def test_connect_superseded_while_resolving_is_ignored() -> None:
    client = _client()
    session = Session(client)
    slow = asyncio.Event()
    real_resolve = client.resolve_profile

    async def delayed(owner: str, workspace: str):
        if owner == "alice":
            await slow.wait()
        return await real_resolve(owner, workspace)

    client.resolve_profile = delayed  # type: ignore[method-assign]
    first = asyncio.create_task(session.connect("alice", "w1"))
    await asyncio.sleep(0)
    assert await session.connect("bob", "w1")
    slow.set()
    assert await first is False  # superseded: never overwrote bob
    assert session.profile == ProfileRef(owner="bob", workspace="w1")

"""Active-thread pointer migration: (principal, workspace) scoping + legacy compat."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agency.butler.commands import ThreadCommands
from agency.butler.threads import ThreadStore


def _store(tmp_path: Path) -> ThreadStore:
    return ThreadStore(str(tmp_path / "threads.db"))


def test_new_writes_scoped_per_workspace(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        ws_a = store.create_workspace("alice", "A")
        ws_b = store.create_workspace("alice", "B")
        thread_a = store.create_thread("alice", ws_a.id, "Alpha")
        thread_b = store.create_thread("alice", ws_b.id, "Beta")

        store.set_active_thread("alice", thread_a.id)
        store.set_active_thread("alice", thread_b.id)

        # Switching workspace does not switch the other workspace's pointer.
        assert store.get_active_thread("alice", ws_a.id) is not None
        assert store.get_active_thread("alice", ws_a.id).id == thread_a.id  # type: ignore[union-attr]
        assert store.get_active_thread("alice", ws_b.id).id == thread_b.id  # type: ignore[union-attr]
        # Unscoped read follows the most recent write for the principal.
        assert store.get_active_thread("alice").id == thread_b.id  # type: ignore[union-attr]
    finally:
        store.close()


def test_two_principals_same_workspace_isolated(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        ws = store.create_workspace("alice", "Shared")
        thread = store.create_thread("alice", ws.id, "Shared thread")

        store.set_active_thread("alice", thread.id)  # principal defaults to owner
        store.set_active_thread("alice", thread.id, principal_id="bob", workspace_id=ws.id)

        alice_active = store.get_active_thread("alice", ws.id)
        bob_active = store.get_active_thread("alice", ws.id, principal_id="bob")
        assert alice_active is not None and alice_active.id == thread.id
        assert bob_active is not None and bob_active.id == thread.id

        # Clearing bob's pointer must not clear alice's.
        assert store.clear_active_thread("alice", ws.id, principal_id="bob") is True
        assert store.get_active_thread("alice", ws.id, principal_id="bob") is None
        assert store.get_active_thread("alice", ws.id) is not None
    finally:
        store.close()


def test_scoped_clear_leaves_other_workspace(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        ws_a = store.create_workspace("alice", "A")
        ws_b = store.create_workspace("alice", "B")
        thread_a = store.create_thread("alice", ws_a.id, "Alpha")
        thread_b = store.create_thread("alice", ws_b.id, "Beta")
        store.set_active_thread("alice", thread_a.id)
        store.set_active_thread("alice", thread_b.id)

        assert store.clear_active_thread("alice", ws_a.id) is True
        assert store.get_active_thread("alice", ws_a.id) is None
        assert store.get_active_thread("alice", ws_b.id).id == thread_b.id  # type: ignore[union-attr]
        assert store.clear_active_thread("alice", ws_a.id) is False
    finally:
        store.close()


def test_pointers_survive_restart(tmp_path: Path) -> None:
    db = tmp_path / "threads.db"
    store = ThreadStore(str(db))
    ws = store.create_workspace("alice", "A")
    thread = store.create_thread("alice", ws.id, "Alpha")
    store.set_active_thread("alice", thread.id)
    store.close()

    reopened = ThreadStore(str(db))
    try:
        active = reopened.get_active_thread("alice", ws.id)
        assert active is not None and active.id == thread.id
    finally:
        reopened.close()


def test_legacy_owner_keyed_row_resolves_for_owner_principal(tmp_path: Path) -> None:
    db = tmp_path / "threads.db"
    # Build a pre-migration database: active_threads keyed by owner only.
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE workspaces (id TEXT PRIMARY KEY, owner TEXT NOT NULL,
            title TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE threads (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
            owner TEXT NOT NULL, title TEXT NOT NULL, parent_thread_id TEXT,
            state TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE active_threads (owner TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO workspaces VALUES ('ws-1', 'alice', 'A', '2026-01-01T00:00:00+00:00');
        INSERT INTO threads VALUES ('th-1', 'ws-1', 'alice', 'Legacy', NULL, 'active',
            '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        INSERT INTO active_threads VALUES ('alice', 'th-1', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    store = ThreadStore(str(db))
    try:
        active = store.get_active_thread("alice")
        assert active is not None and active.id == "th-1"
        scoped = store.get_active_thread("alice", "ws-1")
        assert scoped is not None and scoped.id == "th-1"
        assert store.get_active_thread("bob") is None
        # New writes use the (principal, workspace) key alongside legacy data.
        thread_b = store.create_thread("alice", "ws-1", "New")
        store.set_active_thread("alice", thread_b.id)
        assert store.get_active_thread("alice", "ws-1").id == thread_b.id  # type: ignore[union-attr]
    finally:
        store.close()


def test_null_principal_legacy_row_in_new_schema_resolves(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        ws = store.create_workspace("alice", "A")
        thread = store.create_thread("alice", ws.id, "Legacy-ish")
        store.set_active_thread("alice", thread.id)
        # Simulate a not-yet-migrated row surviving in the new table shape.
        conn = store._connection()
        with conn:
            conn.execute(
                "UPDATE active_threads SET principal_id = NULL, workspace_id = NULL"
                " WHERE owner = 'alice'"
            )
        assert store.get_active_thread("alice").id == thread.id  # type: ignore[union-attr]
        assert store.get_active_thread("alice", ws.id).id == thread.id  # type: ignore[union-attr]
        # A new scoped write supersedes the legacy row instead of duplicating it.
        other = store.create_thread("alice", ws.id, "Other")
        store.set_active_thread("alice", other.id)
        assert store.get_active_thread("alice", ws.id).id == other.id  # type: ignore[union-attr]
        rows = conn.execute("SELECT COUNT(*) FROM active_threads WHERE owner = 'alice'").fetchone()
        assert int(rows[0]) == 1
    finally:
        store.close()


def test_blank_principal_or_workspace_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        ws = store.create_workspace("alice", "A")
        thread = store.create_thread("alice", ws.id, "Alpha")
        with pytest.raises(ValueError):
            store.set_active_thread("alice", thread.id, principal_id="  ")
        with pytest.raises(ValueError):
            store.set_active_thread("alice", thread.id, workspace_id="  ")
        with pytest.raises(ValueError):
            store.get_active_thread("alice", "  ")
    finally:
        store.close()


def test_commands_pass_workspace_scope(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        commands = ThreadCommands(store)
        ws_a = store.create_workspace("alice", "A")
        ws_b = store.create_workspace("alice", "B")
        thread_a = store.create_thread("alice", ws_a.id, "Alpha")
        thread_b = store.create_thread("alice", ws_b.id, "Beta")
        store.set_active_thread("alice", thread_a.id)
        store.set_active_thread("alice", thread_b.id)

        result_a = commands.execute("alice", "current", "", workspace_id=ws_a.id)
        assert result_a.thread_id == thread_a.id
        result_b = commands.execute("alice", "current", "", workspace_id=ws_b.id)
        assert result_b.thread_id == thread_b.id

        switched = commands.execute("alice", "switch", "Alpha")
        assert switched.thread_id == thread_a.id
        assert store.get_active_thread("alice", ws_a.id).id == thread_a.id  # type: ignore[union-attr]
        assert store.get_active_thread("alice", ws_b.id).id == thread_b.id  # type: ignore[union-attr]
    finally:
        store.close()

"""Durable WorkspaceStore: restart persistence over one SQLite file (Wave 4.5)."""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.admission.models import PilotError
from agency.prototype.board_store import connect_sqlite
from agency.prototype.workspaces_api import (
    COOKIE_NAME,
    HumanPrincipal,
    ShareRecord,
    WorkspaceStore,
    _cursor,
    _cursor_seq,
    new_id,
    now_iso,
    router,
    store_for,
    workspaces_error_handler,
)


def _seeded(path: Path) -> WorkspaceStore:
    store = WorkspaceStore(path)
    store.add_human("alice", "alice-secret-value", "Alice")
    store.add_human("bob", "bob-secret-value", "Bob")
    store.add_workspace("ws-alpha", "Alpha", "alice")
    store.add_member("ws-alpha", "alice", "Administrator")
    store.add_member("ws-alpha", "bob", "Viewer")
    store.add_connector("ws-alpha", "conn-1", name="Codex", status="active")
    store.grant("bob", "ws-alpha", "forge.ship", "*")
    resource = store.add_resource(
        "ws-alpha",
        "task",
        "Seeded task",
        owner_human_id="alice",
        visibility="members",
        shared_with=("bob",),
        payload={"pilot_id": "task-1"},
    )
    session = store.open_session("alice")
    store._seeded_resource_id = resource.id  # type: ignore[attr-defined]
    store._seeded_session_token = session.token  # type: ignore[attr-defined]
    return store


def test_restart_preserves_humans_sessions_workspaces_resources_shares(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = _seeded(db)
    resource_id = store._seeded_resource_id  # type: ignore[attr-defined]
    token = store._seeded_session_token  # type: ignore[attr-defined]
    share = ShareRecord(
        id=new_id("shr"),
        workspace_id="ws-alpha",
        resource_id=resource_id,
        kind="task",
        visibility="members",
        shared_with=("bob",),
        reason="seed share",
        shared_by="alice",
        created_at=now_iso(),
    )
    with store.lock:
        store.shares[share.id] = share
        store._persist_share(share)
    principal = HumanPrincipal("alice", "ses-x", store)
    cursor = _cursor(store, principal, "ws-alpha", "task", 1)
    store.close()

    reopened = WorkspaceStore(db)
    try:
        assert reopened.verify_human("alice", "alice-secret-value")
        assert reopened.verify_human("bob", "bob-secret-value")
        assert not reopened.verify_human("alice", "wrong-secret")

        session = reopened.session(token)
        assert session is not None and session.human_id == "alice"

        workspace = reopened.workspaces["ws-alpha"]
        assert workspace.members == {"alice": "Administrator", "bob": "Viewer"}
        assert workspace.connectors["conn-1"]["name"] == "Codex"
        assert ("bob", "ws-alpha", "forge.ship", "*") in workspace.grants
        assert workspace.seq >= 2

        resource = reopened.resources[resource_id]
        assert resource.payload == {"pilot_id": "task-1"}
        assert resource.shared_with == frozenset({"bob"})
        assert resource.visibility == "members"

        assert reopened.shares[share.id].reason == "seed share"

        # Cursor secret is persisted: a cursor minted pre-restart still seals.
        principal2 = HumanPrincipal("alice", "ses-y", reopened)
        assert _cursor_seq(reopened, principal2, "ws-alpha", "task", cursor) == 1

        # Sequence continues instead of restarting at 1.
        nxt = reopened.add_resource(
            "ws-alpha", "task", "Next", owner_human_id="alice", payload={"pilot_id": "task-2"}
        )
        assert nxt.seq > resource.seq
    finally:
        reopened.close()


def test_revoked_session_survives_restart(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = WorkspaceStore(db)
    store.add_human("alice", "alice-secret-value", "Alice")
    session = store.open_session("alice")
    assert store.revoke_session(session.token) is True
    store.close()

    reopened = WorkspaceStore(db)
    try:
        assert reopened.session(session.token) is None
        assert reopened.verify_human("alice", "alice-secret-value")
    finally:
        reopened.close()


def test_default_constructor_stays_in_memory_and_seed_compatible() -> None:
    store = WorkspaceStore()
    store.add_human("e2e-admin", "e2e-admin-secret", "E2E Admin")
    store.add_workspace("e2e-workspace-a", "A", "e2e-admin")
    store.add_member("e2e-workspace-a", "e2e-admin", "Administrator")
    resource = store.add_resource(
        "e2e-workspace-a", "task", "Seeded", owner_human_id="e2e-admin", visibility="workspace"
    )
    with store.lock:
        store.shares["shr_seed"] = ShareRecord(
            id="shr_seed",
            workspace_id="e2e-workspace-a",
            resource_id=resource.id,
            kind="task",
            visibility="workspace",
            shared_with=(),
            reason="seed",
            shared_by="e2e-admin",
            created_at=now_iso(),
        )
    assert store.verify_human("e2e-admin", "e2e-admin-secret")
    assert store.shares["shr_seed"].resource_id == resource.id


def test_store_for_uses_env_db_and_survives_new_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "env-workspaces.db"
    monkeypatch.setenv("AGENCY_WORKSPACES_DB", str(db))

    app_one = FastAPI()
    store_one = store_for(SimpleNamespace(app=app_one))  # type: ignore[arg-type]
    store_one.add_human("alice", "alice-secret-value", "Alice")
    store_one.close()

    app_two = FastAPI()
    store_two = store_for(SimpleNamespace(app=app_two))  # type: ignore[arg-type]
    try:
        assert store_two.verify_human("alice", "alice-secret-value")
        assert set(os.environ)  # env still set; silence linters about unused import guard
    finally:
        store_two.close()


@pytest.mark.asyncio
async def test_router_member_and_share_mutations_persist_across_restart(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = WorkspaceStore(db)
    store.add_human("alice", "alice-secret-value", "Alice")
    store.add_human("bob", "bob-secret-value", "Bob")
    store.add_workspace("ws-alpha", "Alpha", "alice")
    store.add_member("ws-alpha", "alice", "Administrator")
    resource = store.add_resource(
        "ws-alpha",
        "task",
        "Shared task",
        owner_human_id="alice",
        visibility="private",
        payload={"pilot_id": "task-9"},
    )

    app = FastAPI()
    app.include_router(router)
    app.add_exception_handler(PilotError, workspaces_error_handler)
    app.state.workspaces_store = store

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        signin = await client.post(
            "/api/workspaces/session",
            json={"human_id": "alice", "secret": "alice-secret-value"},
        )
        assert signin.status_code == 200, signin.text
        added = await client.post(
            "/api/workspaces/ws-alpha/members",
            json={"human_id": "bob", "role": "Viewer"},
        )
        assert added.status_code == 201, added.text
        shared = await client.post(
            "/api/workspaces/ws-alpha/shares",
            json={
                "resource": {"kind": "task", "id": resource.id},
                "visibility": "members",
                "shared_with": ["bob"],
                "reason": "route share",
            },
        )
        assert shared.status_code == 201, shared.text
        assert client.cookies.get(COOKIE_NAME)

    store.close()
    reopened = WorkspaceStore(db)
    try:
        assert reopened.workspaces["ws-alpha"].members["bob"] == "Viewer"
        assert reopened.resources[resource.id].visibility == "members"
        assert reopened.resources[resource.id].shared_with == frozenset({"bob"})
        assert any(s.reason == "route share" for s in reopened.shares.values())
    finally:
        reopened.close()


def _seeded_single_workspace(path: Path) -> WorkspaceStore:
    store = WorkspaceStore(path)
    store.add_human("alice", "alice-secret-value", "Alice")
    store.add_human("bob", "bob-secret-value", "Bob")
    store.add_workspace("ws-alpha", "Alpha", "alice")
    store.add_member("ws-alpha", "alice", "Administrator")
    store.add_member("ws-alpha", "bob", "Viewer")
    return store


def test_add_resource_crash_leaves_no_partial_disk_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash between the resource row and the sequence bump must roll both
    back, leave memory untouched, and never burn a sequence number."""
    db = tmp_path / "workspaces.db"
    store = _seeded_single_workspace(db)
    try:
        seq_before = store._resource_seq
        ids_before = set(store.resources)

        def crash(*args, **kwargs):
            raise RuntimeError("crash between resource and sequence writes")

        monkeypatch.setattr(store, "_persist_meta", crash)
        with pytest.raises(RuntimeError):
            store.add_resource("ws-alpha", "task", "Doomed", owner_human_id="alice")

        # Memory was not mutated and the sequence was not consumed.
        assert store._resource_seq == seq_before
        assert set(store.resources) == ids_before
        # Disk has neither the resource row nor the bumped sequence.
        with closing(connect_sqlite(db)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM workspace_resources").fetchone()[0] == 0
            row = conn.execute(
                "SELECT value FROM workspace_meta WHERE key='resource_seq'"
            ).fetchone()
        assert int(row["value"]) == seq_before
    finally:
        store.close()

    reopened = WorkspaceStore(db)
    try:
        assert reopened.resources == {}
        created = reopened.add_resource("ws-alpha", "task", "Fine", owner_human_id="alice")
        assert created.seq == 1
        with closing(connect_sqlite(db)) as conn:
            disk = {row["id"] for row in conn.execute("SELECT id FROM workspace_resources")}
        assert disk == set(reopened.resources)
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_create_share_crash_leaves_no_partial_disk_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash after the resource and sequence writes but before the share row
    must roll all three back and leave memory identical to disk."""
    db = tmp_path / "workspaces.db"
    store = _seeded_single_workspace(db)
    resource = store.add_resource(
        "ws-alpha", "task", "Shared task", owner_human_id="alice", payload={"pilot_id": "task-9"}
    )

    app = FastAPI()
    app.include_router(router)
    app.add_exception_handler(PilotError, workspaces_error_handler)
    app.state.workspaces_store = store

    def crash(*args, **kwargs):
        raise RuntimeError("crash between resource/meta and share writes")

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            signin = await client.post(
                "/api/workspaces/session",
                json={"human_id": "alice", "secret": "alice-secret-value"},
            )
            assert signin.status_code == 200, signin.text
            monkeypatch.setattr(store, "_persist_share", crash)
            with pytest.raises(RuntimeError):
                await client.post(
                    "/api/workspaces/ws-alpha/shares",
                    json={
                        "resource": {"kind": "task", "id": resource.id},
                        "visibility": "members",
                        "shared_with": ["bob"],
                        "reason": "doomed share",
                    },
                )

        live = store.resources[resource.id]
        assert live.visibility == "private"
        assert live.shared_with == frozenset()
        assert store.shares == {}
        with closing(connect_sqlite(db)) as conn:
            disk = conn.execute(
                "SELECT visibility, shared_with_json FROM workspace_resources WHERE id=?",
                (resource.id,),
            ).fetchone()
            shares = conn.execute("SELECT COUNT(*) FROM workspace_shares").fetchone()[0]
            seq = conn.execute("SELECT value FROM workspace_meta WHERE key='share_seq'").fetchone()
        assert disk["visibility"] == "private"
        assert disk["shared_with_json"] == "[]"
        assert shares == 0
        assert int(seq["value"]) == 0
    finally:
        store.close()

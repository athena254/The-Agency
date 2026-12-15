"""Durable ChannelBindingStore: bindings survive restart over one SQLite file."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from agency.prototype.channels_api import (
    ChannelBindingStore,
    _open_cursor,
    _seal_cursor,
    store_for,
)


def test_bindings_and_identities_survive_restart(tmp_path: Path) -> None:
    db = tmp_path / "channel_bindings.db"
    store = ChannelBindingStore(db)
    browser = store.register_channel(
        "browser", "browser-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
    )
    telegram = store.register_channel(
        "telegram", "telegram-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
    )
    origin = store.bind_thread(
        browser.channel_id,
        shared_thread_id="shared-1",
        thread_id="thread-1",
        visibility="workspace",
        participant_names=("Alice",),
    )
    store.bind_thread(
        telegram.channel_id,
        shared_thread_id="shared-1",
        thread_id="thread-1",
        visibility="workspace",
        participant_names=("Alice",),
    )
    assert origin.origin is True
    cursor = _seal_cursor(store, "owner-a", "alice", "shared-1")
    store.close()

    reopened = ChannelBindingStore(db)
    try:
        resolved = reopened.resolve_channel("browser", "browser-acct-1")
        assert resolved is not None and resolved.channel_id == browser.channel_id
        assert resolved.owner_id == "owner-a" and resolved.workspace_id == "ws-alpha"

        live = reopened.live("shared-1")
        assert live is not None and live.thread_id == "thread-1" and live.origin is True
        assert reopened.channels_of("shared-1") == ["browser", "telegram"]
        assert [b.shared_thread_id for b in reopened.owner_bindings("owner-a")] == ["shared-1"]
        state = reopened.state()
        assert state["available"] is True
        assert state["channels"]["browser"]["available"] is True

        # Cursor secret persisted: pre-restart cursor still opens.
        assert _open_cursor(reopened, "owner-a", "alice", cursor) == "shared-1"

        # Re-registering the same verified account is idempotent, not a fork.
        again = reopened.register_channel(
            "browser", "browser-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
        )
        assert again.channel_id == browser.channel_id
    finally:
        reopened.close()


def test_revoked_channel_cascade_survives_restart(tmp_path: Path) -> None:
    db = tmp_path / "channel_bindings.db"
    store = ChannelBindingStore(db)
    browser = store.register_channel(
        "browser", "browser-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
    )
    store.bind_thread(
        browser.channel_id,
        shared_thread_id="shared-1",
        thread_id="thread-1",
        visibility="private",
    )
    assert store.revoke_channel(browser.channel_id) is True
    assert store.live("shared-1") is None
    store.close()

    reopened = ChannelBindingStore(db)
    try:
        # Revoked binding exposes no transcript/live binding after restart.
        assert reopened.live("shared-1") is None
        assert reopened.resolve_channel("browser", "browser-acct-1") is None
        assert reopened.owner_bindings("owner-a") == []
        assert reopened.state()["available"] is False
        # A revoked fingerprint cannot be silently re-registered to another owner.
        from agency.admission.models import PilotError

        with pytest.raises(PilotError):
            reopened.register_channel(
                "browser", "browser-acct-1", owner_id="owner-b", workspace_id="ws-alpha"
            )
        assert reopened.revoke_channel(browser.channel_id) is False
    finally:
        reopened.close()


def test_revoked_thread_survives_restart(tmp_path: Path) -> None:
    db = tmp_path / "channel_bindings.db"
    store = ChannelBindingStore(db)
    browser = store.register_channel(
        "browser", "browser-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
    )
    store.bind_thread(
        browser.channel_id,
        shared_thread_id="shared-1",
        thread_id="thread-1",
        visibility="private",
    )
    assert store.revoke_thread("shared-1") is True
    store.close()

    reopened = ChannelBindingStore(db)
    try:
        assert reopened.live("shared-1") is None
        # Identity itself remains resolvable; only the thread binding died.
        assert reopened.resolve_channel("browser", "browser-acct-1") is not None
    finally:
        reopened.close()


def test_default_constructor_stays_in_memory() -> None:
    store = ChannelBindingStore()
    identity = store.register_channel(
        "browser", "browser-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
    )
    assert store.resolve_channel("browser", "browser-acct-1") == identity


def test_store_for_uses_env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "env-channels.db"
    monkeypatch.setenv("AGENCY_CHANNEL_BINDINGS_DB", str(db))
    app_one = FastAPI()
    store_one = store_for(SimpleNamespace(app=app_one))  # type: ignore[arg-type]
    store_one.register_channel(
        "browser", "browser-acct-1", owner_id="owner-a", workspace_id="ws-alpha"
    )
    store_one.close()

    app_two = FastAPI()
    store_two = store_for(SimpleNamespace(app=app_two))  # type: ignore[arg-type]
    try:
        assert store_two.resolve_channel("browser", "browser-acct-1") is not None
    finally:
        store_two.close()

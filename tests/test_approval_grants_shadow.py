"""R-6 approval grants: scoped expiring grant store + shadow logging.

Default OFF (``AGENCY_APPROVAL_GRANTS_SHADOW=1`` enables shadow): the store
records named-human, scoped (repo/action/env/artifact), expiring,
max-uses grants with revocation; would-grant decisions are LOGGED at
ship/deploy boundaries while behavior is unchanged — a named human is still
required per action. No enforcement flip.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from agency.forge.approval_grants import (
    ApprovalGrantError,
    ApprovalGrantStore,
    log_would_grant_shadow,
)
from agency.forge.ship import ship_branch

SHADOW_ENV = "AGENCY_APPROVAL_GRANTS_SHADOW"
DB_ENV = "AGENCY_APPROVAL_GRANTS_DB"


def _expires(days: int = 30) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


def _store(tmp_path: Path) -> ApprovalGrantStore:
    return ApprovalGrantStore(db_path=tmp_path / "grants.db")


def _grant(store: ApprovalGrantStore, **overrides: object):  # type: ignore[no-untyped-def]
    kwargs: dict[str, object] = {
        "approver": "danny-owner",
        "repo": "agency",
        "action_class": "ship",
        "env": "local",
        "expires_at": _expires(),
    }
    kwargs.update(overrides)
    return store.create_grant(**kwargs)  # type: ignore[arg-type]


def test_store_crud_roundtrip(tmp_path: Path) -> None:
    store = _store(tmp_path)
    grant = _grant(store, artifact_sha="abc123", max_uses=3)
    fetched = store.get(grant.grant_id)
    assert fetched is not None
    assert fetched.approver == "danny-owner"
    assert fetched.repo == "agency"
    assert fetched.action_class == "ship"
    assert fetched.env == "local"
    assert fetched.artifact_sha == "abc123"
    assert fetched.max_uses == 3
    assert fetched.uses == 0
    assert fetched.revoked_at is None
    assert [g.grant_id for g in store.list_grants()] == [grant.grant_id]
    assert store.get("missing-grant") is None
    store.close()

    reopened = ApprovalGrantStore(db_path=tmp_path / "grants.db")
    assert reopened.get(grant.grant_id) == fetched
    reopened.close()


@pytest.mark.parametrize("approver", ["", "  ", "bot", "agent", "system"])
def test_create_requires_named_human_approver(tmp_path: Path, approver: str) -> None:
    store = _store(tmp_path)
    with pytest.raises(ApprovalGrantError):
        _grant(store, approver=approver)
    store.close()


def test_would_grant_scoping(tmp_path: Path) -> None:
    store = _store(tmp_path)
    grant = _grant(store, artifact_sha="abc123")
    assert (
        store.would_grant(repo="agency", action_class="ship", env="local", artifact_sha="abc123")
        == grant
    )
    assert (
        store.would_grant(repo="agency", action_class="ship", env="local", artifact_sha="other")
        is None
    )
    assert store.would_grant(repo="other", action_class="ship", env="local") is None
    assert store.would_grant(repo="agency", action_class="deploy", env="local") is None
    assert store.would_grant(repo="agency", action_class="ship", env="prod") is None
    any_sha = _grant(store, artifact_sha="")
    assert (
        store.would_grant(repo="agency", action_class="ship", env="local", artifact_sha="anything")
        == any_sha
        or store.would_grant(
            repo="agency", action_class="ship", env="local", artifact_sha="anything"
        )
        is not None
    )
    store.close()


def test_expiry_and_max_uses(tmp_path: Path) -> None:
    store = _store(tmp_path)
    expired = _grant(store, expires_at=datetime.now(UTC) - timedelta(days=1))
    assert store.would_grant(repo="agency", action_class="ship", env="local") is None

    limited = _grant(store, max_uses=1)
    assert store.would_grant(repo="agency", action_class="ship", env="local") == limited
    used = store.record_use(limited.grant_id)
    assert used is not None and used.uses == 1
    assert store.would_grant(repo="agency", action_class="ship", env="local") is None
    assert expired.grant_id != limited.grant_id
    store.close()


def test_revoke_is_sticky_and_idempotent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    grant = _grant(store)
    revoked = store.revoke(grant.grant_id)
    assert revoked is not None
    assert revoked.revoked_at
    assert store.would_grant(repo="agency", action_class="ship", env="local") is None
    again = store.revoke(grant.grant_id)
    assert again is not None
    assert again.revoked_at == revoked.revoked_at
    assert store.revoke("missing-grant") is None
    store.close()


def test_shadow_helper_off_is_silent_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SHADOW_ENV, raising=False)
    db_path = tmp_path / "should-not-exist.db"
    monkeypatch.setenv(DB_ENV, str(db_path))
    with capture_logs() as logs:
        result = log_would_grant_shadow(repo="agency", action_class="ship", env="local")
    assert result is None
    assert not db_path.exists()
    assert [e for e in logs if e.get("event") == "forge.approval_grant_shadow"] == []


def test_shadow_helper_on_logs_would_grant_and_would_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SHADOW_ENV, "1")
    store = _store(tmp_path)
    grant = _grant(store)
    with capture_logs() as logs:
        granted = log_would_grant_shadow(
            store=store, repo="agency", action_class="ship", env="local"
        )
        denied = log_would_grant_shadow(
            store=store, repo="agency", action_class="deploy", env="local"
        )
    assert granted == grant
    assert denied is None
    events = [e for e in logs if e.get("event") == "forge.approval_grant_shadow"]
    assert [e["decision"] for e in events] == ["would_grant", "would_deny"]
    assert events[0]["grant_id"] == grant.grant_id
    assert events[0]["action_class"] == "ship"
    store.close()


def _seed_ship_grant(db_path: Path, repo: str) -> None:
    store = ApprovalGrantStore(db_path=db_path)
    store.create_grant(
        approver="danny-owner",
        repo=repo,
        action_class="ship",
        env=os.environ.get("AGENCY_ENV", "local") or "local",
        expires_at=_expires(),
    )
    store.close()


def test_ship_boundary_shadow_logs_and_still_requires_human(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "grants.db"
    monkeypatch.setenv(SHADOW_ENV, "1")
    monkeypatch.setenv(DB_ENV, str(db_path))
    _seed_ship_grant(db_path, str(tmp_path))

    with capture_logs() as logs:
        report = ship_branch(tmp_path, "main", pipeline_gate="FAIL", smoke_gate="FAIL")
    assert report.gate == "FAIL"
    assert not report.merged
    assert "human_approval_required" in report.blocked_reasons
    events = [e for e in logs if e.get("event") == "forge.approval_grant_shadow"]
    assert events
    assert events[0]["decision"] == "would_grant"
    assert events[0]["action_class"] == "ship"


def test_ship_boundary_shadow_off_no_log_no_behavior_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "grants.db"
    monkeypatch.delenv(SHADOW_ENV, raising=False)
    monkeypatch.setenv(DB_ENV, str(db_path))
    _seed_ship_grant(db_path, str(tmp_path))

    with capture_logs() as logs:
        report = ship_branch(tmp_path, "main", pipeline_gate="FAIL", smoke_gate="FAIL")
    assert report.gate == "FAIL"
    assert "human_approval_required" in report.blocked_reasons
    assert [e for e in logs if e.get("event") == "forge.approval_grant_shadow"] == []

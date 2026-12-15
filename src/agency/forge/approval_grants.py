"""Scoped, expiring human approval grants (R-6, shadow-first).

A grant is a named human's pre-approval for a bounded scope: repo +
action_class + env (+ optional artifact sha), an expiry, and an optional
max-uses budget. Revocation is immediate and sticky. This module NEVER
authorizes anything by itself: with ``AGENCY_APPROVAL_GRANTS_SHADOW=1`` the
would-grant decision is only LOGGED at ship/deploy boundaries while the
existing named-human-per-action requirements stay fully in force. There is
no enforcement flip here — shadow duration and grant classes are owner-set
(gaps.md Wave 6). Default is OFF: no log, no behavior change.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.forge.ci_feedback import is_valid_approver

logger = structlog.get_logger(__name__)

APPROVAL_GRANTS_SHADOW_ENV = "AGENCY_APPROVAL_GRANTS_SHADOW"
APPROVAL_GRANTS_DB_ENV = "AGENCY_APPROVAL_GRANTS_DB"
DEFAULT_APPROVAL_GRANTS_DB = "data/approval_grants.db"

MAX_SCOPE_CHARS = 200
MAX_APPROVER_CHARS = 120

_SCHEMA = """
CREATE TABLE IF NOT EXISTS approval_grants (
    grant_id     TEXT PRIMARY KEY,
    approver     TEXT NOT NULL,
    repo         TEXT NOT NULL,
    action_class TEXT NOT NULL,
    env          TEXT NOT NULL,
    artifact_sha TEXT NOT NULL DEFAULT '',
    expires_at   TEXT NOT NULL,
    max_uses     INTEGER,
    uses         INTEGER NOT NULL DEFAULT 0,
    revoked_at   TEXT,
    created_at   TEXT NOT NULL
);
"""


class ApprovalGrantError(ValueError):
    """Raised when a grant cannot be created (invalid approver/scope/expiry)."""


class ApprovalGrant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    grant_id: str
    approver: str
    repo: str
    action_class: str
    env: str
    artifact_sha: str = ""
    expires_at: str
    max_uses: int | None = None
    uses: int = Field(default=0, ge=0)
    revoked_at: str | None = None
    created_at: str = ""


def approval_grants_shadow_enabled() -> bool:
    """True only when the owner explicitly enabled R-6 shadow logging."""
    return os.environ.get(APPROVAL_GRANTS_SHADOW_ENV, "").strip() == "1"


def _parse_expiry(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError as exc:
            raise ApprovalGrantError("expires_at must be an ISO-8601 datetime") from exc
    else:
        raise ApprovalGrantError("expires_at is required")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _bounded_scope(value: str, field: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or len(cleaned) > MAX_SCOPE_CHARS:
        raise ApprovalGrantError(f"{field} must be non-blank and bounded")
    return cleaned


class ApprovalGrantStore:
    """SQLite-backed approval grant store (PromotionLedger discipline).

    Grants are created only for a named human approver; validation fails
    closed. Revoked/expired/exhausted grants never would-grant.
    """

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._conn = open_store(db_path, _SCHEMA)

    def create_grant(
        self,
        *,
        approver: str,
        repo: str,
        action_class: str,
        env: str,
        expires_at: datetime | str,
        artifact_sha: str = "",
        max_uses: int | None = None,
    ) -> ApprovalGrant:
        approver_clean = str(approver or "").strip()
        if not is_valid_approver(approver_clean) or len(approver_clean) > MAX_APPROVER_CHARS:
            raise ApprovalGrantError("a named human approver is required")
        if max_uses is not None and (
            not isinstance(max_uses, int) or isinstance(max_uses, bool) or max_uses < 1
        ):
            raise ApprovalGrantError("max_uses must be a positive integer or None")
        grant = ApprovalGrant(
            grant_id=uuid4().hex,
            approver=approver_clean,
            repo=_bounded_scope(repo, "repo"),
            action_class=_bounded_scope(action_class, "action_class"),
            env=_bounded_scope(env, "env"),
            artifact_sha=str(artifact_sha or "").strip()[:MAX_SCOPE_CHARS],
            expires_at=_parse_expiry(expires_at).isoformat(),
            max_uses=max_uses,
            uses=0,
            revoked_at=None,
            created_at=datetime.now(UTC).isoformat(),
        )
        self._conn.execute(
            "INSERT INTO approval_grants (grant_id, approver, repo, action_class, env, "
            "artifact_sha, expires_at, max_uses, uses, revoked_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                grant.grant_id,
                grant.approver,
                grant.repo,
                grant.action_class,
                grant.env,
                grant.artifact_sha,
                grant.expires_at,
                grant.max_uses,
                grant.uses,
                grant.revoked_at,
                grant.created_at,
            ),
        )
        self._conn.commit()
        return grant

    @staticmethod
    def _row_to_grant(row: sqlite3.Row | tuple[Any, ...]) -> ApprovalGrant:
        return ApprovalGrant(
            grant_id=row[0],
            approver=row[1],
            repo=row[2],
            action_class=row[3],
            env=row[4],
            artifact_sha=row[5] or "",
            expires_at=row[6],
            max_uses=row[7],
            uses=row[8],
            revoked_at=row[9],
            created_at=row[10] or "",
        )

    _COLUMNS = (
        "grant_id, approver, repo, action_class, env, artifact_sha, expires_at, "
        "max_uses, uses, revoked_at, created_at"
    )

    def get(self, grant_id: str) -> ApprovalGrant | None:
        row = self._conn.execute(
            f"SELECT {self._COLUMNS} FROM approval_grants WHERE grant_id = ?",
            (str(grant_id),),
        ).fetchone()
        return self._row_to_grant(row) if row is not None else None

    def list_grants(self) -> tuple[ApprovalGrant, ...]:
        rows = self._conn.execute(
            f"SELECT {self._COLUMNS} FROM approval_grants ORDER BY created_at, grant_id"
        ).fetchall()
        return tuple(self._row_to_grant(row) for row in rows)

    def revoke(self, grant_id: str, *, at: datetime | None = None) -> ApprovalGrant | None:
        """Revoke a grant (sticky, idempotent). ``None`` when unknown."""
        existing = self.get(grant_id)
        if existing is None:
            return None
        if existing.revoked_at is not None:
            return existing
        revoked_at = (at or datetime.now(UTC)).isoformat()
        self._conn.execute(
            "UPDATE approval_grants SET revoked_at = ? WHERE grant_id = ?",
            (revoked_at, existing.grant_id),
        )
        self._conn.commit()
        return self.get(existing.grant_id)

    def record_use(self, grant_id: str) -> ApprovalGrant | None:
        """Increment uses (accounting only; shadow would-grant never does)."""
        existing = self.get(grant_id)
        if existing is None:
            return None
        self._conn.execute(
            "UPDATE approval_grants SET uses = uses + 1 WHERE grant_id = ?",
            (existing.grant_id,),
        )
        self._conn.commit()
        return self.get(existing.grant_id)

    @staticmethod
    def _is_usable(grant: ApprovalGrant, now: datetime) -> bool:
        if grant.revoked_at is not None:
            return False
        try:
            expires = datetime.fromisoformat(grant.expires_at)
        except ValueError:
            return False
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if expires <= now:
            return False
        return grant.max_uses is None or grant.uses < grant.max_uses

    def would_grant(
        self,
        *,
        repo: str,
        action_class: str,
        env: str,
        artifact_sha: str = "",
        now: datetime | None = None,
    ) -> ApprovalGrant | None:
        """First usable grant matching the scope, or ``None``. Pure read."""
        moment = now or datetime.now(UTC)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        for grant in self.list_grants():
            if grant.repo != repo or grant.action_class != action_class or grant.env != env:
                continue
            if grant.artifact_sha and grant.artifact_sha != artifact_sha:
                continue
            if self._is_usable(grant, moment):
                return grant
        return None

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def log_would_grant_shadow(
    *,
    repo: str,
    action_class: str,
    env: str,
    artifact_sha: str = "",
    store: ApprovalGrantStore | None = None,
    now: datetime | None = None,
) -> ApprovalGrant | None:
    """Log the would-grant decision at a boundary; behavior never changes.

    Default OFF: returns ``None`` without touching any store. When on, opens
    the env-configured store (unless one is injected) and logs
    ``forge.approval_grant_shadow`` with decision ``would_grant`` /
    ``would_deny``. The caller still requires its named-human approval.
    """
    if not approval_grants_shadow_enabled():
        return None
    owned = store is None
    active = store
    if active is None:
        db_path = os.environ.get(APPROVAL_GRANTS_DB_ENV, "").strip() or DEFAULT_APPROVAL_GRANTS_DB
        active = ApprovalGrantStore(db_path=db_path)
    try:
        grant = active.would_grant(
            repo=repo, action_class=action_class, env=env, artifact_sha=artifact_sha, now=now
        )
    finally:
        if owned:
            active.close()
    logger.info(
        "forge.approval_grant_shadow",
        decision="would_grant" if grant is not None else "would_deny",
        grant_id=grant.grant_id if grant is not None else None,
        repo=repo,
        action_class=action_class,
        env=env,
        artifact_sha=artifact_sha or None,
    )
    return grant


__all__ = [
    "APPROVAL_GRANTS_DB_ENV",
    "APPROVAL_GRANTS_SHADOW_ENV",
    "ApprovalGrant",
    "ApprovalGrantError",
    "ApprovalGrantStore",
    "approval_grants_shadow_enabled",
    "log_would_grant_shadow",
]

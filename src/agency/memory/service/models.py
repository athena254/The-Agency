"""Value types, scope resolution and typed errors for the Agency memory service.

Everything in this module is server-side. A :class:`MemoryPrincipal` is built by
the authenticated admission boundary and is never derived from request arguments;
:class:`MemoryScope` turns it into SQL-level visibility predicates that every
read, count, citation and export must pass through.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
SAFE_COMPONENT = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
TICKET_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]{1,15}-\d{1,6}\b")
SHA_RE = re.compile(r"\b[0-9a-fA-F]{40}\b|\b[0-9a-fA-F]{64}\b")
JOB_RE = re.compile(r"\b(job_[A-Za-z0-9][A-Za-z0-9_-]{0,127})\b")

KINDS = frozenset({"decision", "fact", "preference", "constraint", "checkpoint", "document"})
VISIBILITIES = frozenset({"private", "thread", "project", "workspace"})
LIFECYCLES = frozenset({"proposed", "active", "superseded", "withdrawn"})

_READ_ROLES = frozenset(
    {
        "owner",
        "admin",
        "administrator",
        "member",
        "operator",
        "viewer",
        "agent",
        "service",
        "connector",
        "human",
    }
)
_WRITE_ROLES = frozenset(
    {"owner", "admin", "administrator", "member", "operator", "agent", "service", "connector"}
)


class MemoryError(Exception):
    """Base class for memory service errors."""


class MemoryDeniedError(MemoryError):
    """The scoped missing-resource response for an unauthorized lookup."""


class MemoryValidationError(MemoryError):
    """Untrusted input failed size, encoding or closed-schema validation."""


class MemoryConflictError(MemoryError):
    """Version or idempotency conflict.

    ``record`` carries the *fresh* current revision when one exists, so callers
    can render a compare view without a second authorized lookup.
    """

    def __init__(self, reason: str, record: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.record = record


def safe_component(value: str) -> str:
    """Encode an arbitrary safe ID into a fixed, cross-platform path alphabet."""

    if SAFE_COMPONENT.fullmatch(value):
        return value
    return "h_" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def normalize_identifier(value: str, source_type: str) -> str:
    """Normalize an exact identifier knowing its source type.

    Paths keep their case; checksums and ticket IDs are compared
    case-insensitively.
    """

    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise MemoryValidationError("invalid_identifier")
    text = value.strip()
    if source_type in {"sha", "checksum", "digest"}:
        return text.lower()
    if source_type in {"ticket", "checkpoint"}:
        return text.upper()
    return text


def extract_identifiers(query: str, *, document: bool = False) -> list[tuple[str, str]]:
    """Pull candidate exact identifiers out of a search query (text only)."""

    if not isinstance(query, str) or (not document and len(query) > 2000):
        raise MemoryValidationError("invalid_query")
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for match in (*TICKET_RE.findall(query), *SHA_RE.findall(query), *JOB_RE.findall(query)):
        source_type = (
            "ticket" if "-" in match else ("checkpoint" if match.startswith("job_") else "sha")
        )
        pair = (source_type, normalize_identifier(match, source_type))
        if pair not in seen:
            seen.add(pair)
            found.append(pair)
    return found


def canonical_hash(title: str, body_md: str) -> str:
    """Content hash of a revision, independent of line endings."""

    canonical = f"{title}\n{body_md}".replace("\r\n", "\n").encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class MemoryPrincipal:
    """Trusted identity supplied by the authenticated server boundary.

    ``roles`` is the live authorization state: an empty set means the identity
    has been revoked and every scoped read must return no content.
    """

    principal_id: str
    principal_kind: str
    workspace_id: str
    thread_id: str | None = None
    project_id: str | None = None
    run_id: str | None = None
    roles: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        for name in ("principal_id", "principal_kind", "workspace_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or SAFE_ID.fullmatch(value) is None:
                raise MemoryValidationError(f"invalid_{name}")
        for name in ("thread_id", "project_id", "run_id"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or SAFE_ID.fullmatch(value) is None
            ):
                raise MemoryValidationError(f"invalid_{name}")
        if not isinstance(self.roles, frozenset) or any(
            not isinstance(role, str) or not role or len(role) > 64 for role in self.roles
        ):
            raise MemoryValidationError("invalid_roles")


@dataclass(frozen=True)
class MemoryScope:
    """Server-owned visibility policy for one principal."""

    principal_id: str
    principal_kind: str
    workspace_id: str
    thread_id: str | None
    project_id: str | None
    run_id: str | None
    roles: frozenset[str]

    @classmethod
    def from_principal(cls, principal: MemoryPrincipal) -> MemoryScope:
        return cls(
            principal_id=principal.principal_id,
            principal_kind=principal.principal_kind,
            workspace_id=principal.workspace_id,
            thread_id=principal.thread_id,
            project_id=principal.project_id,
            run_id=principal.run_id,
            roles=principal.roles,
        )

    @property
    def can_read(self) -> bool:
        return bool(self.roles & _READ_ROLES)

    @property
    def can_write(self) -> bool:
        return bool(self.roles & _WRITE_ROLES)

    def authorize(self, *, write: bool = False) -> None:
        """Equivalent of ``require_resource`` at the memory-service boundary."""

        if not self.can_read or (write and not self.can_write):
            raise MemoryDeniedError("resource_not_found")
        if SAFE_ID.fullmatch(self.workspace_id) is None:
            raise MemoryDeniedError("resource_not_found")

    def may(self, record: dict[str, Any]) -> bool:
        """Re-check one record against live scope, including ownership."""

        if record.get("workspace_id") != self.workspace_id:
            return False
        if not self.can_read:
            return False
        visibility = record.get("visibility")
        if visibility == "private":
            return record.get("owner_id") == self.principal_id
        if visibility == "workspace":
            return True
        if visibility == "thread":
            return self.thread_id is not None and record.get("thread_id") == self.thread_id
        if visibility == "project":
            return self.project_id is not None and record.get("project_id") == self.project_id
        return False

    def sql(self, alias: str = "r") -> tuple[str, list[Any]]:
        """SQL fragment applied *before* any candidate is selected or ranked."""

        if not self.can_read:
            return "1 = 0", []
        clauses = [
            f"{alias}.workspace_id = ?",
            f"{alias}.lifecycle IN ('active', 'proposed')",
            f"NOT EXISTS (SELECT 1 FROM memory_tombstone t WHERE t.record_id = {alias}.id)",
        ]
        params: list[Any] = [self.workspace_id]
        visibility = [
            f"({alias}.visibility = 'private' AND {alias}.owner_id = ?)",
            f"({alias}.visibility = 'workspace')",
        ]
        vparams: list[Any] = [self.principal_id]
        if self.thread_id is not None:
            visibility.append(f"({alias}.visibility = 'thread' AND {alias}.thread_id = ?)")
            vparams.append(self.thread_id)
        if self.project_id is not None:
            visibility.append(f"({alias}.visibility = 'project' AND {alias}.project_id = ?)")
            vparams.append(self.project_id)
        clauses.append("(" + " OR ".join(visibility) + ")")
        params.extend(vparams)
        return " AND ".join(clauses), params


__all__ = [
    "KINDS",
    "LIFECYCLES",
    "VISIBILITIES",
    "MemoryConflictError",
    "MemoryDeniedError",
    "MemoryError",
    "MemoryPrincipal",
    "MemoryScope",
    "MemoryValidationError",
    "canonical_hash",
    "extract_identifiers",
    "normalize_identifier",
    "safe_component",
]

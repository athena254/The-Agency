"""Capability bundles (C-1): versioned, governed sets of pinned members.

A bundle is an immutable ``(bundle_id, version)`` record whose definition is
``{"refs": [{"type", "id", "version", "digest"}, ...]}`` — cross-store member
references pinned by ``(type, id, version)`` plus a digest snapshot taken at
registration. Member stores are never mutated by bundle operations.

Lifecycle is forward-only and single-step, cloned from the skill/prompt
registries: ``DRAFT -> TESTING -> APPROVED -> PUBLISHED -> DEPRECATED ->
RETIRED``. Approval requires an approver distinct from the creator.
Publication is fail-closed like :class:`AttestationStore`: it requires a
configured authorizer accepting the publishing actor for
``capability.publish``, and it revalidates every member (still ``PUBLISHED``
for skills/prompts, still registered for workflows — the workflow registry is
immutable, so registration *is* publication in v1) with a matching digest
before the publish transaction points ``capability_bundle_active`` at the new
version. Rollback repoints the active row at a prior ``PUBLISHED`` version
only after the same revalidation; retire deletes the active row. Members are
never transitioned by bundle operations.

Blueprint pinning of bundles is explicitly v2 — out of scope here.

The store is SQLite-backed; callers pass the db path (the API composition
would use ``AGENCY_CAPABILITY_BUNDLES_DB`` / ``data/capability_bundles.db``,
following the other store env patterns in ``agency.api.server``).
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from agency.capability.adapters import (
    PromptCapabilityAdapter,
    SkillCapabilityAdapter,
    WorkflowCapabilityAdapter,
)
from agency.capability.contract import canonical_sha256

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_EVIDENCE_STATUSES = frozenset({"APPROVED", "PUBLISHED"})
_MEMBER_TYPES = frozenset({"skill", "prompt", "workflow"})

PUBLISH_PERMISSION = "capability.publish"


class BundleStatus(str, Enum):
    """Lifecycle states for one versioned capability bundle."""

    DRAFT = "DRAFT"
    TESTING = "TESTING"
    APPROVED = "APPROVED"
    PUBLISHED = "PUBLISHED"
    DEPRECATED = "DEPRECATED"
    RETIRED = "RETIRED"


_ALLOWED_TRANSITIONS: dict[BundleStatus, frozenset[BundleStatus]] = {
    BundleStatus.DRAFT: frozenset({BundleStatus.TESTING}),
    BundleStatus.TESTING: frozenset({BundleStatus.APPROVED}),
    BundleStatus.APPROVED: frozenset({BundleStatus.PUBLISHED}),
    BundleStatus.PUBLISHED: frozenset({BundleStatus.DEPRECATED}),
    BundleStatus.DEPRECATED: frozenset({BundleStatus.RETIRED}),
    BundleStatus.RETIRED: frozenset(),
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_id(value: Any, kind: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{kind} must be a nonblank string.")
    text = value.strip()
    if len(text) > 128:
        raise ValueError(f"{kind} exceeds 128 chars.")
    if _ID_RE.match(text) is None:
        raise ValueError(f"invalid {kind}: {text!r}.")
    return text


def _check_version(value: Any) -> str:
    if not isinstance(value, str) or _VERSION_RE.match(value) is None:
        raise ValueError(f"invalid version: {value!r}.")
    return value


def _check_digest(value: Any) -> str:
    if not isinstance(value, str) or _DIGEST_RE.match(value) is None:
        raise ValueError(f"invalid member digest: {value!r}.")
    return value


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status))


@dataclass(frozen=True)
class BundleMemberRef:
    """One pinned bundle member: ``(type, id, version)`` plus digest snapshot."""

    type: str
    id: str
    version: str
    digest: str

    @property
    def capability_type(self) -> str:
        return self.type

    @property
    def capability_id(self) -> str:
        return self.id

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "id": self.id, "version": self.version, "digest": self.digest}


# Short alias matching the member-ref terminology in the C-1 design.
MemberRef = BundleMemberRef


def _normalize_definition(definition: Any) -> dict[str, Any]:
    if not isinstance(definition, dict) or set(definition) != {"refs"}:
        raise ValueError("bundle definition must be a mapping with a single 'refs' key.")
    raw_refs = definition["refs"]
    if not isinstance(raw_refs, (list, tuple)) or not raw_refs:
        raise ValueError("bundle definition refs must be a non-empty list.")
    refs: list[BundleMemberRef] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in raw_refs:
        if not isinstance(raw, dict):
            raise TypeError(f"invalid bundle member ref: {raw!r}.")
        member_type = raw.get("type", raw.get("capability_type"))
        if member_type not in _MEMBER_TYPES:
            raise ValueError(f"unknown bundle member type: {member_type!r}.")
        ref = BundleMemberRef(
            type=str(member_type),
            id=_check_id(raw.get("id", raw.get("capability_id")), "member id"),
            version=_check_version(raw.get("version")),
            digest=_check_digest(raw.get("digest")),
        )
        key = (ref.type, ref.id, ref.version)
        if key in seen:
            raise ValueError(f"duplicate bundle member ref: {key!r}.")
        seen.add(key)
        refs.append(ref)
    refs.sort(key=lambda r: (r.type, r.id, r.version))
    return {"refs": [ref.to_dict() for ref in refs]}


@dataclass(frozen=True)
class CapabilityBundle:
    """Immutable snapshot of one versioned capability bundle."""

    bundle_id: str
    version: str
    name: str
    definition: dict[str, Any] = field(default_factory=dict)
    digest: str = ""
    status: BundleStatus = BundleStatus.DRAFT
    creator: str = ""
    approver: str | None = None
    evidence: str = ""
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "definition", copy.deepcopy(self.definition))
        if isinstance(self.status, str) and not isinstance(self.status, BundleStatus):
            object.__setattr__(self, "status", BundleStatus(self.status))

    @property
    def refs(self) -> tuple[BundleMemberRef, ...]:
        return tuple(
            BundleMemberRef(
                type=str(item["type"]),
                id=str(item["id"]),
                version=str(item["version"]),
                digest=str(item["digest"]),
            )
            for item in self.definition.get("refs", ())
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_id": self.bundle_id,
            "version": self.version,
            "name": self.name,
            "definition": copy.deepcopy(self.definition),
            "refs": [ref.to_dict() for ref in self.refs],
            "digest": self.digest,
            "status": _status_value(self.status),
            "creator": self.creator,
            "approver": self.approver,
            "evidence": self.evidence,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class CapabilityBundleRegistry:
    """SQLite-backed governed store of versioned capability bundles."""

    def __init__(
        self,
        db_path: str,
        *,
        authorizer: Callable[[str, str], bool] | None = None,
        skill_registry: Any | None = None,
        prompt_registry: Any | None = None,
        workflow_registry: Any | None = None,
        skills: Any | None = None,
        prompts: Any | None = None,
        workflows: Any | None = None,
    ) -> None:
        self._db_path = db_path
        self._authorizer = authorizer
        self._skills = skill_registry if skill_registry is not None else skills
        self._prompts = prompt_registry if prompt_registry is not None else prompts
        self._workflows = workflow_registry if workflow_registry is not None else workflows
        if db_path != ":memory:":
            parent = Path(db_path).parent
            if str(parent) and not parent.exists():
                parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS capability_bundles ("
            "bundle_id TEXT NOT NULL, version TEXT NOT NULL, name TEXT NOT NULL, "
            "definition_json TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL, "
            "creator TEXT NOT NULL, approver TEXT, evidence TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
            "PRIMARY KEY (bundle_id, version))"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS capability_bundle_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, bundle_id TEXT NOT NULL, "
            "version TEXT NOT NULL, from_status TEXT NOT NULL, "
            "to_status TEXT NOT NULL, actor TEXT NOT NULL, "
            "evidence TEXT NOT NULL, at TEXT NOT NULL)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS capability_bundle_active ("
            "bundle_id TEXT PRIMARY KEY, version TEXT NOT NULL, "
            "digest TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self._conn.commit()

    # -- plumbing ---------------------------------------------------------

    def _conn_required(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("capability bundle registry is closed.")
        return self._conn

    def close(self) -> None:
        """Close the underlying SQLite connection (idempotent)."""
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    @property
    def db_path(self) -> str:
        return self._db_path

    # -- member validation ------------------------------------------------

    def _member_digest(self, ref: BundleMemberRef) -> str:
        """Current digest of one member; raises ValueError when unverifiable."""
        try:
            if ref.type == "skill":
                if self._skills is None:
                    raise ValueError("skill member unverifiable: no skill registry configured.")
                spec = self._skills.get(ref.id, ref.version)
                if _status_value(spec.status) != "PUBLISHED":
                    raise ValueError(
                        f"bundle member {ref} is not PUBLISHED "
                        f"(found {_status_value(spec.status)})."
                    )
                return SkillCapabilityAdapter(self._skills).get(ref.id, ref.version).content_digest
            if ref.type == "prompt":
                if self._prompts is None:
                    raise ValueError("prompt member unverifiable: no prompt registry configured.")
                spec = self._prompts.get(ref.id, ref.version)
                if _status_value(spec.status) != "PUBLISHED":
                    raise ValueError(
                        f"bundle member {ref} is not PUBLISHED "
                        f"(found {_status_value(spec.status)})."
                    )
                return (
                    PromptCapabilityAdapter(self._prompts).get(ref.id, ref.version).content_digest
                )
            if ref.type == "workflow":
                if self._workflows is None:
                    raise ValueError(
                        "workflow member unverifiable: no workflow registry configured."
                    )
                # Immutable registry: existence of the exact version *is* the
                # published state in v1 (register-is-publish).
                self._workflows.get(ref.id, ref.version)
                return (
                    WorkflowCapabilityAdapter(self._workflows)
                    .get(ref.id, ref.version)
                    .content_digest
                )
        except KeyError as exc:
            raise ValueError(f"bundle member {ref} not found: {exc}") from exc
        except ValueError:
            raise
        except Exception as exc:  # fail closed on corrupt members
            raise ValueError(f"bundle member {ref} unverifiable: {exc}") from exc
        raise ValueError(f"unknown bundle member type: {ref.type!r}.")  # pragma: no cover

    def _registry_for(self, member_type: str) -> Any | None:
        return {"skill": self._skills, "prompt": self._prompts, "workflow": self._workflows}.get(
            member_type
        )

    def _validate_ref(self, ref: BundleMemberRef, *, require_published: bool) -> None:
        if self._registry_for(ref.type) is None:
            if require_published:
                raise ValueError(
                    f"bundle member {ref} unverifiable: no {ref.type} registry configured."
                )
            return
        current = self._member_digest(ref)
        if current != ref.digest:
            raise ValueError(
                f"bundle member {ref} digest mismatch: pinned {ref.digest}, current {current}."
            )

    def _revalidate_members(self, bundle: CapabilityBundle) -> None:
        for ref in bundle.refs:
            self._validate_ref(ref, require_published=True)

    # -- CRUD -------------------------------------------------------------

    def register(
        self,
        bundle_id: str,
        version: str,
        name: str,
        definition: Any,
        *,
        creator: str,
    ) -> CapabilityBundle:
        """Store a new bundle version in DRAFT; duplicates raise ValueError."""
        bid = _check_id(bundle_id, "bundle_id")
        ver = _check_version(version)
        if not _is_nonblank(name):
            raise ValueError("name must be a nonblank string.")
        if len(name.strip()) > 200:
            raise ValueError("name exceeds 200 chars.")
        if not _is_nonblank(creator):
            raise ValueError("creator must be a nonblank string.")
        normalized = _normalize_definition(definition)
        # Snapshot check: when the member registry is configured, the pinned
        # digest must match the member as it exists now and skills/prompts
        # must already be PUBLISHED (workflows: registered).
        refs = tuple(
            BundleMemberRef(
                type=str(item["type"]),
                id=str(item["id"]),
                version=str(item["version"]),
                digest=str(item["digest"]),
            )
            for item in normalized["refs"]
        )
        for ref in refs:
            if self._registry_for(ref.type) is not None:
                self._validate_ref(ref, require_published=True)
        digest = canonical_sha256(normalized)
        now = _now_iso()
        conn = self._conn_required()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO capability_bundles (bundle_id, version, name,"
                    " definition_json, digest, status, creator, approver, evidence,"
                    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        bid,
                        ver,
                        name.strip(),
                        json.dumps(normalized, sort_keys=True, ensure_ascii=False),
                        digest,
                        BundleStatus.DRAFT.value,
                        creator.strip(),
                        None,
                        "",
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO capability_bundle_events (bundle_id, version,"
                    " from_status, to_status, actor, evidence, at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (bid, ver, "", BundleStatus.DRAFT.value, creator.strip(), "", now),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"duplicate bundle version: {(bid, ver)!r}.") from exc
        return self.get(bid, ver)

    # ``create`` mirrors the factory's verb for the same operation.
    create = register

    def get(self, bundle_id: str, version: str) -> CapabilityBundle:
        """Return one bundle version; unknown raises KeyError."""
        conn = self._conn_required()
        row = conn.execute(
            "SELECT bundle_id, version, name, definition_json, digest, status,"
            " creator, approver, evidence, created_at, updated_at"
            " FROM capability_bundles WHERE bundle_id = ? AND version = ?",
            (bundle_id, version),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown bundle version: {(bundle_id, version)!r}.")
        definition = json.loads(str(row[3]))
        digest = str(row[4])
        # The digest column is the approved identity of the definition: a
        # stored definition that no longer hashes to it is tampered/corrupt
        # and must never be read back as an installed bundle.
        if canonical_sha256(definition) != digest:
            raise ValueError(
                f"bundle digest mismatch for {(bundle_id, version)!r}: "
                "stored definition is not the approved artifact."
            )
        return CapabilityBundle(
            bundle_id=str(row[0]),
            version=str(row[1]),
            name=str(row[2]),
            definition=definition,
            digest=digest,
            status=BundleStatus(str(row[5])),
            creator=str(row[6]),
            approver=row[7],
            evidence=str(row[8]),
            created_at=str(row[9]),
            updated_at=str(row[10]),
        )

    def list_versions(self, bundle_id: str) -> list[CapabilityBundle]:
        conn = self._conn_required()
        rows = conn.execute(
            "SELECT version FROM capability_bundles WHERE bundle_id = ? ORDER BY rowid",
            (bundle_id,),
        ).fetchall()
        return [self.get(bundle_id, str(row[0])) for row in rows]

    def list_events(self, bundle_id: str, version: str) -> list[dict[str, str]]:
        self.get(bundle_id, version)
        conn = self._conn_required()
        rows = conn.execute(
            "SELECT from_status, to_status, actor, evidence, at"
            " FROM capability_bundle_events WHERE bundle_id = ? AND version = ? ORDER BY id",
            (bundle_id, version),
        ).fetchall()
        return [
            {
                "from_status": str(row[0]),
                "to_status": str(row[1]),
                "actor": str(row[2]),
                "evidence": str(row[3]),
                "at": str(row[4]),
            }
            for row in rows
        ]

    def get_active(self, bundle_id: str) -> CapabilityBundle | None:
        """Return the currently active bundle version, or None when unset."""
        conn = self._conn_required()
        row = conn.execute(
            "SELECT version FROM capability_bundle_active WHERE bundle_id = ?",
            (bundle_id,),
        ).fetchone()
        if row is None:
            return None
        return self.get(bundle_id, str(row[0]))

    def active_pointer(self, bundle_id: str) -> tuple[str, str] | None:
        """Return ``(version, digest)`` of the active pointer, or None."""
        conn = self._conn_required()
        row = conn.execute(
            "SELECT version, digest FROM capability_bundle_active WHERE bundle_id = ?",
            (bundle_id,),
        ).fetchone()
        if row is None:
            return None
        return (str(row[0]), str(row[1]))

    # ``get_active`` aliases for callers that speak in pointers.
    def get_active_version(self, bundle_id: str) -> str | None:
        pointer = self.active_pointer(bundle_id)
        return pointer[0] if pointer is not None else None

    # -- lifecycle --------------------------------------------------------

    def _require_publish_authorized(self, actor: str) -> None:
        if self._authorizer is None:
            raise PermissionError(
                "bundle publication requires a configured authorizer (fail closed)."
            )
        try:
            allowed = self._authorizer(actor, PUBLISH_PERMISSION)
        except Exception as exc:  # authorization errors deny by default
            raise PermissionError(f"authorizer failed closed: {exc}") from exc
        if allowed is not True:
            raise PermissionError(f"actor {actor!r} denied for {PUBLISH_PERMISSION}.")

    def transition(
        self,
        bundle_id: str,
        version: str,
        to_status: BundleStatus | str,
        evidence: str = "",
        *,
        actor: str = "",
        approver: str = "",
    ) -> CapabilityBundle:
        """Move one bundle forward a single lifecycle step; only status changes.

        Publishing (``APPROVED -> PUBLISHED``) additionally requires the
        authorizer gate, full member revalidation, and atomically points the
        active row at this version.
        """
        try:
            target = to_status if isinstance(to_status, BundleStatus) else BundleStatus(to_status)
        except ValueError as exc:
            raise ValueError(f"unknown status: {to_status!r}.") from exc
        effective_actor = (actor or approver or "").strip()
        if not _is_nonblank(effective_actor):
            raise ValueError("transition requires a nonblank actor.")
        current = self.get(bundle_id, version)
        if target not in _ALLOWED_TRANSITIONS[current.status]:
            raise ValueError(f"illegal transition: {current.status.value} -> {target.value}.")
        if target.value in _EVIDENCE_STATUSES and not _is_nonblank(evidence):
            raise ValueError(f"transition to {target.value} requires nonempty evidence.")
        if target is BundleStatus.APPROVED and effective_actor == current.creator:
            raise ValueError("approver must differ from creator (no self-approval).")
        if target is BundleStatus.PUBLISHED:
            self._require_publish_authorized(effective_actor)
            self._revalidate_members(current)

        now = _now_iso()
        conn = self._conn_required()
        with conn:
            approver_value = (
                effective_actor if target is BundleStatus.APPROVED else current.approver
            )
            updated = conn.execute(
                "UPDATE capability_bundles SET status = ?, approver = ?, evidence = ?,"
                " updated_at = ? WHERE bundle_id = ? AND version = ? AND status = ?",
                (
                    target.value,
                    approver_value,
                    evidence.strip() if target.value in _EVIDENCE_STATUSES else current.evidence,
                    now,
                    bundle_id,
                    version,
                    current.status.value,
                ),
            )
            if updated.rowcount != 1:
                raise ValueError("bundle state changed concurrently; transition rejected.")
            conn.execute(
                "INSERT INTO capability_bundle_events (bundle_id, version,"
                " from_status, to_status, actor, evidence, at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bundle_id,
                    version,
                    current.status.value,
                    target.value,
                    effective_actor,
                    evidence,
                    now,
                ),
            )
            if target is BundleStatus.PUBLISHED:
                conn.execute(
                    "INSERT INTO capability_bundle_active (bundle_id, version, digest, updated_at)"
                    " VALUES (?, ?, ?, ?)"
                    " ON CONFLICT(bundle_id) DO UPDATE SET version = excluded.version,"
                    " digest = excluded.digest, updated_at = excluded.updated_at",
                    (bundle_id, version, current.digest, now),
                )
        return self.get(bundle_id, version)

    def publish(
        self,
        bundle_id: str,
        version: str,
        evidence: str = "",
        *,
        actor: str = "",
        approver: str = "",
    ) -> CapabilityBundle:
        """Publish an APPROVED bundle (authorizer-gated, members revalidated)."""
        if not _is_nonblank(evidence):
            raise ValueError("publish requires nonempty evidence.")
        current = self.get(bundle_id, version)
        if current.status is not BundleStatus.APPROVED:
            raise ValueError(f"publish requires status APPROVED, found {current.status.value}.")
        return self.transition(
            bundle_id,
            version,
            BundleStatus.PUBLISHED,
            evidence,
            actor=actor,
            approver=approver,
        )

    def rollback(
        self,
        bundle_id: str,
        target_version: str,
        *,
        actor: str,
        evidence: str = "",
    ) -> CapabilityBundle:
        """Point the active row at a prior PUBLISHED version, after revalidation.

        Refuses (leaving the active pointer untouched) when the target is not
        ``PUBLISHED`` or any member is no longer published / digest-drifted.
        """
        if not _is_nonblank(actor):
            raise ValueError("rollback requires a nonblank actor.")
        actor = actor.strip()
        self._require_publish_authorized(actor)
        target = self.get(bundle_id, target_version)
        if target.status is not BundleStatus.PUBLISHED:
            raise ValueError(f"rollback target must be PUBLISHED, found {target.status.value}.")
        self._revalidate_members(target)
        now = _now_iso()
        conn = self._conn_required()
        with conn:
            conn.execute(
                "INSERT INTO capability_bundle_active (bundle_id, version, digest, updated_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(bundle_id) DO UPDATE SET version = excluded.version,"
                " digest = excluded.digest, updated_at = excluded.updated_at",
                (bundle_id, target_version, target.digest, now),
            )
            conn.execute(
                "INSERT INTO capability_bundle_events (bundle_id, version,"
                " from_status, to_status, actor, evidence, at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bundle_id,
                    target_version,
                    BundleStatus.PUBLISHED.value,
                    BundleStatus.PUBLISHED.value,
                    actor,
                    (evidence or "rollback").strip(),
                    now,
                ),
            )
        return target

    def retire(
        self,
        bundle_id: str,
        version: str,
        *,
        actor: str,
        evidence: str = "",
    ) -> CapabilityBundle:
        """Retire a DEPRECATED bundle and delete its active row atomically.

        Members are never touched by bundle retirement.
        """
        current = self.get(bundle_id, version)
        if current.status is not BundleStatus.DEPRECATED:
            raise ValueError(
                f"retire requires status DEPRECATED, found {current.status.value} "
                "(deprecate first; transitions are single-step)."
            )
        now = _now_iso()
        conn = self._conn_required()
        with conn:
            updated = conn.execute(
                "UPDATE capability_bundles SET status = ?, updated_at = ?"
                " WHERE bundle_id = ? AND version = ? AND status = ?",
                (BundleStatus.RETIRED.value, now, bundle_id, version, current.status.value),
            )
            if updated.rowcount != 1:
                raise ValueError("bundle state changed concurrently; retire rejected.")
            conn.execute(
                "INSERT INTO capability_bundle_events (bundle_id, version,"
                " from_status, to_status, actor, evidence, at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bundle_id,
                    version,
                    current.status.value,
                    BundleStatus.RETIRED.value,
                    actor.strip(),
                    evidence,
                    now,
                ),
            )
            conn.execute(
                "DELETE FROM capability_bundle_active WHERE bundle_id = ? AND version = ?",
                (bundle_id, version),
            )
        return self.get(bundle_id, version)


# Alias following the ``*Store`` naming of the attestation store.
CapabilityBundleStore = CapabilityBundleRegistry

ALLOWED_BUNDLE_MEMBER_TYPES = _MEMBER_TYPES

__all__ = [
    "ALLOWED_BUNDLE_MEMBER_TYPES",
    "PUBLISH_PERMISSION",
    "BundleMemberRef",
    "BundleStatus",
    "CapabilityBundle",
    "CapabilityBundleRegistry",
    "CapabilityBundleStore",
    "MemberRef",
]

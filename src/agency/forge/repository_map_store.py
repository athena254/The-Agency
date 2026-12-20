"""Fenced, idempotent persistence for Forge repository-map snapshots.

Metadata lives in the Forge SQLite store; capped graph bytes live in a separate
private directory. Publication is gated by the attempt/lease fence and writes
bytes before the metadata commit, so a partial record is never readable.
Storage is retained per job in a bounded window: older snapshots are pruned on
publication, while active maps are always kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

import structlog
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agency.core.sqlite_store import open_store
from agency.forge.correlation import make_key
from agency.forge.inspection import _rejects_for_name
from agency.forge.repository_map import SUPPORTED_SCHEMA_VERSION

logger = structlog.get_logger(__name__)

MAX_GRAPH_BYTES = 8 * 1024 * 1024
# Retention: the newest snapshots of each job stay on disk; older ones are
# pruned on publication. Active snapshots (the ones a state row points at) are
# always kept, so a current map is never pruned out from under its reader.
MAX_SNAPSHOTS_PER_JOB = 8

MapStatus = Literal["unavailable", "building", "ready", "failed"]
MapKind = Literal["base", "candidate"]

# Durable snapshot identity: what the idempotency key binds plus the frozen
# Git/context fields. Volatile metadata (created_at, snapshot_id, lease,
# provenance, status) is excluded so a rebuild of the same attempt replays.
_IDENTITY_FIELDS = (
    "workspace_id",
    "repo_id",
    "job_id",
    "attempt",
    "kind",
    "git_commit",
    "source_digest",
    "extractor_version",
    "schema_version",
    "include_policy_hash",
    "node_count",
    "edge_count",
)

_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")
_KINDS: frozenset[str] = frozenset({"base", "candidate"})
_STATUSES: frozenset[str] = frozenset({"unavailable", "building", "ready", "failed"})
_ALLOWED_NEXT: dict[str, frozenset[str]] = {
    "unavailable": frozenset({"building", "failed"}),
    "building": frozenset({"building", "failed"}),
    # Only a durable publish may move a map to ready; never a status write.
    "ready": frozenset({"failed"}),
    "failed": frozenset({"failed"}),
}
_CONFIDENCES: frozenset[str] = frozenset({"extracted", "inferred", "unknown"})

_State = tuple[int, int, str, str]  # attempt, lease_generation, status, active_key

_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_repository_map_state (
    workspace_id      TEXT NOT NULL,
    repo_id           TEXT NOT NULL,
    job_id            TEXT NOT NULL,
    kind              TEXT NOT NULL,
    attempt           INTEGER NOT NULL DEFAULT 0,
    lease_generation  INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL,
    active_key        TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (workspace_id, repo_id, job_id, kind)
);
CREATE TABLE IF NOT EXISTS forge_repository_map_snapshots (
    idempotency_key   TEXT PRIMARY KEY,
    snapshot_id       TEXT NOT NULL,
    workspace_id      TEXT NOT NULL,
    repo_id           TEXT NOT NULL,
    job_id            TEXT NOT NULL,
    attempt           INTEGER NOT NULL,
    lease_generation  INTEGER NOT NULL,
    kind              TEXT NOT NULL,
    graph_file        TEXT NOT NULL,
    graph_sha256      TEXT NOT NULL,
    document          TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS forge_repository_map_scope
    ON forge_repository_map_snapshots (workspace_id, repo_id, job_id, attempt, kind);
"""


class RepositoryMapStoreError(ValueError):
    """A publication or read violates the repository-map storage contract."""


class RepositoryMapSnapshot(BaseModel):
    """Immutable Forge-owned snapshot identity; Git IDs stay distinct from digests."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_id: str = Field(pattern=_HEX32_RE.pattern)
    workspace_id: str = Field(min_length=1, max_length=128)
    repo_id: str = Field(min_length=1, max_length=128)
    job_id: str = Field(min_length=1, max_length=128)
    attempt: int = Field(ge=0)
    lease_generation: int = Field(ge=0)
    kind: MapKind
    git_commit: str | None = Field(default=None, max_length=128)
    source_digest: str = Field(pattern=_HEX64_RE.pattern)
    extractor_version: str = Field(min_length=1, max_length=64)
    schema_version: int = Field(gt=0)
    include_policy_hash: str = Field(pattern=_HEX64_RE.pattern)
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)
    created_at: str = Field(min_length=1, max_length=64)
    provenance: tuple[str, ...] = ()
    status: MapStatus = "unavailable"

    @field_validator("provenance")
    @classmethod
    def _bounded_provenance(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > 8:
            raise ValueError("provenance has too many entries")
        for token in value:
            if not _LABEL_RE.fullmatch(token):
                raise ValueError("provenance entries must be short opaque labels")
        return value


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _identity(snapshot: RepositoryMapSnapshot) -> tuple[object, ...]:
    """The durable identity of a snapshot, independent of when it was rebuilt."""
    return tuple(getattr(snapshot, name) for name in _IDENTITY_FIELDS)


def _label(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise RepositoryMapStoreError(f"{name} must be a nonblank string")
    return value.strip()


def _count(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise RepositoryMapStoreError(f"{name} must be a non-negative integer")
    return value


def _optional_count(value: object, name: str) -> int | None:
    return None if value is None else _count(value, name)


def _validate_normalized(normalized: object, snapshot: RepositoryMapSnapshot) -> str:
    """Recheck the normalized contract and its canonical digest before storage."""
    if not isinstance(normalized, dict):
        raise RepositoryMapStoreError("normalized payload must be an object")
    required = ("schema_version", "graphify_version", "nodes", "edges", "digest")
    if any(key not in normalized for key in required):
        raise RepositoryMapStoreError("normalized payload is missing required fields")
    schema = normalized["schema_version"]
    if (
        type(schema) is not int
        or schema != SUPPORTED_SCHEMA_VERSION
        or schema != snapshot.schema_version
    ):
        raise RepositoryMapStoreError("normalized schema_version is unsupported")
    version = normalized["graphify_version"]
    if not isinstance(version, str) or version != snapshot.extractor_version:
        raise RepositoryMapStoreError("normalized extractor version does not match snapshot")
    raw_nodes, raw_edges = normalized["nodes"], normalized["edges"]
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise RepositoryMapStoreError("normalized nodes and edges must be arrays")
    if len(raw_nodes) != snapshot.node_count or len(raw_edges) != snapshot.edge_count:
        raise RepositoryMapStoreError("normalized counts do not match snapshot")

    ids: set[str] = set()
    nodes: list[dict[str, Any]] = []
    for raw in raw_nodes:
        if not isinstance(raw, dict):
            raise RepositoryMapStoreError("normalized node must be an object")
        node_id = raw.get("id")
        if not isinstance(node_id, str) or not node_id or node_id in ids:
            raise RepositoryMapStoreError("normalized node id must be unique and non-empty")
        ids.add(node_id)
        label, kind, path = raw.get("label"), raw.get("kind"), raw.get("path")
        line = raw.get("line")
        if not all(isinstance(item, str) for item in (label, kind, path)):
            raise RepositoryMapStoreError("normalized node fields must be strings")
        if line is not None and (type(line) is not int or line < 1):
            raise RepositoryMapStoreError("normalized node line must be a positive integer")
        if path and _rejects_for_name(path) is not None:
            raise RepositoryMapStoreError("normalized node path is not snapshot-relative")
        nodes.append({"id": node_id, "label": label, "kind": kind, "path": path, "line": line})

    edges: list[dict[str, Any]] = []
    for raw in raw_edges:
        if not isinstance(raw, dict):
            raise RepositoryMapStoreError("normalized edge must be an object")
        source, target = raw.get("source"), raw.get("target")
        if (
            not isinstance(source, str)
            or not isinstance(target, str)
            or source not in ids
            or target not in ids
        ):
            raise RepositoryMapStoreError("normalized edge endpoint is not a known node")
        relation, confidence = raw.get("relation"), raw.get("confidence")
        if (
            not isinstance(relation, str)
            or not isinstance(confidence, str)
            or confidence not in _CONFIDENCES
        ):
            raise RepositoryMapStoreError("normalized edge relation or confidence is invalid")
        edges.append(
            {
                "source": raw["source"],
                "target": raw["target"],
                "relation": relation,
                "confidence": confidence,
            }
        )

    digest = normalized["digest"]
    if not isinstance(digest, str) or not _HEX64_RE.fullmatch(digest):
        raise RepositoryMapStoreError("normalized digest must be a sha256 hex string")
    canonical = json.dumps(
        {
            "schema_version": schema,
            "graphify_version": version,
            "nodes": nodes,
            "edges": edges,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != digest:
        raise RepositoryMapStoreError("normalized digest mismatch")
    return digest


class RepositoryMapStore:
    """SQLite metadata plus private graph bytes, keyed by an exact attempt scope."""

    def __init__(self, db_path: str | Path, graph_dir: str | Path) -> None:
        self._db_path = Path(db_path)
        self._graph_dir = Path(graph_dir)
        self._graph_dir.mkdir(parents=True, exist_ok=True)
        self._conn = open_store(self._db_path, _SCHEMA)
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._migrate_active_key()
        self._tx_lock = threading.RLock()

    def _migrate_active_key(self) -> None:
        """Add the active-row pointer to stores created before the fix."""
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(forge_repository_map_state)")
        }
        if "active_key" not in columns:
            self._conn.execute(
                "ALTER TABLE forge_repository_map_state"
                " ADD COLUMN active_key TEXT NOT NULL DEFAULT ''"
            )
            self._conn.commit()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Short BEGIN IMMEDIATE window around the fence check and metadata write."""
        with self._tx_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    @staticmethod
    def _scope(
        workspace_id: object, repo_id: object, job_id: object, kind: object
    ) -> tuple[str, str, str, str]:
        mapped = _label(kind, "kind")
        if mapped not in _KINDS:
            raise RepositoryMapStoreError("kind must be 'base' or 'candidate'")
        return (
            _label(workspace_id, "workspace_id"),
            _label(repo_id, "repo_id"),
            _label(job_id, "job_id"),
            mapped,
        )

    @staticmethod
    def _state(conn: sqlite3.Connection, scope: tuple[str, str, str, str]) -> _State | None:
        row = conn.execute(
            "SELECT attempt, lease_generation, status, active_key"
            " FROM forge_repository_map_state"
            " WHERE workspace_id = ? AND repo_id = ? AND job_id = ? AND kind = ?",
            scope,
        ).fetchone()
        if row is None:
            return None
        return (int(row[0]), int(row[1]), str(row[2]), str(row[3]))

    @staticmethod
    def _fenced(state: _State | None, attempt: int, lease_generation: int | None) -> bool:
        if state is None:
            return False
        if attempt < state[0]:
            return True
        return attempt == state[0] and lease_generation is not None and lease_generation < state[1]

    @staticmethod
    def _upsert_state(
        conn: sqlite3.Connection,
        scope: tuple[str, str, str, str],
        attempt: int,
        lease_generation: int,
        status: str,
        active_key: str,
    ) -> None:
        conn.execute(
            "INSERT INTO forge_repository_map_state"
            " (workspace_id, repo_id, job_id, kind, attempt, lease_generation, status,"
            "  active_key, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(workspace_id, repo_id, job_id, kind) DO UPDATE SET"
            " attempt=excluded.attempt, lease_generation=excluded.lease_generation,"
            " status=excluded.status, active_key=excluded.active_key,"
            " updated_at=excluded.updated_at",
            (*scope, attempt, lease_generation, status, active_key, _now()),
        )

    @staticmethod
    def _downgrade(conn: sqlite3.Connection, scope: tuple[str, str, str, str]) -> None:
        conn.execute(
            "UPDATE forge_repository_map_state SET status = 'unavailable', updated_at = ?"
            " WHERE workspace_id = ? AND repo_id = ? AND job_id = ? AND kind = ?",
            (_now(), *scope),
        )

    @staticmethod
    def _prune(conn: sqlite3.Connection, scope: tuple[str, str, str, str]) -> list[str]:
        """Delete snapshots beyond the per-job retention window; return their files.

        The window is the ``MAX_SNAPSHOTS_PER_JOB`` newest rows of one job (by
        insertion order) plus every snapshot a state row still points at. Runs
        inside the publication transaction; graph files are unlinked by the
        caller only after the delete commits.
        """
        workspace_id, repo_id, job_id, _kind = scope
        rows = conn.execute(
            "SELECT idempotency_key, graph_file FROM forge_repository_map_snapshots"
            " WHERE workspace_id = ? AND repo_id = ? AND job_id = ?"
            " ORDER BY rowid DESC",
            (workspace_id, repo_id, job_id),
        ).fetchall()
        if len(rows) <= MAX_SNAPSHOTS_PER_JOB:
            return []
        active = {
            str(row[0])
            for row in conn.execute(
                "SELECT active_key FROM forge_repository_map_state"
                " WHERE workspace_id = ? AND repo_id = ? AND job_id = ? AND active_key <> ''",
                (workspace_id, repo_id, job_id),
            )
        }
        keep = {str(row[0]) for row in rows[:MAX_SNAPSHOTS_PER_JOB]} | active
        stale = [(str(row[0]), str(row[1])) for row in rows if str(row[0]) not in keep]
        conn.executemany(
            "DELETE FROM forge_repository_map_snapshots WHERE idempotency_key = ?",
            [(key,) for key, _ in stale],
        )
        return [graph_file for _, graph_file in stale]

    def _unlink_graph(self, name: str) -> None:
        try:
            (self._graph_dir / name).unlink(missing_ok=True)
        except OSError:
            logger.warning("forge.repository_map_graph_unlink_failed", graph_file=name)

    def _write_graph(self, name: str, data: bytes) -> None:
        target = self._graph_dir / name
        fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=str(self._graph_dir))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
            # Directory entry durability is unsupported on Windows; on POSIX the
            # rename must be flushed too so the published name survives a crash.
            if os.name != "nt":
                dir_fd = os.open(self._graph_dir, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _read_graph(self, name: str, expected_sha256: str) -> bytes | None:
        path = self._graph_dir / name
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            return None
        return data

    def publish(
        self,
        snapshot: RepositoryMapSnapshot,
        normalized: dict[str, Any],
        raw_bytes: bytes,
        *,
        max_graph_bytes: int,
    ) -> RepositoryMapSnapshot:
        """Validate, durably store, then publish one snapshot under the fence."""
        if not isinstance(snapshot, RepositoryMapSnapshot):
            raise RepositoryMapStoreError("snapshot must be a RepositoryMapSnapshot")
        cap = _count(max_graph_bytes, "max_graph_bytes")
        if cap == 0:
            raise RepositoryMapStoreError("max_graph_bytes must be positive")
        if not isinstance(raw_bytes, bytes) or not raw_bytes:
            raise RepositoryMapStoreError("raw graph bytes must be a non-empty bytes value")
        if len(raw_bytes) > cap:
            raise RepositoryMapStoreError(f"graph bytes exceed cap: {len(raw_bytes)} > {cap}")
        _validate_normalized(normalized, snapshot)
        graph_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        scope = (snapshot.workspace_id, snapshot.repo_id, snapshot.job_id, snapshot.kind)
        key = make_key(
            "|".join((scope[0], scope[1], scope[2], str(snapshot.attempt), scope[3])),
            "repository_map_publish",
            "|".join(
                (
                    snapshot.source_digest,
                    snapshot.extractor_version,
                    str(snapshot.schema_version),
                    snapshot.include_policy_hash,
                    graph_sha256,
                )
            ),
        )
        with self._transaction() as conn:
            state = self._state(conn, scope)
            if self._fenced(state, snapshot.attempt, snapshot.lease_generation):
                raise RepositoryMapStoreError("stale attempt or lease_generation publication")
            row = conn.execute(
                "SELECT snapshot_id, document, graph_file, graph_sha256"
                " FROM forge_repository_map_snapshots WHERE idempotency_key = ?",
                (key,),
            ).fetchone()
            if row is not None:
                stored = RepositoryMapSnapshot.model_validate_json(str(row[1]))
                if _identity(stored) != _identity(snapshot):
                    raise RepositoryMapStoreError("idempotency key fingerprint conflict")
                if self._read_graph(str(row[2]), str(row[3])) is None:
                    self._write_graph(str(row[2]), raw_bytes)
                if state is not None and state[3] == key:
                    # Same attempt rebuilt: keep the durable map, restore it if
                    # a failed read had hidden it, and record the accepted lease.
                    status = "ready" if state[2] == "unavailable" else state[2]
                    next_attempt = max(state[0], snapshot.attempt)
                    next_lease = max(state[1], snapshot.lease_generation)
                    if (next_attempt, next_lease, status) != (state[0], state[1], state[2]):
                        self._upsert_state(conn, scope, next_attempt, next_lease, status, key)
                current = self._state(conn, scope)
                return stored.model_copy(
                    update={"status": current[2] if current is not None else "ready"}
                )

            graph_file = f"{key}.graph"
            self._write_graph(graph_file, raw_bytes)
            try:
                conn.execute(
                    "INSERT INTO forge_repository_map_snapshots"
                    " (idempotency_key, snapshot_id, workspace_id, repo_id, job_id, attempt,"
                    "  lease_generation, kind, graph_file, graph_sha256, document, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        key,
                        snapshot.snapshot_id,
                        snapshot.workspace_id,
                        snapshot.repo_id,
                        snapshot.job_id,
                        snapshot.attempt,
                        snapshot.lease_generation,
                        snapshot.kind,
                        graph_file,
                        graph_sha256,
                        snapshot.model_dump_json(),
                        snapshot.created_at,
                    ),
                )
                self._upsert_state(
                    conn, scope, snapshot.attempt, snapshot.lease_generation, "ready", key
                )
                pruned = self._prune(conn, scope)
            except BaseException:
                (self._graph_dir / graph_file).unlink(missing_ok=True)
                raise
        for stale_file in pruned:
            self._unlink_graph(stale_file)
        logger.info(
            "forge.repository_map_published",
            snapshot_id=snapshot.snapshot_id,
            job_id=snapshot.job_id,
            attempt=snapshot.attempt,
        )
        return snapshot.model_copy(update={"status": "ready"})

    def get(
        self,
        workspace_id: str,
        repo_id: str,
        job_id: str,
        attempt: int,
        kind: str,
        *,
        lease_generation: int | None = None,
    ) -> tuple[RepositoryMapSnapshot, bytes] | None:
        """Return durable bytes only for the exact, current, ready attempt scope."""
        scope = self._scope(workspace_id, repo_id, job_id, kind)
        wanted_attempt = _count(attempt, "attempt")
        wanted_lease = _optional_count(lease_generation, "lease_generation")
        with self._transaction() as conn:
            state = self._state(conn, scope)
            if state is None or state[0] != wanted_attempt:
                return None
            if wanted_lease is not None and state[1] != wanted_lease:
                return None
            if state[2] != "ready":
                return None
            row = conn.execute(
                "SELECT document, graph_file, graph_sha256 FROM forge_repository_map_snapshots"
                " WHERE workspace_id = ? AND repo_id = ? AND job_id = ? AND attempt = ?"
                " AND kind = ? AND idempotency_key = ?",
                (scope[0], scope[1], scope[2], wanted_attempt, scope[3], state[3]),
            ).fetchone()
            if row is None:
                return None
            data = self._read_graph(str(row[1]), str(row[2]))
            if data is None:
                self._downgrade(conn, scope)
                return None
            snapshot = RepositoryMapSnapshot.model_validate_json(str(row[0]))
            return snapshot.model_copy(update={"status": "ready"}), data

    def set_status(
        self,
        workspace_id: str,
        repo_id: str,
        job_id: str,
        attempt: int,
        kind: str,
        status: str,
        *,
        lease_generation: int,
    ) -> bool:
        """Apply an explicit forward status transition; False means fenced/refused."""
        scope = self._scope(workspace_id, repo_id, job_id, kind)
        wanted_attempt = _count(attempt, "attempt")
        wanted_lease = _count(lease_generation, "lease_generation")
        if status not in _STATUSES:
            raise RepositoryMapStoreError("unknown map status")
        if status == "ready":
            raise RepositoryMapStoreError("ready is set only by a durable publish")
        with self._transaction() as conn:
            state = self._state(conn, scope)
            if self._fenced(state, wanted_attempt, wanted_lease):
                logger.warning("forge.repository_map_status_fenced", scope=scope, status=status)
                return False
            current = state[2] if state is not None else "unavailable"
            if status not in _ALLOWED_NEXT[current]:
                return False
            next_attempt = max(wanted_attempt, state[0]) if state is not None else wanted_attempt
            next_lease = max(state[1], wanted_lease) if state is not None else wanted_lease
            self._upsert_state(
                conn, scope, next_attempt, next_lease, status, state[3] if state is not None else ""
            )
            return True

    def status(
        self,
        workspace_id: str,
        repo_id: str,
        job_id: str,
        attempt: int,
        kind: str,
        *,
        lease_generation: int | None = None,
    ) -> MapStatus:
        """Current status; missing, fenced or incomplete data is unavailable."""
        scope = self._scope(workspace_id, repo_id, job_id, kind)
        wanted_attempt = _count(attempt, "attempt")
        wanted_lease = _optional_count(lease_generation, "lease_generation")
        with self._transaction() as conn:
            state = self._state(conn, scope)
            if state is None or state[0] != wanted_attempt:
                return "unavailable"
            if wanted_lease is not None and state[1] != wanted_lease:
                return "unavailable"
            if state[2] != "ready":
                return state[2]  # type: ignore[return-value]
            row = conn.execute(
                "SELECT graph_file, graph_sha256 FROM forge_repository_map_snapshots"
                " WHERE workspace_id = ? AND repo_id = ? AND job_id = ? AND attempt = ?"
                " AND kind = ? AND idempotency_key = ?",
                (scope[0], scope[1], scope[2], wanted_attempt, scope[3], state[3]),
            ).fetchone()
            if row is None or self._read_graph(str(row[0]), str(row[1])) is None:
                self._downgrade(conn, scope)
                return "unavailable"
            return "ready"

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


__all__ = [
    "MAX_GRAPH_BYTES",
    "MAX_SNAPSHOTS_PER_JOB",
    "RepositoryMapSnapshot",
    "RepositoryMapStore",
    "RepositoryMapStoreError",
]

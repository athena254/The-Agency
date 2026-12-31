"""Job-lifecycle hooks for the optional Forge repository map.

One bounded attempt per request: stage approved tracked files, extract through
the production adapter, normalize, then publish under the current attempt fence.
Every failure becomes a fail-closed map status; nothing here raises into the job
lifecycle. A disabled config performs no staging, no process launch and no store
access at all.

Graph bytes stay in Forge private storage. Only opaque identities and a capped,
source-linked summary are allowed to leave this boundary.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict

from agency.forge.inspection import _rejects_for_name
from agency.forge.repository_map import MAX_GRAPH_BYTES, normalize_graph
from agency.forge.repository_map_adapter import extract_raw
from agency.forge.repository_map_config import RepositoryMapConfig
from agency.forge.repository_map_stage import stage_snapshot
from agency.forge.repository_map_store import (
    MapKind,
    MapStatus,
    RepositoryMapSnapshot,
    RepositoryMapStore,
    RepositoryMapStoreError,
)

logger = structlog.get_logger(__name__)

FORGE_WORKSPACE_ID = "forge-local"
MAX_SUMMARY_CHARS = 800
MAX_TRACKED_FILES = 2000
MAX_SUMMARY_NODES = 8
MAX_SUMMARY_EDGES = 8
MAX_SUMMARY_QUERY_CHARS = 400

_SAFE_LABEL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,60}$")
# Mirrors the browser-facing path whitelist: snapshot-relative, no control
# characters, no traversal. A summary is embedded in a work order, so it must
# never be able to add a line of its own.
_SAFE_PATH_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
_SAFE_RELATION_RE = re.compile(r"^[a-z_]{1,24}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9._+\-]{1,64}$")
_MATCH_SPLIT_RE = re.compile(r"[^0-9A-Za-z_.:/-]+")
_SCOPE = tuple[str, str, str]


def _summary_tokens(query: str) -> frozenset[str]:
    """Bounded, case-folded words of the work-order text used only for ranking."""
    tokens = (
        token.rstrip(".:")
        for token in _MATCH_SPLIT_RE.split(query[:MAX_SUMMARY_QUERY_CHARS].casefold())
    )
    return frozenset(token for token in tokens if token)


def _rank_nodes(nodes: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Exact matches first, then canonical path order; deterministic ties.

    A node is an exact match when a query word equals its label, its full path
    or its file name. The query is never emitted: only the ranking consumes it.
    """
    tokens = _summary_tokens(query)
    needle = query.strip().casefold()

    def rank(node: dict[str, Any]) -> tuple[Any, ...]:
        label = str(node["label"]).casefold()
        path = str(node["path"]).casefold()
        exact = label in tokens or path in tokens or path.rsplit("/", 1)[-1] in tokens
        if needle and (label == needle or path == needle):
            exact = True
        return (
            0 if exact else 1,
            path,
            label,
            str(node["kind"]),
            node["line"] or 0,
            str(node["id"]),
        )

    return sorted(nodes, key=rank)


class RepositoryMapResult(BaseModel):
    """Fail-closed outcome of one map preparation request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: MapKind
    status: MapStatus
    snapshot_id: str = ""
    source_digest: str = ""
    graph_digest: str = ""
    reason: str = ""


def repo_id_for(repo_root: str | Path) -> str:
    """Stable opaque repo binding; the absolute path is hashed, never exposed."""
    digest = hashlib.sha256(str(Path(repo_root)).encode("utf-8")).hexdigest()[:16]
    return f"repo-{digest}"


def map_scope_for(repo_root: str | Path) -> tuple[str, str]:
    """The single workspace/repo identity shared by producers and readers."""
    return FORGE_WORKSPACE_ID, repo_id_for(repo_root)


def store_paths(db_path: str | Path) -> tuple[Path, Path]:
    """Private Forge storage paths for map metadata and graph bytes."""
    parent = Path(db_path).parent
    return parent / "forge_repository_map.db", parent / "repository_map_graphs"


def scratch_root_for(db_path: str | Path) -> Path:
    """Disposable scratch root next to the Forge store; never inside the repo."""
    return Path(db_path).parent / "repository_map_scratch"


def map_evidence_report_id(job_id: str, attempt: int, kind: str) -> str:
    """Bounded, deterministic evidence id for one attempt's map preparation."""
    return f"forge-repo-map-{job_id[:24]}-a{attempt}-{kind}"[:128]


def tracked_paths_for(repo_root: str | Path) -> tuple[str, ...]:
    """Approved tracked file list for a base snapshot, or () when git cannot answer."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if proc.returncode != 0:
        return ()
    paths = (part for part in proc.stdout.decode("utf-8", "replace").split("\0") if part)
    return tuple(path.replace("\\", "/") for path in paths)[:MAX_TRACKED_FILES]


def _policy_hash(config: RepositoryMapConfig) -> str:
    """Content-independent hash of the knobs that affect which files are indexed."""
    policy = {
        "schema_version": config.schema_version,
        "max_graph_bytes": config.max_graph_bytes,
        "timeout_s": config.timeout_s,
        "max_workers": config.max_workers,
    }
    return hashlib.sha256(
        json.dumps(policy, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _set_status(
    store: RepositoryMapStore,
    scope: _SCOPE | None,
    attempt: int,
    lease_generation: int,
    kind: MapKind,
    status: str,
) -> None:
    if scope is None:
        return
    try:
        store.set_status(*scope, attempt, kind, status, lease_generation=lease_generation)
    except Exception:  # noqa: BLE001 - a status write must never break dispatch
        logger.debug("forge.repository_map_status_write_failed", kind=kind, status=status)


class RepositoryMapJobs:
    """Prepare and summarize repository maps for one attempt at a time."""

    def __init__(
        self,
        store: RepositoryMapStore,
        *,
        extractor: Callable[..., bytes] | None = None,
    ) -> None:
        self._store = store
        self._extractor = extractor

    def request_base(
        self,
        job_id: str,
        attempt: int,
        lease_generation: int,
        workspace_id: str,
        repo_id: str,
        repo_root: str | Path,
        tracked_paths: Iterable[str],
        config: RepositoryMapConfig,
        scratch_root: str | Path,
    ) -> RepositoryMapResult:
        """Prepare the approved base snapshot for this exact attempt."""
        return self._request(
            "base",
            job_id,
            attempt,
            lease_generation,
            workspace_id,
            repo_id,
            repo_root,
            tracked_paths,
            config,
            scratch_root,
        )

    def request_candidate(
        self,
        job_id: str,
        attempt: int,
        lease_generation: int,
        workspace_id: str,
        repo_id: str,
        repo_root: str | Path,
        tracked_paths: Iterable[str],
        config: RepositoryMapConfig,
        scratch_root: str | Path,
        *,
        frozen_digest: str = "",
    ) -> RepositoryMapResult:
        """Prepare the frozen candidate manifest; never index a live tree by default."""
        return self._request(
            "candidate",
            job_id,
            attempt,
            lease_generation,
            workspace_id,
            repo_id,
            repo_root,
            tracked_paths,
            config,
            scratch_root,
            frozen_digest=frozen_digest,
        )

    def _request(
        self,
        kind: MapKind,
        job_id: str,
        attempt: int,
        lease_generation: int,
        workspace_id: str,
        repo_id: str,
        repo_root: str | Path,
        tracked_paths: Iterable[str],
        config: RepositoryMapConfig,
        scratch_root: str | Path,
        *,
        frozen_digest: str = "",
    ) -> RepositoryMapResult:
        unavailable = RepositoryMapResult(kind=kind, status="unavailable")
        scope: _SCOPE | None = None
        try:
            if not config.enabled:
                return unavailable.model_copy(update={"reason": "disabled"})
            root = Path(repo_root)
            if not root.is_dir():
                return unavailable.model_copy(update={"reason": "snapshot_unavailable"})
            scope = (workspace_id, repo_id, job_id)
            paths = tuple(dict.fromkeys(path for path in tracked_paths if isinstance(path, str)))[
                :MAX_TRACKED_FILES
            ]
            work_root = Path(scratch_root)
            work_root.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=f"forge-map-{kind}-", dir=str(work_root)))
            try:
                staged = work / "snapshot"
                source_digest = stage_snapshot(root, staged, paths)
                if frozen_digest and frozen_digest != source_digest:
                    _set_status(self._store, scope, attempt, lease_generation, kind, "unavailable")
                    return unavailable.model_copy(update={"reason": "frozen_manifest_mismatch"})
                raw = (
                    self._extractor(config, staged, work / "scratch")
                    if self._extractor is not None
                    else extract_raw(config, staged, work / "scratch")
                )
                payload, _ = json.JSONDecoder().raw_decode(
                    raw.decode("utf-8", errors="replace").lstrip()
                )
                normalized = normalize_graph(payload, max_bytes=config.max_graph_bytes)
                version = str(normalized["graphify_version"])
                if _VERSION_RE.fullmatch(version) is None:
                    raise ValueError("extractor version label is unsupported")
                policy_hash = _policy_hash(config)
                snapshot_id = hashlib.sha256(
                    "|".join(
                        (
                            workspace_id,
                            repo_id,
                            job_id,
                            str(attempt),
                            str(lease_generation),
                            kind,
                            source_digest,
                            str(normalized["digest"]),
                            version,
                            policy_hash,
                        )
                    ).encode("utf-8")
                ).hexdigest()[:32]
                snapshot = RepositoryMapSnapshot(
                    snapshot_id=snapshot_id,
                    workspace_id=workspace_id,
                    repo_id=repo_id,
                    job_id=job_id,
                    attempt=attempt,
                    lease_generation=lease_generation,
                    kind=kind,
                    source_digest=source_digest,
                    extractor_version=version,
                    schema_version=int(normalized["schema_version"]),
                    include_policy_hash=policy_hash,
                    node_count=len(normalized["nodes"]),
                    edge_count=len(normalized["edges"]),
                    created_at=datetime.now(UTC).isoformat(),
                    provenance=("forge:repository-map", "pinned-extractor"),
                    status="building",
                )
                published = self._store.publish(
                    snapshot, normalized, raw, max_graph_bytes=config.max_graph_bytes
                )
                return RepositoryMapResult(
                    kind=kind,
                    status=published.status,
                    snapshot_id=published.snapshot_id,
                    source_digest=source_digest,
                    graph_digest=str(normalized["digest"]),
                )
            finally:
                shutil.rmtree(work, ignore_errors=True)
        except RepositoryMapStoreError:
            preserved = self._existing_result(scope, attempt, lease_generation, kind, config)
            if preserved is not None:
                logger.warning("forge.repository_map_jobs_refused_existing_map_kept", kind=kind)
                return preserved
            _set_status(self._store, scope, attempt, lease_generation, kind, "failed")
            logger.warning("forge.repository_map_jobs_storage_failed", kind=kind)
            return unavailable.model_copy(update={"status": "failed", "reason": "storage_failed"})
        except Exception as exc:  # noqa: BLE001 - never raise into the job lifecycle
            _set_status(self._store, scope, attempt, lease_generation, kind, "unavailable")
            logger.warning(
                "forge.repository_map_jobs_unavailable", kind=kind, error=type(exc).__name__
            )
            return unavailable.model_copy(update={"reason": "preparation_unavailable"})

    def _existing_result(
        self,
        scope: _SCOPE | None,
        attempt: int,
        lease_generation: int,
        kind: MapKind,
        config: RepositoryMapConfig,
    ) -> RepositoryMapResult | None:
        """Describe the durable map of this attempt when a rebuild was refused.

        A refused publication must never hide a map that is already ready: the
        caller keeps the published snapshot and its bounded summary.
        """
        if scope is None:
            return None
        try:
            if (
                self._store.status(*scope, attempt, kind, lease_generation=lease_generation)
                != "ready"
            ):
                return None
            entry = self._store.get(*scope, attempt, kind, lease_generation=lease_generation)
        except Exception:  # noqa: BLE001 - preserving a map must never raise
            return None
        if entry is None:
            return None
        snapshot, raw = entry
        graph_digest = ""
        try:
            payload, _ = json.JSONDecoder().raw_decode(raw.decode("utf-8", "replace").lstrip())
            normalized = normalize_graph(
                payload,
                max_bytes=config.max_graph_bytes,
                pinned_version=snapshot.extractor_version,
            )
            graph_digest = str(normalized["digest"])
        except Exception:  # noqa: BLE001 - the map is ready even if re-reading it failed
            logger.debug("forge.repository_map_jobs_existing_digest_unavailable", kind=kind)
        return RepositoryMapResult(
            kind=kind,
            status="ready",
            snapshot_id=snapshot.snapshot_id,
            source_digest=snapshot.source_digest,
            graph_digest=graph_digest,
        )

    def summary(
        self,
        workspace_id: str,
        repo_id: str,
        job_id: str,
        attempt: int,
        lease_generation: int,
        *,
        kind: MapKind = "base",
        config: RepositoryMapConfig | None = None,
        max_chars: int = MAX_SUMMARY_CHARS,
        query: str = "",
    ) -> str:
        """Return a capped, source-linked worker summary from durable storage only.

        ``query`` is the work-order text, used only to rank exact node matches
        first; it is never emitted. The configured graph cap applies to this
        read, so a raised cap still reads the stored map.
        """
        if config is not None and not config.enabled:
            return ""
        if max_chars < 1:
            return ""
        try:
            entry = self._store.get(
                workspace_id,
                repo_id,
                job_id,
                attempt,
                kind,
                lease_generation=lease_generation,
            )
        except Exception:  # noqa: BLE001 - a map read must never block dispatch
            return ""
        if entry is None:
            return ""
        snapshot, raw = entry
        try:
            payload, _ = json.JSONDecoder().raw_decode(raw.decode("utf-8", "replace").lstrip())
            normalized = normalize_graph(
                payload,
                max_bytes=config.max_graph_bytes if config is not None else MAX_GRAPH_BYTES,
                pinned_version=snapshot.extractor_version,
            )
        except Exception:  # noqa: BLE001 - stale or malformed data is never current
            return ""
        nodes = normalized["nodes"]
        header = (
            f"snapshot {snapshot.snapshot_id}; graph {normalized['digest']}; {kind};"
            f" {snapshot.node_count} nodes, {snapshot.edge_count} edges"
        )
        lines = [header]
        allowed: set[str] = set()
        for node in _rank_nodes(nodes, query):
            if len(allowed) >= MAX_SUMMARY_NODES:
                break
            label, path = node["label"], node["path"]
            if (
                not _SAFE_LABEL_RE.fullmatch(label)
                or not path
                or _SAFE_PATH_RE.fullmatch(path) is None
                or _rejects_for_name(path)
            ):
                continue
            location = f":{node['line']}" if node.get("line") else ""
            lines.append(f"node {label} @ {path}{location}")
            allowed.add(node["id"])
        by_id = {node["id"]: node for node in nodes}
        for edge in normalized["edges"][:MAX_SUMMARY_EDGES]:
            source, target = by_id.get(edge["source"]), by_id.get(edge["target"])
            relation = edge["relation"]
            if (
                source is None
                or target is None
                or source["id"] not in allowed
                or target["id"] not in allowed
                or _SAFE_RELATION_RE.fullmatch(relation) is None
            ):
                continue
            lines.append(f"edge {source['label']} -{relation}-> {target['label']}")
        text = "\n".join(lines)
        if len(text) > max_chars:
            return text[: max_chars - 3].rstrip() + "..."
        return text


__all__ = [
    "FORGE_WORKSPACE_ID",
    "MAX_SUMMARY_CHARS",
    "RepositoryMapJobs",
    "RepositoryMapResult",
    "map_evidence_report_id",
    "map_scope_for",
    "repo_id_for",
    "scratch_root_for",
    "store_paths",
    "tracked_paths_for",
]

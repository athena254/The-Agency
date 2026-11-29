"""Pure, bounded projection of a stored Forge repository map.

Nothing here reads storage, calls a process or echoes an upstream field. Every
name, count and relationship is whitelisted and capped before it leaves this
module, so a browser response can never carry a raw artifact or local path.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

MAX_QUERY_CHARS = 120
MAX_RESULTS = 40
MAX_EDGES = 96
MAX_DEPTH = 3

_KINDS = frozenset({"base", "candidate"})
_CONFIDENCES = frozenset({"extracted", "inferred", "unknown"})
_NODE_RE = re.compile(r"\A[0-9a-f]{16}\Z")
_DEPTH_RE = re.compile(r"\A[1-3]\Z")
_TEXT_RE = re.compile(r"\A[^\x00-\x1f\x7f]{1,120}\Z")
_PATH_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")


class MapProjectionError(ValueError):
    """A caller supplied an unbounded or malformed map query."""


def opaque_repo_id(repo: str) -> str:
    """Scope a job's repo without exposing its local path in any response."""
    if not isinstance(repo, str) or len(repo) > 4096:
        raise MapProjectionError("invalid repository scope")
    return hashlib.sha256(repo.encode("utf-8")).hexdigest()[:32]


def parse_view(raw: str | None) -> str:
    if not isinstance(raw, str) or raw not in _KINDS:
        raise MapProjectionError("invalid view")
    return raw


def parse_query(raw: str | None) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or len(raw) > MAX_QUERY_CHARS or _TEXT_RE.fullmatch(raw) is None:
        raise MapProjectionError("invalid query")
    return raw


def parse_node(raw: str | None) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or _NODE_RE.fullmatch(raw) is None:
        raise MapProjectionError("invalid node")
    return raw


def parse_depth(raw: str | None) -> int:
    if raw is None or raw == "":
        return 1
    if not isinstance(raw, str) or _DEPTH_RE.fullmatch(raw) is None:
        raise MapProjectionError("invalid depth")
    return int(raw)


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or _TEXT_RE.fullmatch(value) is None:
        raise MapProjectionError(f"invalid {name}")
    return value


def _path(value: object) -> str:
    if not isinstance(value, str) or _PATH_RE.fullmatch(value) is None:
        raise MapProjectionError("invalid path")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise MapProjectionError("invalid path")
    return value


def _node(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    node_id = raw.get("id")
    if not isinstance(node_id, str) or _NODE_RE.fullmatch(node_id) is None:
        return None
    line = raw.get("line")
    if line is not None and (type(line) is not int or line < 1):
        return None
    try:
        return {
            "id": node_id,
            "label": _text(raw.get("label"), "label"),
            "kind": _text(raw.get("kind"), "kind"),
            "path": _path(raw.get("path")),
            "line": line,
        }
    except MapProjectionError:
        return None


def _edge(raw: object, ids: frozenset[str]) -> dict[str, str] | None:
    if not isinstance(raw, Mapping):
        return None
    source, target = raw.get("source"), raw.get("target")
    if not isinstance(source, str) or not isinstance(target, str):
        return None
    if source not in ids or target not in ids:
        return None
    relation = raw.get("relation")
    confidence = raw.get("confidence")
    if not isinstance(relation, str) or _TEXT_RE.fullmatch(relation) is None:
        return None
    if not isinstance(confidence, str) or confidence not in _CONFIDENCES:
        return None
    return {
        "source": source,
        "target": target,
        "relation": relation,
        "confidence": confidence,
    }


def snapshot_view(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Expose only the nine documented identity fields, never the storage scope."""
    snapshot_id = raw.get("snapshot_id")
    source_digest = raw.get("source_digest")
    policy = raw.get("include_policy_hash")
    if not isinstance(snapshot_id, str) or _HEX32_RE.fullmatch(snapshot_id) is None:
        raise MapProjectionError("invalid snapshot id")
    if not isinstance(source_digest, str) or _HEX64_RE.fullmatch(source_digest) is None:
        raise MapProjectionError("invalid source digest")
    if not isinstance(policy, str) or _HEX64_RE.fullmatch(policy) is None:
        raise MapProjectionError("invalid policy hash")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _KINDS:
        raise MapProjectionError("invalid snapshot kind")
    git_commit = raw.get("git_commit")
    if git_commit is not None and not isinstance(git_commit, str):
        raise MapProjectionError("invalid git commit")
    version = raw.get("extractor_version")
    if not isinstance(version, str) or _TEXT_RE.fullmatch(version) is None:
        raise MapProjectionError("invalid extractor version")
    schema = raw.get("schema_version")
    nodes = raw.get("node_count")
    edges = raw.get("edge_count")
    if (
        type(schema) is not int
        or schema < 1
        or type(nodes) is not int
        or nodes < 0
        or type(edges) is not int
        or edges < 0
    ):
        raise MapProjectionError("invalid snapshot counts")
    return {
        "snapshot_id": snapshot_id,
        "kind": kind,
        "git_commit": git_commit[:128] if isinstance(git_commit, str) else None,
        "source_digest": source_digest,
        "extractor_version": version,
        "schema_version": schema,
        "node_count": nodes,
        "edge_count": edges,
        "created_at": _text(raw.get("created_at"), "created_at"),
    }


def project(
    normalized: object,
    *,
    query: str | None = None,
    node: str | None = None,
    depth: int = 1,
) -> dict[str, Any]:
    """Select, filter and cap nodes and edges before any value is returned."""
    if not isinstance(normalized, Mapping):
        raise MapProjectionError("invalid normalized graph")
    raw_nodes, raw_edges = normalized.get("nodes"), normalized.get("edges")
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise MapProjectionError("invalid normalized graph")

    nodes = [clean for raw in raw_nodes if (clean := _node(raw)) is not None]
    by_id = {row["id"]: row for row in nodes}
    ids = frozenset(by_id)
    edges = [clean for raw in raw_edges if (clean := _edge(raw, ids)) is not None]

    if node is not None:
        if node in by_id:
            visited = {node}
            frontier = {node}
            related: list[dict[str, str]] = []
            for _ in range(max(1, min(depth, MAX_DEPTH))):
                following: set[str] = set()
                for edge in edges:
                    if edge["source"] in frontier or edge["target"] in frontier:
                        related.append(edge)
                        for endpoint in (edge["source"], edge["target"]):
                            if endpoint not in visited:
                                visited.add(endpoint)
                                following.add(endpoint)
                frontier = following
                if not frontier:
                    break
            selected = [by_id[key] for key in sorted(visited) if key in by_id]
        else:
            selected, related = [], []
    else:
        selected, related = list(nodes), list(edges)

    if query is not None:
        needle = query.casefold()
        selected = [
            row
            for row in selected
            if needle in row["label"].casefold()
            or needle in row["path"].casefold()
            or needle in row["kind"].casefold()
        ]
        keep = {row["id"] for row in selected}
        related = [edge for edge in related if edge["source"] in keep and edge["target"] in keep]

    truncated = len(selected) > MAX_RESULTS or len(related) > MAX_EDGES
    return {
        "results": selected[:MAX_RESULTS],
        "edges": related[:MAX_EDGES],
        "truncated": truncated,
    }


__all__ = [
    "MAX_DEPTH",
    "MAX_EDGES",
    "MAX_QUERY_CHARS",
    "MAX_RESULTS",
    "MapProjectionError",
    "opaque_repo_id",
    "parse_depth",
    "parse_node",
    "parse_query",
    "parse_view",
    "project",
    "snapshot_view",
]

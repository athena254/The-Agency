"""Pure normalization contract for Graphify ``graph.json`` snapshots.

No process execution, storage or API wiring: a validated extractor payload is
turned into a deterministic, canonically ordered dict. Path guards are reused
from the Forge inspection gate rather than reimplemented here.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from agency.forge.inspection import _rejects_for_name

SUPPORTED_SCHEMA_VERSION = 1
MAX_GRAPH_BYTES = 8 * 1024 * 1024

Confidence = Literal["extracted", "inferred", "unknown"]

_LOCATION_RE = re.compile(r"L(\d+)")


class GraphValidationError(ValueError):
    """An extractor payload violates the Forge snapshot contract."""


def normalize_edge_confidence(raw: object) -> Confidence:
    """Collapse upstream confidence spellings to the three Forge tiers."""
    if not isinstance(raw, str):
        return "unknown"
    value = raw.strip().lower()
    if value == "extracted":
        return "extracted"
    if value == "inferred":
        return "inferred"
    return "unknown"


def _parse_line(raw: object) -> int | None:
    """Accept the pinned ``source_location`` (``L3``) and legacy int ``line``."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw if raw >= 1 else None
    if isinstance(raw, str):
        match = _LOCATION_RE.fullmatch(raw.strip())
        if match is not None:
            line = int(match.group(1))
            return line if line >= 1 else None
    return None


def _opaque_id(raw_id: str, path: str, label: str, kind: str, line: int | None) -> str:
    identity = "\x1f".join((path, label, kind, str(line or ""), raw_id))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def normalize_graph(
    payload: object,
    *,
    max_bytes: int = MAX_GRAPH_BYTES,
    pinned_version: str | None = None,
) -> dict[str, Any]:
    """Validate and canonically normalize one extractor payload.

    Raises :class:`GraphValidationError` for malformed, oversized, out-of-root,
    dangling or wrong-producer data. Unknown upstream fields are dropped.
    """
    if not isinstance(payload, dict):
        raise GraphValidationError("graph payload must be an object")
    size = len(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))
    if size > max_bytes:
        raise GraphValidationError(f"graph output exceeds size cap: {size} > {max_bytes}")

    metadata = payload.get("graph")
    if not isinstance(metadata, dict):
        raise GraphValidationError("graph metadata object is required")
    schema_version = metadata.get("schema_version")
    if type(schema_version) is not int or schema_version != SUPPORTED_SCHEMA_VERSION:
        raise GraphValidationError(f"unknown graph schema_version: {schema_version!r}")
    graphify_version = metadata.get("graphify_version", "")
    if not isinstance(graphify_version, str):
        raise GraphValidationError("graphify_version must be a string")
    if pinned_version is not None and graphify_version != pinned_version:
        raise GraphValidationError("graphify version does not match pinned version")

    raw_nodes = payload.get("nodes")
    raw_edges = payload.get("links", payload.get("edges"))
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise GraphValidationError("nodes and links must be arrays")

    nodes: list[dict[str, Any]] = []
    id_map: dict[str, str] = {}
    for raw in raw_nodes:
        if not isinstance(raw, dict):
            raise GraphValidationError("node must be an object")
        raw_id = raw.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            raise GraphValidationError("node id must be a non-empty string")
        if raw_id in id_map:
            raise GraphValidationError(f"duplicate node id: {raw_id}")
        label = raw.get("label", "")
        kind = raw.get("file_type") or raw.get("kind") or ""
        if not isinstance(label, str) or not isinstance(kind, str):
            raise GraphValidationError("node label and kind must be strings")
        path = raw.get("source_file") or raw.get("path") or raw.get("file") or ""
        if not isinstance(path, str):
            raise GraphValidationError("node path must be a string")
        if path:
            reason = _rejects_for_name(path)
            if reason is not None:
                raise GraphValidationError(f"invalid node path ({reason})")
            path = "/".join(
                part for part in path.replace("\\", "/").split("/") if part not in ("", ".")
            )
        line = _parse_line(raw.get("source_location"))
        if line is None:
            line = _parse_line(raw.get("line"))
        opaque = _opaque_id(raw_id, path, label, kind, line)
        id_map[raw_id] = opaque
        nodes.append({"id": opaque, "label": label, "kind": kind, "path": path, "line": line})

    edges: list[dict[str, Any]] = []
    for raw in raw_edges:
        if not isinstance(raw, dict):
            raise GraphValidationError("edge must be an object")
        source, target = raw.get("source"), raw.get("target")
        if source not in id_map or target not in id_map:
            raise GraphValidationError("edge endpoint is not a known node id")
        relation = raw.get("relation", "")
        if not isinstance(relation, str):
            raise GraphValidationError("edge relation must be a string")
        edges.append(
            {
                "source": id_map[source],
                "target": id_map[target],
                "relation": relation,
                "confidence": normalize_edge_confidence(raw.get("confidence")),
            }
        )

    nodes.sort(key=lambda n: (n["path"], n["label"], n["kind"], n["line"] or 0, n["id"]))
    edges.sort(key=lambda e: (e["source"], e["target"], e["relation"], e["confidence"]))
    canonical = json.dumps(
        {
            "schema_version": SUPPORTED_SCHEMA_VERSION,
            "graphify_version": graphify_version,
            "nodes": nodes,
            "edges": edges,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return {
        "schema_version": SUPPORTED_SCHEMA_VERSION,
        "graphify_version": graphify_version,
        "nodes": nodes,
        "edges": edges,
        "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


__all__ = [
    "MAX_GRAPH_BYTES",
    "SUPPORTED_SCHEMA_VERSION",
    "GraphValidationError",
    "normalize_edge_confidence",
    "normalize_graph",
]

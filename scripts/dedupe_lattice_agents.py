"""Dedupe duplicated AGENT nodes in a Lattice SQLite DB (LT-48 follow-up).

Dry-run by default: analyses and prints a JSON report, writes nothing.
``--apply`` first takes a consistent timestamped backup (SQLite backup API,
sibling ``<db>.<timestamp>.bak``) and refuses to proceed if the backup
cannot be created; only then does it rewire edges onto canonical nodes and
delete the duplicate AGENT nodes.

Duplicate classes (canonical identity):

* ``agent_id`` — nodes sharing the same ``agent_id`` property (exact
  duplicates from the pre-dedupe create path).
* ``seed:<domain>`` — singleton default-domain seed nodes: ``agent_type``
  is one of the approved default domains and ``capabilities`` is exactly
  ``[<domain>, "respond"]``. Historically every Butler legacy-seed start
  minted a fresh UUID ``agent_id`` for these singletons
  (``butler/service.py`` ``_seed_legacy_agents``), so grouping by
  ``agent_id`` alone finds none of them; the seed signature is the
  canonical identity those duplicates actually share. Exactly one node
  per domain should exist.

Events referencing duplicate nodes are reported only, never rewritten:
the event log is an append-only hash chain, so history stays attached to
the original node ids while the canonical node absorbs the identity.

Usage (pass a COPY of the live DB until you mean to apply):

    python scripts/dedupe_lattice_agents.py --db <path-to-lattice.db>
    python scripts/dedupe_lattice_agents.py --db <path-to-lattice.db> --apply
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agency.lattice.api import Lattice
from agency.lattice.models import LatticeConfig, NodeType

SEED_DOMAINS = frozenset({"coding", "personal", "work", "business", "research"})
ACTOR = "dedupe-migration"


def _seed_key(properties: dict[str, Any]) -> str | None:
    agent_type = properties.get("agent_type")
    capabilities = properties.get("capabilities")
    if (
        isinstance(agent_type, str)
        and agent_type in SEED_DOMAINS
        and capabilities == [agent_type, "respond"]
    ):
        return f"seed:{agent_type}"
    return None


def _order_key(node: dict[str, Any]) -> tuple[str, str]:
    return (str(node.get("created_at") or ""), str(node.get("id") or ""))


def _node_sort(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(nodes, key=_order_key)


def canonical_groups(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group AGENT ``nodes`` by canonical identity; return duplicate groups.

    Each group keeps the earliest-created node as canonical. A node already
    removed as a duplicate in an earlier (agent_id) group is excluded from
    later (seed) groups so a node is never both canonical and duplicate.
    """
    groups: list[dict[str, Any]] = []
    removed: set[str] = set()

    def _add(kind: str, key: str, members: list[dict[str, Any]]) -> None:
        ordered = _node_sort([n for n in members if str(n["id"]) not in removed])
        if len(ordered) < 2:
            return
        canonical, duplicates = ordered[0], ordered[1:]
        for dup in duplicates:
            removed.add(str(dup["id"]))
        groups.append(
            {
                "kind": kind,
                "key": key,
                "canonical_node_id": str(canonical["id"]),
                "canonical_agent_id": canonical["properties"].get("agent_id"),
                "duplicate_node_ids": [str(d["id"]) for d in duplicates],
                "duplicate_count": len(duplicates),
                "created_order": [str(d.get("created_at") or "") for d in ordered],
            }
        )

    by_agent_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_seed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        properties = node.get("properties") or {}
        agent_id = properties.get("agent_id")
        if isinstance(agent_id, str) and agent_id.strip():
            by_agent_id[agent_id].append(node)
        seed_key = _seed_key(properties)
        if seed_key is not None:
            by_seed[seed_key].append(node)

    for agent_id in sorted(by_agent_id):
        _add("agent_id", agent_id, by_agent_id[agent_id])
    for seed_key in sorted(by_seed):
        _add("seed", seed_key, by_seed[seed_key])
    return groups


def _removal_map(groups: list[dict[str, Any]]) -> dict[str, str]:
    """duplicate node id -> canonical node id."""
    mapping: dict[str, str] = {}
    for group in groups:
        for dup_id in group["duplicate_node_ids"]:
            mapping[dup_id] = group["canonical_node_id"]
    return mapping


async def analyse(lattice: Lattice) -> dict[str, Any]:
    """Build the dedupe report for the lattice's current AGENT nodes."""
    nodes: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = await lattice.find_nodes(NodeType.AGENT, limit=1000, offset=offset)
        nodes.extend(page)
        if len(page) < 1000:
            break
        offset += len(page)

    groups = canonical_groups(nodes)
    removal = _removal_map(groups)

    edge_ids: set[str] = set()
    event_refs = 0
    for dup_id in removal:
        for edge in await lattice.get_edges(dup_id):
            edge_ids.add(str(edge["id"]))
        event_refs += len(await lattice.get_audit_trail(dup_id))

    ungroupable = sum(
        1
        for n in nodes
        if not (n.get("properties") or {}).get("agent_id")
        and _seed_key(n.get("properties") or {}) is None
    )
    return {
        "agent_nodes_total": len(nodes),
        "groups": groups,
        "duplicate_groups": len(groups),
        "duplicates_removable": len(removal),
        "edges_referencing_duplicates": len(edge_ids),
        "events_referencing_duplicates": event_refs,
        "ungroupable_agent_nodes": ungroupable,
        "notes": [
            "events are report-only (append-only hash chain); canonical node absorbs identity",
            "seed groups are singleton default-domain seeds with ephemeral historical agent_ids",
        ],
    }


async def apply_report(lattice: Lattice, report: dict[str, Any]) -> dict[str, Any]:
    """Rewire edges onto canonical nodes, dedupe identical edges, delete dups."""
    removal = _removal_map(report["groups"])
    before = await lattice.get_agent_count()

    def _canon(node_id: str) -> str:
        return removal.get(node_id, node_id)

    seen_signatures: set[tuple[str, str, str, str]] = set()
    canonicals = {str(g["canonical_node_id"]) for g in report["groups"]}
    for canonical_id in canonicals:
        for edge in await lattice.get_edges(canonical_id):
            seen_signatures.add(
                (
                    str(edge["source_id"]),
                    str(edge["target_id"]),
                    str(edge["edge_type"]),
                    json.dumps(edge.get("properties") or {}, sort_keys=True),
                )
            )

    edges_rewired = 0
    edges_dropped = 0
    for dup_id in list(removal):
        for edge in await lattice.get_edges(dup_id):
            source_id = _canon(str(edge["source_id"]))
            target_id = _canon(str(edge["target_id"]))
            properties = dict(edge.get("properties") or {})
            await lattice.remove_edge(str(edge["id"]), actor=ACTOR)
            if source_id == target_id:
                edges_dropped += 1
                continue
            signature = (
                source_id,
                target_id,
                str(edge["edge_type"]),
                json.dumps(properties, sort_keys=True),
            )
            if signature in seen_signatures:
                edges_dropped += 1
                continue
            seen_signatures.add(signature)
            await lattice.add_edge(
                source_id, target_id, str(edge["edge_type"]), properties, actor=ACTOR
            )
            edges_rewired += 1

    nodes_deleted = 0
    for dup_id in removal:
        if await lattice.delete_node(dup_id, actor=ACTOR):
            nodes_deleted += 1

    return {
        "before": before,
        "after": await lattice.get_agent_count(),
        "nodes_deleted": nodes_deleted,
        "edges_rewired": edges_rewired,
        "edges_dropped_or_deduped": edges_dropped,
    }


def make_backup(db_path: Path) -> Path:
    """Create a consistent timestamped sibling backup via the SQLite backup API."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = db_path.with_name(f"{db_path.name}.{stamp}.bak")
    source = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    try:
        destination = sqlite3.connect(str(backup_path))
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    if not backup_path.exists() or backup_path.stat().st_size == 0:
        raise RuntimeError(f"backup verification failed for {backup_path}")
    return backup_path


async def _run(db_path: Path, apply: bool) -> dict[str, Any]:
    backup_path: Path | None = None
    if apply:
        # Backup FIRST (before the store is opened at all); make_backup
        # raises—and --apply aborts—if a verified copy cannot be created.
        backup_path = make_backup(db_path)
    lattice = Lattice(config=LatticeConfig(backend="sqlite", sqlite_path=str(db_path)))
    await lattice.initialize()
    try:
        report = await analyse(lattice)
        report["db"] = str(db_path)
        report["dry_run"] = not apply
        if backup_path is not None:
            report["backup"] = str(backup_path)
        if apply:
            report["apply"] = await apply_report(lattice, report)
        return report
    finally:
        await lattice.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, help="Path to lattice SQLite DB (no default).")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the dedupe (requires a verified backup first). Default is dry-run.",
    )
    args = parser.parse_args(argv)

    db_path = Path(args.db).resolve()
    if not db_path.is_file():
        print(f"error: --db not found: {db_path}", file=sys.stderr)
        return 2
    # Keep stdout machine-parseable: silence agency structlog for the CLI run
    # (restored afterwards; library/test imports of analyse() are unaffected).
    import structlog

    previous_config = structlog.get_config()
    structlog.configure(
        processors=[lambda _logger, _method, event: event],
        logger_factory=lambda *args, **kwargs: structlog.ReturnLogger(),
        cache_logger_on_first_use=False,
    )
    try:
        report = asyncio.run(_run(db_path, apply=args.apply))
    except Exception as exc:  # noqa: BLE001 — CLI surface: report and exit nonzero.
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        structlog.configure(**previous_config)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

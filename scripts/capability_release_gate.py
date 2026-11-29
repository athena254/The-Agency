#!/usr/bin/env python3
"""Reconcile active Lattice agent nodes to canonical capability identities.

Read-only by default (``--dry-run``); ``--write`` applies the deterministic
release policy through ``Lattice.update_node`` so every change carries an
audited ``node_updated`` event with ``prior_state``. Unknown agent types,
inactive nodes and non-agent nodes are never touched (fail closed).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from agency.lattice.api import Lattice
from agency.lattice.models import LatticeConfig, NodeType

PAGE_SIZE = 500
UNCLASSIFIED = "unclassified"
EVIDENCE_FIELD = "release_gate_evidence"

# Single source of truth for both the report buckets and the write patches.
POLICY: dict[str, dict[str, Any]] = {
    **{
        name: {"status": "active", "reconciled_to": f"{name}-agent"}
        for name in ("research", "work", "coding", "personal", "business")
    },
    "forge": {"status": "active", "reconciled_to": "blacksmith"},
    **{
        name: {"status": "quarantined", "decision": "historical-only", "reconciled_to": ""}
        for name in ("general", "memory", "test")
    },
}


async def generate_report(
    db_path: str, actor: str, evidence: str, *, write: bool
) -> dict[str, Any]:
    """Enumerate active agent nodes and apply the release policy if requested."""
    buckets: dict[str, dict[str, Any]] = {
        name: {**fields, "node_ids": []} for name, fields in POLICY.items()
    }
    buckets[UNCLASSIFIED] = {"node_ids": []}
    updated: list[str] = []

    lattice = Lattice(LatticeConfig(backend="sqlite", sqlite_path=db_path))
    await lattice.initialize()
    try:
        offset = 0
        while True:
            page = await lattice.find_nodes(NodeType.AGENT, limit=PAGE_SIZE, offset=offset)
            if not page:
                break
            for node in page:
                properties = node.get("properties") or {}
                if properties.get("status") != "active":
                    continue
                agent_type = properties.get("agent_type")
                if not isinstance(agent_type, str) or agent_type not in POLICY:
                    buckets[UNCLASSIFIED]["node_ids"].append(node["id"])
                    continue

                fields = POLICY[agent_type]
                buckets[agent_type]["node_ids"].append(node["id"])
                # Compare only policy fields: a new evidence string alone must
                # not produce a second audited update on a rerun.
                if all(properties.get(key) == value for key, value in fields.items()):
                    continue
                if write:
                    patch = {**fields, EVIDENCE_FIELD: evidence}
                    if not await lattice.update_node(node["id"], patch, actor=actor):
                        raise RuntimeError(f"node vanished before update: {node['id']}")
                updated.append(node["id"])
            offset += len(page)
            if len(page) < PAGE_SIZE:
                break
    finally:
        await lattice.close()

    for bucket in buckets.values():
        bucket["node_ids"].sort()
    updated.sort()
    active_agents = sum(len(bucket["node_ids"]) for bucket in buckets.values())
    return {
        "db": db_path,
        "actor": actor,
        "evidence": evidence,
        "mode": "write" if write else "dry-run",
        "dry_run": not write,
        "counts": {
            "active_agents": active_agents,
            "updates": len(updated),
            "by_bucket": {name: len(bucket["node_ids"]) for name, bucket in buckets.items()},
        },
        "buckets": buckets,
        "updated_node_ids": updated,
    }


def run_gate(db_path: str | Path, actor: str, evidence: str, *, write: bool) -> dict[str, Any]:
    """Synchronous entry point shared by the CLI and tests."""
    return asyncio.run(generate_report(str(db_path), actor, evidence, write=write))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile legacy Lattice agents.")
    parser.add_argument("--db", default="data/lattice.db", help="Lattice SQLite database path.")
    parser.add_argument("--actor", required=True, help="Actor recorded on update events.")
    parser.add_argument("--evidence", required=True, help="Release evidence for the gate run.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Report only (default).")
    mode.add_argument("--write", action="store_true", help="Apply the policy to the database.")
    args = parser.parse_args(argv)

    if not args.actor.strip() or not args.evidence.strip():
        parser.error("--actor and --evidence must be non-empty")
    if not Path(args.db).is_file():
        print(f"ERROR: lattice database not found: {args.db}", file=sys.stderr)
        return 2

    # Lattice's structlog writes INFO lines to stdout by default; keep stdout
    # reserved for the JSON report.
    with contextlib.redirect_stdout(sys.stderr):
        report = run_gate(args.db, args.actor, args.evidence, write=args.write)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

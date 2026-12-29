"""Tests for scripts/dedupe_lattice_agents.py (LT-48 follow-up, part C).

Synthetic duplication is built in a tmp lattice DB only: historical Butler
legacy seeds (distinct ephemeral agent_ids, same singleton seed signature)
plus exact agent_id duplicates inserted through the raw backend (the
pre-dedupe create path). No live DB is touched.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from agency.lattice.api import Lattice
from agency.lattice.models import LatticeConfig, NodeType

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "dedupe_lattice_agents.py"


@pytest_asyncio.fixture
async def lattice(tmp_path: Path) -> Lattice:
    instance = Lattice(
        config=LatticeConfig(backend="sqlite", sqlite_path=str(tmp_path / "lattice.db"))
    )
    await instance.initialize()
    yield instance
    await instance.close()


async def _seed_legacy_style(lattice: Lattice, agent_id: str, domain: str) -> str:
    """Historical behaviour: distinct agent_id per registration, same signature."""
    return await lattice.register_agent(agent_id, domain, [domain, "respond"])


@pytest.mark.asyncio
async def test_dry_run_reports_historical_seed_and_agent_id_duplicates(
    lattice: Lattice,
) -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import dedupe_lattice_agents as dedupe

    # 3 historical Butler-style seeds for research (distinct ephemeral ids).
    for i in range(3):
        await _seed_legacy_style(lattice, f"ephemeral-{i}", "research")
    # 2 exact agent_id duplicates via the raw backend (pre-dedupe create path).
    for _ in range(2):
        await lattice.backend.create_node(
            NodeType.AGENT,
            {
                "agent_id": "agent-dup",
                "agent_type": "worker",
                "capabilities": ["code"],
                "status": "active",
            },
            actor="tester",
        )
    assert await lattice.get_agent_count() == 5

    report = await dedupe.analyse(lattice)

    assert report["agent_nodes_total"] == 5
    # research seed group: 2 removable; agent-dup group: 1 removable.
    assert report["duplicates_removable"] == 3
    kinds = {(g["kind"], g["key"]) for g in report["groups"]}
    assert ("seed", "seed:research") in kinds
    assert ("agent_id", "agent-dup") in kinds
    # Events are report-only: each duplicate node has a node_created event.
    assert report["events_referencing_duplicates"] >= 3


@pytest.mark.asyncio
async def test_apply_rewires_edges_deletes_duplicates_and_is_idempotent(
    lattice: Lattice,
) -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import dedupe_lattice_agents as dedupe

    first = await _seed_legacy_style(lattice, "ephemeral-0", "coding")
    second = await _seed_legacy_style(lattice, "ephemeral-1", "coding")
    # Windows can give consecutive inserts the same timestamp. The defined
    # tie-break is the node ID, independent of registration order.
    nodes = [await lattice.get_node(node_id) for node_id in (first, second)]
    canonical, duplicate = [
        node["id"] for node in sorted(nodes, key=lambda n: (n["created_at"], n["id"]))
    ]
    task_id = await lattice.create_node(NodeType.TASK, {"status": "open", "title": "t"})
    await lattice.add_edge(task_id, duplicate, "depends_on", {"w": 1})
    await lattice.add_edge(task_id, canonical, "depends_on", {"w": 1})

    report = await dedupe.analyse(lattice)
    assert report["duplicates_removable"] == 1
    assert report["edges_referencing_duplicates"] == 1

    result = await dedupe.apply_report(lattice, report)
    assert result["nodes_deleted"] == 1
    assert result["before"] == 2
    assert result["after"] == 1
    assert await lattice.get_agent_count() == 1
    assert await lattice.get_node(duplicate) is None
    assert await lattice.get_node(canonical) is not None

    # The duplicate's edge was rewired onto the canonical node and deduped
    # against the identical pre-existing edge.
    canonical_edges = await lattice.get_edges(canonical)
    assert len(canonical_edges) == 1
    assert canonical_edges[0]["source_id"] == task_id

    # Second pass: nothing left to remove.
    second = await dedupe.analyse(lattice)
    assert second["duplicates_removable"] == 0


@pytest.mark.asyncio
async def test_distinct_agents_are_never_grouped(lattice: Lattice) -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import dedupe_lattice_agents as dedupe

    await lattice.register_agent("agent-a", "worker", ["code"])
    await lattice.register_agent("agent-b", "worker", ["code"])
    # Same type/capabilities but no singleton-seed signature: not a duplicate.
    await lattice.register_agent("agent-c", "research", ["research"])

    report = await dedupe.analyse(lattice)
    assert report["duplicates_removable"] == 0
    assert report["groups"] == []


def test_cli_dry_run_then_apply_with_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "lattice.db"

    async def build() -> None:
        instance = Lattice(config=LatticeConfig(backend="sqlite", sqlite_path=str(db_path)))
        await instance.initialize()
        await _seed_legacy_style(instance, "eph-1", "work")
        await _seed_legacy_style(instance, "eph-2", "work")
        await instance.close()

    import asyncio

    asyncio.run(build())

    dry = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db_path)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=120,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert '"duplicates_removable": 1' in dry.stdout
    # Dry-run created no backup and deleted nothing.
    assert not list(tmp_path.glob("*.bak"))

    applied = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db_path), "--apply"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=120,
        check=False,
    )
    assert applied.returncode == 0, applied.stderr
    assert '"after": 1' in applied.stdout
    backups = list(tmp_path.glob("*.bak"))
    assert len(backups) == 1 and backups[0].stat().st_size > 0

    again = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db_path), "--apply"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=120,
        check=False,
    )
    assert again.returncode == 0, again.stderr
    assert '"duplicates_removable": 0' in again.stdout


@pytest.mark.asyncio
async def test_concurrent_agent_registration_across_connections(lattice, tmp_path):
    import asyncio

    other = Lattice(
        config=LatticeConfig(backend="sqlite", sqlite_path=str(tmp_path / "lattice.db"))
    )
    await other.initialize()
    try:
        ids = await asyncio.gather(
            *[
                client.create_node(NodeType.AGENT, {"agent_id": "shared", key: True})
                for client, key in [(lattice, "first"), (other, "second")]
            ]
        )
        assert ids[0] == ids[1]
        assert await lattice.get_agent_count() == 1
        props = (await lattice.get_node(ids[0]))["properties"]
        assert props["first"] and props["second"]
    finally:
        await other.close()

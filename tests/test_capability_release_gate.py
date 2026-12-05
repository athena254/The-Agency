"""Tests for the deterministic capability release gate."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import capability_release_gate as gate

from agency.lattice.api import Lattice
from agency.lattice.models import LatticeConfig, NodeType

SEED_TYPES = (
    "research",
    "work",
    "coding",
    "personal",
    "business",
    "forge",
    "general",
    "memory",
    "test",
)
CANONICAL = ("research", "work", "coding", "personal", "business")
HISTORICAL = ("general", "memory", "test")


async def _seed(db: Path) -> dict[str, str]:
    lattice = Lattice(LatticeConfig(backend="sqlite", sqlite_path=str(db)))
    await lattice.initialize()
    ids: dict[str, str] = {}
    for agent_type in SEED_TYPES:
        ids[agent_type] = await lattice.create_node(
            NodeType.AGENT,
            {
                "agent_id": f"legacy-{agent_type}",
                "agent_type": agent_type,
                "capabilities": [],
                "status": "active",
            },
            actor="seed",
        )
    ids["inactive"] = await lattice.create_node(
        NodeType.AGENT, {"agent_type": "general", "status": "inactive"}, actor="seed"
    )
    ids["mystery"] = await lattice.create_node(
        NodeType.AGENT, {"agent_type": "mystery", "status": "active"}, actor="seed"
    )
    ids["task"] = await lattice.create_node(
        NodeType.TASK, {"agent_type": "general", "status": "active"}, actor="seed"
    )
    await lattice.close()
    return ids


@pytest.fixture
def seeded_db(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    db = tmp_path / "lattice.db"
    return db, asyncio.run(_seed(db))


def _snapshot(db: Path) -> tuple[list[tuple[str, str, str]], int]:
    with sqlite3.connect(db) as conn:
        nodes = conn.execute("SELECT id, properties, updated_at FROM nodes ORDER BY id").fetchall()
        events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    return nodes, events


def _properties(db: Path) -> dict[str, dict[str, Any]]:
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT id, properties FROM nodes").fetchall()
    return {node_id: json.loads(raw) for node_id, raw in rows}


def test_dry_run_reports_without_writing(seeded_db: tuple[Path, dict[str, str]]) -> None:
    db, ids = seeded_db
    before = _snapshot(db)

    report = gate.run_gate(db, "gate", "ev-1", write=False)

    assert report["dry_run"] is True
    assert report["mode"] == "dry-run"
    assert report["counts"]["active_agents"] == len(SEED_TYPES) + 1
    assert report["counts"]["updates"] == len(SEED_TYPES)
    assert report["buckets"][gate.UNCLASSIFIED]["node_ids"] == [ids["mystery"]]
    for name in SEED_TYPES:
        assert report["buckets"][name]["node_ids"] == [ids[name]]
    assert _snapshot(db) == before


def test_write_mode_applies_policy_and_appends_events(
    seeded_db: tuple[Path, dict[str, str]],
) -> None:
    db, ids = seeded_db

    report = gate.run_gate(db, "gate", "ev-1", write=True)

    assert report["counts"]["updates"] == len(SEED_TYPES)
    props = _properties(db)
    for name in CANONICAL:
        assert props[ids[name]]["reconciled_to"] == f"{name}-agent"
        assert props[ids[name]]["status"] == "active"
    assert props[ids["forge"]]["reconciled_to"] == "blacksmith"
    assert props[ids["forge"]]["status"] == "active"
    for name in HISTORICAL:
        assert props[ids[name]]["status"] == "quarantined"
        assert props[ids[name]]["decision"] == "historical-only"
        assert props[ids[name]]["reconciled_to"] == ""

    for control in ("inactive", "mystery", "task"):
        assert "reconciled_to" not in props[ids[control]]
        assert "decision" not in props[ids[control]]
    assert props[ids["inactive"]]["status"] == "inactive"
    assert props[ids["task"]]["status"] == "active"

    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT target_id, payload, prior_state FROM events "
            "WHERE event_type = 'node_updated' AND actor = 'gate'"
        ).fetchall()
    assert len(rows) == len(SEED_TYPES)
    assert {row[0] for row in rows} == {ids[name] for name in SEED_TYPES}
    for _target, payload, prior in rows:
        assert json.loads(payload)["properties"][gate.EVIDENCE_FIELD] == "ev-1"
        assert json.loads(prior)["status"] == "active"


def test_rerun_is_idempotent(seeded_db: tuple[Path, dict[str, str]]) -> None:
    db, _ids = seeded_db
    gate.run_gate(db, "gate", "ev-1", write=True)
    first = _snapshot(db)

    second = gate.run_gate(db, "gate", "ev-2", write=True)

    assert second["counts"]["updates"] == 0
    assert _snapshot(db) == first


def test_main_prints_json_and_defaults_to_dry_run(
    seeded_db: tuple[Path, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    db, _ids = seeded_db
    assert gate.main(["--db", str(db), "--actor", "cli", "--evidence", "ticket"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] is True
    assert report["actor"] == "cli"
    assert report["counts"]["updates"] == len(SEED_TYPES)

    assert gate.main(["--db", str(db), "--actor", "cli", "--evidence", "ticket", "--write"]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is False


def test_main_refuses_missing_db(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = gate.main(
        [
            "--db",
            str(tmp_path / "missing.db"),
            "--actor",
            "cli",
            "--evidence",
            "ticket",
            "--write",
        ]
    )
    assert code == 2
    assert "not found" in capsys.readouterr().err

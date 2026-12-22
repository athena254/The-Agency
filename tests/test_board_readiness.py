"""Tests for Task 10a: Agent inventory readiness verification."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agency.factory.manager import AgentManager, InstalledAgent
from agency.kernel.identity import IdentitySource, Role


def _init_prompt_db(path: Path, rows: list[tuple[str, str, str, str, str, str, str]]) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE prompts (prompt_id TEXT, version TEXT, name TEXT, description TEXT, "
        "domain TEXT, kind TEXT, body TEXT, provenance TEXT, status TEXT)"
    )
    conn.executemany(
        "INSERT INTO prompts(prompt_id, version, name, description, domain, kind, body, provenance, status) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def _init_factory_db(path: Path, rows: list[tuple[str, str, str, str, str, str]]) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE blueprints (blueprint_id TEXT, version TEXT, status TEXT, "
        "role TEXT, identity_source TEXT, prompts_json TEXT)"
    )
    conn.executemany(
        "INSERT INTO blueprints(blueprint_id, version, status, role, identity_source, prompts_json) "
        "VALUES (?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def test_unavailable_skipped(tmp_path: Path) -> None:
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"

    _init_prompt_db(
        prompts_db,
        [
            ("ok-prompt-1", "1.0.0", "Good Agent", "", "eng", "PACK", "body", "p", "PUBLISHED"),
            ("draft-prompt-1", "0.0.0", "Draft Agent", "", "eng", "PACK", "body", "p", "DRAFT"),
            ("base-bp", "1.0.0", "BP Prompt", "", "coding", "BASE", "body", "p", "PUBLISHED"),
        ],
    )
    _init_factory_db(
        factory_db,
        [
            (
                "bp-agent",
                "1.0.0",
                "ACTIVE",
                "domain",
                "factory_blueprint",
                json.dumps([["base-bp", "1.0.0"]]),
            )
        ],
    )

    agents = [
        # Ready via PUBLISHED prompt matched by name
        InstalledAgent(
            id="good-agent",
            name="Good Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="pak:eng/good-agent",
            path="missing/file.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
        # Ready via alternate valid ACTIVE factory blueprint
        InstalledAgent(
            id="bp-agent",
            name="BP Agent",
            version="1.0.0",
            domain="coding",
            prompt_id="bp-agent",
            path="missing/bp.md",
            role=Role.DOMAIN,
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
        ),
        # Skipped: missing prompt
        InstalledAgent(
            id="missing-prompt",
            name="No Such Prompt",
            version="1.0.0",
            domain="eng",
            prompt_id="pak:eng/none",
            path="missing/none.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
        # Skipped: DRAFT prompt only (not published)
        InstalledAgent(
            id="draft-only",
            name="Draft Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="pak:eng/draft",
            path="missing/draft.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
        # Skipped: unclassified role
        InstalledAgent(
            id="unclassified-agent",
            name="Good Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="ok-prompt-1",
            path="missing/uncls.md",
            role=Role.UNCLASSIFIED,
            identity_source=IdentitySource.UNKNOWN,
        ),
        # Skipped: revoked
        InstalledAgent(
            id="revoked-agent",
            name="Good Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="ok-prompt-1",
            path="missing/rev.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
        # Skipped: expired grant
        InstalledAgent(
            id="expired-agent",
            name="Good Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="ok-prompt-1",
            path="missing/exp.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
        # Skipped: duplicate ID
        InstalledAgent(
            id="good-agent",
            name="Good Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="ok-prompt-1",
            path="missing/dup.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
        # Skipped: unavailable model
        InstalledAgent(
            id="no-model-agent",
            name="Good Agent",
            version="1.0.0",
            domain="eng",
            prompt_id="ok-prompt-1",
            path="missing/nomodel.md",
            role=Role.SPECIALIZED,
            identity_source=IdentitySource.APPROVED_MANIFEST,
        ),
    ]
    AgentManager(path=manifest).save(agents)

    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    report = evaluate_readiness(
        manifest_path=manifest,
        prompts_db=prompts_db,
        factory_db=factory_db,
        repo_root=tmp_path,
        revoked_ids={"revoked-agent"},
        grant_expiries={"expired-agent": past},
        model_available={"no-model-agent": False},
        registered_ids={
            "good-agent",
            "bp-agent",
            "revoked-agent",
            "expired-agent",
            "no-model-agent",
        },
        active_ids={"good-agent"},
    )

    assert report["counts"]["manifest"] == 9
    assert report["counts"]["installed"] == 8  # distinct valid IDs
    assert report["counts"]["registered"] == 5
    assert report["counts"]["ready"] == 2
    assert report["counts"]["actively_executing"] == 1
    assert sorted(report["ready_ids"]) == ["bp-agent", "good-agent"]

    reasons = {item["agent_id"]: item["reason"] for item in report["skipped"]}
    assert reasons["missing-prompt"] == "prompt_not_found"
    assert reasons["draft-only"] == "prompt_not_published"
    assert reasons["unclassified-agent"] == "role_unclassified"
    assert reasons["revoked-agent"] == "revoked"
    assert reasons["expired-agent"] == "grant_expired"
    assert reasons["no-model-agent"] == "model_unavailable"
    assert report["duplicate_ids"] == ["good-agent"]

    # CLI exits nonzero when below --minimum.
    proc = subprocess.run(
        [
            sys.executable,
            "scripts/board_readiness.py",
            "--manifest",
            str(manifest),
            "--prompts-db",
            str(prompts_db),
            "--factory-db",
            str(factory_db),
            "--minimum",
            "6",
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    parsed = json.loads(proc.stdout)
    assert parsed["counts"]["ready"] == 5

    assert parsed["counts"]["verified_executable"] == 0
    assert parsed["counts"]["prompt_candidates"] == 5

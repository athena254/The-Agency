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
    # The duplicated good-agent is rejected entirely (not just its repeat),
    # so only bp-agent remains ready.
    assert report["counts"]["ready"] == 1
    assert report["counts"]["actively_executing"] == 1
    assert sorted(report["ready_ids"]) == ["bp-agent"]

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
    # Duplicated IDs are rejected entirely, so the CLI reports 4 candidates:
    # bp-agent, revoked-agent, expired-agent and no-model-agent.
    assert parsed["counts"]["ready"] == 4

    assert parsed["counts"]["verified_executable"] == 0
    assert parsed["counts"]["prompt_candidates"] == 4


def _future_iso() -> str:
    return (datetime.now(UTC) + timedelta(hours=1)).isoformat()


def _agent(
    agent_id: str,
    *,
    name: str | None = None,
    version: str = "1.0.0",
    prompt_id: str | None = None,
    role: Role = Role.SPECIALIZED,
    identity_source: IdentitySource = IdentitySource.APPROVED_MANIFEST,
) -> InstalledAgent:
    return InstalledAgent(
        id=agent_id,
        name=name or agent_id,
        version=version,
        domain="eng",
        prompt_id=prompt_id or f"pak:eng/{agent_id}",
        path="missing/file.md",
        role=role,
        identity_source=identity_source,
    )


def test_duplicate_id_is_rejected_from_every_list(tmp_path: Path) -> None:
    """A repeated manifest ID must not stay a candidate or executable.

    The first occurrence used to stay ready while only the repeat was skipped.
    """
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"
    _init_prompt_db(
        prompts_db,
        [("shared-prompt", "1.0.0", "Shared Agent", "", "eng", "PACK", "body", "p", "PUBLISHED")],
    )
    _init_factory_db(factory_db, [])
    AgentManager(path=manifest).save(
        [
            _agent("dup-agent", name="Shared Agent"),
            _agent("dup-agent", name="Shared Agent"),
        ]
    )

    report = evaluate_readiness(
        manifest_path=manifest,
        prompts_db=prompts_db,
        factory_db=factory_db,
        repo_root=tmp_path,
        grant_expiries={"dup-agent": _future_iso()},
        model_available={"dup-agent": True},
        healthy_ids={"dup-agent": True},
        registered_ids={"dup-agent"},
    )

    assert report["duplicate_ids"] == ["dup-agent"]
    assert "dup-agent" not in report["ready_ids"]
    assert "dup-agent" not in report["verified_ids"]
    assert report["counts"]["prompt_candidates"] == 0
    assert report["counts"]["verified_executable"] == 0


def test_fixture_identity_source_is_not_approved(tmp_path: Path) -> None:
    """FIXTURE identities are readable but never admitted to live work.

    The audit used to reject only UNKNOWN, so FIXTURE passed even though
    ``identity_admission.APPROVED_LIVE_SOURCES`` does not include it.
    """
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"
    _init_prompt_db(
        prompts_db,
        [("fixture-prompt", "1.0.0", "Fixture Agent", "", "eng", "PACK", "body", "p", "PUBLISHED")],
    )
    _init_factory_db(factory_db, [])
    AgentManager(path=manifest).save(
        [
            _agent(
                "fixture-agent",
                name="Fixture Agent",
                prompt_id="fixture-prompt",
                identity_source=IdentitySource.FIXTURE,
            )
        ]
    )

    report = evaluate_readiness(
        manifest_path=manifest,
        prompts_db=prompts_db,
        factory_db=factory_db,
        repo_root=tmp_path,
        grant_expiries={"fixture-agent": _future_iso()},
        model_available={"fixture-agent": True},
        healthy_ids={"fixture-agent": True},
        registered_ids={"fixture-agent"},
    )

    reasons = {item["agent_id"]: item["reason"] for item in report["skipped"]}
    assert reasons["fixture-agent"] == "identity_source_unapproved"
    assert "fixture-agent" not in report["ready_ids"]
    assert "fixture-agent" not in report["verified_ids"]
    assert report["counts"]["verified_executable"] == 0


def test_active_blueprint_with_draft_prompt_ref_is_not_executable(tmp_path: Path) -> None:
    """An ACTIVE blueprint only counts when its prompt refs are PUBLISHED.

    The audit used to trust the blueprint status alone.
    """
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"
    _init_prompt_db(
        prompts_db,
        [("bp-prompt", "1.0.0", "BP Prompt", "", "coding", "BASE", "body", "p", "DRAFT")],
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
                json.dumps([["bp-prompt", "1.0.0"]]),
            )
        ],
    )
    AgentManager(path=manifest).save(
        [
            _agent(
                "bp-agent",
                name="BP Agent",
                prompt_id="bp-agent",
                role=Role.DOMAIN,
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
            )
        ]
    )

    report = evaluate_readiness(
        manifest_path=manifest,
        prompts_db=prompts_db,
        factory_db=factory_db,
        repo_root=tmp_path,
        grant_expiries={"bp-agent": _future_iso()},
        model_available={"bp-agent": True},
        healthy_ids={"bp-agent": True},
        registered_ids={"bp-agent"},
    )

    assert "bp-agent" not in report["verified_ids"]
    assert report["counts"]["verified_executable"] == 0
    reasons = {item["agent_id"]: item["reason"] for item in report["skipped"]}
    assert reasons["bp-agent"] == "prompt_not_published"


def test_cli_list_ids_separates_candidates_from_executables(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """``--list-ids`` prints candidate and executable IDs separately, opt-in."""
    import scripts.board_readiness as readiness

    def fake_evaluate(**_kwargs):
        return {
            "counts": {
                "verified_executable": 1,
                "prompt_candidates": 2,
                "trial_registrations": 0,
                "manifest": 2,
                "installed": 2,
                "registered": 1,
                "eligible": 2,
                "ready": 2,
                "actively_executing": 0,
            },
            "resolution_modes": {},
            "skip_reasons": {},
            "duplicate_ids": [],
            "verified_ids": ["exec-agent"],
            "ready_ids": ["cand-agent", "exec-agent"],
            "skipped": [],
        }

    monkeypatch.setattr(readiness, "evaluate_readiness", fake_evaluate)

    # Exit code follows verified_executable >= --minimum.
    assert readiness.main(["--minimum", "1", "--list-ids"]) == 0
    out = capsys.readouterr().out
    assert "CANDIDATE cand-agent" in out
    assert "CANDIDATE exec-agent" in out
    assert "EXECUTABLE exec-agent" in out
    assert "EXECUTABLE cand-agent" not in out

    assert readiness.main(["--minimum", "2", "--list-ids"]) == 1
    capsys.readouterr()

    # IDs stay out of the default output (the canonical run has hundreds).
    assert readiness.main(["--minimum", "1"]) == 0
    plain = capsys.readouterr().out
    assert "CANDIDATE" not in plain
    assert "EXECUTABLE" not in plain


def test_exact_published_prompt_verifies_only_with_all_inputs(tmp_path: Path) -> None:
    """Positive control: exact prompt + registered + grant + model + health."""
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"
    _init_prompt_db(
        prompts_db,
        [("exact-prompt", "1.0.0", "Exact Agent", "", "eng", "PACK", "body", "p", "PUBLISHED")],
    )
    _init_factory_db(factory_db, [])
    AgentManager(path=manifest).save(
        [_agent("exact-agent", name="Exact Agent", prompt_id="exact-prompt", role=Role.DOMAIN)]
    )

    common = {
        "manifest_path": manifest,
        "prompts_db": prompts_db,
        "factory_db": factory_db,
        "repo_root": tmp_path,
        "grant_expiries": {"exact-agent": _future_iso()},
        "model_available": {"exact-agent": True},
        "healthy_ids": {"exact-agent": True},
        "registered_ids": {"exact-agent"},
    }
    report = evaluate_readiness(**common)

    assert report["verified_ids"] == ["exact-agent"]
    assert report["counts"]["verified_executable"] == 1

    # Every verified input must be explicitly true: a missing entry is not a pass.
    assert evaluate_readiness(**{**common, "healthy_ids": {}})["counts"]["verified_executable"] == 0
    assert (
        evaluate_readiness(**{**common, "model_available": {}})["counts"]["verified_executable"]
        == 0
    )
    assert (
        evaluate_readiness(**{**common, "grant_expiries": {}})["counts"]["verified_executable"] == 0
    )
    assert (
        evaluate_readiness(**{**common, "registered_ids": None})["counts"]["verified_executable"]
        == 0
    )


def test_name_only_prompt_match_is_candidate_not_executable(tmp_path: Path) -> None:
    """A name match is a candidate; only an exact approved prompt executes.

    All other verified inputs are supplied, so only the name-based prompt
    resolution can keep this agent out of ``verified_ids``.
    """
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"
    _init_prompt_db(
        prompts_db,
        [("name-prompt", "1.0.0", "Named Agent", "", "eng", "PACK", "body", "p", "PUBLISHED")],
    )
    _init_factory_db(factory_db, [])
    AgentManager(path=manifest).save([_agent("name-agent", name="Named Agent")])

    report = evaluate_readiness(
        manifest_path=manifest,
        prompts_db=prompts_db,
        factory_db=factory_db,
        repo_root=tmp_path,
        grant_expiries={"name-agent": _future_iso()},
        model_available={"name-agent": True},
        healthy_ids={"name-agent": True},
        registered_ids={"name-agent"},
    )

    assert "name-agent" in report["ready_ids"]
    assert "name-agent" not in report["verified_ids"]
    assert report["counts"]["prompt_candidates"] == 1
    assert report["counts"]["verified_executable"] == 0


def test_active_blueprint_version_must_match_agent_version(tmp_path: Path) -> None:
    """A blueprint for another version cannot vouch for this manifest entry."""
    from scripts.board_readiness import evaluate_readiness

    prompts_db = tmp_path / "prompts.db"
    factory_db = tmp_path / "factory.db"
    manifest = tmp_path / "agents.yaml"
    _init_prompt_db(
        prompts_db,
        [("bp-prompt", "1.0.0", "BP Prompt", "", "coding", "BASE", "body", "p", "PUBLISHED")],
    )
    _init_factory_db(
        factory_db,
        [
            (
                "bp-agent",
                "2.0.0",
                "ACTIVE",
                "domain",
                "factory_blueprint",
                json.dumps([["bp-prompt", "1.0.0"]]),
            )
        ],
    )
    AgentManager(path=manifest).save(
        [
            _agent(
                "bp-agent",
                name="BP Agent",
                version="1.0.0",
                prompt_id="bp-agent",
                role=Role.DOMAIN,
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
            )
        ]
    )

    report = evaluate_readiness(
        manifest_path=manifest,
        prompts_db=prompts_db,
        factory_db=factory_db,
        repo_root=tmp_path,
        grant_expiries={"bp-agent": _future_iso()},
        model_available={"bp-agent": True},
        healthy_ids={"bp-agent": True},
        registered_ids={"bp-agent"},
    )

    assert "bp-agent" not in report["verified_ids"]
    assert report["counts"]["verified_executable"] == 0

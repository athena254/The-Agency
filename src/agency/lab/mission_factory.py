"""One fixed, non-executable research blueprint for an isolated lab mission."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

from agency.factory.service import AgentFactory, Blueprint
from agency.kernel.identity import IdentitySource, Role
from agency.lattice.resource_guard import ResourceGuard, resource_digest


def _fields() -> dict[str, Any]:
    return {
        "blueprint_id": "lab-researcher",
        "version": "1.0.0",
        "name": "Lab Researcher",
        "domain": "research",
        "role": Role.DOMAIN,
        "owner_id": "lab-owner",
        "identity_source": IdentitySource.FACTORY_BLUEPRINT,
        "creator": "lab-creator",
    }


def draft_payload() -> dict[str, Any]:
    """Use the same normalized blueprint fields as the factory resource guard."""
    payload = Blueprint(**_fields()).to_dict()
    del payload["created_at"], payload["updated_at"]
    return payload


def draft_digest() -> str:
    return resource_digest("factory.create", draft_payload())


def create_draft(root: Path, guard: ResourceGuard) -> None:
    """Create only a draft. Never reopen or overwrite an uncertain effect."""
    if not callable(guard):
        raise PermissionError("factory creation requires a resource guard")
    path = root / "factory.db"
    path.touch(mode=0o600, exist_ok=False)
    with closing(AgentFactory(str(path), resource_guard=guard)) as factory:
        factory.create(**_fields())


def verify_draft(root: Path) -> int:
    """Require a single matching draft and creation event in one read-only snapshot."""
    path = root / "factory.db"
    if not path.is_file():
        raise RuntimeError("missing factory database")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        rows = db.execute(
            "SELECT blueprint_id, version, name, domain, capabilities_json,"
            " capability_ceilings_json, tools_json, skills_json, workflows_json,"
            " prompts_json, prompt_params_json, prompt_override, creator, status,"
            " approver, evidence, runtime_agent_id, created_at, updated_at,"
            " role, owner_id, parent_id, identity_source, task_binding_json,"
            " skill_profile_json, capability_manifest_json FROM blueprints LIMIT 2"
        ).fetchall()
        events = db.execute(
            "SELECT id, blueprint_id, version, from_status, to_status, actor, evidence, at "
            "FROM factory_events LIMIT 2"
        ).fetchall()
    if len(rows) != 1:
        raise ValueError("expected exactly one factory blueprint")
    draft = AgentFactory._row_to_blueprint(rows[0])
    expected = Blueprint(**_fields())
    at = draft.created_at
    if (
        not at
        or draft != replace(expected, created_at=at, updated_at=at)
        or events
        != [
            (
                1,
                expected.blueprint_id,
                expected.version,
                "",
                expected.status.value,
                expected.creator,
                "",
                at,
            )
        ]
    ):
        raise ValueError("factory draft or creation event mismatch")
    return 1

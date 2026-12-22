"""Honest inventory readiness audit for installed Agency agents (Task 10a).

Reports six distinct counts without cloning IDs or relaxing permissions:
  - manifest: total rows in data/agents/agents.yaml
  - installed: distinct valid agent IDs in the manifest
  - registered: IDs present in the runtime identity registry (when supplied)
  - eligible: valid identity, non-unclassified role, approved source, not revoked/expired
  - ready: eligible + approved prompt/blueprint resolution + model routing + health
  - actively_executing: currently executing IDs (0 offline)

Exits nonzero when ``verified_executable < --minimum``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agency.factory.manager import AGENTS_FILE, AgentManager, parse_version
from agency.kernel.identity import IdentitySource, Role
from agency.kernel.identity_admission import APPROVED_LIVE_SOURCES


def _load_prompts_index(
    prompts_db: Path,
) -> tuple[dict[str, list[dict[str, str]]], dict[str, list[dict[str, str]]]]:
    by_id: dict[str, list[dict[str, str]]] = {}
    by_name: dict[str, list[dict[str, str]]] = {}
    if not prompts_db.is_file():
        return by_id, by_name
    conn = sqlite3.connect(str(prompts_db))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT prompt_id, version, name, kind, status FROM prompts").fetchall()
    except sqlite3.Error:
        return by_id, by_name
    finally:
        conn.close()
    for row in rows:
        entry = {
            "prompt_id": str(row["prompt_id"]),
            "version": str(row["version"]),
            "name": str(row["name"]),
            "kind": str(row["kind"]),
            "status": str(row["status"]),
        }
        by_id.setdefault(entry["prompt_id"], []).append(entry)
        by_name.setdefault(entry["name"].casefold(), []).append(entry)
    return by_id, by_name


def _load_blueprints_index(factory_db: Path) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    if not factory_db.is_file():
        return result
    conn = sqlite3.connect(str(factory_db))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT blueprint_id, version, status, role, identity_source, prompts_json "
            "FROM blueprints"
        ).fetchall()
    except sqlite3.Error:
        return result
    finally:
        conn.close()
    for row in rows:
        bp_id = str(row["blueprint_id"])
        status = str(row["status"])
        # Prefer ACTIVE blueprint if multiple versions exist.
        if bp_id in result and result[bp_id]["status"] == "ACTIVE" and status != "ACTIVE":
            continue
        try:
            prompt_refs = json.loads(str(row["prompts_json"] or "[]"))
        except ValueError:
            prompt_refs = []
        result[bp_id] = {
            "blueprint_id": bp_id,
            "version": str(row["version"]),
            "status": status,
            "role": str(row["role"]),
            "identity_source": str(row["identity_source"]),
            "prompt_refs": prompt_refs,
        }
    return result


def resolve_prompt_on_demand(prompts_db: Path, prompt_id: str, version: str) -> str | None:
    """Load one immutable prompt body by ``(prompt_id, version)`` on demand."""
    if not prompts_db.is_file():
        return None
    conn = sqlite3.connect(str(prompts_db))
    try:
        row = conn.execute(
            "SELECT body FROM prompts WHERE prompt_id=? AND version=? AND status='PUBLISHED' LIMIT 1",
            (prompt_id, version),
        ).fetchone()
        return str(row[0]) if row is not None else None
    finally:
        conn.close()


def _prompt_ref_is_published(by_id: Mapping[str, list[dict[str, str]]], ref: object) -> bool:
    """Return whether one blueprint ``(prompt_id, version)`` ref is PUBLISHED."""
    if not isinstance(ref, (list, tuple)) or len(ref) != 2:
        return False
    prompt_id, version = (str(part) for part in ref)
    return any(
        hit["version"] == version and hit["status"] == "PUBLISHED"
        for hit in by_id.get(prompt_id, [])
    )


def _is_expired(expiry_iso: str | None) -> bool:
    if not expiry_iso:
        return False
    try:
        parsed = datetime.fromisoformat(expiry_iso)
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed <= datetime.now(UTC)


def evaluate_readiness(
    *,
    manifest_path: Path = Path(AGENTS_FILE),
    prompts_db: Path = Path("data/prompts.db"),
    factory_db: Path = Path("data/factory.db"),
    repo_root: Path = Path("."),
    revoked_ids: AbstractSet[str] = frozenset(),
    grant_expiries: Mapping[str, str] = {},
    model_available: Mapping[str, bool] = {},
    healthy_ids: Mapping[str, bool] = {},
    registered_ids: AbstractSet[str] | None = None,
    active_ids: AbstractSet[str] = frozenset(),
) -> dict[str, Any]:
    rows = AgentManager(path=manifest_path).load()
    by_id, by_name = _load_prompts_index(prompts_db)
    blueprints = _load_blueprints_index(factory_db)

    seen_ids: set[str] = set()
    id_counts = Counter(agent.id for agent in rows)
    duplicate_ids = sorted(agent_id for agent_id, count in id_counts.items() if count > 1)
    ready_ids: list[str] = []
    approved_prompt_ids: set[str] = set()
    eligible_ids: list[str] = []
    skipped: list[dict[str, str]] = []
    resolution_modes: Counter[str] = Counter()

    for agent in rows:
        seen_ids.add(agent.id)
        if id_counts[agent.id] > 1:
            # A duplicated ID is ambiguous: reject every occurrence instead of
            # keeping the first one ready.
            skipped.append({"agent_id": agent.id, "reason": "duplicate_id"})
            continue

        try:
            parse_version(agent.version)
        except ValueError:
            skipped.append({"agent_id": agent.id, "reason": "invalid_version"})
            continue

        if agent.id in revoked_ids:
            skipped.append({"agent_id": agent.id, "reason": "revoked"})
            continue

        if _is_expired(grant_expiries.get(agent.id)):
            skipped.append({"agent_id": agent.id, "reason": "grant_expired"})
            continue

        bp = blueprints.get(agent.id)
        if agent.role is Role.UNCLASSIFIED:
            skipped.append({"agent_id": agent.id, "reason": "role_unclassified"})
            continue
        if agent.identity_source is IdentitySource.UNKNOWN:
            skipped.append({"agent_id": agent.id, "reason": "identity_source_unknown"})
            continue
        if agent.identity_source not in APPROVED_LIVE_SOURCES:
            skipped.append({"agent_id": agent.id, "reason": "identity_source_unapproved"})
            continue

        eligible_ids.append(agent.id)

        if not model_available.get(agent.id, True):
            skipped.append({"agent_id": agent.id, "reason": "model_unavailable"})
            continue
        if not healthy_ids.get(agent.id, True):
            skipped.append({"agent_id": agent.id, "reason": "unhealthy"})
            continue

        # Prompt / blueprint resolution order:
        # 1. ACTIVE factory blueprint whose version matches the agent and whose
        #    prompt refs all resolve PUBLISHED (the only blueprint mode that is
        #    executable)
        # 2. Direct repo-relative file path (candidate only)
        # 3. Exact prompt_id in prompts.db (must be PUBLISHED; executable)
        # 4. Name-matched PACK prompt in prompts.db (candidate only: a name is
        #    not proof that the prompt is the agent's prompt)
        resolved = False
        approved = False
        blueprint_unpublished = False
        if bp is not None and bp["status"] == "ACTIVE" and bp["version"] == agent.version:
            refs = bp["prompt_refs"]
            if refs and all(_prompt_ref_is_published(by_id, ref) for ref in refs):
                resolved = True
                approved = True
                resolution_modes["factory_blueprint"] += 1
            else:
                blueprint_unpublished = True
        if not resolved and agent.path and (repo_root / agent.path).is_file():
            resolved = True
            resolution_modes["file_path"] += 1
        if not resolved:
            id_hits = by_id.get(agent.prompt_id, [])
            if id_hits:
                if any(h["status"] == "PUBLISHED" for h in id_hits):
                    resolved = True
                    approved = True
                    resolution_modes["prompt_id_published"] += 1
                else:
                    skipped.append({"agent_id": agent.id, "reason": "prompt_not_published"})
                    continue
            else:
                name_hits = by_name.get(agent.name.casefold(), [])
                if name_hits:
                    if any(h["status"] == "PUBLISHED" for h in name_hits):
                        resolved = True
                        resolution_modes["prompt_name_published"] += 1
                    else:
                        skipped.append({"agent_id": agent.id, "reason": "prompt_not_published"})
                        continue

        if not resolved:
            reason = "prompt_not_published" if blueprint_unpublished else "prompt_not_found"
            skipped.append({"agent_id": agent.id, "reason": reason})
            continue

        ready_ids.append(agent.id)
        if approved:
            approved_prompt_ids.add(agent.id)

    # Probe the governed installer in memory only. A successful dry run does
    # not establish a running model, policy grant or provider health.
    trial = set()
    if registered_ids is None:
        import contextlib
        import io

        from agency.agents.bootstrap import apply_installed_agents
        from agency.kernel.registry import AgentRegistry

        registry = AgentRegistry()
        with contextlib.redirect_stdout(io.StringIO()):
            for agent in sorted(rows, key=lambda a: a.role.value != "domain"):
                if agent.id not in eligible_ids or agent.id in duplicate_ids:
                    continue
                try:
                    apply_installed_agents([agent], registry)
                except (ValueError, PermissionError):
                    continue
                if registry.get(agent.id) is not None:
                    trial.add(agent.id)
    verified = [
        a
        for a in ready_ids
        if a in approved_prompt_ids
        and registered_ids
        and a in registered_ids
        and model_available.get(a) is True
        and healthy_ids.get(a) is True
        and grant_expiries.get(a)
        and not _is_expired(grant_expiries[a])
    ]
    registered_count = len(registered_ids) if registered_ids is not None else None
    reason_counts = dict(Counter(item["reason"] for item in skipped))
    return {
        "counts": {
            "verified_executable": len(verified),
            "prompt_candidates": len(ready_ids),
            "trial_registrations": len(trial),
            "manifest": len(rows),
            "installed": len(seen_ids),
            "registered": registered_count,
            "eligible": len(eligible_ids),
            "ready": len(ready_ids),
            "actively_executing": len(active_ids),
        },
        "resolution_modes": dict(resolution_modes),
        "skip_reasons": reason_counts,
        "duplicate_ids": duplicate_ids,
        "verified_ids": verified,
        "ready_ids": ready_ids,
        "skipped": skipped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Agency agent readiness.")
    parser.add_argument("--manifest", type=Path, default=Path(AGENTS_FILE))
    parser.add_argument("--prompts-db", type=Path, default=Path("data/prompts.db"))
    parser.add_argument("--factory-db", type=Path, default=Path("data/factory.db"))
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--minimum", type=int, default=300)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument(
        "--list-ids",
        action="store_true",
        dest="list_ids",
        help="print candidate and executable agent IDs (kept out of the default output)",
    )
    args = parser.parse_args(argv)

    report = evaluate_readiness(
        manifest_path=args.manifest,
        prompts_db=args.prompts_db,
        factory_db=args.factory_db,
        repo_root=args.repo_root,
    )
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        c = report["counts"]
        print(
            f"manifest={c['manifest']} installed={c['installed']} "
            f"registered={c['registered']} eligible={c['eligible']} "
            f"prompt_candidates={c['prompt_candidates']} trial_registrations={c['trial_registrations']} verified_executable={c['verified_executable']} actively_executing=unmeasured"
        )
        print(f"resolution_modes={report['resolution_modes']}")
        print(f"skip_reasons={report['skip_reasons']}")
        if report["duplicate_ids"]:
            print(f"duplicate_ids={report['duplicate_ids']}")
        if args.list_ids:
            print(f"CANDIDATE_IDS={len(report['ready_ids'])}")
            for agent_id in report["ready_ids"]:
                print(f"  CANDIDATE {agent_id}")
            print(f"EXECUTABLE_IDS={len(report['verified_ids'])}")
            for agent_id in report["verified_ids"]:
                print(f"  EXECUTABLE {agent_id}")
        for item in report["skipped"]:
            print(f"  SKIP {item['agent_id']}: {item['reason']}")
    return 0 if report["counts"]["verified_executable"] >= args.minimum else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Resolve the owner stack's SQLite stores once, independently of its checkout."""

import os
import sys
from pathlib import Path

CORE = {
    "AGENCY_MEMORY_DB": "memory.db",
    "AGENCY_MEMORY_DB_PATH": "memory.db",
    "AGENCY_TASKS_DB": "tasks.db",
    "AGENCY_FACTORY_DB": "factory.db",
    "AGENCY_PROMPTS_DB": "prompts.db",
    "AGENCY_SKILL_DB_PATH": "skills.db",
    "AGENCY_ATTESTATION_DB": "attestations.db",
    "AGENCY_WORKFLOWS_DB": "workflows.db",
    "AGENCY_IDE_DB": "ide.db",
    "AGENCY_AGENT_INTAKE_DB": "agent_intake.sqlite3",
    "AGENCY_AUDIT_DB": "audit.db",
    "AGENCY_AUDIT_DB_PATH": "audit.db",
    "AGENCY_EVIDENCE_DB": "evidence.db",
    "AGENCY_EVIDENCE_DB_PATH": "evidence.db",
    "LATTICE_SQLITE_PATH": "lattice.db",
}
TELEGRAM = {
    "TELEGRAM_POLL_DB_PATH": "telegram_poll.db",
    "REMEX_PROFILE_DB_PATH": "remex_profiles.db",
}


def stack_storage(pilot: Path) -> dict[str, dict[str, str]]:
    """Only an explicitly migrated installation uses shared operational storage."""
    pilot = pilot.resolve()
    home = pilot.parent
    if pilot.name != "pilot" or not (home / "central-storage.enabled").is_file():
        return {}
    root = home / "operational"
    if root.resolve() != root or not (root / "memory_markdown").is_dir():
        raise ValueError("Missing or redirected operational storage")
    # Butler derives these two paths from the memory database.
    for name in {*CORE.values(), *TELEGRAM.values(), "threads.db", "butler_gateway.db"}:
        path = root / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError(f"Missing or invalid operational store: {name}")
    core = {key: str(root / name) for key, name in CORE.items()}
    telegram = {key: str(root / name) for key, name in TELEGRAM.items()}
    return {"api": core, "butler": core, "telegram": telegram}


def main() -> None:
    pilot, service = sys.argv[1:3]
    del sys.argv[1:3]
    paths = stack_storage(Path(pilot))
    if service not in paths:
        raise SystemExit("Central storage is unavailable for this service")
    os.environ.update(paths[service])
    if service == "telegram":
        from run_telegram_bot import main as run_bot

        run_bot()
    else:
        import uvicorn

        sys.argv.insert(1, f"agency.{service}.server:app")
        uvicorn.main()


if __name__ == "__main__":
    main()

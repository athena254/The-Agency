from pathlib import Path

import pytest
from stack_storage import CORE, TELEGRAM, stack_storage


def test_stack_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pilot = tmp_path / "pilot"
    pilot.mkdir()
    root = tmp_path / "operational"
    root.mkdir()
    assert stack_storage(pilot) == {}
    (tmp_path / "central-storage.enabled").touch()
    with pytest.raises(ValueError):
        stack_storage(pilot)
    (root / "memory_markdown").mkdir()
    for name in {*CORE.values(), *TELEGRAM.values(), "threads.db", "butler_gateway.db"}:
        (root / name).write_bytes(b"sample")
    monkeypatch.chdir(pilot)
    paths = stack_storage(pilot)
    assert set(paths) == {"api", "butler", "telegram"}
    assert paths["api"] == paths["butler"]
    assert paths["api"]["AGENCY_AUDIT_DB"] == str(root / "audit.db")
    assert paths["api"]["AGENCY_EVIDENCE_DB"] == str(root / "evidence.db")
    assert paths["telegram"]["TELEGRAM_POLL_DB_PATH"] == str(root / "telegram_poll.db")
    assert stack_storage(tmp_path / "other") == {}
    (root / "threads.db").unlink()
    with pytest.raises(ValueError, match="threads.db"):
        stack_storage(pilot)


def test_stack_backup(tmp_path: Path) -> None:
    import json
    import sqlite3
    from contextlib import closing

    from backup_pilot_state import REQUIRED_DBS
    from backup_stack_storage import snapshot

    home = tmp_path / "home"
    pilot = home / "pilot"
    pilot.mkdir(parents=True)
    source = tmp_path / "live"
    memory = source / "memory_markdown"
    memory.mkdir(parents=True)
    (memory / "sample.md").write_text("example")
    files = [pilot / name for name in REQUIRED_DBS] + [home / "workers.db", source / "tasks.db"]
    for path in files:
        with closing(sqlite3.connect(path)) as db:
            db.execute("create table records (id integer)")
    out = tmp_path / "snapshot"
    with closing(sqlite3.connect(source / "tasks.db")) as db:
        db.execute("pragma journal_mode=WAL")
        db.execute("insert into records values (1)")
        db.commit()
        snapshot(home, source, out)
    manifest = json.loads((out / "stack-manifest.json").read_text())
    assert manifest["operational/tasks.db"]["tables"] == {"records": 1}
    assert (out / "operational/memory_markdown/sample.md").read_text() == "example"
    assert "workers/workers.db" in manifest and "pilot/pilot.db" in manifest
    with pytest.raises(FileExistsError):
        snapshot(home, source, out)

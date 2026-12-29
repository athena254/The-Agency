"""Backup/restore operability for pilot state (production-readiness §3).

Builds a small real data dir (ThreadStore on pilot.db, OwnerDataStore on
planning-calendar.db, minimal sqlite for quota/audit/memory), backs it up
with scripts/backup_pilot_state.py, mutates/deletes the originals, restores
into an isolated dir and verifies hashes, integrity and row counts.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from agency.butler.threads import ThreadStore
from agency.prototype.planning_api import OwnerDataStore

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "backup_pilot_state.py"
MARKER = "SECRET-MARKER-DO-NOT-PRINT-12345"

REQUIRED = ("pilot.db", "quota.db", "audit.db", "planning-calendar.db")
OPTIONAL = (
    "spend.db",
    "memory.db",
    "forge_jobs.db",
    "butler_gateway.db",
    "workspaces.db",
    "channel_bindings.db",
    "factory.db",
    "prompts.db",
    "workflows.db",
    "ide.db",
)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        timeout=60,
        check=False,
    )


def _minimal_db(path: Path, table: str) -> None:
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute(f"INSERT INTO {table} (note) VALUES (?)", (MARKER,))
        conn.commit()


def _build_data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    threads = ThreadStore(str(data / "pilot.db"))
    try:
        workspace = threads.create_workspace("alice", "Project Alpha")
        thread = threads.create_thread("alice", workspace.id, "Architecture")
        threads.append_message("alice", thread.id, "user", MARKER)
        threads.append_message("alice", thread.id, "assistant", "reply")
    finally:
        threads.close()
    # Real constructor for planning-calendar.db (creates owner_data schema).
    OwnerDataStore(data / "planning-calendar.db")
    _minimal_db(data / "quota.db", "quota_rows")
    _minimal_db(data / "audit.db", "audit_rows")
    _minimal_db(data / "memory.db", "memory_rows")
    return data


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(backup_dir: Path) -> dict:
    return json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))


def _entries(manifest: dict) -> dict[str, dict]:
    return {entry["name"]: entry for entry in manifest["files"]}


def test_backup_manifest_and_restore_roundtrip_preserves_real_stores(
    tmp_path: Path,
) -> None:
    data = _build_data_dir(tmp_path)
    backup_dir = tmp_path / "backup"

    result = _run("--data-dir", str(data), "--out", str(backup_dir))
    assert result.returncode == 0, result.stderr
    assert MARKER not in result.stdout
    assert MARKER not in result.stderr

    manifest_text = (backup_dir / "manifest.json").read_text(encoding="utf-8")
    assert MARKER not in manifest_text
    manifest = json.loads(manifest_text)
    assert manifest["created_at"].endswith("Z")
    entries = _entries(manifest)

    for name in REQUIRED:
        entry = entries[name]
        assert entry["status"] == "backed_up"
        assert entry["required"] is True
        assert entry["sha256"] == _sha256(backup_dir / name)
        assert entry["size_bytes"] == (backup_dir / name).stat().st_size
        assert entry["created_at"].endswith("Z")
        assert entry["integrity_check"] == "ok"
    assert entries["pilot.db"]["tables"]["threads"] == 1
    assert entries["pilot.db"]["tables"]["thread_messages"] == 2
    assert entries["quota.db"]["tables"]["quota_rows"] == 1
    # Optional DB present in source is backed up; absent ones are noted.
    assert entries["memory.db"]["status"] == "backed_up"
    for name in OPTIONAL:
        if name == "memory.db":
            continue
        assert entries[name]["status"] == "absent", name
        assert entries[name]["sha256"] is None
        assert not (backup_dir / name).exists()

    # Mutate/delete the originals: restore must come from the backup alone.
    (data / "pilot.db").unlink()
    with closing(sqlite3.connect(str(data / "quota.db"))) as conn:
        conn.execute("DELETE FROM quota_rows")
        conn.commit()

    target = tmp_path / "restored"
    result = _run("--restore", str(backup_dir), "--target", str(target))
    assert result.returncode == 0, result.stderr
    assert MARKER not in result.stdout

    for name in (*REQUIRED, "memory.db"):
        assert _sha256(target / name) == entries[name]["sha256"], name
        with closing(sqlite3.connect(str(target / name))) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            for table, count in entries[name]["tables"].items():
                actual = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                assert actual == count, (name, table)
    assert not (target / "forge_jobs.db").exists()

    restored_threads = ThreadStore(str(target / "pilot.db"))
    try:
        workspaces = restored_threads.list_workspaces("alice")
        assert len(workspaces) == 1
        thread = restored_threads.list_threads("alice", workspaces[0].id)[0]
        messages = restored_threads.list_messages("alice", thread.id)
        assert [(m.role, m.content) for m in messages] == [
            ("user", MARKER),
            ("assistant", "reply"),
        ]
    finally:
        restored_threads.close()


def test_backup_refuses_overwrite_without_force_and_allows_with_force(
    tmp_path: Path,
) -> None:
    data = _build_data_dir(tmp_path)
    backup_dir = tmp_path / "backup"
    assert _run("--data-dir", str(data), "--out", str(backup_dir)).returncode == 0
    manifest_path = backup_dir / "manifest.json"
    before = manifest_path.read_bytes()

    refused = _run("--data-dir", str(data), "--out", str(backup_dir))
    assert refused.returncode != 0
    assert manifest_path.read_bytes() == before

    forced = _run("--data-dir", str(data), "--out", str(backup_dir), "--force")
    assert forced.returncode == 0, forced.stderr
    assert _entries(_manifest(backup_dir))["pilot.db"]["status"] == "backed_up"


def test_backup_missing_required_db_is_error_without_manifest(tmp_path: Path) -> None:
    data = _build_data_dir(tmp_path)
    (data / "audit.db").unlink()
    backup_dir = tmp_path / "backup"

    result = _run("--data-dir", str(data), "--out", str(backup_dir))
    assert result.returncode != 0
    assert not (backup_dir / "manifest.json").exists()


def _non_sidecar_names(data: Path) -> list[str]:
    # SQLite itself may create/remove -wal/-shm/-journal next to a WAL
    # source when it is opened; those are runtime sidecars the launcher
    # whitelists, not backup output. Backup output must never land here.
    return sorted(
        p.name for p in data.iterdir() if not p.name.endswith(("-wal", "-shm", "-journal"))
    )


def test_backup_refuses_out_inside_source_and_writes_no_output_to_source(
    tmp_path: Path,
) -> None:
    data = _build_data_dir(tmp_path)
    before = _non_sidecar_names(data)

    inside = _run("--data-dir", str(data), "--out", str(data / "backup"))
    assert inside.returncode != 0
    assert _non_sidecar_names(data) == before

    ok = _run("--data-dir", str(data), "--out", str(tmp_path / "backup"))
    assert ok.returncode == 0, ok.stderr
    assert _non_sidecar_names(data) == before
    assert not (data / "manifest.json").exists()


def test_restore_refuses_nonempty_target(tmp_path: Path) -> None:
    data = _build_data_dir(tmp_path)
    backup_dir = tmp_path / "backup"
    assert _run("--data-dir", str(data), "--out", str(backup_dir)).returncode == 0

    target = tmp_path / "occupied"
    target.mkdir()
    keep = target / "keep.txt"
    keep.write_text("keep me", encoding="utf-8")

    result = _run("--restore", str(backup_dir), "--target", str(target))
    assert result.returncode != 0
    assert keep.read_text(encoding="utf-8") == "keep me"
    assert not (target / "pilot.db").exists()


def test_restore_refuses_tampered_backup_before_copying(tmp_path: Path) -> None:
    data = _build_data_dir(tmp_path)
    backup_dir = tmp_path / "backup"
    assert _run("--data-dir", str(data), "--out", str(backup_dir)).returncode == 0

    tampered = backup_dir / "quota.db"
    tampered.write_bytes(tampered.read_bytes() + b"tamper")

    target = tmp_path / "restored"
    result = _run("--restore", str(backup_dir), "--target", str(target))
    assert result.returncode != 0
    assert not (target / "quota.db").exists()
    assert not (target / "pilot.db").exists()


def test_restore_missing_manifest_is_error(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    result = _run("--restore", str(backup_dir), "--target", str(tmp_path / "restored"))
    assert result.returncode != 0

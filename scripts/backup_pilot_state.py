"""Consistent SQLite backup/restore for private pilot state.

Inventory mirrors ``agency.prototype.pilot_launcher``: the required store
files are ``_REQUIRED_STORE_FILES`` and the optional files are the remaining
names in ``_RUNTIME_NAMES``. Required databases must exist or backup fails
before anything is written; optional databases that are absent are recorded
in the manifest as ``absent``. The script is table-agnostic: it records
per-table row counts for every user table it finds.

Backups use the SQLite online backup API (``Connection.backup``) from a
read-only source connection, so committed WAL content is captured without
copying ``-wal``/``-shm`` sidecars (SQLite itself may still create/remove
those sidecars next to a WAL source when opening it; backup output is never
written into the source directory). Only hashes, sizes and counts are ever
printed or written to the manifest -- never row values or secret material.

Restore copies only manifest-listed databases into an empty isolated target
directory and verifies SHA-256, ``PRAGMA integrity_check`` and per-table row
counts against the manifest. It never launches services and never copies
``owner.token`` or config; handle those separately. Stop the pilot process
before backup or restore.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# pilot_launcher._REQUIRED_STORE_FILES
REQUIRED_DBS = ("pilot.db", "quota.db", "audit.db", "planning-calendar.db")
# Remaining .db names from pilot_launcher._RUNTIME_NAMES.
OPTIONAL_DBS = (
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
ALL_DBS = REQUIRED_DBS + OPTIONAL_DBS
MANIFEST_NAME = "manifest.json"
FORMAT_VERSION = 1


class BackupError(Exception):
    """Operator-facing failure with a fixed machine-readable code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    counts: dict[str, int] = {}
    for (name,) in rows:
        quoted = '"' + str(name).replace('"', '""') + '"'
        counts[str(name)] = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
    return counts


def _integrity_ok(conn: sqlite3.Connection) -> bool:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    return len(rows) == 1 and rows[0][0] == "ok"


def _backup_one(source: Path, dest: Path) -> dict[str, Any]:
    dest_names = (dest, dest.with_name(dest.name + "-wal"), dest.with_name(dest.name + "-shm"))
    for candidate in dest_names:
        candidate.unlink(missing_ok=True)
    try:
        with (
            closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src_conn,
            closing(sqlite3.connect(str(dest))) as dest_conn,
        ):
            src_conn.backup(dest_conn)
    except sqlite3.Error:
        raise BackupError("sqlite_backup_failed") from None
    with closing(sqlite3.connect(str(dest))) as conn:
        if not _integrity_ok(conn):
            raise BackupError("integrity_check_failed")
        tables = _table_counts(conn)
    return {
        "name": source.name,
        "required": source.name in REQUIRED_DBS,
        "status": "backed_up",
        "size_bytes": dest.stat().st_size,
        "sha256": _sha256(dest),
        "tables": tables,
        "integrity_check": "ok",
        "created_at": _utc_now_iso(),
    }


def backup(data_dir: Path, out_dir: Path, *, force: bool) -> dict[str, Any]:
    source = data_dir.resolve()
    backup_dir = out_dir.resolve()
    if not source.is_dir():
        raise BackupError("data_dir_missing")
    if _within(backup_dir, source) or _within(source, backup_dir):
        raise BackupError("backup_dir_overlaps_source")
    missing_required = [name for name in REQUIRED_DBS if not (source / name).is_file()]
    if missing_required:
        raise BackupError("required_db_missing")
    if backup_dir.exists():
        if not backup_dir.is_dir():
            raise BackupError("backup_dir_not_a_directory")
        if any(backup_dir.iterdir()) and not force:
            raise BackupError("backup_dir_exists")
    backup_dir.mkdir(parents=True, exist_ok=True)

    created_at = _utc_now_iso()
    files: list[dict[str, Any]] = []
    for name in ALL_DBS:
        src_file = source / name
        if src_file.is_file():
            files.append(_backup_one(src_file, backup_dir / name))
        else:
            files.append(
                {
                    "name": name,
                    "required": name in REQUIRED_DBS,
                    "status": "absent",
                    "size_bytes": None,
                    "sha256": None,
                    "tables": {},
                    "integrity_check": None,
                    "created_at": created_at,
                }
            )
    manifest: dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "created_at": created_at,
        "tool": "backup_pilot_state.py",
        "files": files,
    }
    tmp_manifest = backup_dir / (MANIFEST_NAME + ".tmp")
    tmp_manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp_manifest.replace(backup_dir / MANIFEST_NAME)
    return {
        "status": "ok",
        "mode": "backup",
        "created_at": created_at,
        "files": [
            {
                "name": entry["name"],
                "status": entry["status"],
                "sha256": entry["sha256"],
                "size_bytes": entry["size_bytes"],
            }
            for entry in files
        ],
    }


def _load_manifest(backup_dir: Path) -> dict[str, Any]:
    path = backup_dir / MANIFEST_NAME
    if not path.is_file():
        raise BackupError("manifest_missing")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BackupError("manifest_invalid") from None
    if not isinstance(manifest, dict) or manifest.get("format_version") != FORMAT_VERSION:
        raise BackupError("manifest_invalid")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise BackupError("manifest_invalid")
    return manifest


def restore(backup_dir_arg: Path, target_arg: Path) -> dict[str, Any]:
    backup_dir = backup_dir_arg.resolve()
    target = target_arg.resolve()
    if not backup_dir.is_dir():
        raise BackupError("backup_dir_missing")
    if _within(target, backup_dir) or _within(backup_dir, target):
        raise BackupError("restore_target_overlaps_backup")
    manifest = _load_manifest(backup_dir)
    entries: dict[str, Any] = {}
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or entry.get("name") not in ALL_DBS:
            raise BackupError("manifest_invalid")
        if entry.get("status") not in ("backed_up", "absent"):
            raise BackupError("manifest_invalid")
        entries[str(entry["name"])] = entry
    for name in REQUIRED_DBS:
        entry = entries.get(name)
        if entry is None or entry.get("status") != "backed_up":
            raise BackupError("manifest_missing_required")
    # Verify every backup copy against the manifest before copying anything.
    for name, entry in entries.items():
        if entry["status"] != "backed_up":
            continue
        backed_up = backup_dir / name
        if not backed_up.is_file():
            raise BackupError("backup_file_missing")
        if _sha256(backed_up) != entry.get("sha256"):
            raise BackupError("backup_hash_mismatch")

    if target.exists():
        if not target.is_dir():
            raise BackupError("target_not_a_directory")
        if any(target.iterdir()):
            raise BackupError("target_not_empty")
    target.mkdir(parents=True, exist_ok=True)

    verified: list[dict[str, Any]] = []
    for name in ALL_DBS:
        entry = entries.get(name)
        if entry is None or entry["status"] == "absent":
            continue
        dest = target / name
        shutil.copyfile(backup_dir / name, dest)
        if _sha256(dest) != entry.get("sha256"):
            raise BackupError("restore_hash_mismatch")
        with closing(sqlite3.connect(str(dest))) as conn:
            if not _integrity_ok(conn):
                raise BackupError("integrity_check_failed")
            if _table_counts(conn) != entry.get("tables"):
                raise BackupError("row_count_mismatch")
        verified.append(
            {"name": name, "sha256": entry["sha256"], "tables": entry.get("tables", {})}
        )
    return {"status": "ok", "mode": "restore", "verified_files": verified}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backup or restore private pilot SQLite state. Stop the pilot first."
    )
    parser.add_argument("--data-dir", type=Path, help="live pilot data dir (backup mode)")
    parser.add_argument("--out", type=Path, help="backup dir to write (backup mode)")
    parser.add_argument("--force", action="store_true", help="allow overwriting a backup dir")
    parser.add_argument(
        "--restore", type=Path, metavar="BACKUP_DIR", help="backup dir (restore mode)"
    )
    parser.add_argument("--target", type=Path, help="empty isolated dir (restore mode)")
    args = parser.parse_args(argv)

    restoring = args.restore is not None or args.target is not None
    backing_up = args.data_dir is not None or args.out is not None
    if restoring and backing_up:
        parser.error("--restore/--target cannot be combined with --data-dir/--out")
    if restoring and (args.restore is None or args.target is None):
        parser.error("--restore requires --target and vice versa")
    if not restoring and (args.data_dir is None or args.out is None):
        parser.error("backup mode requires --data-dir and --out")

    try:
        if restoring:
            summary = restore(args.restore, args.target)
        else:
            summary = backup(args.data_dir, args.out, force=args.force)
    except BackupError as exc:
        print(json.dumps({"error": exc.code}), file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

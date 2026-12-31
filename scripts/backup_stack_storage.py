"""Snapshot local stack databases into a new private directory. Pause writers for cutover."""

import argparse
import json
import shutil
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT

from backup_pilot_state import REQUIRED_DBS, _backup_one, _sha256
from stack_storage import stack_storage


def linked(path: Path) -> bool:
    return (
        bool(getattr(path.lstat(), "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)
        or path.is_symlink()
    )


def snapshot(home: Path, source: Path, out: Path) -> None:
    if source.resolve() == (home / "operational").resolve() and not stack_storage(home / "pilot"):
        raise ValueError("Central storage is not enabled")
    for folder in (source, home / "pilot", home):
        if linked(folder) or out.resolve().is_relative_to((folder / "memory_markdown").resolve()):
            raise ValueError("Invalid source or output directory")
    out.mkdir(exist_ok=False, mode=0o700)
    manifest = {}
    for label, folder in (("operational", source), ("pilot", home / "pilot"), ("workers", home)):
        dest = out / label
        dest.mkdir()
        files = sorted(p for p in folder.iterdir() if p.suffix in {".db", ".sqlite3", ".sqlite"})
        if not files or (label == "pilot" and set(REQUIRED_DBS).difference(p.name for p in files)):
            raise ValueError(f"Incomplete {label} source")
        for db in files:
            if not db.is_file() or linked(db):
                raise ValueError(f"Invalid store {db.name}")
            record = _backup_one(db, dest / db.name)
            if _sha256(dest / db.name) != record["sha256"]:
                raise ValueError(f"Backup verification failed for {db.name}")
            manifest[f"{label}/{db.name}"] = record
        markdown = folder / "memory_markdown"
        if markdown.is_dir():
            if any(linked(p) for p in [markdown, *markdown.rglob("*")]):
                raise ValueError("Refusing linked memory files")
            shutil.copytree(markdown, dest / markdown.name)
            for item in markdown.rglob("*"):
                if item.is_file():
                    relative = item.relative_to(folder)
                    digest = _sha256(item)
                    if digest != _sha256(dest / relative):
                        raise ValueError("Memory verification failed")
                    manifest[f"{label}/{relative.as_posix()}"] = {"sha256": digest}
    (out / "stack-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("home", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    snapshot(args.home, args.source or args.home / "operational", args.out)

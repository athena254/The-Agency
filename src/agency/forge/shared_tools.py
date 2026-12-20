"""Local owner publication of trusted Forge builds, shared across queue consumers."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import structlog

from agency.tools.base import ToolSpec
from agency.tools.registry import ToolRegistry

DEFAULT_CATALOG = Path(__file__).resolve().parents[3] / "config/forge_tools.sqlite3"
_NAME = re.compile(r"shared_[a-z][a-z0-9_]{0,55}")
_log = structlog.get_logger(__name__)


def _digest(code: str) -> str:
    return "sha256:" + hashlib.sha256(code.encode()).hexdigest()


def _read(path: Path) -> list[tuple[str, int, str, str]]:
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        return db.execute(
            "SELECT name, version, digest, code FROM revisions AS r WHERE version = "
            "(SELECT MAX(version) FROM revisions WHERE name=r.name) ORDER BY name"
        ).fetchall()


def inventory(path: Path = DEFAULT_CATALOG) -> list[tuple[str, int, str]]:
    return [(name, version, digest) for name, version, digest, _ in _read(path)]


def publish(name: str, code: str, tests: str, *, tune: bool, path: Path = DEFAULT_CATALOG) -> int:
    """Run the existing Forge pipeline. Append only if the reviewed parent is still current."""
    from agency.autonomy.forge_auto import build_tool

    if not _NAME.fullmatch(name):
        raise ValueError("Use a shared_ prefix followed by a lowercase tool name")
    active = {key: (version, digest) for key, version, digest in inventory(path)}
    if tune != (name in active):
        raise ValueError("Use build-tool for a new tool and tune-tool for an existing one")
    version, previous = active.get(name, (0, ""))
    if previous == _digest(code):
        raise ValueError("Tuning requires changed source")
    staging = ToolRegistry()
    try:
        result = build_tool(name, code, tests, staging)
        if result.gate != "PASS" or not result.registered or result.digest != _digest(code):
            raise ValueError(f"Forge refused publication: {result.detail} ({result.report_id})")
        if not isinstance(staging.get(name).spec, ToolSpec):
            raise TypeError("Expected an Agency ToolSpec")
    finally:
        staging.close()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS revisions (name TEXT, version INTEGER, "
            "digest TEXT, code TEXT, tests TEXT, report TEXT, PRIMARY KEY(name,version))"
        )
        current = db.execute("SELECT MAX(version) FROM revisions WHERE name=?", (name,)).fetchone()
        if (current[0] or 0) != version:
            raise ValueError("The tool changed during verification. Review the latest revision.")
        db.execute(
            "INSERT INTO revisions VALUES (?,?,?,?,?,?)",
            (name, version + 1, result.digest, code, tests, result.report_id),
        )
    return version + 1


def refresh(path: Path, registry: ToolRegistry) -> set[str]:
    """Only owner-published artifacts with matching bytes enter the shared namespace."""
    if not path.exists():
        return set()
    from agency.autonomy.forge_auto import _resolve_tool

    try:
        rows = _read(path)
    except (OSError, sqlite3.Error):
        _log.error("forge_catalog_unavailable")
        return set()
    names = set()
    for name, version, digest, code in rows:
        try:
            if not _NAME.fullmatch(name) or digest != _digest(code):
                raise ValueError("invalid shared revision")
            if registry.active_digest(name) != digest:
                tool = _resolve_tool(code, name)
                if not isinstance(tool.spec, ToolSpec):
                    raise ValueError("invalid shared spec")
                registry.record_revision(
                    name, digest, version=str(version), tool=tool, approved=True
                )
            names.add(name)
        except Exception:  # noqa: BLE001 - isolate a broken plugin from other tools
            _log.error("forge_revision_unavailable", tool=name)
    return names

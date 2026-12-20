"""Local operator checks for the file-backed Agency Memory Service."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from agency.memory.factory import build_memory_backend, memory_path


def existing_database() -> Path:
    path = Path(memory_path()).resolve()
    if not path.is_file():
        raise ValueError("No persistent AMS database found at the configured path")
    return path


def status() -> dict[str, Any]:
    """Inspect the active index and queue without loading any memory content."""
    path = existing_database()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        integrity = db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        active, missing = db.execute(
            """SELECT count(*),count(*) FILTER (WHERE v.record_id IS NULL OR f.record_id IS NULL)
               FROM memory_record r
               LEFT JOIN memory_revision v ON r.id=v.record_id AND r.current_revision=v.revision
               LEFT JOIN memory_fts f ON r.id=f.record_id AND r.current_revision=f.revision
               WHERE r.lifecycle='active'"""
        ).fetchone()
        agents, items, embeddings = db.execute(
            "SELECT count(DISTINCT agent_id),count(*),count(embedding) FROM legacy_memory_meta"
        ).fetchone()
        queue = dict(
            db.execute("SELECT state,count(*) FROM memory_projection_event GROUP BY state")
        )
        return {
            "database": str(path),
            "ready": integrity and missing == 0,
            "active": active,
            "missing_revision_or_index": missing,
            "agent_scopes": agents,
            "agent_items": items,
            "embeddings": embeddings,
            "markdown_events": queue,
        }


async def search(agent_id: str, query: str, limit: int) -> list[dict[str, Any]]:
    if not agent_id.strip() or not query.strip():
        raise ValueError("A runtime agent ID and a non-empty query are required")
    backend = build_memory_backend(str(existing_database()))
    try:
        items = await backend.search_text(query, agent_id=agent_id, limit=limit)
        return [item.model_dump(mode="json", exclude={"embedding"}) for item in items]
    finally:
        await backend.close()

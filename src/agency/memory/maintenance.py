"""Local operator checks for the file-backed Agency Memory Service."""

import json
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


async def backfill_jina(*, batch_size: int = 16) -> int:
    """Embed missing active adapter notes. Commit only unchanged revisions, one batch at a time."""
    from agency.memory.service.embedder import JinaEmbedder, default_embedder

    provider = default_embedder()
    if not isinstance(provider, JinaEmbedder):
        raise TypeError("Configure AGENCY_MEMORY_EMBEDDER=jina and JINA_API_KEY")
    if not 1 <= batch_size <= 32:
        raise ValueError("Expected 1 to 32 records per batch")
    updated = 0
    after = ""
    async with build_memory_backend(str(existing_database()), embedder=provider) as backend:
        conn = backend.connection
        while True:
            async with conn.execute(
                """
                SELECT m.record_id, r.current_revision, rv.body_md
                FROM legacy_memory_meta m JOIN memory_record r ON m.record_id=r.id
                JOIN memory_revision rv ON rv.record_id=r.id AND rv.revision=r.current_revision
                WHERE r.lifecycle='active' AND m.record_id>?
                AND NOT EXISTS (SELECT 1 FROM memory_tombstone t WHERE t.record_id=m.record_id)
                AND (m.embedding IS NULL OR m.embedding_model IS NOT ?)
                ORDER BY m.record_id LIMIT ?""",
                (after, provider.model, batch_size),
            ) as cur:
                rows = list(await cur.fetchall())
            if not rows:
                return updated
            vectors = await provider.passages([row["body_md"] for row in rows])
            # This operator owns a dedicated adapter. Never hold a lock across a remote call.
            await conn.execute("BEGIN IMMEDIATE")
            try:
                for row, vector in zip(rows, vectors, strict=True):
                    cur = await conn.execute(
                        """
                        UPDATE legacy_memory_meta SET embedding=?,embedding_model=?
                        WHERE record_id=? AND (embedding IS NULL OR embedding_model IS NOT ?)
                        AND EXISTS(SELECT 1 FROM memory_record r WHERE r.id=legacy_memory_meta.record_id
                                   AND r.lifecycle='active' AND r.current_revision=?)""",
                        (
                            json.dumps(vector, separators=(",", ":")),
                            provider.model,
                            row["record_id"],
                            provider.model,
                            row["current_revision"],
                        ),
                    )
                    updated += cur.rowcount
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
            after = rows[-1]["record_id"]

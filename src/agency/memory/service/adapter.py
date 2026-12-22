"""Legacy ``MemoryBackend`` over the Agency Memory Service (AMS).

Callers keep the Agency Memory Service-shaped :class:`MemoryItem` API; every note itself is
stored, indexed and retrieved through :class:`MemoryService`. AMS records have
no tier/importance/tags/access time, so those legacy fields live in a small
side table in the *same* SQLite file on a second connection. The side table is
metadata only -- note content never comes from it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

import aiosqlite
import structlog

from agency.memory.service.embedder import Embedder, JinaEmbedder
from agency.memory.service.lexical import tokenize
from agency.memory.service.models import (
    MemoryConflictError,
    MemoryPrincipal,
    MemoryValidationError,
    canonical_hash,
    extract_identifiers,
)
from agency.memory.service.ontology import RELATION_QUERY
from agency.memory.service.service import MAX_BODY_CHARS, MemoryService, _now_iso
from agency.memory.service.store import destination_for
from agency.memory.service.types import MemoryItem, MemoryQuery, MemoryTier, ensure_utc

logger = structlog.get_logger(__name__)

_TITLE = "legacy memory"
_KIND = "fact"

_META_SCHEMA = """
CREATE TABLE IF NOT EXISTS legacy_memory_meta (
    item_id      TEXT PRIMARY KEY,
    record_id    TEXT NOT NULL UNIQUE,
    agent_id     TEXT NOT NULL,
    tier         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    accessed_at  TEXT NOT NULL,
    importance   REAL NOT NULL,
    tags         TEXT NOT NULL,
    embedding    TEXT
);
CREATE TRIGGER IF NOT EXISTS invalidate_legacy_embedding AFTER INSERT ON memory_revision
BEGIN
    UPDATE legacy_memory_meta SET embedding=NULL WHERE record_id=NEW.record_id;
END;
CREATE INDEX IF NOT EXISTS idx_legacy_meta_agent ON legacy_memory_meta(agent_id);
CREATE INDEX IF NOT EXISTS idx_legacy_meta_tier ON legacy_memory_meta(tier);
CREATE INDEX IF NOT EXISTS idx_legacy_meta_record ON legacy_memory_meta(record_id);
"""


def _parse_dt(raw: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(raw))


def _request_id() -> str:
    return f"ams-{uuid4().hex}"


def _principal_for(agent_id: str) -> MemoryPrincipal:
    """Map a legacy agent id onto a server-owned AMS workspace."""

    workspace = "legacy_" + hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:24]
    return MemoryPrincipal(
        principal_id=workspace,
        principal_kind="service",
        workspace_id=workspace,
        roles=frozenset({"owner"}),
    )


class AMSMemoryAdapter:
    """Agency Memory Service-shaped memory backend whose notes live in AMS storage."""

    def __init__(self, db_path: str = ":memory:", embedder: Embedder | None = None) -> None:
        self._db_path = str(db_path)
        self._embedder = embedder
        markdown_root = (
            Path(self._db_path).parent / "memory_markdown"
            if self._db_path != ":memory:"
            else Path("memory_markdown")
        )
        self._service = MemoryService(self._db_path, markdown_root=markdown_root)
        self._conn: aiosqlite.Connection | None = None
        self._initialized = False
        self._init_lock = asyncio.Lock()

    async def __aenter__(self) -> Self:
        await self.initialize()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    @property
    def db_path(self) -> str:
        return self._db_path

    @property
    def embedder(self) -> Embedder | None:
        """Compatibility with Agency Memory Service retrieval engines (embeddings stay best-effort)."""

        return self._embedder

    @property
    def connection(self) -> aiosqlite.Connection:
        """AMS persistence seam, kept for legacy readiness probes."""

        return self._service.store.connection

    def principal_for(self, agent_id: str) -> MemoryPrincipal:
        """The server-owned principal backing ``agent_id`` (an operator seam)."""

        return _principal_for(agent_id)

    async def record_id_for(self, item_id: str) -> str | None:
        """The AMS record id for a legacy item id, if the item is live."""

        row = await self._meta_by_id(item_id)
        return str(row["record_id"]) if row is not None else None

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self._init_lock:
            if self._initialized:
                return
            await self._service.initialize()
            self._conn = (
                self.connection
                if self._db_path == ":memory:"
                else await aiosqlite.connect(self._db_path)
            )
            self._conn.row_factory = aiosqlite.Row
            await self._conn.execute("PRAGMA journal_mode=WAL")
            await self._conn.execute("PRAGMA busy_timeout=5000")
            await self._conn.executescript(_META_SCHEMA)
            async with self._service.store.transaction() as conn:
                async with conn.execute("PRAGMA table_info(legacy_memory_meta)") as cursor:
                    columns = {row[1] for row in await cursor.fetchall()}
                if "embedding_model" not in columns:
                    await conn.execute(
                        "ALTER TABLE legacy_memory_meta ADD COLUMN embedding_model TEXT"
                    )
            self._initialized = True
            logger.debug("ams_adapter.initialized")

    async def close(self) -> None:
        if self._conn is not None:
            if self._db_path != ":memory:":
                await self._conn.close()
            self._conn = None
        await self._service.close()
        self._initialized = False

    async def check_ready(self) -> bool:
        """Legacy readiness probe against the AMS store."""

        try:
            await self.initialize()
            async with self._meta.execute(
                "SELECT item_id FROM legacy_memory_meta LIMIT 1"
            ) as cursor:
                await cursor.fetchone()
            return await self._service.store.check_ready()
        except (OSError, aiosqlite.Error, RuntimeError):
            return False

    async def _flush_changes(self) -> None:
        if self._db_path == ":memory:":
            return
        try:
            await self.sync_markdown(limit=10)
        except (OSError, aiosqlite.Error, RuntimeError):
            # The database commit already succeeded. Retain pending events for retry.
            logger.warning("ams_adapter.markdown_deferred")

    async def sync_markdown(self, limit: int = 100) -> dict[str, Any]:
        """Publish approved notes under the database's managed directory."""
        if self._db_path == ":memory:":
            raise ValueError("Markdown sync requires a persistent database")
        await self.initialize()
        return await self._service.project_pending(max_events=limit)

    # ------------------------------------------------------------ metadata

    @property
    def _meta(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("AMSMemoryAdapter is not initialized")
        return self._conn

    async def _meta_by_id(self, item_id: str) -> aiosqlite.Row | None:
        await self.initialize()
        async with self._meta.execute(
            "SELECT * FROM legacy_memory_meta WHERE item_id = ?", (item_id,)
        ) as cursor:
            return await cursor.fetchone()

    async def _meta_by_record(self, record_id: str) -> aiosqlite.Row | None:
        await self.initialize()
        async with self._meta.execute(
            "SELECT * FROM legacy_memory_meta WHERE record_id = ?", (record_id,)
        ) as cursor:
            return await cursor.fetchone()

    async def _agent_ids(self) -> list[str]:
        await self.initialize()
        async with self._meta.execute("SELECT DISTINCT agent_id FROM legacy_memory_meta") as cursor:
            return [str(row["agent_id"]) for row in await cursor.fetchall()]

    async def _item_from_row(self, row: aiosqlite.Row) -> MemoryItem | None:
        """Read note content from AMS; the meta row supplies legacy fields only."""

        agent_id = str(row["agent_id"])
        view = await self._service.get(_principal_for(agent_id), str(row["record_id"]))
        if view is None:
            return None
        embedding = row["embedding"]
        return MemoryItem(
            id=str(row["item_id"]),
            agent_id=agent_id,
            content=str(view["body_md"]),
            tier=MemoryTier(str(row["tier"])),
            created_at=_parse_dt(str(row["created_at"])),
            accessed_at=_parse_dt(str(row["accessed_at"])),
            importance=float(row["importance"]),
            tags=json.loads(str(row["tags"])),
            embedding=json.loads(str(embedding)) if embedding else None,
        )

    async def _write_meta(
        self,
        conn: aiosqlite.Connection,
        record_id: str,
        item: MemoryItem,
        embedding: list[float] | None,
    ) -> None:
        cursor = await conn.execute(
            """
            INSERT INTO legacy_memory_meta
                (item_id, record_id, agent_id, tier, created_at, accessed_at,
                 importance, tags, embedding, embedding_model)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
                record_id=excluded.record_id, agent_id=excluded.agent_id,
                tier=excluded.tier, created_at=excluded.created_at,
                accessed_at=excluded.accessed_at, importance=excluded.importance,
                tags=excluded.tags, embedding=excluded.embedding, embedding_model=excluded.embedding_model
            WHERE legacy_memory_meta.record_id=excluded.record_id AND legacy_memory_meta.agent_id=excluded.agent_id
            """,
            (
                item.id,
                record_id,
                item.agent_id,
                item.tier.value,
                item.created_at.isoformat(),
                item.accessed_at.isoformat(),
                item.importance,
                json.dumps(item.tags),
                json.dumps(embedding) if embedding is not None else None,
                self._embedding_model if embedding is not None else None,
            ),
        )
        if cursor.rowcount != 1:
            raise MemoryConflictError("item_conflict")

    async def store(self, item: MemoryItem) -> MemoryItem:
        """Publish an auto-approved legacy note and its metadata in one transaction."""
        await self.initialize()
        if not 1 <= len(item.content) <= MAX_BODY_CHARS:
            raise MemoryValidationError("invalid_body")
        principal = _principal_for(item.agent_id)
        previous = await self._meta_by_id(item.id)
        now = _now_iso()
        if previous is not None:
            if previous["agent_id"] != item.agent_id:
                raise MemoryConflictError("item_conflict")
            record_id = str(previous["record_id"])
            record = await self._service.store.get_current(record_id)
            if (
                not record
                or record["workspace_id"] != principal.workspace_id
                or record["kind"] != _KIND
                or record["owner_id"] != principal.principal_id
                or record["lifecycle"] != "active"
            ):
                raise MemoryConflictError("item_conflict")
            expected = int(record["current_revision"])
        else:
            record_id = "mem_" + uuid4().hex
            expected = 0
            record = {
                "id": record_id,
                "workspace_id": principal.workspace_id,
                "owner_id": principal.principal_id,
                "visibility": "workspace",
                "kind": _KIND,
                "source_authority": "ams",
                "created_at": now,
            }
        record.update(lifecycle="active", current_revision=expected + 1, updated_at=now)
        revision = {
            "revision": expected + 1,
            "title": _TITLE,
            "body_md": item.content,
            "actor": principal.principal_id,
            "event_at": now,
            "supersedes": expected or None,
            "content_hash": canonical_hash(_TITLE, item.content),
        }
        embedding = None if isinstance(self._embedder, JinaEmbedder) else item.embedding
        if embedding is None and self._embedder is not None:
            try:
                embedding = await self._embedder(item.content)
            except Exception:  # noqa: BLE001 - optional embeddings must not block storage
                logger.warning("ams_adapter.embed_failed")

        async def metadata(conn: aiosqlite.Connection) -> None:
            await self._write_meta(conn, record_id, item, embedding)

        if not await self._service.store.commit_revision(
            record,
            revision,
            self._service._identifiers(_TITLE, item.content),
            {
                "operation": "publish",
                "destination": destination_for(principal.workspace_id),
                "created_at": now,
            },
            expected,
            on_commit=metadata,
        ):
            raise MemoryConflictError("revision_conflict")
        await self._flush_changes()
        logger.debug("ams_adapter.stored", tier=item.tier.value)
        return item

    async def get(self, item_id: str) -> MemoryItem | None:
        row = await self._meta_by_id(item_id)
        return await self._item_from_row(row) if row is not None else None

    async def search(self, query: MemoryQuery) -> list[MemoryItem]:
        await self.initialize()
        clauses: list[str] = []
        params: list[Any] = []
        if query.agent_id is not None:
            clauses.append("agent_id = ?")
            params.append(query.agent_id)
        if query.tier is not None:
            clauses.append("tier = ?")
            params.append(query.tier.value)
        if query.tags:
            placeholders = ", ".join("?" for _ in query.tags)
            clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(tags) AS tag WHERE tag.value IN ({placeholders}))"
            )
            params.extend(query.tags)
        where = " AND ".join(clauses) if clauses else "1 = 1"
        params.append(query.limit)
        async with self._meta.execute(
            "SELECT * FROM legacy_memory_meta WHERE "
            + where
            + " ORDER BY importance DESC, accessed_at DESC LIMIT ?",
            params,
        ) as cursor:
            rows = await cursor.fetchall()
        items: list[MemoryItem] = []
        for row in rows:
            item = await self._item_from_row(row)
            if item is not None:
                items.append(item)
        return items

    async def _ams_items(self, text: str, *, agent_id: str | None, limit: int) -> list[MemoryItem]:
        await self.initialize()
        agent_ids = [agent_id] if agent_id is not None else await self._agent_ids()
        found: list[MemoryItem] = []
        for candidate_agent in agent_ids:
            principal = _principal_for(candidate_agent)
            result = await self._service.search(principal, text, limit=limit)
            for view in result["items"]:
                item: MemoryItem | None
                row = await self._meta_by_record(str(view["record_id"]))
                if row is None:
                    native = await self._service.get(principal, str(view["record_id"]))
                    if (
                        not native
                        or native["lifecycle"] != "active"
                        or native["revision"] != view["revision"]
                    ):
                        continue
                    content = native["body_md"].strip() or native["title"]
                    if "relation" in view:
                        rel = view["relation"]
                        content = (
                            f"{rel['checkpoint_id']}@{rel['checkpoint_revision']} implements "
                            f"{rel['decision_id']}@{rel['decision_revision']} "
                            f"(evidence {rel['evidence_id']})\n{content}"
                        )
                    item = MemoryItem(
                        id=native["record_id"],
                        agent_id=candidate_agent,
                        content=content,
                        created_at=_parse_dt(native["updated_at"]),
                        accessed_at=_parse_dt(native["updated_at"]),
                    )
                elif row["agent_id"] == candidate_agent:
                    item = await self._item_from_row(row)
                else:
                    continue
                if item is not None and item not in found:
                    found.append(item)
                if len(found) >= limit:
                    return found
        return found

    async def search_text(
        self, text: str, *, agent_id: str | None = None, limit: int = 10
    ) -> list[MemoryItem]:
        found = await self._ams_items(text, agent_id=agent_id, limit=limit)
        if found or extract_identifiers(text) or RELATION_QUERY.fullmatch(text.strip()):
            return found
        terms = tokenize(text)
        if not terms:
            return []
        candidates = (
            await self.list_by_agent(agent_id, limit=1000)
            if agent_id is not None
            else await self.list_all(limit=1000)
        )
        scored: list[tuple[int, MemoryItem]] = []
        for item in candidates:
            haystack = (item.content + " " + " ".join(item.tags)).lower()
            score = sum(1 for term in terms if term in haystack)
            if score:
                scored.append((score, item))
        scored.sort(key=lambda pair: (-pair[0], -pair[1].importance))
        return [item for _, item in scored[:limit]]

    @property
    def _embedding_model(self) -> str | None:
        if isinstance(self._embedder, JinaEmbedder):
            return self._embedder.model
        return None

    async def search_vectors(
        self, query_vector: list[float], *, agent_id: str | None = None, limit: int = 10
    ) -> list[MemoryItem]:
        """Rank active notes with stored embeddings, restricted before scoring."""
        await self.initialize()
        norm = math.hypot(*query_vector)
        if not norm or not math.isfinite(norm) or limit <= 0:
            return []
        sql = (
            "SELECT m.* FROM legacy_memory_meta m JOIN memory_record r ON m.record_id=r.id "
            "WHERE m.embedding IS NOT NULL AND m.embedding_model IS ? AND r.lifecycle='active'"
        )
        params = [self._embedding_model]
        if agent_id is not None:
            sql += " AND m.agent_id=? AND r.workspace_id=?"
            params.extend([agent_id, _principal_for(agent_id).workspace_id])
        scored = []
        async with self._meta.execute(sql, params) as cursor:
            async for row in cursor:
                vector = json.loads(row["embedding"])
                if len(vector) != len(query_vector):
                    continue
                size = math.hypot(*vector)
                if not size:
                    continue
                score = sum(a * b for a, b in zip(query_vector, vector, strict=True)) / (
                    size * norm
                )
                if score > 0 and math.isfinite(score):
                    scored.append((score, row))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["item_id"]))
        return [
            item
            for _, row in scored[:limit]
            if (item := await self._item_from_row(row)) is not None
        ]

    async def search_fts(
        self, match: str, *, agent_id: str | None = None, limit: int = 10
    ) -> list[MemoryItem]:
        # AMS re-tokenizes and quotes before FTS5; raw match syntax is text here.
        return await self._ams_items(match, agent_id=agent_id, limit=limit)

    async def list_by_agent(self, agent_id: str, limit: int = 100) -> list[MemoryItem]:
        await self.initialize()
        async with self._meta.execute(
            "SELECT * FROM legacy_memory_meta WHERE agent_id = ? ORDER BY accessed_at DESC LIMIT ?",
            (agent_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [item for row in rows if (item := await self._item_from_row(row)) is not None]

    async def list_by_tier(self, tier: MemoryTier, limit: int = 1000) -> list[MemoryItem]:
        await self.initialize()
        async with self._meta.execute(
            "SELECT * FROM legacy_memory_meta WHERE tier = ? ORDER BY accessed_at DESC LIMIT ?",
            (tier.value, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [item for row in rows if (item := await self._item_from_row(row)) is not None]

    async def list_all(self, limit: int = 10000) -> list[MemoryItem]:
        await self.initialize()
        async with self._meta.execute(
            "SELECT * FROM legacy_memory_meta ORDER BY accessed_at ASC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
        return [item for row in rows if (item := await self._item_from_row(row)) is not None]

    async def touch(self, item_id: str, accessed_at: datetime | None = None) -> bool:
        return await self.touch_many([item_id], accessed_at) > 0

    async def touch_many(self, item_ids: list[str], accessed_at: datetime | None = None) -> int:
        if not item_ids:
            return 0
        await self.initialize()
        when = ensure_utc(accessed_at or datetime.now(UTC)).isoformat()
        placeholders = ", ".join("?" for _ in item_ids)
        async with self._service.store.write_lock:
            cursor = await self._meta.execute(
                f"UPDATE legacy_memory_meta SET accessed_at = ? WHERE item_id IN ({placeholders})",
                (when, *item_ids),
            )
            await self._meta.commit()
        return cursor.rowcount

    async def count(self) -> int:
        await self.initialize()
        async with self._meta.execute("SELECT COUNT(*) AS n FROM legacy_memory_meta") as cursor:
            row = await cursor.fetchone()
        return int(row["n"]) if row is not None else 0

    async def update_tier(self, item_id: str, tier: MemoryTier) -> MemoryItem | None:
        row = await self._meta_by_id(item_id)
        if row is None:
            return None
        # Tier is adapter metadata. Aging does not revise the note body
        # or enqueue a second Markdown publication.
        async with self._service.store.write_lock:
            cursor = await self._meta.execute(
                "UPDATE legacy_memory_meta SET tier = ? WHERE item_id = ?", (tier.value, item_id)
            )
            await self._meta.commit()
        if cursor.rowcount == 0:
            return None
        return await self.get(item_id)

    async def delete(self, item_id: str) -> bool:
        row = await self._meta_by_id(item_id)
        if row is None:
            return False
        principal = _principal_for(str(row["agent_id"]))
        view = await self._service.get(principal, str(row["record_id"]))
        if view is not None:
            await self._service.withdraw(
                principal,
                str(row["record_id"]),
                _request_id(),
                int(view["revision"]),
            )
        async with self._service.store.write_lock:
            await self._meta.execute("DELETE FROM legacy_memory_meta WHERE item_id = ?", (item_id,))
            await self._meta.commit()
        await self._flush_changes()
        logger.debug("ams_adapter.deleted")
        return True


__all__ = ["AMSMemoryAdapter"]

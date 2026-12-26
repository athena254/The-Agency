"""Multi-mode retrieval for the Agency Memory Service.

Three modes are exposed:

* :meth:`RetrievalEngine.semantic_search` - SQLite FTS5 full-text search with a
  local fallback when FTS yields nothing.
* :meth:`RetrievalEngine.graph_search` - lightweight tag/entity co-occurrence
  traversal (no external graph DB required).
* :meth:`RetrievalEngine.hybrid_search` - merge of the two, de-duplicated and
  re-ranked.
"""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable

import structlog

from agency.memory.service.embedder import Embedder, JinaEmbedder
from agency.memory.service.interfaces import MemoryBackend
from agency.memory.service.models import extract_identifiers
from agency.memory.service.ontology import RELATION_QUERY
from agency.memory.service.types import MemoryItem, utc_now

logger = structlog.get_logger(__name__)

DEFAULT_LIMIT = 10
_TERM_PATTERN = re.compile(r"[A-Za-z0-9_]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)


def _split_camel(value: str) -> list[str]:
    return re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+", value)


def tokenize(text: str) -> list[str]:
    """Split text into meaningful lowercase tokens."""
    raw = _TERM_PATTERN.findall(text)
    out: list[str] = []
    for token in raw:
        parts = _split_camel(token) or [token]
        for part in parts:
            low = part.lower()
            # Digit chunks of an alphanumeric run (the "31" in an ID-like
            # token) prefix-match unrelated records; exact-ID search is
            # handled before the lexical supplement.
            if low and low not in _STOPWORDS and len(low) >= 2 and not low.isdigit():
                out.append(low)
    # de-duplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for t in out:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


def build_fts_match(query: str) -> str:
    """Turn free text into a safe FTS5 ``MATCH`` expression."""
    tokens = tokenize(query)
    if not tokens:
        raw = _TERM_PATTERN.findall(query)
        tokens = [t.lower() for t in raw if t]
    if not tokens:
        return ""
    return " OR ".join(f'"{token}"*' for token in tokens)


@runtime_checkable
class _VectorSearchBackend(Protocol):
    @property
    def embedder(self) -> Embedder | None: ...

    async def search_vectors(
        self, query_vector: list[float], *, agent_id: str | None = None, limit: int = 10
    ) -> list[MemoryItem]: ...


class RetrievalEngine:
    """Search across agent memory using embeddings (free Lattice model), FTS, or both."""

    def __init__(self, store: MemoryBackend, embedder: Embedder | None = None) -> None:
        """Create an engine for ``store``; ``embedder`` overrides the store's own."""
        self._store = store
        self._embedder = embedder

    async def semantic_search(
        self,
        query: str,
        agent_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> list[MemoryItem]:
        """Embedding-similarity search over Agency Memory Service memory, with an FTS fallback."""
        results: list[MemoryItem] = []
        if (
            isinstance(self._store, _VectorSearchBackend)
            and not extract_identifiers(query)
            and not RELATION_QUERY.fullmatch(query.strip())
        ):
            embedder = self._embedder or self._store.embedder
            if embedder is not None:
                try:
                    query_vector = (
                        await embedder.query(query)
                        if isinstance(embedder, JinaEmbedder)
                        else await embedder(query)
                    )
                    results = await self._store.search_vectors(
                        query_vector, agent_id=agent_id, limit=limit
                    )
                except Exception:  # noqa: BLE001 — embeddings are best-effort; FTS remains available
                    logger.debug("retrieval.vector_search_unavailable", agent_id=agent_id)
                    results = []

        # Include native records even when vectors are available for legacy notes.
        lexical = await self._store.search_text(query, agent_id=agent_id, limit=limit)
        seen = {item.id for item in results}
        results.extend(item for item in lexical if item.id not in seen)

        # Phrase boost: items containing the full query phrase first.
        q_lower = query.strip().lower()
        if q_lower and len(results) > 1 and not extract_identifiers(query):
            phrase_hits = [r for r in results if q_lower in r.content.lower()]
            others = [r for r in results if q_lower not in r.content.lower()]
            results = phrase_hits + others

        results = results[:limit]
        if results:
            now = utc_now()
            await self._store.touch_many([item.id for item in results], now)
            results = [item.model_copy(update={"accessed_at": now}) for item in results]
        logger.debug(
            "retrieval.semantic_search",
            agent_id=agent_id,
            results=len(results),
        )
        return results[:limit]

    async def graph_search(
        self,
        entity: str,
        relationship: str = "related",
        limit: int = DEFAULT_LIMIT,
        agent_id: str | None = None,
    ) -> list[MemoryItem]:
        """Lightweight tag/entity co-occurrence traversal."""
        if relationship in {"implements", "implemented_by"}:
            request = f"{relationship} {entity.strip()}"
            if agent_id is None or not RELATION_QUERY.fullmatch(request):
                return []
            return await self._store.search_text(request, agent_id=agent_id, limit=limit)
        if relationship != "related" or not entity.strip():
            return []
        if agent_id is not None:
            candidates = await self._store.list_by_agent(agent_id, limit=1000)
        else:
            candidates = await self._store.list_all(limit=1000)

        entity_low = entity.strip().lower()
        seed_ids: set[str] = set()
        seed_tags: set[str] = set()
        for item in candidates:
            if entity_low in item.content.lower() or any(
                entity_low in t.lower() for t in item.tags
            ):
                seed_ids.add(item.id)
                seed_tags.update(t.lower() for t in item.tags)

        related: list[MemoryItem] = []
        seen: set[str] = set(seed_ids)
        for item in candidates:
            if item.id in seen:
                continue
            item_tags = {t.lower() for t in item.tags}
            if seed_tags and (item_tags & seed_tags) or entity_low in item.content.lower():
                related.append(item)
                seen.add(item.id)
        # rank by importance then recency (newest first on ties)
        related.sort(key=lambda m: (-m.importance, -m.accessed_at.timestamp()), reverse=False)
        return related[:limit]

    async def hybrid_search(
        self,
        query: str,
        agent_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> list[MemoryItem]:
        """Combine semantic and graph results, de-duplicated and re-ranked."""
        semantic = await self.semantic_search(query, agent_id=agent_id, limit=limit)
        if RELATION_QUERY.fullmatch(query.strip()) or extract_identifiers(query):
            return semantic
        graph = await self.graph_search(
            query, relationship="related", limit=limit, agent_id=agent_id
        )

        merged: list[MemoryItem] = []
        seen: set[str] = set()
        for item in (*semantic, *graph):
            if item.id in seen:
                continue
            seen.add(item.id)
            merged.append(item)

        # Re-rank: semantic order first (already relevance), then by importance.
        sem_ids = {i.id for i in semantic}
        merged.sort(key=lambda m: (0 if m.id in sem_ids else 1, -m.importance))
        merged = merged[:limit]

        if merged:
            now = utc_now()
            # touch already done in semantic; touch graph-only
            graph_only = [i.id for i in merged if i.id not in sem_ids]
            if graph_only:
                await self._store.touch_many(graph_only, now)
        logger.debug(
            "hybrid_search",
            agent_id=agent_id,
            semantic=len(semantic),
            graph=len(graph),
            results=len(merged),
        )
        return merged

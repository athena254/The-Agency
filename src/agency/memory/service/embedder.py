"""AMS embeddings. Remote Jina requests require explicit provider selection."""

from __future__ import annotations

import asyncio
import math
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import structlog

logger = structlog.get_logger(__name__)

Embedder = Callable[[str], Awaitable[list[float]]]
"""Async text → vector mapping used for Agency Memory Service memory embeddings."""

DEFAULT_VECTOR_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
"""Matches the Lattice ``vector_model`` default (``lattice/models.py:283``)."""


def default_vector_model() -> str:
    """The embedding model name: Lattice default, ``LATTICE_VECTOR_MODEL`` overridable."""

    return os.environ.get("LATTICE_VECTOR_MODEL", "").strip() or DEFAULT_VECTOR_MODEL


class SentenceTransformerEmbedder:
    """Lazy ``sentence-transformers`` embedder using the Lattice free embedding model."""

    def __init__(self, model_name: str | None = None) -> None:
        self._model_name = model_name or default_vector_model()
        self._model: Any = None

    def _load(self) -> None:
        # Optional dependency (extra "memory"); default_embedder() gates on its presence.
        from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

        self._model = SentenceTransformer(self._model_name)

    def _embed(self, text: str) -> list[float]:
        vector = self._model.encode(text, normalize_embeddings=True)
        return [float(value) for value in vector]

    async def __call__(self, text: str) -> list[float]:
        if self._model is None:
            await asyncio.to_thread(self._load)
        return await asyncio.to_thread(self._embed, text)


class JinaEmbedder:
    """Text-only AMS adapter for Jina's normalized retrieval vectors."""

    model = "jina-embeddings-v5-omni-small"

    def __init__(self, key: str) -> None:
        if not key.strip():
            raise ValueError("JINA_API_KEY is required")
        self._key = key.strip()

    async def __call__(self, text: str) -> list[float]:
        return (await self.passages([text]))[0]

    async def query(self, text: str) -> list[float]:
        return (await self._embed([text], "retrieval.query"))[0]

    async def passages(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, "retrieval.passage")

    async def _embed(self, texts: list[str], task: str) -> list[list[float]]:
        from agency.peers.redaction import redact_text

        if not texts or any(not text.strip() for text in texts):
            raise ValueError("Empty embedding input")
        inputs = []
        for text in texts:
            clean = re.sub(r"\bjina_[A-Za-z0-9_-]{20,}", "[REDACTED]", redact_text(text))
            for key, value in os.environ.items():
                if len(value) >= 12 and key.endswith(
                    ("_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_TOKENS")
                ):
                    clean = clean.replace(value, "[REDACTED]")
            inputs.append({"text": clean})
        async with httpx.AsyncClient(
            timeout=30 if len(texts) > 1 else 10, follow_redirects=False
        ) as client:
            response = await client.post(
                "https://api.jina.ai/v1/embeddings",
                headers={"Authorization": f"Bearer {self._key}"},
                json={
                    "model": self.model,
                    "task": task,
                    "normalized": True,
                    "input": inputs,
                },
            )
        if response.status_code != 200:
            raise RuntimeError(f"Jina embedding request failed ({response.status_code})")
        try:
            data = response.json()["data"]
            if not isinstance(data, list) or len(data) != len(texts):
                raise ValueError
            if len(data) > 1:
                data = sorted(data, key=lambda row: row["index"])
            result: list[list[float]] = []
            for index, row in enumerate(data):
                vector = row["embedding"]
                if (
                    row.get("index", 0) != index
                    or not isinstance(vector, list)
                    or len(vector) != 1024
                    or not all(type(x) in (int, float) and math.isfinite(x) for x in vector)
                    or not math.isclose(math.hypot(*vector), 1.0, abs_tol=0.02)
                ):
                    raise ValueError
                result.append([float(x) for x in vector])
            return result
        except (KeyError, IndexError, ValueError, TypeError, OverflowError):
            pass
        raise ValueError("Invalid Jina embedding response")


def default_embedder() -> SentenceTransformerEmbedder | JinaEmbedder | None:
    """Remote embeddings are opt-in. Missing dependencies leave lexical recall available."""
    if os.getenv("AGENCY_MEMORY_EMBEDDER", "").strip().lower() == "jina":
        key = os.getenv("JINA_API_KEY", "").strip()
        if not key:
            logger.warning("memory.jina_key_missing")
            return None
        return JinaEmbedder(key)

    try:
        import sentence_transformers  # noqa: F401  # type: ignore[import-not-found]
    except ImportError:
        return None
    return SentenceTransformerEmbedder()

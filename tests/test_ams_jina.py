"""Offline Jina provider contract and integration with the factory backend."""

import json
from pathlib import Path

import httpx
import pytest

from agency.memory.factory import build_memory_backend
from agency.memory.service.embedder import JinaEmbedder, default_embedder
from agency.memory.service.retrieval import RetrievalEngine
from agency.memory.service.types import MemoryItem


async def test_jina_tasks_and_model_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENCY_MEMORY_EMBEDDER", "jina")
    monkeypatch.setenv("JINA_API_KEY", "synthetic-key")
    provider = default_embedder()
    assert isinstance(provider, JinaEmbedder)
    calls = []
    vector = [1.0] + [0.0] * 1023

    async def send(
        client: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        assert str(request.url) == "https://api.jina.ai/v1/embeddings"
        assert request.headers["authorization"] == "Bearer synthetic-key"
        data = json.loads(request.content)
        assert data["model"] == "jina-embeddings-v5-omni-small" and data["normalized"]
        calls.append((data["task"], data["input"][0]["text"]))
        return httpx.Response(200, json={"data": [{"embedding": vector}]})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    path = str(tmp_path / "db")
    async with build_memory_backend(path) as local:
        await local.store(MemoryItem(agent_id="alice", content="pear", embedding=vector))
    async with build_memory_backend(path, embedder=provider) as backend:
        note = await backend.store(MemoryItem(agent_id="alice", content="sunset"))
        engine = RetrievalEngine(backend)
        assert [i.id for i in await engine.semantic_search("coucher", "alice")] == [note.id]
        assert not await engine.semantic_search("AB-999 sunset", "alice")
        assert calls == [("retrieval.passage", "sunset"), ("retrieval.query", "coucher")]
    async with build_memory_backend(path) as local:
        assert [i.content for i in await local.search_vectors(vector, agent_id="alice")] == ["pear"]


@pytest.mark.parametrize("status", [200, 429, 503])
async def test_fallback_on_bad_jina_response(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    async def send(
        client: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        return httpx.Response(status, json={"data": [{"embedding": [0.0]}]})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with build_memory_backend(":memory:", embedder=JinaEmbedder("fake")) as backend:
        note = await backend.store(MemoryItem(agent_id="alice", content="sunset"))
        assert not await backend.search_vectors([1.0], agent_id="alice")
        results = await RetrievalEngine(backend).semantic_search("sunset", "alice")
        assert [item.id for item in results] == [note.id]


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENCY_MEMORY_EMBEDDER", "jina")
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    assert default_embedder() is None


async def test_backfill_only_current_revisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.memory.maintenance import backfill_jina

    path = str(tmp_path / "db")
    monkeypatch.setenv("AGENCY_MEMORY_DB", path)
    monkeypatch.setenv("AGENCY_MEMORY_EMBEDDER", "jina")
    monkeypatch.setenv("JINA_API_KEY", "synthetic-key")
    async with build_memory_backend(path) as a:
        x = await a.store(MemoryItem(agent_id="agent", content="secret synthetic-key"))
        await a.store(MemoryItem(agent_id="agent", content="second"))
        calls = []

        async def send(
            client: httpx.AsyncClient, request: httpx.Request, **kwargs: object
        ) -> httpx.Response:
            texts = [i["text"] for i in json.loads(request.content)["input"]]
            assert all("synthetic-key" not in t for t in texts)
            if not calls:
                await a.store(x.model_copy(update={"content": "changed"}))
            calls.append(texts)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": n, "embedding": [1.0 if t == "second" else -1.0] + [0.0] * 1023}
                        for n, t in reversed(list(enumerate(texts)))
                    ]
                },
            )

        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        assert await backfill_jina() == 1
        assert await backfill_jina() == 1
        assert await backfill_jina() == 0
        assert len(calls) == 2 and calls[1] == ["changed"]
        changed = await a.get(x.id)
        assert changed and changed.embedding and changed.embedding[0] == -1.0

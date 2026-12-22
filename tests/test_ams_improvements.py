"""Regression tests for the factory backend and scoped AMS queries."""

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from agency.memory.factory import build_memory_backend
from agency.memory.service.models import (
    MemoryConflictError,
    MemoryDeniedError,
    MemoryValidationError,
)
from agency.memory.service.retrieval import RetrievalEngine
from agency.memory.service.service import MemoryService
from agency.memory.service.types import MemoryItem
from tests.test_memory_service_core import add_active, forge_record, principal


async def test_atomic_replacement(tmp_path: Path) -> None:
    path = str(tmp_path / "db")
    async with build_memory_backend(path) as a:
        x = await a.store(MemoryItem(agent_id="alice", content="original"))
        rid = await a.record_id_for(x.id)
        with pytest.raises(MemoryValidationError):
            await a.store(x.model_copy(update={"content": "x" * 100001}))
        with pytest.raises(MemoryConflictError):
            await a.store(x.model_copy(update={"agent_id": "bob"}))
        await a.connection.execute(
            "CREATE TEMP TRIGGER fail BEFORE UPDATE ON legacy_memory_meta BEGIN SELECT RAISE(ABORT,'fail'); END"
        )
        with pytest.raises(sqlite3.IntegrityError):
            await a.store(x.model_copy(update={"content": "replacement"}))
    async with build_memory_backend(path) as a:
        old = await a.get(x.id)
        assert old and old.content == "original"
        await a.store(x.model_copy(update={"content": "replacement"}))
        assert await a.record_id_for(x.id) == rid
        assert not await a.search_text("original", agent_id="alice")
        assert await a.search_text("replacement", agent_id="alice")


async def test_factory_recall(tmp_path: Path) -> None:
    async def embed(text: str) -> list[float]:
        return [1.0, 0.0] if text in {"automobile", "car"} else [0.0, 1.0]

    path = str(tmp_path / "db")
    async with (
        build_memory_backend(path, embedder=embed) as a,
        MemoryService(path, tmp_path / "md") as s,
    ):
        e = RetrievalEngine(a)
        x = await a.store(MemoryItem(agent_id="alice", content="automobile"))
        await a.store(MemoryItem(agent_id="bob", content="automobile"))
        assert [i.id for i in await e.semantic_search("car", "alice")] == [x.id]
        assert not await e.semantic_search("AB-999 automobile", "alice")
        p = a.principal_for("alice")
        rid = await add_active(s, p, "native", "Decision", "mauve", target="workspace")
        assert (await e.semantic_search("mauve", "alice"))[0].id == rid
        native = await a.record_id_for(x.id)
        assert native
        old = await s.get(p, native)
        assert old
        await s.revise(p, native, "revise-note", old["revision"], body_md="pear")
        assert not await e.semantic_search("car", "alice")
        cp = await s.checkpoint(p, "job_forge_42", forge_record())
        await s.link_decision(p, cp["record_id"], 1, rid, 2)
        hits = await e.graph_search(cp["record_id"], "implements", agent_id="alice")
        assert hits[0].id == rid and "ev-123" in hits[0].content
        assert not await e.graph_search(cp["record_id"], "implements", agent_id="bob")


async def test_paging_and_context(tmp_path: Path) -> None:
    async with MemoryService(str(tmp_path / "db"), tmp_path / "md") as s:
        p = principal()
        expected = set()
        for i in range(65):
            expected.add(
                await add_active(
                    s, p, str(i), "AB-123" if i % 2 else "note", "saffron " + "\u6f22" * 2500
                )
            )
        await s.propose(p, "draft-proposal", "decision", "pending", "saffron", [], "project")
        for query, size in [("saffron", 100), ("AB-123 saffron", 11)]:
            cursor = None
            seen: list[str] = []
            for _ in range(10):
                page = await s.search(p, query, limit=size, cursor=cursor)
                seen.extend(item["record_id"] for item in page["items"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
            assert cursor is None and set(seen) == expected and len(seen) == 65
        for query in ("", "saffron"):
            ctx = await s.agent_context(p, query)
            assert ctx["items"] and all(i["lifecycle"] == "active" for i in ctx["items"])
            assert len(json.dumps(ctx["items"], ensure_ascii=False).encode()) <= 2000


async def test_scoped_links(tmp_path: Path) -> None:
    async with MemoryService(str(tmp_path / "db"), tmp_path / "md") as s:
        p = principal()
        d = await add_active(s, p, "decision", "decision", "test", target="private")
        cid = (await s.checkpoint(p, "job_forge_42", forge_record()))["record_id"]
        fake = await add_active(s, p, "fake", "job_forge_42", "fake", kind="checkpoint")
        with pytest.raises(MemoryDeniedError):
            await s.link_decision(p, fake, 2, d, 2)
        with pytest.raises(MemoryDeniedError):
            await s.link_decision(p, cid, 1, d, 1)
        await s.link_decision(p, cid, 1, d, 2)
        await s.link_decision(p, cid, 1, d, 2)
        assert len((await s.related(p, cid))["items"]) == 1
        assert (await s.search(p, "implemented_by " + d))["items"][0]["record_id"] == cid
        assert (await s.agent_context(p, "implements " + cid))["items"][0]["relation"][
            "evidence_id"
        ] == "ev-123"
        for denied in (
            principal(principal_id="bob"),
            principal(project_id="other"),
            principal(workspace_id="other"),
            principal(roles=frozenset()),
        ):
            assert not (await s.related(denied, cid))["items"]
            assert not (await s.related(denied, d, inverse=True))["items"]
        await s.revise(p, d, "revise-decision", 2, body_md="changed")
        assert not (await s.related(p, cid))["items"]
        await s.link_decision(p, cid, 1, d, 3)
        await s.withdraw(p, cid, "withdraw-checkpoint", 1)
        assert not (await s.related(p, d, inverse=True))["items"]


async def test_concurrent_replacements_have_one_winner(tmp_path: Path) -> None:
    barrier = asyncio.Barrier(2)

    async def embed(text: str) -> list[float]:
        if text != "old":
            await asyncio.wait_for(barrier.wait(), timeout=5)
        return [1.0]

    async with build_memory_backend(str(tmp_path / "db"), embedder=embed) as a:
        x = await a.store(MemoryItem(agent_id="alice", content="old"))
        result = await asyncio.gather(
            *(
                a.store(x.model_copy(update={"content": name, "tags": [name]}))
                for name in ("one", "two")
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(r, MemoryConflictError) for r in result) == 1
        winner = await a.get(x.id)
        assert winner and winner.tags == [winner.content] and winner.content in {"one", "two"}


async def test_memory_only_backend_shares_transaction() -> None:
    async with build_memory_backend(":memory:") as a:
        note = await a.store(MemoryItem(agent_id="alice", content="persist", embedding=[1.0]))
        assert (await a.search_vectors([1.0], agent_id="alice"))[0].id == note.id
        await a.store(note.model_copy(update={"content": "updated"}))
        assert (await a.search_text("updated", agent_id="alice"))[0].id == note.id

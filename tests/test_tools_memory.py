"""Tests for MemoryQueryTool and MemoryWriteTool (real file-backed store)."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest_asyncio

from agency.memory.service.item_store import MemoryStore
from agency.memory.service.types import MemoryItem
from agency.tools.base import ToolContext
from agency.tools.builtin.memory import MemoryQueryTool, MemoryWriteTool


@pytest_asyncio.fixture
async def file_memory_store(tmp_path) -> AsyncGenerator[MemoryStore, None]:
    store = MemoryStore(str(tmp_path / "memory.db"))
    await store.initialize()
    try:
        yield store
    finally:
        await store.close()


def _ctx(store: MemoryStore | None) -> ToolContext:
    return ToolContext(agent_id="agent-1", task_id="task-1", memory_store=store)


async def test_query_with_text_finds_stored_item(file_memory_store: MemoryStore):
    await file_memory_store.store(
        MemoryItem(agent_id="agent-1", content="suspicious exfiltration channel detected")
    )
    await file_memory_store.store(MemoryItem(agent_id="agent-1", content="weather is sunny"))
    tool = MemoryQueryTool()
    result = await tool.run({"query": "exfiltration"}, _ctx(file_memory_store))
    assert result.ok is True
    assert len(result.output) == 1
    assert "exfiltration" in result.output[0]["content"]
    assert set(result.output[0]) == {"id", "content", "tier", "agent_id", "created_at"}


async def test_query_with_agent_id_in_legacy_mode_is_rejected(file_memory_store: MemoryStore):
    await file_memory_store.store(MemoryItem(agent_id="agent-7", content="first note"))
    tool = MemoryQueryTool()
    result = await tool.run({"agent_id": "agent-7"}, _ctx(file_memory_store))
    assert result.ok is False
    assert "agent_id" in (result.error or "")


async def test_query_requires_query(file_memory_store: MemoryStore):
    tool = MemoryQueryTool()
    result = await tool.run({}, _ctx(file_memory_store))
    assert result.ok is False
    assert "query required" in (result.error or "")


async def test_query_with_no_store_is_not_ok():
    tool = MemoryQueryTool()
    result = await tool.run({"query": "anything"}, _ctx(None))
    assert result.ok is False
    assert "no memory store" in (result.error or "")


async def test_write_stores_and_returns_id(file_memory_store: MemoryStore):
    tool = MemoryWriteTool()
    result = await tool.run({"content": "probe result: open port 443"}, _ctx(file_memory_store))
    assert result.ok is True
    assert result.output["id"]
    assert result.evidence["memory_id"] == result.output["id"]
    fetched = await file_memory_store.get(result.output["id"])
    assert fetched is not None
    assert fetched.content == "probe result: open port 443"
    assert fetched.agent_id == "agent-1"


async def test_write_with_title_prepends_title(file_memory_store: MemoryStore):
    tool = MemoryWriteTool()
    result = await tool.run(
        {"content": "body text", "title": "Scan Report"}, _ctx(file_memory_store)
    )
    assert result.ok is True
    fetched = await file_memory_store.get(result.output["id"])
    assert fetched is not None
    assert fetched.content.startswith("Scan Report")


async def test_write_with_no_store_is_not_ok():
    tool = MemoryWriteTool()
    result = await tool.run({"content": "hello"}, _ctx(None))
    assert result.ok is False
    assert "no memory store" in (result.error or "")


async def test_roundtrip_write_then_query(file_memory_store: MemoryStore):
    ctx = _ctx(file_memory_store)
    write_result = await MemoryWriteTool().run({"content": "roundtrip canary zephyrquake"}, ctx)
    assert write_result.ok is True
    query_result = await MemoryQueryTool().run({"query": "zephyrquake"}, ctx)
    assert query_result.ok is True
    ids = [item["id"] for item in query_result.output]
    assert write_result.output["id"] in ids


async def test_write_rejects_empty_content(file_memory_store: MemoryStore):
    tool = MemoryWriteTool()
    result = await tool.run({"content": "   "}, _ctx(file_memory_store))
    assert result.ok is False


async def test_successful_write_replayed_only_in_same_task(file_memory_store):
    ctx = _ctx(file_memory_store)
    tool = MemoryWriteTool()
    first = await tool.run({"content": " fact "}, ctx)
    second = await tool.run({"content": "fact"}, ctx)
    assert first.ok and second.evidence["replayed"] and first.output == second.output
    assert len(await file_memory_store.list_by_agent(ctx.agent_id, 10)) == 1
    ctx.task_id = "different"
    assert (await tool.run({"content": "fact"}, ctx)).output != first.output


async def test_scoped_write_receipts_do_not_cross_users(file_memory_store):
    from agency.memory.service.scope import PrincipalMemoryScope, PrincipalScope

    ctx = _ctx(file_memory_store)
    tool = MemoryWriteTool(scoped=True)
    results = []
    for user in ("alice", "bob"):
        ctx.memory_scope = PrincipalMemoryScope(
            file_memory_store, PrincipalScope("owner", "local", user)
        )
        for _ in range(2):
            result = await tool.run({"content": "same fact"}, ctx)
            assert result.ok
            results.append(result.output)
    assert results[0] == results[1] != results[2] == results[3]

"""AMS-backed legacy MemoryBackend adapter: storage, search and lifecycle."""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

import agency.memory.service as ams
from agency.memory.factory import build_memory_backend
from agency.memory.service.adapter import AMSMemoryAdapter
from agency.memory.service.service import MemoryService
from agency.memory.service.types import MemoryItem, MemoryQuery, MemoryTier


@pytest_asyncio.fixture
async def adapter(tmp_path: Path) -> AsyncGenerator[AMSMemoryAdapter, None]:
    backend = build_memory_backend(str(tmp_path / "memory.db"))
    await backend.initialize()
    try:
        yield backend
    finally:
        await backend.close()


def _ams(db_path: str, tmp_path: Path) -> MemoryService:
    return MemoryService(db_path, markdown_root=str(tmp_path / "ams-md"))


async def test_store_is_readable_through_ams_service(
    adapter: AMSMemoryAdapter, tmp_path: Path
) -> None:
    stored = await adapter.store(MemoryItem(agent_id="agent-1", content="needle alpha"))
    record_id = await adapter.record_id_for(stored.id)
    assert record_id is not None

    service = _ams(adapter.db_path, tmp_path)
    await service.initialize()
    try:
        view = await service.get(adapter.principal_for("agent-1"), record_id)
        assert view is not None
        assert view["body_md"] == "needle alpha"
        assert view["lifecycle"] == "active"
    finally:
        await service.close()


async def test_exact_and_fts_search(adapter: AMSMemoryAdapter) -> None:
    await adapter.store(
        MemoryItem(agent_id="agent-1", content="suspicious exfiltration channel detected")
    )
    await adapter.store(MemoryItem(agent_id="agent-1", content="weather is sunny"))

    fts = await adapter.search_fts("exfiltration")
    assert len(fts) == 1
    assert "exfiltration" in fts[0].content

    text = await adapter.search_text("exfiltration", agent_id="agent-1")
    assert len(text) == 1

    exact = await adapter.search(MemoryQuery(agent_id="agent-1"))
    assert len(exact) == 2


async def test_tier_update_and_touch_preserve_metadata(
    adapter: AMSMemoryAdapter, tmp_path: Path
) -> None:
    when = datetime.now(UTC) - timedelta(days=2)
    item = await adapter.store(
        MemoryItem(
            agent_id="agent-1",
            content="stable content",
            tier=MemoryTier.NORMAL,
            importance=0.7,
            tags=["scan"],
            accessed_at=when,
        )
    )
    record_id = await adapter.record_id_for(item.id)

    assert record_id is not None

    assert await adapter.touch(item.id, when + timedelta(hours=1)) is True
    touched = await adapter.get(item.id)
    assert touched is not None
    assert touched.accessed_at == when + timedelta(hours=1)
    assert touched.tier is MemoryTier.NORMAL
    assert touched.importance == 0.7
    assert touched.tags == ["scan"]

    updated = await adapter.update_tier(item.id, MemoryTier.HOT)
    assert updated is not None and updated.tier is MemoryTier.HOT
    fetched = await adapter.get(item.id)
    assert fetched is not None
    assert fetched.content == "stable content"
    assert fetched.importance == 0.7 and fetched.tags == ["scan"]

    service = _ams(adapter.db_path, tmp_path)
    await service.initialize()
    try:
        view = await service.get(adapter.principal_for("agent-1"), record_id)
        assert view is not None and view["body_md"] == "stable content"
    finally:
        await service.close()


async def test_delete_tombstones_out_of_ams_search(
    adapter: AMSMemoryAdapter, tmp_path: Path
) -> None:
    item = await adapter.store(MemoryItem(agent_id="agent-1", content="removable marker"))
    record_id = await adapter.record_id_for(item.id)
    assert record_id is not None
    assert await adapter.search_text("removable", agent_id="agent-1") != []

    service = _ams(adapter.db_path, tmp_path)
    await service.initialize()
    try:
        assert await adapter.delete(item.id) is True
        assert await adapter.delete(item.id) is False
        assert await adapter.get(item.id) is None
        assert await adapter.search_text("removable", agent_id="agent-1") == []
        assert await service.get(adapter.principal_for("agent-1"), record_id) is None
        found = await service.search(adapter.principal_for("agent-1"), "removable")
        assert found["items"] == []
    finally:
        await service.close()


def test_sms_package_removed_and_ams_exports_moved_types() -> None:
    assert importlib.util.find_spec("agency.memory.sms") is None
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("agency.memory.sms")

    assert ams.MemoryItem is MemoryItem
    assert ams.MemoryQuery is MemoryQuery
    assert ams.MemoryTier is MemoryTier
    for name in (
        "ContextCompressor",
        "RetrievalEngine",
        "SecretsStore",
        "TieredMemoryEngine",
    ):
        assert hasattr(ams, name), name

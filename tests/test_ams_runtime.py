"""Verify real agent tools against AMS and the local operator view."""

import json

import pytest
from typer.testing import CliRunner

from agency.cli.main import app
from agency.kernel.identity import Agent
from agency.memory.maintenance import search, status
from agency.memory.service.types import MemoryTier
from agency.orchestrator import AgencyOrchestrator


@pytest.mark.asyncio
async def test_public_store_uses_ams(tmp_path):
    from agency.memory import MemoryItem, MemoryStore
    from agency.memory.service.adapter import AMSMemoryAdapter

    assert MemoryStore is AMSMemoryAdapter
    async with MemoryStore(str(tmp_path / "store.db")) as store:
        saved = await store.store(MemoryItem(agent_id="one", content="notebook"))
        assert await store.record_id_for(saved.id)
    assert store._conn is None


@pytest.mark.asyncio
async def test_agents_recall_only_their_own_notes_after_restart(monkeypatch, tmp_path):
    path = tmp_path / "ams.db"
    monkeypatch.setenv("AGENCY_MEMORY_DB", str(path))
    monkeypatch.setenv("AGENCY_MEMORY_DB_PATH", str(tmp_path / "ignored.db"))

    def consumer():
        orch = AgencyOrchestrator()
        for key in ("alice", "bob"):
            orch._identity_registry.register(
                Agent(id=key, name=key, domain="general", capabilities=[])
            )
        return orch

    orch = consumer()
    await orch.start()
    try:
        ctx = orch._tool_context("alice", "first")
        result = await orch._tool_registry.call("memory_write", {"content": "apricot archive"}, ctx)
        assert result.ok
        key = result.output["id"]
        await orch._memory_store.update_tier(key, MemoryTier.COOL)
        assert status()["markdown_events"] == {"done": 1}
        assert len(list(tmp_path.rglob("*.md"))) == 1
    finally:
        await orch.stop()
    assert not (tmp_path / "ignored.db").exists()
    assert status()["ready"]
    assert (await search("alice", "apricot", 2))[0]["id"] == key
    assert await search("bob", "apricot", 2) == []
    orch = consumer()
    await orch.start()
    try:
        for who in ("alice", "bob"):
            ctx = orch._tool_context(who, "second")
            found = await orch._tool_registry.call("memory_query", {"query": "apricot"}, ctx)
            assert found.ok
            assert ("apricot archive" in str(found.output)) == (who == "alice")
            assert not (
                await orch._tool_registry.call(
                    "memory_query", {"query": "apricot", "agent_id": "alice"}, ctx
                )
            ).ok
        assert await orch._memory_store.delete(key)
        assert not list(tmp_path.rglob("*.md"))
        assert await search("alice", "apricot", 2) == []
    finally:
        await orch.stop()


def test_local_cli_is_scoped_and_never_creates_missing_db(tmp_path, monkeypatch):
    import asyncio

    from agency.memory.factory import build_memory_backend
    from agency.memory.service.types import MemoryItem

    path = tmp_path / "local.db"
    monkeypatch.setenv("AGENCY_MEMORY_DB", str(path))
    runner = CliRunner()
    assert runner.invoke(app, ["memory", "status"]).exit_code != 0
    assert not path.exists()

    async def seed():
        adapter = build_memory_backend(str(path))
        try:
            await adapter.store(MemoryItem(agent_id="alice", content="oranges"))
        finally:
            await adapter.close()

    asyncio.run(seed())
    args = ["memory", "search", "oranges", "--json", "--local"]
    assert runner.invoke(app, args).exit_code != 0
    for who in ("alice", "bob"):
        r = runner.invoke(app, [*args, "--agent-id", who])
        assert r.exit_code == 0, r.output
        assert json.loads(r.stdout)["count"] == int(who == "alice")
    result = runner.invoke(app, ["memory", "status"])
    assert json.loads(result.stdout)["ready"]
    assert "oranges" not in result.stdout

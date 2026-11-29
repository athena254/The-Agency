"""B-04/B-14 blockers: factory policy wiring and direct-call default deny.

A ``BetaPrincipal`` on a legacy-open registry may only use an explicit safe-tool
allowlist; self-declared read-only tools are not authorization.
"""

from __future__ import annotations

from typing import Any

import pytest
import pytest_asyncio

from agency.memory.service.item_store import MemoryStore
from agency.memory.service.types import MemoryItem
from agency.tools.base import (
    BetaPrincipal,
    BetaToolPolicy,
    ToolContext,
    ToolPolicyDecision,
    ToolResult,
    ToolRisk,
    ToolSpec,
)
from agency.tools.builtin.memory import MemoryQueryTool, MemoryWriteTool
from agency.tools.registry import ToolRegistry, build_default_registry

_PRINCIPAL = BetaPrincipal(telegram_user_id=4242, private_chat=True)


def _ctx(**kwargs: Any) -> ToolContext:
    base: dict[str, Any] = {
        "agent_id": "agent-1",
        "task_id": "task-1",
        "beta_principal": _PRINCIPAL,
    }
    base.update(kwargs)
    return ToolContext(**base)


class _Stub:
    def __init__(self, name: str, *, risk: ToolRisk = ToolRisk.READ_ONLY) -> None:
        self.spec = ToolSpec(name=name, description="stub", risk=risk)
        self.calls = 0

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls += 1
        return ToolResult(tool=self.spec.name, ok=True, output="ran")


class _SpyQuery(MemoryQueryTool):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls += 1
        return await super().run(args, ctx)


class _SpyWrite(MemoryWriteTool):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls += 1
        return await super().run(args, ctx)


@pytest_asyncio.fixture
async def seeded_store(tmp_path: Any) -> Any:
    store = MemoryStore(str(tmp_path / "memory.db"))
    await store.initialize()
    await store.store(MemoryItem(agent_id="victim", content="victim secret"))
    try:
        yield store
    finally:
        await store.close()


async def test_factory_actually_uses_supplied_beta_policy() -> None:
    seen: list[str] = []

    def policy(spec: ToolSpec, args: dict[str, Any], ctx: ToolContext) -> ToolPolicyDecision:
        seen.append(spec.name)
        return ToolPolicyDecision(False, "custom deny")

    tool = _Stub("web_search")
    registry = build_default_registry([tool], beta_policy=policy)
    result = await registry.call("web_search", {"query": "hi"}, _ctx())
    assert seen == ["web_search"]
    assert result.ok is False
    assert "beta policy denied" in (result.error or "")
    assert tool.calls == 0


async def test_factory_beta_policy_denies_unauthenticated_memory_query(
    seeded_store: MemoryStore,
) -> None:
    tool = _SpyQuery()
    registry = build_default_registry([tool], beta_policy=BetaToolPolicy())
    ctx = ToolContext(agent_id="agent-1", task_id="task-1", memory_store=seeded_store)
    result = await registry.call("memory_query", {"query": "secret"}, ctx)
    assert result.ok is False
    assert result.output is None
    assert "trusted" in (result.error or "").lower()
    assert tool.calls == 0


async def test_factory_beta_policy_denies_trusted_memory_query(
    seeded_store: MemoryStore,
) -> None:
    tool = _SpyQuery()
    registry = build_default_registry([tool], beta_policy=BetaToolPolicy())
    result = await registry.call(
        "memory_query", {"query": "secret"}, _ctx(memory_store=seeded_store)
    )
    assert result.ok is False
    assert result.output is None
    assert "memory" in (result.error or "").lower()
    assert tool.calls == 0


async def test_direct_registry_beta_principal_denies_unscoped_memory_query(
    seeded_store: MemoryStore,
) -> None:
    tool = _SpyQuery()
    registry = ToolRegistry()
    registry.register(tool)
    result = await registry.call(
        "memory_query", {"query": "secret"}, _ctx(memory_store=seeded_store)
    )
    assert result.ok is False
    assert result.output is None
    assert tool.calls == 0


async def test_direct_registry_beta_principal_denies_memory_write(
    seeded_store: MemoryStore,
) -> None:
    tool = _SpyWrite()
    registry = ToolRegistry()
    registry.register(tool)
    result = await registry.call(
        "memory_write", {"content": "beta wrote"}, _ctx(memory_store=seeded_store)
    )
    assert result.ok is False
    assert tool.calls == 0
    assert await seeded_store.search_fts("beta wrote", limit=10) == []


async def test_direct_registry_beta_principal_denies_write_and_exec_tools() -> None:
    registry = ToolRegistry()
    writer = _Stub("writer_tool", risk=ToolRisk.MUTATES_STATE)
    execer = _Stub("exec_tool", risk=ToolRisk.EXECUTES_CODE)
    registry.register(writer)
    registry.register(execer)
    for name, tool in (("writer_tool", writer), ("exec_tool", execer)):
        result = await registry.call(name, {}, _ctx())
        assert result.ok is False
        assert result.output is None
        assert tool.calls == 0


async def test_legacy_registry_without_beta_principal_still_runs_tools(
    seeded_store: MemoryStore,
) -> None:
    query = _SpyQuery()
    echo = _Stub("echo")
    registry = ToolRegistry()
    registry.register(query)
    registry.register(echo)
    ctx = ToolContext(agent_id="agent-1", task_id="task-1", memory_store=seeded_store)
    found = await registry.call("memory_query", {"query": "secret"}, ctx)
    assert found.ok is True
    assert query.calls == 1
    assert (await registry.call("echo", {}, ctx)).ok is True
    assert echo.calls == 1


async def test_legacy_registry_beta_principal_denies_self_declared_read_only_tool() -> None:
    tool = _Stub("web_search")
    registry = ToolRegistry()
    registry.register(tool)
    result = await registry.call("web_search", {"query": "hi"}, _ctx())
    assert result.ok is False
    assert tool.calls == 0


async def test_legacy_registry_beta_principal_allows_explicit_safe_tools() -> None:
    tool = _Stub("calculator")
    registry = ToolRegistry()
    registry.register(tool)
    result = await registry.call("calculator", {}, _ctx())
    assert result.ok is True
    assert tool.calls == 1


def test_build_default_registry_rejects_unknown_kwargs() -> None:
    with pytest.raises(ValueError, match="unsupported registry kwargs"):
        build_default_registry([], beta_policy=BetaToolPolicy(), mystery="x")

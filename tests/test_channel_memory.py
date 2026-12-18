"""Channel turns isolate history and memory (channels plan task 06).

A channel turn runs under a server-built :class:`ChannelTurnScope`. Its
context is the bound thread's committed history assembled in local-only
mode: home history, another thread's summary, and sender-global memory are
never blended in, and a turn never writes memory outside its thread scope.

Canaries are distinct marker strings seeded in each memory location; the
assertions read the assembled context exactly as the dispatched specialist
receives it (the ``memory_context`` on the submitted task payload).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

import agency.butler.context as butler_context
from agency.butler.config import ButlerConfig
from agency.butler.service import ButlerService, ChannelTurnScope
from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway
from agency.gateway.contract import AuthorizationError, GatewayStore, PrincipalBinding
from agency.kernel.identity import Agent
from agency.kernel.tasks import TaskStatus
from agency.memory.service.item_store import MemoryStore
from agency.memory.service.types import MemoryItem

HOME = "canary-home-thread"
WORK = "canary-work-thread"
GLOBAL = "canary-global-memory"
FOREIGN = "canary-foreign-org"
AGENT = Agent(id="channel-worker", name="channel-worker", domain="research")


# --------------------------------------------------------------------------- #
# Doubles and fixtures
# --------------------------------------------------------------------------- #


class _TaskLedger:
    """The orchestrator surface a dispatched channel turn touches."""

    def __init__(self) -> None:
        self.submissions: list[dict[str, Any]] = []

    async def list_agents(self) -> list[Agent]:
        return []

    async def register_agent(
        self,
        *,
        agent_id: str,
        name: str,
        domain: str,
        capabilities: list[str] | None = None,
        **kwargs: Any,
    ) -> Agent:
        return Agent(id=agent_id, name=name, domain=domain)

    async def submit_task(
        self,
        *,
        title: str,
        description: str,
        agent_id: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> Any:
        self.submissions.append(
            {
                "title": title,
                "description": description,
                "agent_id": agent_id,
                "context": dict(context or {}),
            }
        )
        return SimpleNamespace(task_id=f"task-{len(self.submissions)}")

    async def wait_task_result(self, task_id: str, *, timeout: float | None = None) -> Any:
        return SimpleNamespace(
            status=TaskStatus.COMPLETED,
            output={"summary": "worker answer", "assessment": None},
        )

    @property
    def last_context(self) -> dict[str, Any]:
        assert self.submissions, "no task was submitted"
        return self.submissions[-1]["context"]


@dataclass
class _Stores:
    threads: ThreadStore
    memory: MemoryStore


@dataclass
class _Service:
    service: ButlerService
    ledger: _TaskLedger
    stories: dict[str, str] = field(default_factory=dict)


def _open_stores(tmp_path: Path, tag: str = "") -> _Stores:
    threads = ThreadStore(str(tmp_path / f"threads{tag}.db"))
    memory = MemoryStore(str(tmp_path / f"memory{tag}.db"))
    return _Stores(threads=threads, memory=memory)


async def _make_service(
    stores: _Stores,
    tmp_path: Path,
    *,
    timeout: float = 5.0,
) -> _Service:
    memory = stores.memory
    await memory.initialize()
    ledger = _TaskLedger()
    orchestrator = SimpleNamespace(
        _memory_store=memory,
        _lattice=None,
        has_dispatcher=True,
        list_agents=ledger.list_agents,
        register_agent=ledger.register_agent,
        submit_task=ledger.submit_task,
        wait_task_result=ledger.wait_task_result,
        start=AsyncMock(),
        stop=AsyncMock(),
    )
    service = ButlerService(
        config=ButlerConfig(llm_provider="none", decision_provider="none", timeout=timeout),
        orchestrator=orchestrator,  # type: ignore[arg-type]
        thread_store=stores.threads,
        memory_store=memory,
    )
    # One seeded specialist; the manifest sync is inert here (the real
    # agents.yaml is operator data, never read by these tests).
    service.router.register_agent(AGENT)
    service.sync_manifest_agents = lambda: 0  # type: ignore[method-assign]
    return _Service(service=service, ledger=ledger)


@pytest_asyncio.fixture()
async def stores(tmp_path: Path):
    opened = _open_stores(tmp_path)
    await opened.memory.initialize()
    try:
        yield opened
    finally:
        opened.threads.close()
        await opened.memory.close()


def _build_automation(stores: _Stores) -> dict[str, str]:
    """Home history, a work summary and sender-global memory, all canaried."""
    owner = "o1.p1"
    workspace = stores.threads.create_workspace(owner, "Private")
    home = stores.threads.create_thread(owner, workspace.id, "Home")
    work = stores.threads.create_thread(owner, workspace.id, "Work")
    stories = {
        "home": home.id,
        "work": work.id,
        HOME: "dentist on Tuesday, remember the parking garage",
        WORK: "sprint deadline is Friday, the release owner is Dana",
        GLOBAL: "the user's bank pin hint lives here",
    }
    stores.threads.append_message(owner, work.id, "user", f"old work note: {WORK}")
    work_row = stores.threads.list_message_rows(owner, work.id)[0][0]
    stores.threads.set_summary(owner, work.id, f"work summary: {WORK}", work_row)
    stores.threads.append_message(owner, home.id, "user", f"home note: {HOME}")
    return stories


async def _seed_memory(stores: _Stores, stories: dict[str, str]) -> None:
    for agent_id, content in (
        (f"thread-{stories['home']}", stories[HOME]),
        (f"thread-{stories['work']}", stories[WORK]),
        ("chat-o1.p1", stories[GLOBAL]),
    ):
        await stores.memory.store(MemoryItem(agent_id=agent_id, content=content))


def _scope() -> ChannelTurnScope:
    return ChannelTurnScope(allowed_domains=frozenset({"research"}))


async def _run_channel_turn(
    built: _Service, thread_id: str | None, text: str = "summarize the findings"
) -> Any:
    context: dict[str, Any] = {"request_id": "req-1"}
    if thread_id is not None:
        context["thread_id"] = thread_id
    try:
        return await built.service.handle_message_turn(
            text, "o1.p1", context, commands_enabled=False, channel_scope=_scope()
        )
    finally:
        await built.service.stop()


async def _namespaces(memory: MemoryStore) -> dict[str, list[str]]:
    async with memory.connection.execute(
        "SELECT agent_id, content FROM memory_items ORDER BY agent_id, content"
    ) as cursor:
        rows = await cursor.fetchall()
    found: dict[str, list[str]] = {}
    for row in rows:
        found.setdefault(str(row["agent_id"]), []).append(str(row["content"]))
    return found


# --------------------------------------------------------------------------- #
# 06 cases
# --------------------------------------------------------------------------- #


async def _assert_isolated_turn(
    built: _Service,
    stores: _Stores,
    stories: dict[str, str],
    *,
    thread_id: str,
    text: str,
    sender: str = "o1.p1",
    own: str = HOME,
    forbidden: tuple[str, ...] = (WORK, GLOBAL),
) -> dict[str, Any]:
    """Run one channel turn and prove only ``own``'s canary reaches the payload."""
    before = await _namespaces(stores.memory)
    context: dict[str, Any] = {"thread_id": thread_id, "request_id": "req-1"}
    try:
        turn = await built.service.handle_message_turn(
            text, sender, context, commands_enabled=False, channel_scope=_scope()
        )
    finally:
        await built.service.stop()
    assert turn.status == "completed"
    payload = built.ledger.last_context
    memory_context = str(payload.get("memory_context", ""))
    assert own in memory_context
    for marker in forbidden:
        assert marker not in memory_context
        assert marker not in str(payload)
    after = await _namespaces(stores.memory)
    assert set(after) <= set(before) | {f"thread-{thread_id}"}
    for namespace in set(before) - {f"thread-{thread_id}"}:
        assert after[namespace] == before[namespace]
    return payload


@pytest.mark.asyncio
async def test_channel_turn_sees_only_its_thread_canary(tmp_path: Path, stores: _Stores) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)
    engine = built.service.thread_context_engine
    engine._window = 1  # force the work/home summaries to cover older rows
    shared_recall = AsyncMock(wraps=engine._retrieval.semantic_search)
    engine._retrieval.semantic_search = shared_recall  # type: ignore[method-assign]
    stores.threads.append_message("o1.p1", stories["home"], "user", "latest home line")

    # The ask matches the sender-global canary: only thread-local assembly
    # may keep it out of the specialist payload.
    payload = await _assert_isolated_turn(
        built, stores, stories, thread_id=stories["home"], text="bank pin hint"
    )

    shared_recall.assert_not_awaited()
    assert HOME in str(payload.get("memory_context", ""))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "dentist parking garage",
        "sprint deadline Dana",
        "bank pin hint",
        "what do you remember about me?",
        "summarize the findings",
    ],
    ids=["home-topic", "work-topic", "global-topic", "personal-topic", "plain"],
)
async def test_other_topics_never_pull_another_threads_canary(
    tmp_path: Path, stores: _Stores, text: str
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)

    await _assert_isolated_turn(built, stores, stories, thread_id=stories["home"], text=text)


@pytest.mark.asyncio
async def test_two_users_sharing_stores_stay_in_their_own_thread(
    tmp_path: Path, stores: _Stores
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    other_ws = stores.threads.create_workspace("o2.p2", "Their own")
    other = stores.threads.create_thread("o2.p2", other_ws.id, "Their home")
    other_canary = "canary-second-user"
    stores.threads.append_message("o2.p2", other.id, "user", f"their note: {other_canary}")
    await stores.memory.store(MemoryItem(agent_id=f"thread-{other.id}", content=other_canary))
    await stores.memory.store(MemoryItem(agent_id="chat-o2.p2", content=other_canary))
    built = await _make_service(stores, tmp_path)
    before_other = await _namespaces(stores.memory)

    await _assert_isolated_turn(
        built,
        stores,
        stories,
        thread_id=stories["home"],
        text=f"note {other_canary}",
        forbidden=(WORK, GLOBAL, other_canary),
    )

    after = await _namespaces(stores.memory)
    assert after[f"thread-{other.id}"] == before_other[f"thread-{other.id}"]
    assert after["chat-o2.p2"] == before_other["chat-o2.p2"]


@pytest.mark.asyncio
async def test_two_organizations_never_share_history(tmp_path: Path) -> None:
    a = _open_stores(tmp_path, "-org-a")
    b = _open_stores(tmp_path, "-org-b")
    await a.memory.initialize()
    await b.memory.initialize()
    try:
        stories_a = _build_automation(a)
        await _seed_memory(a, stories_a)
        owner_b = "o9.p9"
        workspace_b = b.threads.create_workspace(owner_b, "Org B")
        home_b = b.threads.create_thread(owner_b, workspace_b.id, "Org B home")
        b.threads.append_message(owner_b, home_b.id, "user", f"org b note: {FOREIGN}")
        await b.memory.store(MemoryItem(agent_id=f"thread-{home_b.id}", content=FOREIGN))
        await b.memory.store(MemoryItem(agent_id=f"chat-{owner_b}", content=FOREIGN))
        built_a = await _make_service(a, tmp_path)
        built_b = await _make_service(b, tmp_path)

        # Org A's turn, asked about org B's canary, only ever sees org A's thread.
        await _assert_isolated_turn(
            built_a,
            a,
            stories_a,
            thread_id=stories_a["home"],
            text=FOREIGN,
            forbidden=(WORK, GLOBAL, FOREIGN),
        )
        # Org B symmetrically sees only its own canary, never org A's.
        payload_b = await _assert_isolated_turn(
            built_b,
            b,
            {},
            thread_id=home_b.id,
            text=FOREIGN,
            sender=owner_b,
            own=FOREIGN,
            forbidden=(HOME, WORK, GLOBAL),
        )
        assert FOREIGN in str(payload_b.get("memory_context", ""))
    finally:
        a.threads.close()
        await a.memory.close()
        b.threads.close()
        await b.memory.close()


@pytest.mark.asyncio
async def test_restart_keeps_the_thread_and_its_isolation(tmp_path: Path, stores: _Stores) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)
    built.service.thread_context_engine._window = 1
    await _assert_isolated_turn(
        built, stores, stories, thread_id=stories["home"], text="bank pin hint"
    )
    # Restart the thread store from its path: a brand-new service reads the
    # persisted thread, summary and window, and still isolates them.
    stores.threads.close()
    stores.threads = ThreadStore(str(tmp_path / "threads.db"))
    restarted = await _make_service(stores, tmp_path)

    await _assert_isolated_turn(
        restarted, stores, stories, thread_id=stories["home"], text="bank pin hint"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["bank pin hint", "build me a weather tool", "/new General"],
    ids=["text", "forge-intent", "command-like"],
)
async def test_writes_never_escape_the_channel_thread(
    tmp_path: Path, stores: _Stores, text: str
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)
    before = await _namespaces(stores.memory)
    context = {"thread_id": stories["home"], "request_id": "req-1"}
    try:
        await built.service.handle_message_turn(
            text, "o1.p1", context, commands_enabled=False, channel_scope=_scope()
        )
    finally:
        await built.service.stop()

    after = await _namespaces(stores.memory)
    # Only the current thread may gain a write: no chat-<sender> global memory,
    # no other thread, no specialist-agent namespace.
    assert set(after) == set(before)
    for namespace, contents in before.items():
        if namespace == f"thread-{stories['home']}":
            assert len(after[namespace]) >= len(contents)
        else:
            assert after[namespace] == contents


@pytest.mark.asyncio
async def test_channel_turn_forces_local_only_assembly(
    tmp_path: Path, stores: _Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)
    seen: list[dict[str, Any]] = []
    real_assemble = butler_context.ThreadContextEngine.assemble

    async def spy_assemble(self: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(dict(kwargs))
        return await real_assemble(self, *args, **kwargs)

    monkeypatch.setattr(butler_context.ThreadContextEngine, "assemble", spy_assemble)

    # Even a caller that explicitly asks for shared recall cannot get it on a
    # channel turn: the channel scope wins.
    context = {
        "thread_id": stories["home"],
        "request_id": "req-1",
        "local_only": False,
    }
    try:
        await built.service.handle_message_turn(
            "bank pin hint", "o1.p1", context, commands_enabled=False, channel_scope=_scope()
        )
    finally:
        await built.service.stop()

    assert seen == [{"local_only": True}]


@pytest.mark.asyncio
@pytest.mark.parametrize("thread_id", ["", "   "], ids=["empty", "blank"])
async def test_bridge_admission_requires_a_thread(
    tmp_path: Path, stores: _Stores, thread_id: str
) -> None:
    built = await _make_service(stores, tmp_path)
    store = GatewayStore(str(tmp_path / "gateway.db"))
    bridge = ButlerGateway(store, built.service, stores.threads)
    binding = PrincipalBinding(
        owner_id="o1.p1",
        platform="local",
        account_id="o1.p1",
        installation_id="local",
        active=True,
        created_at="2026-12-17T00:00:00+00:00",
    )
    try:
        with pytest.raises(AuthorizationError) as denied:
            await bridge.admit_turn(
                binding=binding,
                message="hello",
                request_id="req-1",
                thread_id=thread_id,
                destination_id="d1",
                conversation_id="c1",
                fingerprint="f1",
            )
        assert denied.value.args == ("thread_not_allowed",)
        assert store.get_request("req-1") is None  # denied before any write
    finally:
        await built.service.stop()


@pytest.mark.asyncio
async def test_channel_turn_without_a_thread_is_unavailable_and_writes_nothing(
    tmp_path: Path, stores: _Stores
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)
    recall = AsyncMock(return_value="")
    built.service._recall_history = recall  # type: ignore[method-assign]

    turn = await _run_channel_turn(built, None)

    assert turn.status == "unavailable"
    assert turn.agent is None and turn.task_id is None
    assert built.ledger.submissions == []
    recall.assert_not_awaited()
    # A fresh connection sees committed writes only: none happened.
    reopened = MemoryStore(stores.memory.db_path)
    await reopened.initialize()
    try:
        assert await reopened.count() == 3  # the three seeded canaries
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_engine_timeout_keeps_the_turn_on_empty_history(
    tmp_path: Path, stores: _Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path, timeout=0.5)
    recall = AsyncMock(return_value="")
    built.service._recall_history = recall  # type: ignore[method-assign]
    real_assemble = butler_context.ThreadContextEngine.assemble

    async def slow_assemble(self: Any, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(5)
        return await real_assemble(self, *args, **kwargs)

    monkeypatch.setattr(butler_context.ThreadContextEngine, "assemble", slow_assemble)

    turn = await _run_channel_turn(built, stories["home"], "bank pin hint")

    assert turn.status == "completed"
    assert "memory_context" not in built.ledger.last_context
    recall.assert_not_awaited()


@pytest.mark.asyncio
async def test_engine_failure_keeps_the_turn_on_empty_history(
    tmp_path: Path, stores: _Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    stories = _build_automation(stores)
    await _seed_memory(stores, stories)
    built = await _make_service(stores, tmp_path)
    recall = AsyncMock(return_value="")
    built.service._recall_history = recall  # type: ignore[method-assign]

    async def broken_assemble(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("context engine unavailable")

    monkeypatch.setattr(butler_context.ThreadContextEngine, "assemble", broken_assemble)

    turn = await _run_channel_turn(built, stories["home"], "bank pin hint")

    assert turn.status == "completed"
    assert "memory_context" not in built.ledger.last_context
    recall.assert_not_awaited()

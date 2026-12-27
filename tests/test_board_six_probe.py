"""Isolated workboard diagnostic. No live credentials or model calls."""

import asyncio
import json
from time import perf_counter

import pytest
from httpx import ASGITransport, AsyncClient

from agency.memory import MemoryItem, MemoryStore
from agency.memory.service.types import MemoryQuery, MemoryTier
from agency.prototype.workspaces_api import COOKIE_NAME
from agency.work_coordinator import WorkNode
from agency.work_dispatch import Executor, WorkspaceDispatcher
from tests.test_board_scope import _make_app, _setup_store
from tests.test_butler_forge_draft import service  # noqa: F401

TASK = (
    "Build a stock reorder dashboard app for a fictional shop. Use six distinct agents "
    "across product (requirements and UX), engineering (data and implementation), "
    "and QA (boundary tests and integration). Compare stock with reorder thresholds. "
    "Share findings on the board. Use Agency Memory Service to save and recall "
    "a requirement, a decision and a test result. Prepare a Forge draft for review only."
)


@pytest.mark.asyncio
async def test_butler_route(service):  # noqa: F811
    turn = await service.handle_message_turn(TASK, "tester", {})
    print("BUTLER", turn.text, "task", turn.task_id, "draft", bool(turn.forge_draft))
    assert turn.task_id is None and turn.forge_draft is None and "gateway" in turn.text.lower()


@pytest.mark.asyncio
async def test_board_six(tmp_path):
    roles = [
        ("product-spec", "flag stock at or below threshold", ()),
        ("product-ux", "show a reorder badge", ()),
        ("engineering-data", "store integer quantities", ("0",)),
        ("engineering-app", "compare stock <= threshold", ("1", "2")),
        ("qa-boundary", "stock 5 threshold 5 should trigger", ("0", "2")),
        ("qa-integration", "verify badge and threshold together", ("3", "4")),
    ]
    nodes = [WorkNode(str(i), role, goal, deps) for i, (role, goal, deps) in enumerate(roles)]
    store = _setup_store(tmp_path / "work.db")
    session = store.open_session("alice")
    path = str(tmp_path / "notes.db")
    start = perf_counter()
    calls = []
    async with MemoryStore(path) as memory:

        def resolve(binding, agent):
            async def model(message, context):
                i = next(n for n, r in enumerate(roles) if r[0] == agent)
                role, goal, deps = roles[i]
                evidence = json.loads(context.splitlines()[1])
                authors = {r["actor_id"] for r in evidence}
                print(
                    "WORKER",
                    role,
                    round(perf_counter() - start, 3),
                    "visible posts",
                    len(evidence),
                    flush=True,
                )
                assert all(roles[int(d)][0] in authors for d in deps)
                tier = [MemoryTier.HOT, MemoryTier.NORMAL, MemoryTier.COOL][i // 2]
                note = await memory.store(
                    MemoryItem(agent_id=role, content=goal, tier=tier, tags=[role.split("-")[0]])
                )
                assert (await memory.get(note.id)).content == goal
                calls.append(role)
                await asyncio.sleep(0.05)
                return json.dumps(
                    {"board_post": {"parent_seq": 1, "kind": "finding", "body": goal}}
                )

            return Executor(agent, model, "default", 0)

        pool = WorkspaceDispatcher(store, resolve, plan=lambda _: nodes)
        app = _make_app(store, work_queue=pool)
        app.state.board_enabled = True
        headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as client:
            w = (await client.post("work", json={"request_id": "job", "message": TASK})).json()
            topic = (
                await client.post(
                    "board/topics",
                    json={
                        "request_id": "topic",
                        "thread_id": w["thread_id"],
                        "work_id": w["work_id"],
                        "title": "Reorder",
                        "body": "Agree on reorder logic",
                    },
                )
            ).json()
            await pool.drain()
            result = (await client.get("work/job")).json()
            posts = (await client.get("board/topics/" + topic["topic_id"])).json()["posts"]
            print("RESULT", result["state"], len(posts), round(perf_counter() - start, 3))
            assert result["state"] == "completed" and len(set(calls)) == 6 and len(posts) == 7
    store.close()
    async with MemoryStore(path) as memory:
        for i, (role, goal, _) in enumerate(roles):
            rows = await memory.search(MemoryQuery(agent_id=role))
            assert [r.content for r in rows] == [goal]
            assert rows[0].tier == [MemoryTier.HOT, MemoryTier.NORMAL, MemoryTier.COOL][i // 2]
            print("RECALL", role, rows[0].tier.value)

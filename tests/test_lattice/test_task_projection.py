"""Cross-process task lifecycle and dependency projection."""

import asyncio

import pytest

from agency.kernel.tasks import TaskStatus
from agency.lattice.backends.sqlite import SQLiteLattice
from agency.orchestrator import AgencyOrchestrator


@pytest.mark.asyncio
async def test_task_projection(tmp_path):
    orch = AgencyOrchestrator(memory_db_path=":memory:")
    await orch.start()
    try:
        queue = orch._task_manager
        lattice = orch._lattice
        parent = await queue.create_task(created_by="lead", title="private prompt")
        key = "runtime-task:" + parent.task_id
        assert (await lattice.get_node(key))["properties"]["status"] == "pending"
        await queue.take_next_pending()
        assert (await lattice.get_node(key))["properties"]["status"] == "running"
        await queue.update_status(parent.task_id, TaskStatus.BLOCKED)
        assert (await lattice.get_node(key))["properties"]["status"] == "blocked"
        child = await queue.create_task(created_by="one", parent_id=parent.task_id)
        claimed = await queue.claim_task(child.task_id)
        await queue.update_status(
            child.task_id,
            TaskStatus.COMPLETED,
            output={"private": "answer"},
            expected_lease_owner=claimed.lease_owner,
            expected_lease_gen=claimed.lease_gen,
        )
        node = await lattice.get_node("runtime-task:" + child.task_id)
        assert node["properties"]["status"] == "completed"
        assert "private" not in str(node) and "private" not in str(await lattice.get_node(key))
        edges = await lattice.get_edges(key)
        assert len(edges) == 1 and edges[0]["target_id"] == node["id"]
        await queue.update_status(parent.task_id, TaskStatus.FAILED, error="failure")
        assert (await lattice.get_node(key))["properties"]["status"] == "failed"
        cancelled = await queue.create_task(created_by="lead")
        await queue.update_status(
            cancelled.task_id, TaskStatus.FAILED, error="cancelled before execution"
        )
        assert (await lattice.get_node("runtime-task:" + cancelled.task_id))["properties"][
            "status"
        ] == "cancelled"
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_reordered_cross_connection_replays(tmp_path):
    a, b = [SQLiteLattice(str(tmp_path / "graph.db")) for _ in range(2)]
    await a.initialize()
    await b.initialize()
    try:
        await a.project_task("p", "lead", "running", 1, None, "1")
        await asyncio.gather(
            a.project_task("c", "worker", "running", 1, "p", "1"),
            b.project_task("c", "worker", "completed", 1, "p", "2"),
        )
        await b.project_task("c", "worker", "pending", 0, "p", "0")
        assert len(await a.get_edges("runtime-task:p")) == 1
        assert (await a.get_node("runtime-task:c"))["properties"]["status"] == "completed"
    finally:
        await a.close()
        await b.close()


@pytest.mark.asyncio
async def test_child_before_parent_recovers_edge_across_restart(tmp_path):
    db = str(tmp_path / "graph.db")
    first = SQLiteLattice(db)
    await first.initialize()
    try:
        await first.project_task("child", "worker", "completed", 1, "parent", "2")
    finally:
        await first.close()

    second = SQLiteLattice(db)
    await second.initialize()
    try:
        for _ in range(2):
            await second.project_task("parent", "lead", "running", 1, None, "1")
        edges = await second.get_edges("runtime-task:parent")
        assert [edge["target_id"] for edge in edges] == ["runtime-task:child"]
        assert (await second.get_node("runtime-task:child"))["properties"]["status"] == "completed"
    finally:
        await second.close()

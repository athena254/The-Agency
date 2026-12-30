"""Mission dependencies are scoped, transitive and independently checked."""

from pathlib import Path

import pytest

from agency.lab.mission_dependencies import discover_consumers, record_dependencies
from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.models import EdgeType, NodeType
from agency.peers.identities import PeerIdentity


@pytest.mark.asyncio
async def test_derive_scoped_dependents_and_block_omissions(tmp_path: Path) -> None:
    owner, first, second, child = [PeerIdentity.generate().peer_id for _ in range(4)]
    store = SQLiteLattice(str(tmp_path / "peer.db"))
    await store.initialize()
    try:
        args = (store, "mission", "resource", owner)
        await record_dependencies(*args, [first])
        parent = (await store.find_nodes(NodeType.TASK, {"agent_id": first}))[0]["id"]
        agent = await store.create_node(NodeType.AGENT, {"agent_id": child, "creator": owner})
        await store.add_edge(agent, parent, EdgeType.MEMBER_OF)
        assert await discover_consumers(*args, [first]) == [first]
        await store.create_node(NodeType.AGENT, {"agent_id": second})
        downstream = await store.create_node(
            NodeType.TASK,
            {
                "mission": "mission",
                "resource": "resource",
                "agent_id": second,
                "task_id": f"mission:{second}",
            },
        )
        edge = await store.add_edge(downstream, parent, EdgeType.DEPENDS_ON)
        with pytest.raises(ValueError, match="relationships"):
            await discover_consumers(*args, [first])
        with pytest.raises(ValueError, match="relationships"):
            await discover_consumers(*args, [first, child])
        assert await discover_consumers(*args, [second, first]) == sorted([first, second])
        await store.remove_edge(edge)
        with pytest.raises(ValueError, match="relationships"):
            await discover_consumers(*args, [first, second])
        assert await discover_consumers(*args, [first]) == [first]
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_roster_bounds_before_writing() -> None:
    owner, *peers = [f"peer_{i:032x}" for i in range(1001)]
    store = SQLiteLattice(":memory:")
    await store.initialize()
    try:
        for consumers in ([], [owner], peers[:1] * 2, peers):
            with pytest.raises(ValueError, match="relationships"):
                await record_dependencies(store, "mission", "resource", owner, consumers)
        assert not await store.find_nodes(NodeType.TASK)
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_deep_chain_detects_hidden_consumers_and_cycles() -> None:
    owner, *peers = [f"peer_{i:032x}" for i in range(1000)]
    store = SQLiteLattice(":memory:")
    await store.initialize()
    try:
        args = (store, "mission", "resource", owner)
        scope = {"mission": "mission", "resource": "resource"}
        root = parent = await store.create_node(
            NodeType.TASK, {**scope, "task_id": "mission", "agent_id": owner}
        )
        for peer in peers:
            child = await store.create_node(
                NodeType.TASK, {**scope, "task_id": f"mission:{peer}", "agent_id": peer}
            )
            await store.add_edge(child, parent, EdgeType.DEPENDS_ON)
            parent = child
        with pytest.raises(ValueError, match="relationships"):
            await discover_consumers(*args, peers[:100])
        assert await discover_consumers(*args, peers) == peers
        await store.add_edge(root, parent, EdgeType.DEPENDS_ON)
        with pytest.raises(ValueError, match="cycle"):
            await discover_consumers(*args, peers)
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["owner", "scope", "duplicate", "child"])
async def test_invalid_relationships(tmp_path: Path, change: str) -> None:
    owner, consumer, child = [PeerIdentity.generate().peer_id for _ in range(3)]
    store = SQLiteLattice(str(tmp_path / "peer.db"))
    await store.initialize()
    try:
        args = (store, "mission", "resource", owner, [consumer])
        await record_dependencies(*args)
        producer = (await store.find_nodes(NodeType.TASK, {"agent_id": owner}))[0]
        dependent = (await store.find_nodes(NodeType.TASK, {"agent_id": consumer}))[0]
        if change == "owner":
            await store.update_node(producer["id"], {"agent_id": child})
        elif change == "scope":
            await store.update_node(dependent["id"], {"resource": "other"})
        elif change == "duplicate":
            await store.create_node(NodeType.TASK, producer["properties"])
        else:
            await store.update_node(
                dependent["id"], {"agent_id": child, "task_id": f"mission:{child}"}
            )
        with pytest.raises(ValueError, match="relationships"):
            await discover_consumers(*args)
    finally:
        await store.close()

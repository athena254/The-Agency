"""Discover who consumes a lab task result through Lattice DEPENDS_ON edges."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.models import EdgeType, NodeType
from agency.peers.canonical import MAX_AFFECTED_CONSUMERS, validate_peer_id


def _validate_roster(specialist: str, consumers: list[str]) -> None:
    validate_peer_id(specialist, "mission relationships owner")
    if not 1 <= len(consumers) < MAX_AFFECTED_CONSUMERS:
        raise ValueError("mission relationships outside affected roster bounds")
    for peer in consumers:
        validate_peer_id(peer, "mission relationships peer")
    if len({specialist, *consumers}) != len(consumers) + 1:
        raise ValueError("mission relationships require distinct peers")


async def record_dependencies(
    store: SQLiteLattice, task_id: str, resource: str, specialist: str, consumers: list[str]
) -> None:
    """Seed the disposable task graph with one consuming task per peer."""
    _validate_roster(specialist, consumers)
    scope = {"mission": task_id, "resource": resource}
    producer = await store.create_node(
        NodeType.TASK, {**scope, "task_id": task_id, "agent_id": specialist}
    )
    for peer in consumers:
        dependent = await store.create_node(
            NodeType.TASK, {**scope, "task_id": f"{task_id}:{peer}", "agent_id": peer}
        )
        await store.add_edge(dependent, producer, EdgeType.DEPENDS_ON)
    await discover_consumers(store, task_id, resource, specialist, consumers)


async def discover_consumers(
    store: SQLiteLattice, task_id: str, resource: str, specialist: str, consumers: list[str]
) -> list[str]:
    """Compare scoped downstream task assignments with the pinned roster."""
    _validate_roster(specialist, consumers)
    discovered = await downstream_agents(store, task_id, resource, specialist)
    if discovered != sorted(consumers):
        raise ValueError("mission relationships differ from approved consumers")
    return discovered


async def downstream_agents(
    store: SQLiteLattice, task_id: str, resource: str, specialist: str
) -> list[str]:
    """Identify the agents reachable from this resource's producer."""
    validate_peer_id(specialist, "mission relationships owner")
    scope = {"mission": task_id, "resource": resource}
    roots = await store.find_nodes(NodeType.TASK, {**scope, "task_id": task_id}, limit=2)
    if len(roots) != 1 or roots[0]["properties"].get("agent_id") != specialist:
        raise ValueError("mission relationships require one matching producer")
    # get_dependents stops at depth 100 and hides cycles back to the root.
    root = roots[0]["id"]
    pending = [root]
    seen = {root}
    graph: TopologicalSorter[str] = TopologicalSorter()
    while pending:
        parent = pending.pop()
        for edge in await store.get_edges(parent, "in", EdgeType.DEPENDS_ON):
            child = edge["source_id"]
            graph.add(child, parent)
            if child not in seen:
                if len(seen) >= MAX_AFFECTED_CONSUMERS:
                    raise ValueError("mission relationships differ from dependent tasks")
                seen.add(child)
                pending.append(child)
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("mission relationships contain a cycle") from exc

    tasks = await store.find_nodes(NodeType.TASK, scope, limit=len(seen))
    by_id = {node["id"]: node for node in tasks}
    discovered: set[str] = set()
    for node_id in seen - {root}:
        node = by_id.get(node_id) or await store.get_node(node_id)
        if not node or node["node_type"] != NodeType.TASK.value:
            raise ValueError("mission relationships require dependent tasks")
        props = node["properties"]
        peer = validate_peer_id(props.get("agent_id"), "mission relationships peer")
        if (
            props.get("mission") != task_id
            or props.get("resource") != resource
            or props.get("task_id") != f"{task_id}:{peer}"
            or peer == specialist
            or peer in discovered
        ):
            raise ValueError("mission relationships include an invalid assignment")
        discovered.add(peer)
    if not discovered:
        raise ValueError("mission relationships require a consumer")
    return sorted(discovered)

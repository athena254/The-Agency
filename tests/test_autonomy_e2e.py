"""E2E: run_autonomous + orchestrator.submit_autonomous_task.

Creates registry with 2 agents, runs multi-step task requiring missing
capability + missing tool, asserts spawns + tool_gaps + proof chain
verifies + lattice nodes created.
"""

from __future__ import annotations

import hashlib

from agency.agents.planner import AgentPlanner, SubtaskSpec
from agency.agents.registry import AgentRegistry
from agency.autonomy.engine import run_autonomous
from agency.autonomy.proof import verify_chain
from agency.autonomy.toolforge import can_self_publish, decide_tool_gap
from agency.kernel.identity import Agent, Capability
from agency.lattice.models import NodeType
from agency.orchestrator import AgencyOrchestrator


def _strategy(_task: str) -> list[SubtaskSpec]:
    return [
        SubtaskSpec(title="research step", required_capabilities=["research"]),
        SubtaskSpec(title="quantum step", required_capabilities=["quantum-compute"]),
    ]


def _registry() -> AgentRegistry:
    reg = AgentRegistry()
    reg.register(
        Agent(id="a1", name="a1", domain="general", capabilities=[Capability(name="research")])
    )
    reg.register(
        Agent(id="a2", name="a2", domain="general", capabilities=[Capability(name="code")])
    )
    return reg


def test_run_autonomous_e2e() -> None:
    reg = _registry()
    planner = AgentPlanner(reg, strategy=_strategy)
    result = run_autonomous(
        "Step 1: research. Step 2: quantum.",
        reg,
        planner,
        available_tools={"web_search"},
        required_tools=["web_search", "quantum_sim"],
    )
    assert result.plan_id
    # spawns are proposals, not admitted runtime identities
    assert len(result.spawns) == 1
    assert result.spawns[0]["capabilities"] == ["quantum-compute"]
    assert isinstance(result.spawns[0]["agent_id"], str)
    assert result.spawns[0]["agent_id"] not in reg
    assert reg.get_agent(result.spawns[0]["agent_id"]) is None
    # planner state reflects assignment (router agent_id may be None when busy)
    graph = planner.get_plan(result.plan_id)
    assert graph is not None
    assert "a1" in {s.assigned_agent_id for s in graph.subtasks}
    # The proposed generic worker has no admitted identity, so its subtask is
    # left unassigned until a governed issuance path materialises one.
    assert any(s.assigned_agent_id is None for s in graph.subtasks)
    # tool gaps: present -> USE, missing -> BUILD
    gaps = {g["tool"]: g for g in result.tool_gaps}
    assert gaps["web_search"]["action"] == "USE"
    assert gaps["quantum_sim"]["action"] == "BUILD"
    assert gaps["quantum_sim"]["rule"] == "T-BUILD"
    # forge: no ops/specs supplied -> honest build_blocked, never a fake publish
    sha = hashlib.sha256(b"quantum_sim").hexdigest()
    assert decide_tool_gap("quantum_sim", {"web_search"}).action == "BUILD"
    assert can_self_publish("PASS", sha, sha) is True
    assert can_self_publish("FAIL", sha, sha) is False
    assert any(e.actor == "forge" and e.action == "build_blocked" for e in result.proof.events)
    assert not any(
        e.actor == "forge" and e.action == "self_publish" and e.payload.get("published")
        for e in result.proof.events
    )
    # proof chain verifies + manifest
    assert verify_chain(result.proof.events) is True
    assert result.proof.count == len(result.proof.events) > 0


async def test_submit_autonomous_task_e2e(tmp_path) -> None:  # type: ignore[no-untyped-def]
    orch = AgencyOrchestrator(memory_db_path=str(tmp_path / "memory.db"))
    await orch.start()
    try:
        await orch.register_agent("researcher", "general", ["research"])
        await orch.register_agent("coder", "general", ["code"])
        orch._planner = AgentPlanner(orch._runtime_registry, strategy=_strategy)
        assert orch._lattice is not None
        before = await orch._lattice.find_nodes(NodeType.TASK, limit=10000)
        result = await orch.submit_autonomous_task(
            "Step 1: research. Step 2: quantum.",
            required_tools=["web_search", "quantum_sim"],
            available_tools={"web_search"},
        )
        assert len(result.spawns) == 1
        assert {g["tool"]: g["action"] for g in result.tool_gaps} == {
            "web_search": "USE",
            "quantum_sim": "BUILD",
        }
        assert verify_chain(result.proof.events) is True
        # generic autonomy spawns are proposals, not admitted identities.
        spawn_id = result.spawns[0]["agent_id"]
        assert spawn_id.startswith("spawned-")
        assert all(a.id != spawn_id for a in await orch.list_agents())
        assert orch._runtime_registry.get_agent(spawn_id) is None
        # lattice nodes created (task node from submit_task mirror)
        after = await orch._lattice.find_nodes(NodeType.TASK, limit=10000)
        assert len(after) > len(before)
        # SQLite projects committed IDs and status, never private job text.
        parent = next(t for t in await orch.list_tasks() if t.title.startswith("Step 1: research"))
        projected = next(n for n in after if n["id"] == f"runtime-task:{parent.task_id}")
        assert projected["properties"]["payload"] == {"task_id": parent.task_id}
        assert projected["properties"]["status"] == parent.status.value
    finally:
        await orch.stop()

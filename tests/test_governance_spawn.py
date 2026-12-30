"""Legacy advisory votes cannot issue identities. Registration requires a Lattice write."""

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

from agency.lattice.api import Lattice
from agency.lattice.models import LatticeConfig, NodeType
from agency.orchestrator import AgencyOrchestrator

Connected = tuple[AgencyOrchestrator, Lattice]


@pytest.fixture
async def connected() -> AsyncIterator[Connected]:
    orch = AgencyOrchestrator(memory_db_path=":memory:")
    lattice = Lattice(LatticeConfig(sqlite_path=":memory:"))
    await lattice.initialize()
    orch._lattice = lattice
    try:
        yield orch, lattice
    finally:
        orch._lattice = None
        await lattice.close()
        await orch.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("voter", [" Butler ", "USER", "peer-a", "peer-b"])
async def test_unsigned_spawn_cannot_issue_even_after_legacy_pass(
    connected: Connected, voter: str
) -> None:
    orch, lattice = connected
    pid = await lattice.submit_proposal(
        "creator",
        "spawn_agent",
        {
            "name": "TestBot",
            "domain": "coding",
            "role": "domain",
            "identity_source": "factory_blueprint",
        },
        eligible_voters=["peer-a", "peer-b"],
        quorum=0.66,
    )
    with pytest.raises(PermissionError):
        await orch.resolve_agent_proposal(pid, voter, "approve")
    assert not (await lattice.get_proposal_status(pid)).votes
    for peer in ("peer-a", "peer-b"):
        await lattice.cast_vote(peer, pid, "approve")
    assert (await lattice.get_proposal_status(pid)).status == "passed"
    with pytest.raises(PermissionError):
        await orch.resolve_agent_proposal(pid, voter, "approve")
    assert not await orch.list_agents()
    assert not await lattice.find_nodes(NodeType.AGENT)


@pytest.mark.asyncio
async def test_other_proposals_still_record_eligible_votes(connected: Connected) -> None:
    orch, lattice = connected
    pid = await lattice.submit_proposal(
        "creator", "policy_change", {}, eligible_voters=["a", "b"], quorum=0.66
    )
    for voter in ["butler", " user ", "outsider", ""]:
        with pytest.raises(PermissionError):
            await orch.resolve_agent_proposal(pid, voter, "approve")
    assert (await orch.resolve_agent_proposal(pid, "a", "approve"))["status"] == "open"
    assert (await orch.resolve_agent_proposal(pid, "b", "approve"))["status"] == "passed"
    assert not await orch.list_agents()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "empty", "cancel", "disconnect"])
async def test_registration_failure_has_no_local_authority(
    connected: Connected, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    orch, lattice = connected

    async def fail(**kwargs: object) -> str:
        assert not await orch.list_agents()
        assert not orch._runtime_registry.get_agent("fixed")
        if failure == "exception":
            raise RuntimeError("unavailable")
        if failure == "cancel":
            raise asyncio.CancelledError
        if failure == "disconnect":
            orch._lattice = None
            return "node"
        return ""

    monkeypatch.setattr(lattice, "register_agent", fail)
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else RuntimeError):
        await orch.register_agent("worker", "research", ["inspect"], agent_id="fixed")
    assert not await orch.list_agents()
    assert not orch._runtime_registry.get_agent("fixed")
    assert not orch._policy_engine.permissions_for("fixed")


@pytest.mark.asyncio
async def test_duplicate_cannot_overwrite_lattice_or_permissions(connected: Connected) -> None:
    orch, lattice = connected
    results = await asyncio.gather(
        *[
            orch.register_agent("worker", "research", [cap], agent_id="fixed")
            for cap in ("inspect", "write")
        ],
        return_exceptions=True,
    )
    assert sum(isinstance(result, ValueError) for result in results) == 1
    (agent,) = await orch.list_agents()
    (node,) = await lattice.find_nodes(NodeType.AGENT)
    (permission,) = orch._policy_engine.permissions_for("fixed")
    assert (
        node["properties"]["capabilities"]
        == permission.capabilities
        == [agent.capabilities[0].name]
    )
    assert orch._runtime_registry.get_required("fixed").agent is agent


@pytest.mark.asyncio
async def test_failed_mirror_can_retry_without_losing_runtime_evidence(
    connected: Connected, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_agent_identity_admission import _domain_agent

    orch, lattice = connected
    agent = _domain_agent()
    orch._runtime_registry.register(agent)
    with monkeypatch.context() as patch:
        patch.setattr(lattice, "register_agent", AsyncMock(side_effect=RuntimeError))
        await orch._mirror_spawn(agent.id)
    assert not await orch.list_agents()
    assert orch._runtime_registry.get_required(agent.id).agent is agent
    await orch._mirror_spawn(agent.id)
    assert await orch.list_agents() == [agent]


@pytest.mark.asyncio
async def test_disappearing_lattice_node_cannot_confirm_registration(
    connected: Connected, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch, lattice = connected
    await lattice.register_agent("fixed", "research", ["inspect"])
    monkeypatch.setattr(lattice, "update_node", AsyncMock(return_value=False))
    with pytest.raises(RuntimeError, match="disappeared"):
        await orch.register_agent("worker", "research", ["inspect"], agent_id="fixed")
    assert not await orch.list_agents()


@pytest.mark.asyncio
async def test_removed_worker_cannot_be_mirrored(
    connected: Connected, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_agent_identity_admission import _domain_agent

    orch, lattice = connected
    agent = _domain_agent()
    orch._runtime_registry.register(agent)

    async def remove(**kwargs: object) -> str:
        orch._runtime_registry.deregister(agent.id)
        return "node"

    monkeypatch.setattr(lattice, "register_agent", remove)
    await orch._mirror_spawn(agent.id)
    assert not await orch.list_agents()


@pytest.mark.asyncio
async def test_local_rejection_drops_runtime_entry(
    connected: Connected, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch, _ = connected

    def reject(*args: object) -> None:
        raise ValueError("identity rejected")

    monkeypatch.setattr(orch._identity_registry, "register", reject)
    with pytest.raises(ValueError, match="identity rejected"):
        await orch.register_agent("worker", "research", ["inspect"], agent_id="fixed")
    assert not orch._runtime_registry.get_agent("fixed")
    assert not orch._policy_engine.permissions_for("fixed")

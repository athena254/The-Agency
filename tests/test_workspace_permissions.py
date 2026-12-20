from pathlib import Path

import pytest

from agency.kernel.identity import Agent
from agency.orchestrator import AgencyOrchestrator


@pytest.fixture
def agency(tmp_path):
    policy = tmp_path / "permissions.toml"
    policy.write_text("[global]\n")
    orch = AgencyOrchestrator(
        config={
            "tool_permissions_path": policy,
            "agent_workspace_root": tmp_path / "work",
            "tools_enable_optin_local": True,
        },
        memory_db_path=":memory:",
    )
    orch._build_tool_layer()
    for key in ("alice", "bob"):
        orch._identity_registry.register(Agent(id=key, name=key, domain="design", capabilities=[]))
    return orch, policy


@pytest.mark.asyncio
async def test_workspace_round_trip_and_isolation(agency):
    orch, _ = agency
    call = orch._tool_registry.call
    ctx = orch._tool_context("alice", "1")
    assert (await call("write_file", {"path": "docs/a", "content": "hello"}, ctx)).ok
    assert (await call("shell", {"command": "cat docs/a"}, ctx)).output == "hello"
    assert (await call("shell", {"command": "echo updated > docs/a"}, ctx)).ok
    assert (
        await call("read_file", {"path": "docs/a"}, orch._tool_context("alice", "2"))
    ).output == "updated\n"
    assert not (await call("read_file", {"path": "docs/a"}, orch._tool_context("bob", "3"))).ok
    for bad in (
        "../outside",
        "/absolute",
        "C:/Windows/a",
        "a:stream",
        "dir/../../config/tool_permissions.toml",
    ):
        assert not (await call("write_file", {"path": bad, "content": "test"}, ctx)).ok
    for command in ("cat ../outside", "powershell", "echo hi | sh", "mkdir /tmp", "cat ../../.env"):
        assert not (await call("shell", {"command": command}, ctx)).ok


@pytest.mark.asyncio
async def test_grant_and_revoke_during_task(agency):
    orch, policy = agency
    ctx = orch._tool_context("alice", "1")
    policy.write_text(
        '[global]\ngrant=["forge_read"]\nrevoke=["calculator"]\n[agents.alice]\ngrant=["calculator"]\nrevoke=["web_fetch"]'
    )
    assert not (await orch._tool_registry.call("calculator", {"expression": "1+1"}, ctx)).ok
    assert "forge_read" not in ctx.metadata["allowed_tools"]
    alice = orch._resolve_allowed_tools("alice")
    assert "calculator" not in alice and "web_fetch" not in alice and "forge_read" in alice
    assert "web_fetch" in orch._resolve_allowed_tools("bob")
    policy.write_text('[global]\n[agents.bob]\ngrant=["forge_read"]')
    assert "forge_read" not in orch._resolve_allowed_tools("alice")
    assert "forge_read" in orch._resolve_allowed_tools("bob")
    policy.write_text("broken")
    assert not orch._resolve_allowed_tools("alice")
    policy.unlink()
    assert not orch._resolve_allowed_tools("bob")


@pytest.mark.asyncio
async def test_workspace_links_denied(agency, tmp_path: Path):
    orch, _ = agency
    ctx = orch._tool_context("alice", "1")
    call = orch._tool_registry.call
    assert (await call("shell", {"command": "mkdir docs"}, ctx)).ok
    outside = tmp_path / "outside"
    outside.write_text("untouched")
    link = next((tmp_path / "work").iterdir()) / "docs" / "linked"
    link.hardlink_to(outside)
    assert not (await call("write_file", {"path": "docs/linked", "content": "changed"}, ctx)).ok
    assert outside.read_text() == "untouched"

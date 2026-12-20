import sqlite3
from contextlib import closing

import pytest

from agency.forge.shared_tools import inventory, publish
from agency.kernel.identity import Agent
from agency.orchestrator import AgencyOrchestrator

NAME = "shared_double"
CODE = "def run(args, ctx):\n    return args['value'] * 2\n"
TEST = "from tool import run\ndef test_run():\n    assert run({'value':3}, None) == 6\n"


@pytest.mark.asyncio
async def test_shared_lifecycle(tmp_path):
    catalog = tmp_path / "tools.db"
    policy = tmp_path / "permissions.toml"
    policy.write_text("[global]\n")

    def consumer():
        orch = AgencyOrchestrator(
            config={"forge_tool_catalog": catalog, "tool_permissions_path": policy},
            memory_db_path=":memory:",
        )
        orch._build_tool_layer()
        for name in ("alice", "bob"):
            orch._identity_registry.register(
                Agent(id=name, name=name, domain="design", capabilities=[])
            )
        return orch

    first, second = consumer(), consumer()
    assert NAME not in first._resolve_allowed_tools("alice")
    assert publish(NAME, CODE, TEST, tune=False, path=catalog) == 1
    assert inventory(catalog)[0][:2] == (NAME, 1)
    restarted = consumer()
    assert NAME in {spec.name for spec in restarted._tool_registry.list_specs()}
    for orch in (first, second, restarted):
        for who in ("alice", "bob"):
            ctx = orch._tool_context(who, "task")
            assert NAME in ctx.metadata["allowed_tools"]
            assert (await orch._tool_registry.call(NAME, {"value": 4}, ctx)).output == 8
    with pytest.raises(ValueError):
        publish(NAME, CODE, TEST, tune=False, path=catalog)
    with pytest.raises(ValueError):
        publish(NAME, CODE.replace("* 2", "* 3"), TEST, tune=True, path=catalog)
    assert inventory(catalog)[0][1] == 1
    assert (
        publish(
            NAME, CODE.replace("* 2", "* 3"), TEST.replace("== 6", "== 9"), tune=True, path=catalog
        )
        == 2
    )
    ctx = first._tool_context("alice", "next")
    assert (await first._tool_registry.call(NAME, {"value": 4}, ctx)).output == 12
    policy.write_text('[global]\n[agents.alice]\nrevoke=["shared_double"]')
    assert not (await first._tool_registry.call(NAME, {"value": 4}, ctx)).ok
    assert NAME in second._resolve_allowed_tools("bob")
    with closing(sqlite3.connect(catalog)) as db, db:
        db.execute("UPDATE revisions SET code='damaged' WHERE version=2")
    assert NAME not in second._resolve_allowed_tools("bob")

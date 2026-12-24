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


# --------------------------------------------------------------------------- #
# X11: constrain tool access and cost for one attempt
# --------------------------------------------------------------------------- #
def _grant(**over):
    from agency.forge.assignment_policy import AttemptGrant

    base = {
        "attempt_id": "job-1#a1",
        "allowed_paths": ("src/a.py",),
        "tool_ids": ("read", "edit"),
        "network_destinations": ("127.0.0.1:8080",),
        "timeout_s": 60,
        "max_spend_usd": 1.5,
    }
    base.update(over)
    return AttemptGrant(**base)


def test_attempt_grant_carries_every_bounded_dimension() -> None:
    grant = _grant()
    assert grant.allows_tool("read") is True
    assert grant.allows_tool("shell") is False
    assert grant.allows_path("src/a.py") is True
    assert grant.allows_path("src/a.py/deep/more.py") is True
    assert grant.allows_path("src/b.py") is False
    assert grant.network_destinations == ("127.0.0.1:8080",)
    assert grant.timeout_s == 60
    assert grant.max_spend_usd == 1.5


def test_out_of_scope_tool_request_is_refused_with_no_invocation() -> None:
    from agency.forge.assignment_policy import AttemptAuthority, request_tool

    invoked: list[str] = []
    authority = AttemptAuthority(_grant())

    def invoke(tool_id: str) -> None:
        invoked.append(tool_id)

    decision = request_tool(authority, "shell")
    if decision.admitted:
        invoke("shell")

    assert decision.admitted is False
    assert decision.code == "tool_out_of_scope"
    assert invoked == []

    allowed = request_tool(authority, "read")
    assert allowed.admitted is True


def test_grant_is_revoked_on_every_exit_path() -> None:
    from agency.forge.assignment_policy import AttemptAuthority

    cases = (
        ("completed", None),
        ("timeout", TimeoutError("slow")),
        ("worker_crash", RuntimeError("boom")),
        ("cancelled", BaseException("cancel")),
    )
    for reason, error in cases:
        authority = AttemptAuthority(_grant(attempt_id=f"job-1#{reason}"))
        caught: list[BaseException] = []
        try:
            with authority.hold():
                if error is not None:
                    raise error
        except BaseException as exc:  # noqa: BLE001 - the test drives every exit path
            caught.append(exc)
        assert len(caught) == (0 if error is None else 1)
        assert authority.revoked is True
        assert authority.revoke_reason == reason
        assert authority.revoke("again") is False  # revoked exactly once
        from agency.forge.assignment_policy import request_tool

        assert request_tool(authority, "read").code == "grant_revoked"


def test_worktree_alone_is_not_containment() -> None:
    from agency.forge.assignment_policy import unattended_work_decision

    decision = unattended_work_decision(_grant(), process_contained=False)
    assert decision.admitted is False
    assert decision.code == "unattended_blocked"
    assert "containment_unavailable" in decision.reason
    assert "unenforced:network" in decision.reason
    assert "unenforced:time" in decision.reason

    contained = unattended_work_decision(_grant(unenforced=()), process_contained=True)
    assert contained.admitted is True

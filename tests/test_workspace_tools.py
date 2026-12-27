from pathlib import Path

import pytest

from agency.tools.base import ToolContext
from agency.tools.builtin.workspace import register_workspace_tools
from agency.tools.registry import ToolRegistry


@pytest.fixture
def registry(tmp_path: Path):
    reg = ToolRegistry()
    register_workspace_tools(reg, tmp_path / "work")
    return reg, tmp_path


def _ctx(agent_id: str = "alice") -> ToolContext:
    return ToolContext(agent_id=agent_id, task_id="1", metadata={"allowed_tools": {"read_file", "write_file", "shell"}})


@pytest.mark.asyncio
async def test_extended_shell_commands_and_size_limit(registry):
    reg, _ = registry
    ctx = _ctx("alice")

    # touch, echo >>, head, tail, wc, stat
    assert (await reg.call("shell", {"command": "touch notes/todo.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "echo first > notes/todo.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "echo second >> notes/todo.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "echo third >> notes/todo.txt"}, ctx)).ok

    assert (await reg.call("shell", {"command": "head -n 2 notes/todo.txt"}, ctx)).output == "first\nsecond"
    assert (await reg.call("shell", {"command": "tail -n 1 notes/todo.txt"}, ctx)).output == "third"
    wc_out = (await reg.call("shell", {"command": "wc notes/todo.txt"}, ctx)).output
    assert wc_out.startswith("3 3 ")
    stat_out = (await reg.call("shell", {"command": "stat notes/todo.txt"}, ctx)).output
    assert stat_out.startswith("file ")

    # find & grep
    find_out = (await reg.call("shell", {"command": "find"}, ctx)).output
    assert "notes/todo.txt" in find_out
    grep_out = (await reg.call("shell", {"command": "grep second"}, ctx)).output
    assert grep_out == "notes/todo.txt:2:second"

    # cp, mv, rm, rmdir, rm -r
    assert (await reg.call("shell", {"command": "cp notes/todo.txt notes/copy.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "mv notes/copy.txt archive/moved.txt"}, ctx)).ok
    assert (await reg.call("read_file", {"path": "archive/moved.txt"}, ctx)).output == "first\nsecond\nthird\n"
    assert (await reg.call("shell", {"command": "rm archive/moved.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "rmdir archive"}, ctx)).ok
    assert (await reg.call("shell", {"command": "rm -r notes"}, ctx)).ok
    assert (await reg.call("shell", {"command": "ls"}, ctx)).output == ""

    # 256 KiB limit works (>64 KiB allowed, >256 KiB rejected)
    big_ok = "a" * (128 * 1024)
    assert (await reg.call("write_file", {"path": "big.txt", "content": big_ok}, ctx)).ok
    too_big = "a" * (257 * 1024)
    assert not (await reg.call("write_file", {"path": "too_big.txt", "content": too_big}, ctx)).ok


@pytest.mark.asyncio
async def test_extended_shell_safety_boundaries(registry):
    reg, tmp_path = registry
    ctx = _ctx("alice")

    # Cannot delete, touch, or move workspace root itself
    for bad_cmd in (
        "rm .",
        "rm -r .",
        "rmdir .",
        "touch .",
        "mv . other",
        "cp ../secret.txt out.txt",
        "mv a.txt ../escape.txt",
        "grep secret ../../.env",
        "head -n 0 a.txt",
        "echo hi | cat",
        "rm -rf .",
    ):
        assert not (await reg.call("shell", {"command": bad_cmd}, ctx)).ok

    # Cross-agent isolation still holds
    assert (await reg.call("write_file", {"path": "secret.txt", "content": "alice-only"}, ctx)).ok
    bob_ctx = _ctx("bob")
    assert not (await reg.call("shell", {"command": "grep alice-only"}, bob_ctx)).output
    assert not (await reg.call("shell", {"command": "cp secret.txt stolen.txt"}, bob_ctx)).ok

    # Hardlink escape still blocked on rm/cp/grep
    outside = tmp_path / "outside.txt"
    outside.write_text("safe")
    assert (await reg.call("shell", {"command": "mkdir sub"}, ctx)).ok
    ws_dir = next((tmp_path / "work").iterdir())
    (ws_dir / "sub" / "link.txt").hardlink_to(outside)
    assert not (await reg.call("shell", {"command": "rm sub/link.txt"}, ctx)).ok
    assert not (await reg.call("shell", {"command": "cp sub/link.txt copy.txt"}, ctx)).ok
    assert outside.read_text() == "safe"

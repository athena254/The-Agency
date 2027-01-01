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
    return ToolContext(
        agent_id=agent_id,
        task_id="1",
        metadata={"allowed_tools": {"read_file", "write_file", "shell"}},
    )


@pytest.mark.asyncio
async def test_extended_shell_commands_and_size_limit(registry):
    reg, _ = registry
    ctx = _ctx("alice")

    # touch, echo >>, head, tail, wc, stat
    assert (await reg.call("shell", {"command": "touch notes/todo.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "echo first > notes/todo.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "echo second >> notes/todo.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "echo third >> notes/todo.txt"}, ctx)).ok

    assert (
        await reg.call("shell", {"command": "head -n 2 notes/todo.txt"}, ctx)
    ).output == "first\nsecond"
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
    assert (
        await reg.call("read_file", {"path": "archive/moved.txt"}, ctx)
    ).output == "first\nsecond\nthird\n"
    assert (await reg.call("shell", {"command": "rm archive/moved.txt"}, ctx)).ok
    assert (await reg.call("shell", {"command": "rmdir archive"}, ctx)).ok
    assert (await reg.call("shell", {"command": "rm -r notes"}, ctx)).ok
    assert (await reg.call("shell", {"command": "ls"}, ctx)).output == ""

    # 1024 KiB default limit works (>256 KiB allowed, >1024 KiB rejected)
    big_ok = "a" * (512 * 1024)
    assert (await reg.call("write_file", {"path": "big.txt", "content": big_ok}, ctx)).ok
    too_big = "a" * (1025 * 1024)
    assert not (await reg.call("write_file", {"path": "too_big.txt", "content": too_big}, ctx)).ok


@pytest.mark.asyncio
async def test_dynamic_workspace_limit(tmp_path: Path, monkeypatch):
    # 1. Environment variable override
    monkeypatch.setenv("AGENCY_WORKSPACE_LIMIT_BYTES", "2048")
    reg_env = ToolRegistry()
    register_workspace_tools(reg_env, tmp_path / "env_work")
    ctx = _ctx("alice")
    assert (await reg_env.call("write_file", {"path": "ok.txt", "content": "x" * 2048}, ctx)).ok
    assert not (await reg_env.call("write_file", {"path": "no.txt", "content": "x" * 2049}, ctx)).ok

    # 2. Explicit config limit overrides env var
    reg_cfg = ToolRegistry()
    register_workspace_tools(reg_cfg, tmp_path / "cfg_work", limit=4096)
    assert (await reg_cfg.call("write_file", {"path": "ok.txt", "content": "x" * 4096}, ctx)).ok
    assert not (await reg_cfg.call("write_file", {"path": "no.txt", "content": "x" * 4097}, ctx)).ok

    # 3. Per-context metadata override
    small_ctx = ToolContext(
        agent_id="alice",
        task_id="2",
        metadata={"allowed_tools": {"write_file"}, "workspace_limit_bytes": 1024},
    )
    assert (
        await reg_cfg.call("write_file", {"path": "ctx_ok.txt", "content": "x" * 1024}, small_ctx)
    ).ok
    assert not (
        await reg_cfg.call("write_file", {"path": "ctx_no.txt", "content": "x" * 1025}, small_ctx)
    ).ok


@pytest.mark.asyncio
async def test_line_range_read_and_edit_file(tmp_path: Path):
    reg = ToolRegistry()
    register_workspace_tools(reg, tmp_path / "work", limit=2048)
    ctx = ToolContext(
        agent_id="alice",
        task_id="1",
        metadata={"allowed_tools": {"read_file", "write_file", "edit_file"}},
    )

    # Create a file larger than 2048 bytes directly in alice's workspace to test chunked reading
    assert (
        await reg.call(
            "write_file", {"path": "code.py", "content": "line 1\nline 2\nline 3\nline 2\n"}, ctx
        )
    ).ok
    slice_res = await reg.call(
        "read_file", {"path": "code.py", "start_line": 2, "end_line": 3}, ctx
    )
    assert slice_res.ok and slice_res.output == "line 2\nline 3\n"
    assert not (
        await reg.call("read_file", {"path": "code.py", "start_line": 3, "end_line": 2}, ctx)
    ).ok
    assert not (await reg.call("read_file", {"path": "code.py", "start_line": 0}, ctx)).ok

    # edit_file rejects ambiguous multi-match when replace_all is False
    assert not (
        await reg.call(
            "edit_file",
            {"path": "code.py", "target": "line 2", "replacement": "LINE TWO"},
            ctx,
        )
    ).ok
    # edit_file succeeds on unique match
    assert (
        await reg.call(
            "edit_file",
            {"path": "code.py", "target": "line 3", "replacement": "LINE THREE"},
            ctx,
        )
    ).ok
    # edit_file with replace_all=True replaces all occurrences
    assert (
        await reg.call(
            "edit_file",
            {"path": "code.py", "target": "line 2", "replacement": "LINE TWO", "replace_all": True},
            ctx,
        )
    ).ok
    assert (await reg.call("read_file", {"path": "code.py"}, ctx)).output == (
        "line 1\nLINE TWO\nLINE THREE\nLINE TWO\n"
    )
    # Missing target or path escape fails
    assert not (
        await reg.call("edit_file", {"path": "code.py", "target": "nope", "replacement": "x"}, ctx)
    ).ok
    assert not (
        await reg.call(
            "edit_file", {"path": "../outside.py", "target": "a", "replacement": "b"}, ctx
        )
    ).ok

    # Line-range read works even on a file larger than the 2048-byte limit
    ws_dir = next((tmp_path / "work").iterdir())
    (ws_dir / "huge.txt").write_text("".join(f"row {i}\n" for i in range(1, 501)), encoding="utf-8")
    assert not (await reg.call("read_file", {"path": "huge.txt"}, ctx)).ok
    chunk = await reg.call("read_file", {"path": "huge.txt", "start_line": 10, "end_line": 12}, ctx)
    assert chunk.ok and chunk.output == "row 10\nrow 11\nrow 12\n"
    numbered = await reg.call(
        "read_file",
        {"path": "huge.txt", "start_line": 10, "end_line": 11, "line_numbers": True},
        ctx,
    )
    assert numbered.ok and numbered.output == "10: row 10\n11: row 11\n"


@pytest.mark.asyncio
async def test_workspace_quota_and_case_insensitive_grep(tmp_path: Path):
    reg = ToolRegistry()
    register_workspace_tools(reg, tmp_path / "work", limit=2048, quota=3072)
    ctx = ToolContext(
        agent_id="alice",
        task_id="1",
        metadata={"allowed_tools": {"read_file", "write_file", "edit_file", "shell"}},
    )

    # Case-insensitive grep
    assert (
        await reg.call("write_file", {"path": "log.txt", "content": "Error: boom\nok\n"}, ctx)
    ).ok
    assert (await reg.call("shell", {"command": "grep error log.txt"}, ctx)).output == ""
    assert (
        await reg.call("shell", {"command": "grep -i error log.txt"}, ctx)
    ).output == "log.txt:1:Error: boom"

    # Total workspace quota (3072 bytes) enforced across files, but overwriting fits
    assert (await reg.call("write_file", {"path": "f1.txt", "content": "a" * 1800}, ctx)).ok
    assert not (await reg.call("write_file", {"path": "f2.txt", "content": "b" * 1500}, ctx)).ok
    # Replacing f1.txt with 1800 bytes still fits under 3072 quota
    assert (await reg.call("write_file", {"path": "f1.txt", "content": "c" * 1800}, ctx)).ok
    assert (await reg.call("write_file", {"path": "f2.txt", "content": "d" * 1000}, ctx)).ok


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

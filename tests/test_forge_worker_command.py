"""A03: one immutable, supported worker command for every Forge launch path.

The installed OpenCode (v2.6.3) has no ``--dir`` flag for ``run``; the
qualified mode is cwd-only: the child process runs with its working directory
set to the isolated worktree. These tests pin the exact argv, option
boundaries and mode rejection without spawning any process.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agency.forge import worker_command as worker_command_module
from agency.forge.worker_command import (
    DEFAULT_MODE,
    OPENCODE_PRESET,
    SUPPORTED_MODES,
    UnsupportedWorkerMode,
    build_worker_command,
)


def test_a03_exact_argv_for_qualified_cwd_mode() -> None:
    argv = build_worker_command(mode="cwd", model="opencode/subq-savant-1.4-free")
    assert argv == (
        "opencode",
        "run",
        "--auto",
        "--format",
        "json",
        "--model",
        "opencode/subq-savant-1.4-free",
    )
    assert isinstance(argv, tuple)
    # cwd-only: no directory flag or placeholder, and no nested worktree flag.
    assert "--dir" not in argv
    assert all("{workdir}" not in part for part in argv)
    assert "--worktree" not in argv
    # Automatic permission mode appears exactly once, in the isolated preset.
    assert argv.count("--auto") == 1


def test_a03_model_omitted_when_not_selected() -> None:
    assert build_worker_command() == OPENCODE_PRESET
    assert build_worker_command(model="") == ("opencode", "run", "--auto", "--format", "json")
    assert DEFAULT_MODE in SUPPORTED_MODES


def test_a03_blank_model_omits_model_argument() -> None:
    assert build_worker_command(model="   ") == OPENCODE_PRESET
    assert build_worker_command(model="\t\n") == OPENCODE_PRESET


def test_a03_model_with_spaces_stays_one_argument() -> None:
    argv = build_worker_command(model="provider/model with spaces#variant")
    assert argv[-2] == "--model"
    assert argv[-1] == "provider/model with spaces#variant"
    assert len(argv) == 7


def test_a03_unknown_mode_rejected_before_spawn() -> None:
    assert SUPPORTED_MODES == frozenset({"cwd"})
    for mode in ("dir", "shell", "host", ""):
        with pytest.raises(UnsupportedWorkerMode):
            build_worker_command(mode=mode)
    with pytest.raises(UnsupportedWorkerMode, match="dir"):
        build_worker_command(mode="dir")


def test_a03_mode_rejected_before_custom_override() -> None:
    with pytest.raises(UnsupportedWorkerMode):
        build_worker_command(mode="dir", command=["opencode", "run", "--auto"])


def test_a03_custom_command_override_preserved() -> None:
    custom = ["my-agent", "run", "--flag", "value with spaces"]
    argv = build_worker_command(command=custom, model="unused/model")
    assert argv == ("my-agent", "run", "--flag", "value with spaces")
    # The caller's list is never mutated.
    assert custom == ["my-agent", "run", "--flag", "value with spaces"]


def test_a03_empty_override_rejected() -> None:
    for empty in ([], ()):
        with pytest.raises(ValueError, match="empty"):
            build_worker_command(command=empty)


def test_a03_shell_string_override_rejected() -> None:
    with pytest.raises(TypeError, match="shell string"):
        build_worker_command(command="opencode run --auto")


def test_a03_non_string_override_rejected() -> None:
    # A caller that bypasses the annotation (bytes) must not be silently coerced.
    with pytest.raises(TypeError, match="strings"):
        build_worker_command(command=[b"abc"])


def test_worker_preflight_prefers_native_over_windows_shim(monkeypatch, tmp_path) -> None:
    calls = []
    shim = tmp_path / "opencode.cmd"
    monkeypatch.setattr(worker_command_module, "worker_command", lambda _model: ["opencode"])
    monkeypatch.setattr(worker_command_module.shutil, "which", lambda _name: str(shim))
    monkeypatch.setattr(
        worker_command_module.subprocess,
        "run",
        lambda command, **kwargs: calls.append((command, kwargs)) or SimpleNamespace(returncode=0),
    )

    assert worker_command_module.worker_preflight("opencode/test") == ""
    assert calls[0][0] == ["cmd", "/c", "call", str(shim), "--version"]
    native = tmp_path / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    native.parent.mkdir(parents=True)
    native.touch()
    assert worker_command_module.worker_preflight("opencode/test") == ""
    assert calls[1][0] == [str(native), "--version"]

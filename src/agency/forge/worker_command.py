"""One supported Forge worker command, built in a single place.

The installed OpenCode (v2.6.3) has no ``--dir`` flag for ``run``. The
qualified launch mode is cwd-only: the caller sets the child process working
directory to the isolated worktree. ``--auto`` (auto-approve permissions) is
therefore only ever emitted for that approved isolated mode.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from agency.llm.codex_cli import DEFAULT_CODEX_MODEL

CODEX_WORKER = "codex-cli"


def codex_executable() -> str | None:
    path = shutil.which("codex")
    if path and path.lower().endswith((".cmd", ".bat")):
        # Do not pass a multiline work order through cmd.exe.
        package = Path(path).parent / "node_modules/@openai/codex/node_modules/@openai"
        native = next(package.glob("codex-win32-*/vendor/*/bin/codex.exe"), None)
        return str(native) if native else None
    return path


def worker_choices(primary: str) -> tuple[str, ...]:
    """Resolve operator choices before loading any target checkout configuration."""
    choices = [primary]
    for name in os.getenv("AGENCY_FORGE_WORKER_FALLBACKS", CODEX_WORKER).split(","):
        name = name.strip()
        if not name or name in choices:
            continue
        if name == CODEX_WORKER:
            if not codex_executable():
                continue
        elif not re.fullmatch(r"[\w.-]+/[\w./:-]+", name):
            raise ValueError("Invalid Forge fallback worker name")
        choices.append(name)
    return tuple(choices[:3])


def worker_command(model: str, *, plan: bool = False) -> list[str]:
    if model == CODEX_WORKER:
        exe = codex_executable()
        if not exe:
            raise RuntimeError("Codex worker unavailable")
        return [
            exe,
            *(["-c", 'windows.sandbox="unelevated"'] if os.name == "nt" else []),
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only" if plan else "workspace-write",
            "--model",
            DEFAULT_CODEX_MODEL,
            "--",
            "{task}\nWrite source files as UTF-8 without a BOM and with a final newline.",
        ]
    if plan:
        return ["opencode", "run", "--format", "json", "--agent", "plan", "--model", model]
    return list(build_worker_command(model=model))


def opencode_from_shim(shim: str) -> str:
    # The npm shim reparses multiline specifications through cmd.exe.
    native = Path(shim).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    return str(native) if native.is_file() else shim


def worker_preflight(model: str, timeout_s: int = 10) -> str:
    """Return a bounded unavailable reason, or an empty string when launchable."""

    try:
        command = worker_command(model)
        executable = shutil.which(command[0])
        if executable is None:
            return "worker_unavailable: executable not found"
        if command[0] == "opencode" and executable.lower().endswith((".cmd", ".bat")):
            executable = opencode_from_shim(executable)
        probe = [executable, "--version"]
        if executable.lower().endswith((".cmd", ".bat")):
            probe = ["cmd", "/c", "call", executable, "--version"]
        proc = subprocess.run(
            probe,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return "worker_unavailable: probe failed"
    return "" if proc.returncode == 0 else f"worker_unavailable: probe exit {proc.returncode}"


def worker_failure(code: int | None, output: str) -> str:
    """Classify terminal errors only, never arbitrary assistant text or tool output."""
    if code == 124:
        return "timeout"
    if code in (None, 0):
        return ""
    for line in reversed(output.splitlines()):
        if not line.startswith("{") or len(line) > 65536:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") != "error":
            continue
        error = event.get("error")
        if not isinstance(error, dict):
            return ""
        data = error.get("data")
        status = error.get("status") or (data.get("statusCode") if isinstance(data, dict) else None)
        if status == 429 or (not status and error.get("type") == "provider.free-limit"):
            return "quota"
        if status in (408, 504):
            return "timeout"
        return ""
    return ""


#: Launch modes qualified for Forge. ``cwd`` means the child process runs with
#: its working directory set to the isolated worktree; it is the only mode
#: proven on the installed OpenCode.
SUPPORTED_MODES: frozenset[str] = frozenset({"cwd"})
DEFAULT_MODE = "cwd"

#: The allowed OpenCode preset: one-shot run with automatic permissions.
#: ``--auto`` stays confined to the isolated ``cwd`` mode below.
OPENCODE_PRESET: tuple[str, ...] = ("opencode", "run", "--auto", "--format", "json")


class UnsupportedWorkerMode(ValueError):
    """A launch mode was requested that has not been qualified."""


def build_worker_command(
    *,
    mode: str = DEFAULT_MODE,
    model: str = "",
    command: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Return the immutable worker argv for *mode*.

    ``command`` is an explicit caller override: it is returned unchanged, as a
    tuple, with its option boundaries intact. Otherwise the allowed preset is
    used and ``--model <model>`` is appended as two arguments when a model is
    selected; an empty model keeps OpenCode's own default.
    """
    if mode not in SUPPORTED_MODES:
        raise UnsupportedWorkerMode(
            f"unsupported worker mode {mode!r}; supported: {sorted(SUPPORTED_MODES)}"
        )
    if isinstance(command, str):
        raise TypeError("command must be a sequence of arguments, not a shell string")
    if command is not None:
        if not command:
            raise ValueError("command override must not be empty")
        if any(not isinstance(part, str) for part in command):
            raise TypeError("command arguments must be strings")
        return tuple(command)
    argv = list(OPENCODE_PRESET)
    model = model.strip()
    if model:
        argv.extend(("--model", model))
    return tuple(argv)

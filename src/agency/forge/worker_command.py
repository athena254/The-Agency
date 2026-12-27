"""One supported Forge worker command, built in a single place.

The installed OpenCode (v2.6.3) has no ``--dir`` flag for ``run``. The
qualified launch mode is cwd-only: the caller sets the child process working
directory to the isolated worktree. ``--auto`` (auto-approve permissions) is
therefore only ever emitted for that approved isolated mode.
"""

from __future__ import annotations

from collections.abc import Sequence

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

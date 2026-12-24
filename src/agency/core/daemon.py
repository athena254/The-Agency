"""Daemon stop policy shared by the Butler and Agency CLIs.

One implementation of the pid-file/SIGTERM/stale-pid/wait sequence; each CLI
keeps its own pid file, operator label and error exit.
"""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

from rich.console import Console


def stop_daemon(pid_file: Path, label: str, console: Console) -> None:
    """SIGTERM a daemon from its pid file, wait briefly, then remove the file.

    ``label`` names the server in operator messages. Raises ``RuntimeError``
    with an operator-facing message for a missing or corrupt pid file or an
    unsignalable process; the calling CLI turns that into its own exit.
    """
    if not pid_file.exists():
        raise RuntimeError(f"no pid file at {pid_file}; is the server running?")
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except ValueError:
        raise RuntimeError(f"corrupt pid file at {pid_file}") from None
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        console.print(f"[yellow]No process {pid}; removing stale pid file.[/yellow]")
        pid_file.unlink(missing_ok=True)
        return
    except OSError as exc:
        if getattr(exc, "winerror", None) == 87:
            console.print(f"[yellow]No process {pid}; removing stale pid file.[/yellow]")
            pid_file.unlink(missing_ok=True)
            return
        raise RuntimeError(f"could not signal pid {pid}: {exc}") from None
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        except OSError as exc:
            if getattr(exc, "winerror", None) == 87:
                break
            raise
        time.sleep(0.1)
    pid_file.unlink(missing_ok=True)
    console.print(f"[green]Stopped {label}[/green] (pid {pid})")

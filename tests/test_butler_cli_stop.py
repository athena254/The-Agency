"""Butler CLI ``stop``: stale-pidfile cleanup on Windows WinError 87.

RED mirror of ``tests/test_loopback_bind.py::test_agency_stop_*`` for
``src/agency/butler/cli.py`` ``stop()`` (lines 178-204), which is the
identical twin of the already-fixed agency-cli bug: on Windows a stale
pid surfaces as ``OSError`` with ``winerror == 87`` (ERROR_INVALID_PARAMETER)
— at SIGTERM time (currently routed to ``_fail``) and in the sig-0 poll
loop (currently uncaught, traceback).

Hermetic: ``PID_FILE`` (module attr, ``agency.butler.cli.PID_FILE``) is
monkeypatched to a ``tmp_path`` pidfile and ``os.kill`` is fully mocked,
so the real ``~/.theagency/butler.pid`` and any running daemon are
never touched.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# ``agency.butler.cli`` instantiates ``ButlerConfig()`` at import time
# (``_DEFAULTS``, cli.py:51); ``decision_provider`` must be ``none|jev``.
# Existing butler tests do not pin this (conftest has no ``BUTLER_*``
# overrides and ``test_butler_tls.py`` imports the module unpinned relying
# on the valid default), so only setdefault a valid value — never
# override an explicitly configured environment — before first import.
os.environ.setdefault("BUTLER_DECISION_PROVIDER", "none")


def test_butler_stop_removes_stale_pidfile_on_windows_winerror_87(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import signal

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.butler.cli")

    pidfile = tmp_path / "butler.pid"
    pidfile.write_text("5136", encoding="utf-8")
    monkeypatch.setattr(cli_main, "PID_FILE", pidfile)

    calls: list[tuple[int, int]] = []

    def _fake_kill(pid: int, sig: int) -> None:
        calls.append((pid, sig))
        err = OSError(87, "The parameter is incorrect")
        err.winerror = 87
        raise err

    monkeypatch.setattr(cli_main.os, "kill", _fake_kill)

    result = CliRunner().invoke(cli_main.app, ["stop"])

    assert result.exit_code == 0
    assert "No process 5136" in result.output
    assert not pidfile.exists()
    assert calls == [(5136, signal.SIGTERM)]


def test_butler_stop_poll_loop_removes_pidfile_on_windows_winerror_87(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import signal

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.butler.cli")

    pidfile = tmp_path / "butler.pid"
    pidfile.write_text("5136", encoding="utf-8")
    monkeypatch.setattr(cli_main, "PID_FILE", pidfile)

    calls: list[tuple[int, int]] = []

    def _fake_kill(pid: int, sig: int) -> None:
        calls.append((pid, sig))
        if sig == signal.SIGTERM:
            return
        err = OSError(87, "The parameter is incorrect")
        err.winerror = 87
        raise err

    monkeypatch.setattr(cli_main.os, "kill", _fake_kill)

    result = CliRunner().invoke(cli_main.app, ["stop"])

    assert result.exit_code == 0
    assert "Stopped Butler" in result.output
    assert not pidfile.exists()
    assert calls == [(5136, signal.SIGTERM), (5136, 0)]


def test_butler_stop_keeps_pidfile_on_windows_winerror_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.butler.cli")

    pidfile = tmp_path / "butler.pid"
    pidfile.write_text("5136", encoding="utf-8")
    monkeypatch.setattr(cli_main, "PID_FILE", pidfile)

    def _fake_kill(pid: int, sig: int) -> None:
        err = OSError(5, "Access is denied")
        err.winerror = 5
        raise err

    monkeypatch.setattr(cli_main.os, "kill", _fake_kill)

    result = CliRunner().invoke(cli_main.app, ["stop"])

    assert result.exit_code != 0
    assert pidfile.exists()

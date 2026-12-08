"""Loopback-only bind enforcement for the documented pilot/API startup command."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ACL_PROVISION = r"""
$ErrorActionPreference = 'Stop'
$p = $env:AGENCY_TEST_PRIVATE_DIR
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
& "$env:SystemRoot\System32\icacls.exe" $p /inheritance:r /grant:r "*$($sid.Value):(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'ACL provisioning failed' }
"""


def _protect(path: Path) -> None:
    if sys.platform == "win32":
        result = subprocess.run(
            [
                str(
                    Path(os.environ["SystemRoot"])
                    / "System32/WindowsPowerShell/v1.0/powershell.exe"
                ),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _ACL_PROVISION,
            ],
            env=dict(os.environ, AGENCY_TEST_PRIVATE_DIR=str(path)),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, "synthetic private directory provisioning failed"
    else:
        path.chmod(0o700)


@pytest.fixture
def bind_dir(tmp_path: Path) -> Path:
    _protect(tmp_path)
    config = tmp_path / "owner.json"
    config.write_text(
        json.dumps(
            {
                "owner_id": "synthetic-owner",
                "subject_id": "synthetic-browser",
                "provider": "openai",
                "model": "synthetic-model",
                "base_url": "http://127.0.0.1:9999/v1",
                "api_key": "synthetic-key-not-real",
            }
        ),
        encoding="utf-8",
    )
    token = tmp_path / "owner.token"
    token.write_text("t" * 64, encoding="ascii")
    if sys.platform != "win32":
        config.chmod(0o600)
        token.chmod(0o600)
    return tmp_path


def _argv(directory: Path, host: str) -> list[str]:
    return [
        "--config",
        str(directory / "owner.json"),
        "--data-dir",
        str(directory),
        "--check",
        "--host",
        host,
    ]


@pytest.mark.parametrize("host", ["", " ", "0.0.0.0", "::", "[::]", "8.8.8.8", "example.com"])
def test_api_server_rejects_non_loopback_bind_host(host: str) -> None:
    from agency.api import server

    with pytest.raises(ValueError, match="loopback"):
        server.require_loopback_bind_host(host)


@pytest.mark.parametrize(
    "host,expected",
    [("127.0.0.1", "127.0.0.1"), ("localhost", "127.0.0.1"), ("::1", "::1"), ("[::1]", "::1")],
)
def test_api_server_accepts_loopback_bind_host(host: str, expected: str) -> None:
    from agency.api import server

    assert server.require_loopback_bind_host(host) == expected


def test_api_server_app_factory_refuses_public_bind_host() -> None:
    from agency.api import server

    with pytest.raises(ValueError, match="loopback"):
        server.create_app(bind_host="0.0.0.0")


@pytest.mark.parametrize("host", ["", "0.0.0.0", "::", "8.8.8.8", "example.com"])
def test_pilot_cli_refuses_public_bind_host(
    bind_dir: Path, host: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from agency.prototype import pilot_launcher as launcher

    before = {p.name: p.read_bytes() for p in bind_dir.iterdir()}
    assert launcher.main(_argv(bind_dir, host)) == 2
    output = capsys.readouterr()
    assert "loopback_bind_required" in output.err
    assert "synthetic-key-not-real" not in output.out + output.err
    assert "t" * 64 not in output.out + output.err
    assert {p.name: p.read_bytes() for p in bind_dir.iterdir()} == before


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_pilot_cli_accepts_loopback_bind_host(
    bind_dir: Path, host: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from agency.prototype import pilot_launcher as launcher

    assert launcher.main(_argv(bind_dir, host)) == 0
    assert "configuration_valid" in capsys.readouterr().out


@pytest.mark.parametrize("host,expected", [("127.0.0.1", "127.0.0.1"), ("localhost", "127.0.0.1")])
def test_pilot_bind_host_reaches_uvicorn_config(bind_dir: Path, host: str, expected: str) -> None:
    from agency.prototype import pilot_launcher as launcher

    settings = launcher.validate(bind_dir / "owner.json", bind_dir, host=host)
    assert settings.host == expected
    assert launcher.build_server_config(object(), settings).host == expected


def test_pilot_refuses_public_bind_before_any_store_open(
    bind_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from agency.prototype import pilot_launcher as launcher

    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **kw: pytest.fail("public bind opened SQLite")
    )
    with pytest.raises(launcher.LauncherError, match="loopback_bind_required"):
        launcher.validate(bind_dir / "owner.json", bind_dir, host="0.0.0.0")


def test_agency_start_cli_refuses_public_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.cli.main")

    called: list[str] = []

    def _never_run(*_args: object, **_kwargs: object) -> None:
        called.append("uvicorn")

    monkeypatch.setattr("uvicorn.run", _never_run, raising=False)

    result = CliRunner().invoke(cli_main.app, ["start", "--host", "0.0.0.0"])

    assert result.exit_code != 0
    assert "loopback" in result.output.lower()
    assert called == []


def test_agency_start_cli_accepts_loopback_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.cli.main")

    called: list[str] = []

    def _never_run(*_args: object, **_kwargs: object) -> None:
        called.append("uvicorn")

    monkeypatch.setattr("uvicorn.run", _never_run, raising=False)

    result = CliRunner().invoke(cli_main.app, ["start", "--host", "127.0.0.1"])

    assert result.exit_code == 0
    assert called == ["uvicorn"]


def test_agency_stop_removes_stale_pidfile_on_windows_winerror_87(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import signal

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.cli.main")

    pidfile = tmp_path / "agency.pid"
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


def test_agency_stop_poll_loop_removes_pidfile_on_windows_winerror_87(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import signal

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.cli.main")

    pidfile = tmp_path / "agency.pid"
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
    assert "Stopped Agency server" in result.output
    assert not pidfile.exists()
    assert calls == [(5136, signal.SIGTERM), (5136, 0)]


def test_agency_stop_keeps_pidfile_on_windows_winerror_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    from typer.testing import CliRunner

    cli_main = importlib.import_module("agency.cli.main")

    pidfile = tmp_path / "agency.pid"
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

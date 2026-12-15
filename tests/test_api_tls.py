"""Agency API server TLS: fail-closed pair + verified HTTPS round trip (Gap 18a)."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import socket
import ssl
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "gen_test_ca.py"


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("gen_test_ca", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cli_main() -> Any:
    return importlib.import_module("agency.cli.main")


@pytest.fixture
def uvicorn_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, dict[str, Any]]]:
    calls: list[tuple[Any, dict[str, Any]]] = []

    def fake_run(app: Any, **kwargs: Any) -> None:
        calls.append((app, kwargs))

    monkeypatch.setattr("uvicorn.run", fake_run, raising=False)
    return calls


@pytest.fixture
def popen_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, list[list[str]]]:
    cli_main = _cli_main()
    monkeypatch.setattr(cli_main, "PID_FILE", tmp_path / "agency.pid")
    calls: list[list[str]] = []

    class _Proc:
        pid = 424242

    def fake_popen(cmd: list[str], **_kwargs: Any) -> _Proc:
        calls.append(list(cmd))
        return _Proc()

    monkeypatch.setattr(cli_main.subprocess, "Popen", fake_popen)
    return cli_main, calls


def _dummy_pair(tmp_path: Path) -> tuple[Path, Path]:
    cert = tmp_path / "server.cert.pem"
    key = tmp_path / "server.key.pem"
    cert.write_text("dummy-cert", encoding="utf-8")
    key.write_text("dummy-key", encoding="utf-8")
    return cert, key


# ------------------------------------------------------------------ #
# Fail-closed pair (before spawn, foreground and daemon)
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("daemon", [False, True])
@pytest.mark.parametrize("lone", ["cert", "key"])
def test_start_half_tls_pair_refused_before_spawn(
    tmp_path: Path,
    uvicorn_calls: list[tuple[Any, dict[str, Any]]],
    popen_calls: tuple[Any, list[list[str]]],
    daemon: bool,
    lone: str,
) -> None:
    cli_main, spawned = popen_calls
    cert, key = _dummy_pair(tmp_path)
    args = ["start"]
    if daemon:
        args.append("--daemon")
    if lone == "cert":
        args += ["--tls-certfile", str(cert)]
    else:
        args += ["--tls-keyfile", str(key)]

    result = CliRunner().invoke(cli_main.app, args)

    assert result.exit_code != 0
    assert "tls_cert_and_key_required" in result.output
    assert uvicorn_calls == []
    assert spawned == []


# ------------------------------------------------------------------ #
# Missing/unreadable TLS files: clean config error, no traceback
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("daemon", [False, True])
@pytest.mark.parametrize("missing", ["cert", "key", "both"])
def test_start_missing_tls_file_is_clean_error_before_spawn(
    tmp_path: Path,
    uvicorn_calls: list[tuple[Any, dict[str, Any]]],
    popen_calls: tuple[Any, list[list[str]]],
    daemon: bool,
    missing: str,
) -> None:
    cli_main, spawned = popen_calls
    cert, key = _dummy_pair(tmp_path)
    certfile = tmp_path / "missing.cert.pem" if missing in {"cert", "both"} else cert
    keyfile = tmp_path / "missing.key.pem" if missing in {"key", "both"} else key
    args = ["start"]
    if daemon:
        args.append("--daemon")
    args += ["--tls-certfile", str(certfile), "--tls-keyfile", str(keyfile)]

    result = CliRunner().invoke(cli_main.app, args)

    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "not found" in result.output or "not readable" in result.output
    assert uvicorn_calls == []
    assert spawned == []


@pytest.mark.parametrize("daemon", [False, True])
def test_start_tls_directory_instead_of_file_is_clean_error(
    tmp_path: Path,
    uvicorn_calls: list[tuple[Any, dict[str, Any]]],
    popen_calls: tuple[Any, list[list[str]]],
    daemon: bool,
) -> None:
    cli_main, spawned = popen_calls
    _cert, key = _dummy_pair(tmp_path)
    args = ["start"]
    if daemon:
        args.append("--daemon")
    args += ["--tls-certfile", str(tmp_path), "--tls-keyfile", str(key)]

    result = CliRunner().invoke(cli_main.app, args)

    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert uvicorn_calls == []
    assert spawned == []


# ------------------------------------------------------------------ #
# Wiring: foreground kwargs, daemon cmd, scheme-aware messages
# ------------------------------------------------------------------ #


def test_start_foreground_passes_tls_to_uvicorn_and_uses_https(
    tmp_path: Path, uvicorn_calls: list[tuple[Any, dict[str, Any]]]
) -> None:
    cli_main = _cli_main()
    cert, key = _dummy_pair(tmp_path)

    result = CliRunner().invoke(
        cli_main.app,
        ["start", "--tls-certfile", str(cert), "--tls-keyfile", str(key)],
    )

    assert result.exit_code == 0, result.output
    assert len(uvicorn_calls) == 1
    _app, kwargs = uvicorn_calls[0]
    assert kwargs["ssl_certfile"] == str(cert)
    assert kwargs["ssl_keyfile"] == str(key)
    assert "https://127.0.0.1:8000" in result.output


def test_start_foreground_no_tls_keeps_plain_http(
    uvicorn_calls: list[tuple[Any, dict[str, Any]]],
) -> None:
    cli_main = _cli_main()

    result = CliRunner().invoke(cli_main.app, ["start"])

    assert result.exit_code == 0, result.output
    assert len(uvicorn_calls) == 1
    _app, kwargs = uvicorn_calls[0]
    assert "ssl_certfile" not in kwargs
    assert "ssl_keyfile" not in kwargs
    assert "http://127.0.0.1:8000" in result.output


def test_start_daemon_appends_tls_flags_and_uses_https(
    tmp_path: Path, popen_calls: tuple[Any, list[list[str]]]
) -> None:
    cli_main, spawned = popen_calls
    cert, key = _dummy_pair(tmp_path)

    result = CliRunner().invoke(
        cli_main.app,
        [
            "start",
            "--daemon",
            "--tls-certfile",
            str(cert),
            "--tls-keyfile",
            str(key),
        ],
    )

    assert result.exit_code == 0, result.output
    assert len(spawned) == 1
    cmd = spawned[0]
    assert "--tls-certfile" in cmd and str(cert) in cmd
    assert "--tls-keyfile" in cmd and str(key) in cmd
    assert "https://127.0.0.1:8000" in result.output


def test_start_daemon_no_tls_keeps_plain_http(
    popen_calls: tuple[Any, list[list[str]]],
) -> None:
    cli_main, spawned = popen_calls

    result = CliRunner().invoke(cli_main.app, ["start", "--daemon"])

    assert result.exit_code == 0, result.output
    assert len(spawned) == 1
    assert "--tls-certfile" not in spawned[0]
    assert "--tls-keyfile" not in spawned[0]
    assert "http://127.0.0.1:8000" in result.output


# ------------------------------------------------------------------ #
# Loopback enforcement is unconditional, TLS or not
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("daemon", [False, True])
def test_start_non_loopback_refused_even_with_tls(
    tmp_path: Path,
    uvicorn_calls: list[tuple[Any, dict[str, Any]]],
    popen_calls: tuple[Any, list[list[str]]],
    daemon: bool,
) -> None:
    cli_main, spawned = popen_calls
    cert, key = _dummy_pair(tmp_path)
    args = ["start", "--host", "0.0.0.0"]
    if daemon:
        args.append("--daemon")
    args += ["--tls-certfile", str(cert), "--tls-keyfile", str(key)]

    result = CliRunner().invoke(cli_main.app, args)

    assert result.exit_code != 0
    assert "loopback" in result.output.lower()
    assert uvicorn_calls == []
    assert spawned == []


# ------------------------------------------------------------------ #
# Hermetic HTTPS e2e: generated CA, loopback, chain-verified GET
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_https_health_round_trip_verified_against_generated_test_ca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    import uvicorn

    from agency.api.server import create_app
    from agency.butler.cli import tls_kwargs

    out = tmp_path / "tls"
    assert _load_script().main([str(out)]) == 0

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_MEMORY_DB", ":memory:")
    monkeypatch.setenv("AGENCY_EVIDENCE_DB", ":memory:")
    monkeypatch.setenv("AGENCY_AUDIT_DB", ":memory:")
    monkeypatch.setenv("AGENCY_SKILL_DB_PATH", str(tmp_path / "skills.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.delenv("AGENCY_AGENT_REQUEST_DOMAINS", raising=False)

    app = create_app()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    kwargs = tls_kwargs(out / "server.cert.pem", out / "server.key.pem")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", **kwargs)

    class ShutdownServer(uvicorn.Server):
        async def serve(self, sockets: list[socket.socket] | None = None) -> None:
            running = asyncio.create_task(super().serve(sockets=sockets))
            try:
                for _ in range(500):
                    if self.started:
                        break
                    await asyncio.sleep(0.01)
                assert self.started, "api TLS server did not start"
                context = ssl.create_default_context(cafile=str(out / "ca.cert.pem"))
                async with httpx.AsyncClient(verify=context) as client:
                    response = await client.get(f"https://127.0.0.1:{port}/v1/health")
                assert response.status_code == 200, response.text
                assert response.json()["status"] in {"ok", "degraded"}
            finally:
                self.should_exit = True
                await running

    monkeypatch.setattr(uvicorn, "Server", ShutdownServer)
    server = ShutdownServer(config)
    await server.serve()

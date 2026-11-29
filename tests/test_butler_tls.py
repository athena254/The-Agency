"""Butler HTTP launch TLS: fail-closed pair + chain-verified HTTPS round trip."""

from __future__ import annotations

import asyncio
import importlib.util
import socket
import ssl
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agency.butler import cli as butler_cli
from agency.butler.server import create_app

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "gen_test_ca.py"


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("gen_test_ca", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tls_pair_is_both_or_nothing() -> None:
    cert = Path("server.cert.pem")
    key = Path("server.key.pem")
    assert butler_cli.tls_kwargs(None, None) == {}
    assert butler_cli.tls_kwargs(cert, key) == {
        "ssl_certfile": str(cert),
        "ssl_keyfile": str(key),
    }
    with pytest.raises(ValueError, match="tls_cert_and_key_required"):
        butler_cli.tls_kwargs(cert, None)
    with pytest.raises(ValueError, match="tls_cert_and_key_required"):
        butler_cli.tls_kwargs(None, key)


def test_start_passes_tls_kwargs_to_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(app: Any, **kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    butler_cli.start(
        host="127.0.0.1",
        port=8123,
        reload=False,
        daemon=False,
        log_level="warning",
        workers=1,
        tls_certfile=Path("cert.pem"),
        tls_keyfile=Path("key.pem"),
    )
    assert seen["ssl_certfile"] == "cert.pem"
    assert seen["ssl_keyfile"] == "key.pem"

    with pytest.raises(ValueError, match="tls_cert_and_key_required"):
        butler_cli.start(
            host="127.0.0.1",
            port=8123,
            daemon=False,
            tls_certfile=Path("cert.pem"),
            tls_keyfile=None,
        )


class _StubService:
    """Health-only service: the TLS test is about transport, not execution."""

    _started = False
    config = SimpleNamespace(max_message_length=4000)
    lattice = None

    class _Router:
        def list_agents(self) -> list[Any]:
            return []

    router = _Router()

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False


@pytest.mark.asyncio
async def test_https_round_trip_verified_against_generated_test_ca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    import uvicorn

    out = tmp_path / "tls"
    assert _load_script().main([str(out)]) == 0
    app = create_app()
    app.state.butler = _StubService()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    kwargs = butler_cli.tls_kwargs(out / "server.cert.pem", out / "server.key.pem")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", **kwargs)

    class ShutdownServer(uvicorn.Server):
        async def serve(self, sockets: list[socket.socket] | None = None) -> None:
            running = asyncio.create_task(super().serve(sockets=sockets))
            try:
                for _ in range(300):
                    if self.started:
                        break
                    await asyncio.sleep(0.01)
                assert self.started, "butler TLS server did not start"
                context = ssl.create_default_context(cafile=str(out / "ca.cert.pem"))
                async with httpx.AsyncClient(verify=context) as client:
                    response = await client.get(f"https://127.0.0.1:{port}/v1/health")
                assert response.status_code == 200, response.text
                assert response.json()["butler"] == "running"
            finally:
                self.should_exit = True
                await running

    monkeypatch.setattr(uvicorn, "Server", ShutdownServer)
    server = ShutdownServer(config)
    await server.serve()

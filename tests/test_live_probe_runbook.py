"""Hermetic tests for the live user-probe runbook.

No real credentials, no network and no messages: the transport and sender are
injected fakes so the evidence contract can be verified without a live server.
"""

from __future__ import annotations

import importlib.util
import json
import os
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.peers.identities import PeerIdentity
from tests._genesis_fixture import write_strict_genesis

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK_PATH = ROOT / "scripts" / "live_probe_runbook.py"
REQUIRED_ENV = (
    "TELEGRAM_BOT_TOKEN",
    "AGENCY_API_TOKENS",
    "AGENCY_AGENT_REQUEST_APPROVER",
    "AGENCY_GENESIS_PATH",
)


@pytest.fixture
def runbook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("live_probe_runbook", RUNBOOK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    """Bounded in-memory stand-in for the configured local server."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes]:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "timeout": timeout,
            }
        )
        path = urlsplit(url).path
        if path == "/v1/health":
            return 200, b'{"status":"ok","version":"0.3.0"}'
        if path == "/v1/tasks":
            if headers.get("Authorization"):
                return 200, b'{"tasks":[]}'
            return 401, b'{"detail":"Invalid or missing bearer token."}'
        if path.endswith("/decision"):
            return 200, b'{"decision_id":"probe","outcome":{"status":"passed"}}'
        return 404, b'{"detail":"not found"}'


class ForbiddenSender:
    """Any live send attempt fails the test immediately."""

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("a live message was attempted without explicit --execute")


FIXED_NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=UTC)


def _credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    identities = [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(4)]
    members = [{"public_key": item.fingerprint, "voting_power": 1} for item in identities]
    genesis = write_strict_genesis(
        tmp_path / "genesis.json", members, "peer-policy/1", chain_id="agency-beta-probe"
    )
    token_file = tmp_path / "tokens.json"
    token_file.write_text(
        json.dumps([{"token": "sk-" + "a" * 40, "caller_id": "probe-owner", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:test-bot-token")
    monkeypatch.setenv("AGENCY_API_TOKENS", str(token_file))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "owner-approver")
    monkeypatch.setenv("AGENCY_GENESIS_PATH", str(genesis))
    monkeypatch.setenv("AGENCY_LIVE_PROBE_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.delenv("AGENCY_LIVE_PROBE_CHAT_ID", raising=False)


def test_missing_credentials_block_with_clear_reason(runbook: ModuleType) -> None:
    transport = FakeTransport()

    report, exit_code = runbook.run(
        environ={}, transport=transport, sender=ForbiddenSender(), execute=False
    )

    assert exit_code != 0
    assert report["status"] == "BLOCKED"
    for name in REQUIRED_ENV:
        assert name in report["missing"]
        assert name in report["reason"]
    assert report["probes"] == []
    assert transport.calls == []


def test_dry_run_records_four_read_only_probes(
    runbook: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _credentials(monkeypatch, tmp_path)
    transport = FakeTransport()

    report, exit_code = runbook.run(
        environ=os.environ,
        transport=transport,
        sender=ForbiddenSender(),
        execute=False,
        now=lambda: FIXED_NOW,
    )

    assert exit_code == 0, report
    assert report["status"] == "PASS"
    assert [probe["name"] for probe in report["probes"]] == [
        "health",
        "auth_rejection",
        "admitted_read",
        "decision_snapshot",
    ]
    assert len(transport.calls) == 4
    assert all(probe["ok"] for probe in report["probes"])
    for probe in report["probes"]:
        assert probe["timestamp"] == FIXED_NOW.isoformat()
        assert len(probe["digest"]) == 64
        assert probe["method"] == "GET"
    assert len(report["report_digest"]) == 64
    assert report["send"]["skipped"] is True


def test_probes_use_real_credential_without_fabricating_a_principal(
    runbook: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _credentials(monkeypatch, tmp_path)
    transport = FakeTransport()

    report, _ = runbook.run(
        environ=os.environ, transport=transport, sender=ForbiddenSender(), execute=False
    )

    task_calls = [c for c in transport.calls if c["url"].endswith("/v1/tasks")]
    assert len(task_calls) == 2
    rejection_call, admitted_call = task_calls
    assert "Authorization" not in rejection_call["headers"]
    assert admitted_call["headers"]["Authorization"] == "Bearer " + "sk-" + "a" * 40
    assert "authorization" not in json.dumps(report).lower()


def test_live_send_is_forbidden_without_execute_flag(
    runbook: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _credentials(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENCY_LIVE_PROBE_CHAT_ID", "12345")

    report, _ = runbook.run(
        environ=os.environ,
        transport=FakeTransport(),
        sender=ForbiddenSender(),
        execute=False,
    )

    assert report["send"]["skipped"] is True
    with pytest.raises(PermissionError, match="--execute"):
        runbook.send_live_message(
            "123456:test-bot-token", "12345", "probe", execute=False, post=ForbiddenSender()
        )


def test_send_failure_never_leaks_bot_token(
    runbook: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _credentials(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENCY_LIVE_PROBE_CHAT_ID", "12345")

    def failing_post(*args: Any) -> None:
        raise RuntimeError("POST https://api.telegram.org/botSECRET-TOKEN/sendMessage failed")

    report, exit_code = runbook.run(
        environ=os.environ, transport=FakeTransport(), sender=failing_post, execute=True
    )

    assert exit_code == 1
    assert report["send"]["ok"] is False
    assert "SECRET-TOKEN" not in json.dumps(report)


def test_http_transport_returns_rejection_status_instead_of_raising(
    runbook: ModuleType,
) -> None:
    class Rejecting(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"detail":"denied"}'
            self.send_response(401)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Rejecting)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = runbook._http_transport(
            "GET", f"http://127.0.0.1:{server.server_address[1]}/v1/tasks", {}, 5.0
        )
        assert status == 401
        assert json.loads(body)["detail"] == "denied"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_invalid_pinned_genesis_is_reported_not_fabricated(
    runbook: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _credentials(monkeypatch, tmp_path)
    (tmp_path / "genesis.json").write_text('{"chain_id":"broken"}', encoding="utf-8")
    transport = FakeTransport()

    report, exit_code = runbook.run(
        environ=os.environ, transport=transport, sender=ForbiddenSender(), execute=False
    )

    assert exit_code != 0
    assert report["status"] == "BLOCKED"
    assert "AGENCY_GENESIS_PATH" in report["reason"]
    assert transport.calls == []

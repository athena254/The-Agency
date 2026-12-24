"""Tests for ECC wave 2 runtime specs and durable apprentice promotion."""

from __future__ import annotations

import importlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.promotion_ledger import (
    MAX_PROMOTIONS,
    PromotionError,
    PromotionLedger,
)
from agency.forge.runtime_specs import (
    NODE_SPEC,
    PYTHON_SPEC,
    RuntimeSpec,
    spec_for,
)
from agency.forge.runtime_verify import verify_runtime

# --- runtime specs ---------------------------------------------------------


def test_node_spec_has_real_command_and_loopback_endpoints() -> None:
    spec = spec_for("node")
    assert isinstance(spec, RuntimeSpec)
    assert spec == NODE_SPEC
    assert spec.verify_command == ("npm", "run", "start")
    assert spec.endpoints
    assert all(url.startswith("http://127.0.0.1:") for url in spec.endpoints)


def test_python_spec_has_real_command_and_loopback_endpoints() -> None:
    spec = spec_for("python")
    assert spec == PYTHON_SPEC
    assert spec.verify_command[0] == "python"
    assert spec.endpoints
    assert all(url.startswith("http://127.0.0.1:") for url in spec.endpoints)


def test_product_type_is_normalized() -> None:
    assert spec_for("  NODE  ") == NODE_SPEC
    assert spec_for("Python") == PYTHON_SPEC


def test_unknown_product_type_fails_closed() -> None:
    spec = spec_for("cobol")
    assert spec.verify_command == ()
    assert spec.endpoints == ()
    assert "unsupported_product_type" in spec.caveats


def test_import_does_no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    module = importlib.import_module("agency.forge.runtime_specs")

    def boom(*args: object, **kwargs: object) -> object:
        raise AssertionError("network call at import time")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    importlib.reload(module)
    assert module.spec_for("node").verify_command == NODE_SPEC.verify_command


def test_runtime_spec_is_immutable() -> None:
    with pytest.raises(ValidationError):
        NODE_SPEC.verify_command = ("changed",)


# --- promotion ledger ------------------------------------------------------


def _ledger(path: Path, *, max_records: int = MAX_PROMOTIONS) -> PromotionLedger:
    return PromotionLedger(path, max_records=max_records)


def test_record_then_is_promoted(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "ledger.jsonl")
    record = ledger.record_promotion("Apprentice-1", approver="alice")
    assert record.apprentice == "apprentice-1"
    assert record.approver == "alice"
    assert record.at
    assert ledger.is_promoted("apprentice-1") is True
    assert ledger.is_promoted("APPRENTICE-1") is True


def test_unknown_apprentice_is_not_promoted(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "ledger.jsonl")
    assert ledger.is_promoted("nobody") is False


@pytest.mark.parametrize(
    "approver",
    [
        "agent",
        "forge",
        "auto",
        "automatic",
        "auto-promotion",
        "system",
        "cli",
        "bot",
        "none",
        "self",
        "   ",
    ],
)
def test_generic_approver_refused(tmp_path: Path, approver: str) -> None:
    ledger = _ledger(tmp_path / "ledger.jsonl")
    with pytest.raises(PromotionError):
        ledger.record_promotion("apprentice", approver=approver)
    assert ledger.is_promoted("apprentice") is False


def test_self_approval_refused(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "ledger.jsonl")
    with pytest.raises(PromotionError):
        ledger.record_promotion("apprentice", approver="apprentice")


def test_blank_apprentice_refused(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "ledger.jsonl")
    with pytest.raises(PromotionError):
        ledger.record_promotion("   ", approver="alice")


def test_duplicate_promotion_refused(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = _ledger(path)
    ledger.record_promotion("apprentice", approver="alice")
    before = path.read_text(encoding="utf-8")
    with pytest.raises(PromotionError):
        ledger.record_promotion("apprentice", approver="bob")
    assert path.read_text(encoding="utf-8") == before


def test_ledger_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "ledger.jsonl"
    _ledger(path).record_promotion("apprentice", approver="alice")
    assert _ledger(path).is_promoted("apprentice") is True


def test_ledger_is_bounded_and_append_only(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = _ledger(path, max_records=2)
    ledger.record_promotion("one", approver="alice")
    ledger.record_promotion("two", approver="alice")
    before = path.read_text(encoding="utf-8")
    with pytest.raises(PromotionError):
        ledger.record_promotion("three", approver="alice")
    assert len(before.strip().splitlines()) == 2
    assert path.read_text(encoding="utf-8") == before
    assert ledger.is_promoted("three") is False


def test_note_is_bounded(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "ledger.jsonl")
    record = ledger.record_promotion("apprentice", approver="alice", note="x" * 5000)
    assert len(record.note) <= 1000


def test_corrupt_line_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    assert _ledger(path).is_promoted("apprentice") is False


# --- runtime verification (C05) -------------------------------------------

_SERVER = """
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""


def _ephemeral_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _server_fixture(tmp_path: Path) -> Path:
    server = tmp_path / "server.py"
    server.write_text(_SERVER, encoding="utf-8")
    return server


def _endpoint_closed(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=1)
    except (urllib.error.URLError, OSError):
        return True
    return False


def test_local_fixture_on_ephemeral_port_passes(tmp_path: Path) -> None:
    server = _server_fixture(tmp_path)
    report = None
    endpoint = ""
    # Bounded retry: the port is allocated test-side, so a rare race with
    # another listener is retried rather than hardcoded away.
    for _ in range(3):
        port = _ephemeral_port()
        endpoint = f"http://127.0.0.1:{port}/health"
        report = verify_runtime(
            tmp_path,
            [sys.executable, str(server), str(port)],
            [endpoint],
            timeout_s=10,
            expected_body='"status": "ok"',
        )
        if report.gate == "PASS":
            break
    assert report is not None
    assert report.gate == "PASS", report.note
    assert report.statuses == ((endpoint, 200),)
    assert report.body_checks == ((endpoint, "matched"),)
    # Child cleanup after success: nothing listens on the port any more.
    assert _endpoint_closed(endpoint)


def test_wrong_body_with_http_200_fails(tmp_path: Path) -> None:
    server = _server_fixture(tmp_path)
    port = _ephemeral_port()
    endpoint = f"http://127.0.0.1:{port}/health"

    report = verify_runtime(
        tmp_path,
        [sys.executable, str(server), str(port)],
        [endpoint],
        timeout_s=5,
        expected_body="definitely not in the body",
    )

    assert report.statuses == ((endpoint, 200),)  # the HTTP layer said OK...
    assert report.body_checks == ((endpoint, "mismatch"),)
    assert report.gate == "FAIL"  # ...but the body is not meaningful
    assert _endpoint_closed(endpoint)


def test_startup_failure_returns_a_fail_report(tmp_path: Path) -> None:
    report = verify_runtime(
        tmp_path,
        [str(tmp_path / "no-such-tool")],
        ["http://127.0.0.1:1/health"],
        timeout_s=1,
    )

    assert report.gate == "FAIL"
    assert "start" in report.note


def test_deadline_expiry_fails_and_terminates_child(tmp_path: Path) -> None:
    child = tmp_path / "child.py"
    child.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "beat = Path(sys.argv[1])\n"
        "i = 0\n"
        "while True:\n"
        "    beat.write_text(str(i))\n"
        "    i += 1\n"
        "    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    beat = tmp_path / "beat.txt"
    port = _ephemeral_port()

    started = time.monotonic()
    report = verify_runtime(
        tmp_path,
        [sys.executable, str(child), str(beat)],
        [f"http://127.0.0.1:{port}/never"],
        timeout_s=1,
    )
    elapsed = time.monotonic() - started

    assert report.gate == "FAIL"
    assert report.note
    assert elapsed < 30
    assert beat.is_file(), "the child never ran"
    last = beat.read_text()
    time.sleep(0.6)
    assert beat.read_text() == last, "the child was not terminated"


def test_cleanup_waits_after_kill(tmp_path: Path) -> None:
    calls: list[object] = []

    class FakeProc:
        def terminate(self) -> None:
            calls.append("terminate")

        def wait(self, timeout: int | None = None) -> int:
            calls.append(("wait", timeout))
            if len([c for c in calls if isinstance(c, tuple)]) == 1:
                raise subprocess.TimeoutExpired("cmd", timeout)
            return 0

        def kill(self) -> None:
            calls.append("kill")

    def _never(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError("not listening")

    report = verify_runtime(
        tmp_path,
        ["fake-command"],
        ["http://127.0.0.1:1/health"],
        timeout_s=1,
        popen=lambda *_a, **_k: FakeProc(),
        urlopen=_never,
        sleep=lambda _s: None,
    )

    assert report.gate == "FAIL"
    assert calls == ["terminate", ("wait", 5), "kill", ("wait", 5)]

"""Operability for the private pilot (production-readiness §3 bullets 1+3).

Covers the read-only health snapshot (``agency.ops.status``), its exit-code
semantics and alert webhook, and the supervised startup helper
(``agency.ops.supervisor``) with bounded restarts, log rotation and the
stop-marker pause control. Real SQLite stores are built on tmp paths;
services and webhooks are local HTTP stubs; nothing touches the network.
"""

from __future__ import annotations

import csv
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Self

from agency.admission.store import OwnerPilotStore
from agency.butler.threads import ThreadStore
from agency.gateway.contract import GatewayStore
from agency.ops.status import Options, alert_payload, collect_snapshot, send_alert
from agency.ops.status import main as status_main
from agency.ops.supervisor import (
    STOP_MARKER,
    RotatingLog,
    ServiceSpec,
    Supervisor,
    load_spec,
    request_stop,
)
from agency.telegram.budget_store import BetaBudgetStore

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "ops_status.py"

# Fixed reference instant: every check takes an injected ``now`` so the
# tests never depend on the wall clock.
NOW = 1_800_000_000.0

TOKEN_MARKER = "MARKER-TOKEN-DO-NOT-PRINT-abcdefghijklmnopqrstuvwxyz0123456789"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# --------------------------------------------------------------------------- #
# Local HTTP stub (services, capabilities endpoint, alert webhook)
# --------------------------------------------------------------------------- #


class StubServer:
    """Tiny HTTP stub that records requests and serves canned responses."""

    def __init__(self, routes: dict[str, tuple[int, bytes]] | None = None) -> None:
        self.routes = routes or {}
        self.requests: list[tuple[str, str, bytes, dict[str, str]]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append((self.command, self.path, body, dict(self.headers)))
                code, payload = outer.routes.get(self.path, (200, b'{"ok": true}'))
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, format: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def url(self, path: str) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}{path}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --------------------------------------------------------------------------- #
# Real SQLite stores on tmp paths
# --------------------------------------------------------------------------- #


def _make_thread_db(path: Path) -> None:
    store = ThreadStore(str(path))
    try:
        workspace = store.create_workspace("alice", "Project")
        thread = store.create_thread("alice", workspace.id, "Ops")
        store.append_message("alice", thread.id, "user", "hello")
        store.append_message("alice", thread.id, "assistant", "reply")
    finally:
        store.close()


async def _make_pilot_db(path: Path) -> None:
    _make_thread_db(path)
    owner = OwnerPilotStore(str(path))
    await owner.initialize()
    await owner.close()


async def _make_quota_db(path: Path) -> None:
    store = BetaBudgetStore(str(path), clock=lambda: NOW)
    await store.initialize()
    await store.close()


def _insert_requests(
    quota_db: Path, count: int, *, created_at: float, state: str = "COMPLETED"
) -> None:
    with closing(sqlite3.connect(str(quota_db))) as conn:
        for index in range(count):
            conn.execute(
                "INSERT INTO requests(bot_id, update_id, user_id, created_at, state)"
                " VALUES (?,?,?,?,?)",
                ("bot", index, 1, created_at, state),
            )
        conn.commit()


def _insert_pilot_request(pilot_db: Path, *, state: str, created_at: float) -> None:
    with closing(sqlite3.connect(str(pilot_db))) as conn:
        conn.execute(
            "INSERT INTO pilot_requests(owner_id, request_id, operation, input_digest,"
            " input_json, state, phase, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "owner",
                f"req-{state}-{int(created_at)}",
                "turn",
                "digest",
                "{}",
                state,
                "test",
                created_at,
                created_at,
            ),
        )
        conn.commit()


def _write_manifest(backup_dir: Path, created_at: float) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / "manifest.json").write_text(
        json.dumps({"format_version": 1, "created_at": _iso(created_at), "files": []}),
        encoding="utf-8",
    )


# --------------------------------------------------------------------------- #
# Status snapshot
# --------------------------------------------------------------------------- #


def _options(stub: StubServer, data_dir: Path | None = None, **overrides: object) -> Options:
    base = Options(
        api_url=stub.url("/v1/health"),
        butler_url=stub.url("/v1/health"),
        pilot_url=stub.url("/healthz"),
        data_dir=data_dir,
        min_free_gb=0.001,
        timeout_s=2.0,
    )
    return replace(base, **overrides)


async def test_healthy_snapshot_exits_zero(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    backup = tmp_path / "backup"
    _write_manifest(backup, NOW - 3600)

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data, backup_dir=backup), now=NOW)

    assert snapshot.exit_code == 0, snapshot.as_dict()
    assert snapshot.status == "healthy"
    checks = {check.name: check for check in snapshot.checks}
    assert checks["service.api"].status == "ok"
    assert checks["service.butler"].status == "ok"
    assert checks["service.pilot"].status == "ok"
    assert checks["quota"].status == "ok"
    assert checks["quota"].data["limits_source"] == "defaults"
    assert checks["quota"].data["requests_1h"] == 0
    assert checks["stuck"].status == "ok"
    assert checks["threads"].data == {"threads": 1, "messages": 2, "workspaces": 1}
    assert checks["disk"].status == "ok"
    assert checks["backup"].status == "ok"


def test_missing_service_is_critical() -> None:
    port = _free_port()
    options = Options(
        api_url=f"http://127.0.0.1:{port}/v1/health",
        butler_url=f"http://127.0.0.1:{port}/v1/health",
        pilot_url=f"http://127.0.0.1:{port}/healthz",
        timeout_s=0.5,
        min_free_gb=0.001,
    )
    snapshot = collect_snapshot(options, now=NOW)
    assert snapshot.exit_code == 2
    assert snapshot.status == "critical"
    api = next(check for check in snapshot.checks if check.name == "service.api")
    assert api.status == "critical"
    # Unconfigured checks are skipped, never failures.
    skipped = {check.name for check in snapshot.checks if check.status == "skipped"}
    assert {"quota", "stuck", "threads", "backup", "log"} <= skipped


async def test_exhausted_hourly_quota_is_critical(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _insert_requests(data / "quota.db", 5, created_at=NOW - 60)

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    quota = next(check for check in snapshot.checks if check.name == "quota")
    assert quota.status == "critical"
    assert quota.data["requests_1h"] == 5
    assert snapshot.exit_code == 2


async def test_near_limit_quota_is_warning(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _insert_requests(data / "quota.db", 4, created_at=NOW - 60)

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    quota = next(check for check in snapshot.checks if check.name == "quota")
    assert quota.status == "warning"
    assert snapshot.exit_code == 1


async def test_daily_quota_exhaustion_is_critical(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    # Inside the 24h window but outside the 1h window: only the day cap trips.
    _insert_requests(data / "quota.db", 20, created_at=NOW - 7200)

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    quota = next(check for check in snapshot.checks if check.name == "quota")
    assert quota.data["requests_1h"] == 0
    assert quota.status == "critical"
    assert snapshot.exit_code == 2


async def test_stuck_running_job_is_critical(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _insert_pilot_request(data / "pilot.db", state="RUNNING", created_at=NOW - 3600)
    _insert_pilot_request(data / "pilot.db", state="ADMITTED", created_at=NOW - 120)

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    stuck = next(check for check in snapshot.checks if check.name == "stuck")
    assert stuck.status == "critical"
    assert stuck.data["running"] == 1
    assert stuck.data["admitted"] == 1
    assert stuck.data["stuck"] == 1
    assert snapshot.exit_code == 2


async def test_fresh_running_job_is_not_stuck(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _insert_pilot_request(data / "pilot.db", state="RUNNING", created_at=NOW - 60)

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    stuck = next(check for check in snapshot.checks if check.name == "stuck")
    assert stuck.status == "ok"
    assert stuck.data["stuck"] == 0


def test_overdue_backup_warns_then_goes_critical(tmp_path: Path) -> None:
    backup = tmp_path / "backup"
    _write_manifest(backup, NOW - 30 * 3600)
    with StubServer() as stub:
        warned = collect_snapshot(_options(stub, backup_dir=backup), now=NOW)
    assert warned.exit_code == 1
    assert next(c for c in warned.checks if c.name == "backup").status == "warning"

    _write_manifest(backup, NOW - 60 * 3600)
    with StubServer() as stub:
        critical = collect_snapshot(_options(stub, backup_dir=backup), now=NOW)
    assert critical.exit_code == 2
    assert next(c for c in critical.checks if c.name == "backup").status == "critical"


def test_missing_backup_manifest_is_critical(tmp_path: Path) -> None:
    backup = tmp_path / "backup"
    backup.mkdir()
    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, backup_dir=backup), now=NOW)
    assert snapshot.exit_code == 2
    assert next(c for c in snapshot.checks if c.name == "backup").status == "critical"


def test_stale_log_file_is_warning(tmp_path: Path) -> None:
    log = tmp_path / "stack.log"
    log.write_text("line\n", encoding="utf-8")
    os.utime(log, (NOW - 7200, NOW - 7200))
    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, log_file=log, max_log_age_minutes=60), now=NOW)
    check = next(c for c in snapshot.checks if c.name == "log")
    assert check.status == "warning"
    assert snapshot.exit_code == 1


async def test_capabilities_limits_used_when_token_file_given(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _insert_requests(data / "quota.db", 2, created_at=NOW - 60)
    token_file = tmp_path / "owner.token"
    token_file.write_text(TOKEN_MARKER + "\n", encoding="utf-8")
    limits = {
        "requests_per_hour": 2,
        "requests_per_day": 20,
        "model_calls_per_hour": 40,
        "model_calls_per_day": 160,
    }
    routes = {"/api/pilot/capabilities": (200, json.dumps({"limits": limits}).encode())}

    with StubServer(routes) as stub:
        snapshot = collect_snapshot(_options(stub, data, token_file=token_file), now=NOW)

    quota = next(check for check in snapshot.checks if check.name == "quota")
    assert quota.data["limits_source"] == "capabilities"
    assert quota.data["limits"]["requests_per_hour"] == 2
    # 2 requests in the hour is critical against the fetched cap of 2,
    # whereas the documented default of 5 would only warn at 4.
    assert quota.status == "critical"
    # The bearer token went in the header, never into the snapshot output.
    auth = [r[3].get("Authorization") for r in stub.requests if r[1] == "/api/pilot/capabilities"]
    assert auth == [f"Bearer {TOKEN_MARKER}"]
    assert TOKEN_MARKER not in json.dumps(snapshot.as_dict())


def test_alert_webhook_posts_exact_summary(tmp_path: Path) -> None:
    backup = tmp_path / "backup"
    backup.mkdir()
    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, backup_dir=backup), now=NOW)
        assert snapshot.exit_code == 2
        assert send_alert(stub.url("/hook"), snapshot, timeout=2.0) is True

    posts = [request for request in stub.requests if request[0] == "POST"]
    assert len(posts) == 1
    _, path, body, headers = posts[0]
    assert path == "/hook"
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {
        "status": "critical",
        "exit_code": 2,
        "generated_at": _iso(NOW),
        "checks": [
            {
                "name": "backup",
                "status": "critical",
                "detail": "no manifest.json under backup dir",
            }
        ],
    }
    assert alert_payload(snapshot)["checks"][0]["name"] == "backup"


def test_main_posts_webhook_only_when_unhealthy(tmp_path: Path, capsys) -> None:
    backup = tmp_path / "backup"
    backup.mkdir()
    with StubServer() as stub:
        argv = [
            "--api-url",
            stub.url("/v1/health"),
            "--butler-url",
            stub.url("/v1/health"),
            "--pilot-url",
            stub.url("/healthz"),
            "--backup-dir",
            str(backup),
            "--min-free-gb",
            "0.001",
            "--alert-webhook",
            stub.url("/hook"),
            "--json",
        ]
        code = status_main(argv)
        out = capsys.readouterr().out
    assert code == 2
    payload = json.loads(out)
    assert payload["status"] == "critical"
    assert payload["exit_code"] == 2
    posts = [request for request in stub.requests if request[0] == "POST"]
    assert len(posts) == 1
    posted = json.loads(posts[0][2])
    assert [check["name"] for check in posted["checks"]] == ["backup"]


def test_main_never_prints_token(tmp_path: Path, capsys) -> None:
    token_file = tmp_path / "owner.token"
    token_file.write_text(TOKEN_MARKER, encoding="utf-8")
    port = _free_port()
    argv = [
        "--api-url",
        f"http://127.0.0.1:{port}/v1/health",
        "--butler-url",
        f"http://127.0.0.1:{port}/v1/health",
        "--pilot-url",
        f"http://127.0.0.1:{port}/healthz",
        "--token-file",
        str(token_file),
        "--timeout",
        "0.5",
        "--json",
    ]
    code = status_main(argv)
    captured = capsys.readouterr()
    assert code == 2
    assert TOKEN_MARKER not in captured.out
    assert TOKEN_MARKER not in captured.err
    assert json.loads(captured.out)["status"] == "critical"


def test_script_wrapper_runs_without_pythonpath() -> None:
    port = _free_port()
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--api-url",
            f"http://127.0.0.1:{port}/v1/health",
            "--butler-url",
            f"http://127.0.0.1:{port}/v1/health",
            "--pilot-url",
            f"http://127.0.0.1:{port}/healthz",
            "--timeout",
            "0.5",
            "--json",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert json.loads(result.stdout)["status"] == "critical"


# --------------------------------------------------------------------------- #
# Supervisor: log rotation
# --------------------------------------------------------------------------- #


def test_rotating_log_rotates_by_size_and_prunes(tmp_path: Path) -> None:
    clock = [1000.0]
    log = RotatingLog(tmp_path / "svc.log", max_bytes=10, max_files=2, clock=lambda: clock[0])
    try:
        log.write(b"0123456789")  # exactly 10 bytes: fits
        for payload in (b"ABCDEFGHIJ", b"abcdefghij", b"KLMNOPQRST"):
            clock[0] += 10.0
            log.write(payload)
    finally:
        log.close()

    assert (tmp_path / "svc.log").read_bytes() == b"KLMNOPQRST"
    rotated = sorted(path.name for path in tmp_path.glob("svc.*.log"))
    assert len(rotated) == 2  # max_files pruned the oldest two of four rotations


def test_rotating_log_rotates_on_new_day(tmp_path: Path) -> None:
    clock = [1000.0]
    log = RotatingLog(tmp_path / "svc.log", max_bytes=10_000, max_files=5, clock=lambda: clock[0])
    try:
        log.write(b"before")
        clock[0] += 3 * 86400  # cross at least one local date boundary
        log.write(b"after")
    finally:
        log.close()

    assert (tmp_path / "svc.log").read_bytes() == b"after"
    rotated = list(tmp_path.glob("svc.*.log"))
    assert len(rotated) == 1
    assert rotated[0].read_bytes() == b"before"


# --------------------------------------------------------------------------- #
# Supervisor: spec loading, bounded restarts, stop marker
# --------------------------------------------------------------------------- #


def test_load_spec_roundtrip_and_rejects_bad_specs(tmp_path: Path) -> None:
    spec_path = tmp_path / "services.json"
    spec_path.write_text(
        json.dumps(
            [
                {"name": "api", "command": ["python", "-m", "uvicorn", "app:app"]},
                {"name": "pilot", "command": ["python", "-m", "agency.prototype.pilot_launcher"]},
            ]
        ),
        encoding="utf-8",
    )
    specs = load_spec(spec_path)
    assert [spec.name for spec in specs] == ["api", "pilot"]
    assert specs[0].command == ("python", "-m", "uvicorn", "app:app")

    for bad in (
        "not json",
        json.dumps([]),
        json.dumps([{"name": "api", "command": []}]),
        json.dumps([{"name": "a", "command": ["x"]}, {"name": "a", "command": ["y"]}]),
        json.dumps([{"name": "../escape", "command": ["x"]}]),
        json.dumps([{"name": "api", "command": "python -m x"}]),
    ):
        spec_path.write_text(bad, encoding="utf-8")
        try:
            load_spec(spec_path)
        except ValueError:
            continue
        raise AssertionError(f"spec accepted: {bad}")


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        for row in csv.reader(result.stdout.splitlines()):
            if len(row) > 1 and row[1] == str(pid):
                return True
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _wait_pid_gone(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_supervisor_restarts_are_bounded(tmp_path: Path) -> None:
    crash = ServiceSpec(name="crash", command=(sys.executable, "-c", "import sys; sys.exit(3)"))
    sup = Supervisor(
        [crash],
        log_dir=tmp_path / "logs",
        state_dir=tmp_path / "state",
        max_restarts=2,
        backoff_base_s=0.01,
        backoff_max_s=0.02,
        poll_s=0.02,
    )
    assert sup.run() == 1
    state = json.loads((tmp_path / "state" / "supervisor-state.json").read_text())
    assert state["services"]["crash"] == {
        "failed": True,
        "last_exit": 3,
        "restarts": 2,
        "starts": 3,
    }
    assert not (tmp_path / "state" / "supervisor.pid").exists()


def test_supervisor_stop_marker_terminates_child(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    script = (
        "import os, sys, time\n"
        "handle = open(sys.argv[1], 'w')\n"
        "handle.write(str(os.getpid()))\n"
        "handle.close()\n"
        "time.sleep(60)\n"
    )
    sleeper = ServiceSpec(name="sleeper", command=(sys.executable, "-c", script, str(pid_file)))
    sup = Supervisor(
        [sleeper],
        log_dir=tmp_path / "logs",
        state_dir=tmp_path / "state",
        poll_s=0.02,
        stop_grace_s=5.0,
        backoff_base_s=0.01,
    )
    results: list[int] = []
    thread = threading.Thread(target=lambda: results.append(sup.run()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert pid_file.exists(), "child never started"
    marker = request_stop(tmp_path / "state")
    assert marker.name == STOP_MARKER
    thread.join(timeout=15)
    assert not thread.is_alive()
    assert results == [0]
    assert not marker.exists()  # cleared on clean exit
    assert _wait_pid_gone(int(pid_file.read_text()))


def test_request_stop_creates_marker_idempotently(tmp_path: Path) -> None:
    state = tmp_path / "state"
    first = request_stop(state)
    second = request_stop(state)
    assert first == second == state / STOP_MARKER
    assert first.exists()


# --------------------------------------------------------------------------- #
# Settlement summary (read-only operator view over the real stores)
# --------------------------------------------------------------------------- #


def _make_gateway_db(path: Path) -> None:
    store = GatewayStore(str(path))
    store.close()


def _insert_gateway_request(
    gateway_db: Path,
    *,
    request_id: str,
    state: str,
    created_at: float,
    task_id: str | None = None,
) -> None:
    stamp = _iso(created_at)
    with closing(sqlite3.connect(str(gateway_db))) as conn:
        conn.execute(
            "INSERT INTO gateway_requests(request_id, fingerprint, owner_id, platform,"
            " sender_id, conversation_id, thread_id, destination, state, task_id,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                request_id,
                "fp",
                "owner",
                "local",
                "owner",
                "conv",
                "thread",
                "dest",
                state,
                task_id,
                stamp,
                stamp,
            ),
        )
        conn.commit()


async def test_settlement_summary_reports_outstanding_uncertain_blocked_and_recent(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _insert_pilot_request(data / "pilot.db", state="RUNNING", created_at=NOW - 300)
    _insert_pilot_request(data / "pilot.db", state="ADMITTED", created_at=NOW - 60)
    _insert_pilot_request(data / "pilot.db", state="UNCERTAIN", created_at=NOW - 600)
    _insert_pilot_request(data / "pilot.db", state="COMPLETED", created_at=NOW - 900)
    _make_gateway_db(data / "butler_gateway.db")
    _insert_gateway_request(
        data / "butler_gateway.db", request_id="g-run", state="running", created_at=NOW - 120
    )
    _insert_gateway_request(
        data / "butler_gateway.db", request_id="g-blocked", state="blocked", created_at=NOW - 240
    )
    _insert_gateway_request(
        data / "butler_gateway.db",
        request_id="g-uncertain",
        state="uncertain",
        created_at=NOW - 360,
    )
    _insert_gateway_request(
        data / "butler_gateway.db",
        request_id="g-done",
        state="completed",
        created_at=NOW - 480,
        task_id="task-9",
    )

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    check = next(c for c in snapshot.checks if c.name == "settlement")
    assert check.status == "warning"
    pilot = check.data["stores"]["pilot"]
    assert pilot["available"] is True
    assert pilot["outstanding"] == {"ADMITTED": 1, "RUNNING": 1}
    assert pilot["outstanding_total"] == 2
    assert pilot["uncertain"] == 1
    assert pilot["blocked"] is None  # pilot_requests has no blocked state
    assert [row["state"] for row in pilot["recent_settlements"]] == ["UNCERTAIN", "COMPLETED"]
    assert pilot["oldest_outstanding_minutes"] == 5.0
    gateway = check.data["stores"]["gateway"]
    assert gateway["available"] is True
    assert gateway["outstanding"] == {"running": 1}
    assert gateway["uncertain"] == 1
    assert gateway["blocked"] == 1
    assert [row["request_id"] for row in gateway["recent_settlements"]] == [
        "g-uncertain",
        "g-done",
    ]
    assert gateway["recent_settlements"][1]["task_id"] == "task-9"
    assert "2 outstanding" in check.detail
    assert "1 blocked" in check.detail


def test_settlement_unavailable_store_is_reported_not_zeroed(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "pilot.db").write_text("not a database", encoding="utf-8")

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    check = next(c for c in snapshot.checks if c.name == "settlement")
    assert check.status == "critical"
    pilot = check.data["stores"]["pilot"]
    assert pilot["available"] is False
    assert "unreadable" in pilot["reason"]
    assert pilot["outstanding"] is None
    assert pilot["uncertain"] is None
    gateway = check.data["stores"]["gateway"]
    assert gateway["available"] is False
    assert "missing" in gateway["reason"]
    assert gateway["blocked"] is None
    assert "unavailable" in check.detail


async def test_settlement_empty_stores_are_honest_empty(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    await _make_pilot_db(data / "pilot.db")
    await _make_quota_db(data / "quota.db")
    _make_gateway_db(data / "butler_gateway.db")

    with StubServer() as stub:
        snapshot = collect_snapshot(_options(stub, data), now=NOW)

    check = next(c for c in snapshot.checks if c.name == "settlement")
    assert check.status == "ok"
    for store in ("pilot", "gateway"):
        source = check.data["stores"][store]
        assert source["available"] is True
        assert source["outstanding_total"] == 0
        assert source["uncertain"] == 0
        assert source["recent_settlements"] == []
    assert check.data["stores"]["gateway"]["blocked"] == 0
    assert "none outstanding" in check.detail
    assert "no recent settlements" in check.detail

"""Supervised multi-service runner for the private pilot stack.

Starts each service from a JSON spec, restarts an unexpectedly exited
service with exponential backoff up to a bounded number of attempts, merges
its stdout/stderr into a size- and date-rotated log file, and shuts every
child down when a stop marker appears (the pause control) or the process is
interrupted.

The PowerShell wrapper ``scripts/start_stack.ps1`` is glue only: this module
owns the logic so it can be unit-tested. Loopback enforcement stays in the
wrapper and in each service's own bind validation
(``agency.core.loopback``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

STOP_MARKER = "stop.requested"
PID_FILE = "supervisor.pid"
STATE_FILE = "supervisor-state.json"

DEFAULT_MAX_RESTARTS = 5
DEFAULT_BACKOFF_BASE_S = 1.0
DEFAULT_BACKOFF_MAX_S = 30.0
DEFAULT_POLL_S = 0.5
DEFAULT_STOP_GRACE_S = 10.0
DEFAULT_MAX_LOG_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_LOG_FILES = 7

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class SpecError(ValueError):
    """Invalid service spec JSON."""


@dataclass(frozen=True)
class ServiceSpec:
    """One supervised service: a stable name and its argv."""

    name: str
    command: tuple[str, ...]

    def __post_init__(self) -> None:
        if _NAME_RE.fullmatch(self.name) is None:
            raise SpecError(f"invalid service name: {self.name!r}")
        if not self.command or not all(isinstance(part, str) and part for part in self.command):
            raise SpecError(f"service {self.name!r} needs a non-empty string command")


def load_spec(path: Path) -> list[ServiceSpec]:
    """Load ``[{"name": ..., "command": [...]}]`` from a JSON file."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        raise SpecError("spec file unreadable") from None
    try:
        payload = json.loads(text)
    except ValueError:
        raise SpecError("spec is not valid JSON") from None
    if not isinstance(payload, list) or not payload:
        raise SpecError("spec must be a non-empty list of services")
    specs: list[ServiceSpec] = []
    seen: set[str] = set()
    for entry in payload:
        if not isinstance(entry, dict):
            raise SpecError("each service must be an object")
        name = entry.get("name")
        command = entry.get("command")
        if not isinstance(name, str):
            raise SpecError("service name must be a string")
        if name in seen:
            raise SpecError(f"duplicate service name: {name}")
        if not isinstance(command, list) or not all(
            isinstance(part, str) and part for part in command
        ):
            raise SpecError(f"service {name}: command must be a non-empty list of strings")
        specs.append(ServiceSpec(name=name, command=tuple(command)))
        seen.add(name)
    return specs


class RotatingLog:
    """Append-only byte log with size- and date-based rotation.

    One instance serves one service, written from that service's pump
    thread only, so no locking is needed. Rotation happens before a write
    that would exceed ``max_bytes`` or cross a UTC date boundary; rotated
    files are pruned to ``max_files`` (oldest first). A failed rename keeps
    appending to the current file rather than dropping output.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = DEFAULT_MAX_LOG_BYTES,
        max_files: int = DEFAULT_MAX_LOG_FILES,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if max_files < 0:
            raise ValueError("max_files must be nonnegative")
        self._path = path
        self._max_bytes = max_bytes
        self._max_files = max_files
        self._clock = clock
        self._handle: IO[bytes] | None = None
        self._size = 0
        self._day = self._today()

    def _today(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=UTC).strftime("%Y-%m-%d")

    def _open(self) -> IO[bytes]:
        if self._handle is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self._path.open("ab")
            self._size = self._path.stat().st_size
        return self._handle

    def write(self, data: bytes) -> None:
        if not data:
            return
        handle = self._open()
        today = self._today()
        if self._size > 0 and (self._size + len(data) > self._max_bytes or today != self._day):
            handle.close()
            self._handle = None
            self._rotate(today)
            handle = self._open()
        handle.write(data)
        handle.flush()
        self._size += len(data)

    def _rotate(self, today: str) -> None:
        self._day = today
        if not self._path.exists():
            return
        stamp = datetime.fromtimestamp(self._clock(), tz=UTC).strftime("%Y%m%d-%H%M%S")
        candidate = self._path.with_name(f"{self._path.stem}.{stamp}{self._path.suffix}")
        index = 1
        while candidate.exists():
            candidate = self._path.with_name(
                f"{self._path.stem}.{stamp}.{index}{self._path.suffix}"
            )
            index += 1
        try:
            self._path.replace(candidate)
        except OSError:
            return
        self._prune()

    def _prune(self) -> None:
        rotated = sorted(self._path.parent.glob(f"{self._path.stem}.*{self._path.suffix}"))
        excess = len(rotated) - self._max_files
        for stale in rotated[:excess] if excess > 0 else []:
            try:
                stale.unlink()
            except OSError:
                pass

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


@dataclass
class _Service:
    spec: ServiceSpec
    starts: int = 0
    failed: bool = False
    last_exit: int | None = None
    process: subprocess.Popen[bytes] | None = None
    pump: threading.Thread | None = None
    next_start_at: float | None = None


def _pump(stream: IO[bytes] | None, log: RotatingLog) -> None:
    """Copy a child's merged output into its rotating log until EOF."""
    if stream is None:
        return
    try:
        read1 = getattr(stream, "read1", None)
        while True:
            chunk = read1(4096) if read1 is not None else stream.read(4096)
            if not chunk:
                return
            log.write(chunk)
    finally:
        try:
            stream.close()
        except OSError:
            pass


class Supervisor:
    """Run services until a stop marker appears or every service gives up."""

    def __init__(
        self,
        specs: Sequence[ServiceSpec],
        *,
        log_dir: Path,
        state_dir: Path,
        max_restarts: int = DEFAULT_MAX_RESTARTS,
        backoff_base_s: float = DEFAULT_BACKOFF_BASE_S,
        backoff_max_s: float = DEFAULT_BACKOFF_MAX_S,
        poll_s: float = DEFAULT_POLL_S,
        stop_grace_s: float = DEFAULT_STOP_GRACE_S,
        max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
        max_log_files: int = DEFAULT_MAX_LOG_FILES,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not specs:
            raise ValueError("at least one service spec is required")
        names = [spec.name for spec in specs]
        if len(names) != len(set(names)):
            raise ValueError("duplicate service names")
        if max_restarts < 0:
            raise ValueError("max_restarts must be nonnegative")
        self._services = [_Service(spec=spec) for spec in specs]
        self._log_dir = log_dir
        self._state_dir = state_dir
        self._max_restarts = max_restarts
        self._backoff_base = backoff_base_s
        self._backoff_max = backoff_max_s
        self._poll = poll_s
        self._stop_grace = stop_grace_s
        self._max_log_bytes = max_log_bytes
        self._max_log_files = max_log_files
        self._clock = clock
        self._sleep = sleep
        self._marker = state_dir / STOP_MARKER

    # -- public API --

    def run(self) -> int:
        """Supervise until stopped (0) or a service exhausts its restarts (1)."""
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._log_dir.mkdir(parents=True, exist_ok=True)
        pid_file = self._state_dir / PID_FILE
        if pid_file.exists():
            print(
                f"supervisor: pid file exists ({pid_file}); another stack may be running",
                file=sys.stderr,
            )
            return 2
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        self._marker.unlink(missing_ok=True)
        logs = {
            service.spec.name: RotatingLog(
                self._log_dir / f"{service.spec.name}.log",
                max_bytes=self._max_log_bytes,
                max_files=self._max_log_files,
            )
            for service in self._services
        }
        try:
            self._loop(logs)
        finally:
            self._shutdown(logs)
            self._write_state()
            pid_file.unlink(missing_ok=True)
            self._marker.unlink(missing_ok=True)
        return 1 if any(service.failed for service in self._services) else 0

    # -- supervision loop --

    def _loop(self, logs: Mapping[str, RotatingLog]) -> None:
        previous = None
        while not self._marker.exists():
            for service in self._services:
                self._reap(service)
                if (
                    service.process is None
                    and not service.failed
                    and (service.next_start_at is None or self._clock() >= service.next_start_at)
                ):
                    self._launch(service, logs[service.spec.name])
            current = [
                (s.starts, s.failed, s.last_exit, s.process is not None) for s in self._services
            ]
            if current != previous:
                try:
                    self._write_state()
                    previous = current
                except OSError as exc:
                    print(f"supervisor: state unavailable ({type(exc).__name__})", file=sys.stderr)
            if all(service.failed for service in self._services):
                return
            self._sleep(self._poll)

    def _launch(self, service: _Service, log: RotatingLog) -> None:
        env = dict(os.environ)
        env.setdefault("PYTHONUNBUFFERED", "1")
        # Windows pipes otherwise inherit the ANSI code page, including for tracebacks.
        env["PYTHONIOENCODING"] = "utf-8:backslashreplace"
        try:
            process = subprocess.Popen(
                service.spec.command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
            )
        except OSError as exc:
            service.failed = True
            print(
                f"{service.spec.name}: failed to start ({type(exc).__name__})",
                file=sys.stderr,
            )
            return
        service.starts += 1
        service.process = process
        pump = threading.Thread(
            target=_pump, args=(process.stdout, log), name=f"log-{service.spec.name}", daemon=True
        )
        service.pump = pump
        pump.start()
        print(
            f"{service.spec.name}: started (pid {process.pid}, attempt {service.starts})",
            file=sys.stderr,
        )

    def _reap(self, service: _Service) -> None:
        process = service.process
        if process is None:
            return
        code = process.poll()
        if code is None:
            return
        if service.pump is not None:
            service.pump.join(timeout=5.0)
            service.pump = None
        service.process = None
        service.last_exit = code
        restarts_done = service.starts - 1
        if restarts_done >= self._max_restarts:
            service.failed = True
            print(
                f"{service.spec.name}: gave up after {restarts_done} restart(s) (last exit {code})",
                file=sys.stderr,
            )
            return
        delay = min(self._backoff_max, self._backoff_base * (2.0**restarts_done))
        service.next_start_at = self._clock() + delay
        print(
            f"{service.spec.name}: exited {code}; restart {restarts_done + 1}"
            f"/{self._max_restarts} in {delay:.1f}s",
            file=sys.stderr,
        )

    def _shutdown(self, logs: Mapping[str, RotatingLog]) -> None:
        for service in self._services:
            if service.process is not None and service.process.poll() is None:
                service.process.terminate()
        deadline = self._clock() + self._stop_grace
        while self._clock() < deadline and any(
            service.process is not None and service.process.poll() is None
            for service in self._services
        ):
            self._sleep(0.05)
        for service in self._services:
            process = service.process
            if process is not None:
                if process.poll() is None:
                    process.kill()
                if service.pump is not None:
                    service.pump.join(timeout=5.0)
                    service.pump = None
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            service.process = None
        for log in logs.values():
            log.close()

    def _write_state(self) -> None:
        payload = {
            "services": {
                service.spec.name: {
                    "failed": service.failed,
                    "last_exit": service.last_exit,
                    "restarts": max(service.starts - 1, 0),
                    "starts": service.starts,
                }
                for service in self._services
            }
        }
        path = self._state_dir / STATE_FILE
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)


# --------------------------------------------------------------------------- #
# Pause control and CLI
# --------------------------------------------------------------------------- #


def request_stop(state_dir: Path) -> Path:
    """Create the stop marker the running supervisor polls (idempotent)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    marker = state_dir / STOP_MARKER
    marker.touch()
    return marker


def stop(
    state_dir: Path,
    *,
    wait_seconds: float = 0.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Request a clean pause; optionally wait for the supervisor to exit."""
    request_stop(state_dir)
    pid_file = state_dir / PID_FILE
    deadline = clock() + wait_seconds
    while pid_file.exists() and clock() < deadline:
        sleep(0.2)
    return 0 if not pid_file.exists() else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agency.ops.supervisor",
        description="Supervise the private pilot services (start, restart, pause).",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="supervise the services until stopped")
    run.add_argument("--spec", type=Path, required=True, help="services JSON spec")
    run.add_argument("--log-dir", type=Path, required=True)
    run.add_argument("--state-dir", type=Path, required=True)
    run.add_argument("--max-restarts", type=int, default=DEFAULT_MAX_RESTARTS)
    run.add_argument("--max-log-bytes", type=int, default=DEFAULT_MAX_LOG_BYTES)
    run.add_argument("--max-log-files", type=int, default=DEFAULT_MAX_LOG_FILES)
    pause = sub.add_parser("stop", help="request a clean pause/shutdown")
    pause.add_argument("--state-dir", type=Path, required=True)
    pause.add_argument("--wait-seconds", type=float, default=0.0)
    args = parser.parse_args(argv)
    if args.command == "stop":
        return stop(args.state_dir, wait_seconds=args.wait_seconds)
    try:
        specs = load_spec(args.spec)
    except SpecError as exc:
        print(f"supervisor: {exc}", file=sys.stderr)
        return 2
    return Supervisor(
        specs,
        log_dir=args.log_dir,
        state_dir=args.state_dir,
        max_restarts=args.max_restarts,
        max_log_bytes=args.max_log_bytes,
        max_log_files=args.max_log_files,
    ).run()


if __name__ == "__main__":
    raise SystemExit(main())

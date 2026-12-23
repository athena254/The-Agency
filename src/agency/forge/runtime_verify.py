"""Build a real runtime gate: start the product and poll its endpoints.

``agency.forge.runtime_specs`` is deliberately not imported here: this module
is the mechanism that runs an *injected* command, while the orchestrator
resolves per-product defaults (``external_agent``) and the ``forge verify``
CLI takes explicit values. Keeping policy out also keeps the fail-closed
contract: no command or endpoints means FAIL, never a silently started
default server.
"""

from __future__ import annotations

import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MAX_BODY_BYTES = 64 * 1024
MAX_EXPECTED_BODY_CHARS = 500
_STOP_TIMEOUT_S = 5


class RuntimeReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: str
    command: tuple[str, ...]
    endpoints: tuple[str, ...]
    statuses: tuple[tuple[str, int], ...] = ()
    #: Per-endpoint body check state when an expected body was supplied:
    #: ``matched`` or ``mismatch``. The body itself is never stored.
    body_checks: tuple[tuple[str, str], ...] = ()
    duration_s: float = Field(ge=0)
    note: str = ""


def _body_text(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)[:MAX_BODY_BYTES].decode("utf-8", errors="replace")
    return str(raw or "")[:MAX_BODY_BYTES]


def _stop(proc: Any) -> None:
    """Terminate the child, then kill and wait again if it does not stop."""
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=_STOP_TIMEOUT_S)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=_STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        pass


def verify_runtime(
    root: str | Path,
    command: list[str],
    endpoints: list[str],
    *,
    timeout_s: int = 30,
    expected_body: str = "",
    urlopen: Any = None,
    popen: Any = None,
    sleep: Any = None,
) -> RuntimeReport:
    """Start ``command``, poll each endpoint, then stop the process.

    ``expected_body`` is optional: when supplied, each responding endpoint's
    body is read (bounded) and must contain it, so an HTTP 200 with a wrong
    body is a FAIL. The body is never stored in the report.

    ``urlopen``, ``popen`` and ``sleep`` are injectable so callers and tests can
    substitute harmless fakes; production defaults are the real stdlib
    primitives. No credentials are read, logged or returned.
    """
    if not command or not endpoints:
        return RuntimeReport(
            gate="FAIL",
            command=tuple(command),
            endpoints=tuple(endpoints),
            statuses=(),
            duration_s=0.0,
            note="missing_command_or_endpoints",
        )
    opener = urlopen if urlopen is not None else urllib.request.urlopen
    spawn = popen if popen is not None else subprocess.Popen
    nap = sleep if sleep is not None else time.sleep
    expected = (expected_body or "").strip()[:MAX_EXPECTED_BODY_CHARS]
    try:
        proc = spawn(
            command,
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        # A command that cannot start is a bounded FAIL report, never a crash.
        return RuntimeReport(
            gate="FAIL",
            command=tuple(command),
            endpoints=tuple(endpoints),
            statuses=(),
            body_checks=(),
            duration_s=0.0,
            note=f"failed to start command: {type(exc).__name__}: {exc}"[:200],
        )
    deadline = time.monotonic() + max(1, timeout_s)
    statuses: list[tuple[str, int]] = []
    body_checks: list[tuple[str, str]] = []
    try:
        while time.monotonic() < deadline and len(statuses) < len(endpoints):
            for url in endpoints:
                if any(url == seen for seen, _ in statuses):
                    continue
                try:
                    with opener(url, timeout=2) as response:
                        code = int(response.status)
                        body = ""
                        if expected:
                            read = getattr(response, "read", None)
                            try:
                                body = _body_text(read(MAX_BODY_BYTES)) if callable(read) else ""
                            except Exception:  # noqa: BLE001 - unreadable body is a mismatch
                                body = ""
                except (urllib.error.URLError, OSError, ValueError):
                    continue
                statuses.append((url, code))
                if expected:
                    body_checks.append((url, "matched" if expected in body else "mismatch"))
            if len(statuses) < len(endpoints):
                nap(0.25)
    finally:
        _stop(proc)
    ok = (
        len(statuses) == len(endpoints)
        and all(200 <= code < 400 for _, code in statuses)
        and all(state == "matched" for _, state in body_checks)
    )
    return RuntimeReport(
        gate="PASS" if ok else "FAIL",
        command=tuple(command),
        endpoints=tuple(endpoints),
        statuses=tuple(statuses),
        body_checks=tuple(body_checks),
        duration_s=round(min(timeout_s, max(0, timeout_s - (deadline - time.monotonic()))), 3),
        note="runtime endpoints probed" if ok else "one or more endpoints did not respond",
    )

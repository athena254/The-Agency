"""Local readiness monitor. The supervisor owns restarts and log rotation."""

from __future__ import annotations

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from agency.core.loopback import require_loopback_bind_host
from agency.ops.status import check_disk, check_stuck, read_token


def sample(client: httpx.Client, urls: dict[str, str], data_dir: Path) -> dict[str, str]:
    checks: dict[str, str] = {}
    for name, url in urls.items():
        try:
            headers = {}
            if name == "admission":
                token = read_token(data_dir / "owner.token")
                if not token:
                    checks[name] = "token_unavailable"
                    continue
                headers["Authorization"] = "Bearer " + token
            response = client.get(url, headers=headers)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                checks[name] = "invalid_response"
            elif name == "admission":
                ready = all(body.get(key) is True for key in ("enabled", "ready", "provider_ready"))
                checks[name] = (
                    "ok" if ready and body.get("uncertainty_blocked") is False else "blocked"
                )
            elif name == "pilot":
                checks[name] = "ok" if body.get("ready") is True else "not_ready"
            else:
                checks[name] = "ok" if body.get("status") == "ok" else "unhealthy"
        except (httpx.HTTPError, ValueError) as exc:
            checks[name] = type(exc).__name__
    checks["stuck"] = check_stuck(
        data_dir / "pilot.db", threshold_minutes=5, now=time.time()
    ).status
    checks["disk"] = check_disk(data_dir, min_free_gb=1).status
    return checks


def write_snapshot(path: Path, snapshot: str) -> None:
    """Windows readers can briefly block replacement. Preserve the last good sample."""
    tmp = path.with_suffix(".tmp")
    for attempt in range(3):
        try:
            tmp.write_text(snapshot, encoding="utf-8")
            tmp.replace(path)
            return
        except OSError as exc:
            if isinstance(exc, PermissionError) and attempt < 2:
                time.sleep(0.1 * (attempt + 1))
                continue
            print(f"watchdog: snapshot unavailable ({type(exc).__name__})", flush=True)
            return


def main() -> None:
    host, api, butler, pilot, data_dir, state_dir = sys.argv[1:]
    host = require_loopback_bind_host(host.strip("[]"))
    if ":" in host:
        host = f"[{host}]"
    urls = {
        "api": f"http://{host}:{int(api)}/v1/health",
        "butler": f"http://{host}:{int(butler)}/v1/health",
        "pilot": f"http://{host}:{int(pilot)}/readyz",
        "admission": f"http://{host}:{int(pilot)}/api/pilot/capabilities",
    }
    path = Path(state_dir) / "watchdog.json"
    previous = None
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=4) as client:
        while True:
            checks = sample(client, urls, Path(data_dir))
            snapshot = json.dumps({"timestamp": datetime.now(UTC).isoformat(), "checks": checks})
            if checks != previous:
                print(snapshot, flush=True)
                previous = checks
            write_snapshot(path, snapshot)
            time.sleep(30)


if __name__ == "__main__":
    main()

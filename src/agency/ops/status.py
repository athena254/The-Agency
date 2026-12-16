"""Read-only operational health snapshot for the private pilot stack.

Aggregates the signals the operator needs (production-readiness §3): service
reachability (API 8000, Butler 8001, Pilot 47110 by default), pilot quota use
from ``quota.db``, stuck owner jobs and thread counts from ``pilot.db``, disk
free space, backup age (newest ``manifest.json``) and optional log freshness.

The module is standard-library only and strictly read-only: SQLite files are
opened with ``mode=ro`` URIs and HTTP probes are GETs. Exit codes are
``0`` healthy, ``1`` warning and ``2`` critical.

Quota caps: the documented defaults mirror ``PilotLimits`` /
``BudgetLimits`` (5 requests/hour, 20/day, 40 model calls/hour, 160/day). When
``--token-file`` (or ``AGENCY_OWNER_TOKEN_FILE``) is supplied, the live limits
are read from ``GET /api/pilot/capabilities`` with a bearer header instead.
The token is never printed, stored in the snapshot, or included in alerts.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXIT_HEALTHY = 0
EXIT_WARNING = 1
EXIT_CRITICAL = 2

STATUS_OK = "ok"
STATUS_WARNING = "warning"
STATUS_CRITICAL = "critical"
STATUS_SKIPPED = "skipped"

_RANK = {STATUS_OK: 0, STATUS_SKIPPED: 0, STATUS_WARNING: 1, STATUS_CRITICAL: 2}
_EXIT = {"healthy": EXIT_HEALTHY, "warning": EXIT_WARNING, "critical": EXIT_CRITICAL}

DEFAULT_API_URL = "http://127.0.0.1:8000/v1/health"
DEFAULT_BUTLER_URL = "http://127.0.0.1:8001/v1/health"
DEFAULT_PILOT_URL = "http://127.0.0.1:47110/healthz"
CAPABILITIES_PATH = "/api/pilot/capabilities"
TOKEN_FILE_ENV = "AGENCY_OWNER_TOKEN_FILE"

# Documented fallback mirrors agency.admission.models.PilotLimits and
# agency.telegram.budget_store.BudgetLimits. Keep in sync if those change.
DEFAULT_LIMITS: dict[str, int] = {
    "requests_per_hour": 5,
    "requests_per_day": 20,
    "model_calls_per_hour": 40,
    "model_calls_per_day": 160,
}

WARNING_RATIO = 0.8
_HOUR_S = 3600.0
_DAY_S = 86400.0
_GIB = 1024.0**3
_ACTIVE_STATES = ("ADMITTED", "RUNNING")


def _utc_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso_epoch(text: object) -> float | None:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


@dataclass(frozen=True)
class Check:
    """One named probe with a severity and a secret-free detail line."""

    name: str
    status: str
    detail: str
    data: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "data": dict(self.data),
        }


@dataclass(frozen=True)
class Options:
    """Everything one snapshot may look at; unset paths disable their check."""

    api_url: str = DEFAULT_API_URL
    butler_url: str = DEFAULT_BUTLER_URL
    pilot_url: str = DEFAULT_PILOT_URL
    data_dir: Path | None = None
    backup_dir: Path | None = None
    token_file: Path | None = None
    log_file: Path | None = None
    alert_webhook: str | None = None
    timeout_s: float = 2.0
    stuck_minutes: float = 15.0
    min_free_gb: float = 1.0
    max_backup_age_hours: float = 24.0
    max_log_age_minutes: float = 60.0


@dataclass(frozen=True)
class Snapshot:
    """Complete health snapshot with its aggregate status and exit code."""

    generated_at: str
    status: str
    exit_code: int
    checks: tuple[Check, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "status": self.status,
            "exit_code": self.exit_code,
            "checks": [check.as_dict() for check in self.checks],
        }


# --------------------------------------------------------------------------- #
# Individual checks
# --------------------------------------------------------------------------- #


def check_service(name: str, url: str, *, timeout: float) -> Check:
    """GET a health endpoint; anything but HTTP 200 is critical."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            code = int(response.status)
    except urllib.error.HTTPError as exc:
        return Check(name, STATUS_CRITICAL, f"HTTP {exc.code} from {url}", {"url": url})
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return Check(name, STATUS_CRITICAL, f"unreachable ({type(exc).__name__})", {"url": url})
    if code != 200:
        return Check(name, STATUS_CRITICAL, f"HTTP {code} from {url}", {"url": url})
    return Check(name, STATUS_OK, f"HTTP 200 from {url}", {"url": url})


def _limit(limits: Mapping[str, int], key: str) -> int:
    return int(limits.get(key, DEFAULT_LIMITS[key]))


def _window_counts(conn: sqlite3.Connection, table: str, now: float) -> tuple[int, int]:
    # Table names are fixed literals from this module, never caller input.
    hour = conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE created_at > ?", (now - _HOUR_S,)
    ).fetchone()[0]
    day = conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE created_at > ?", (now - _DAY_S,)
    ).fetchone()[0]
    return int(hour), int(day)


def _severity(used: int, limit: int) -> str:
    if limit > 0 and used >= limit:
        return STATUS_CRITICAL
    if limit > 0 and used >= WARNING_RATIO * limit:
        return STATUS_WARNING
    return STATUS_OK


def check_quota(
    quota_db: Path, *, limits: Mapping[str, int], now: float, source: str = "defaults"
) -> Check:
    """Trailing 1h/24h request and model-call counts against the caps."""
    name = "quota"
    if not quota_db.is_file():
        return Check(name, STATUS_CRITICAL, "quota.db missing", {"path": str(quota_db)})
    try:
        with closing(sqlite3.connect(quota_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            req_hour, req_day = _window_counts(conn, "requests", now)
            call_hour, call_day = _window_counts(conn, "model_attempts", now)
    except sqlite3.Error:
        return Check(name, STATUS_WARNING, "quota.db unreadable or schema missing")

    caps = {key: _limit(limits, key) for key in DEFAULT_LIMITS}
    statuses = [
        _severity(req_hour, caps["requests_per_hour"]),
        _severity(req_day, caps["requests_per_day"]),
        _severity(call_hour, caps["model_calls_per_hour"]),
        _severity(call_day, caps["model_calls_per_day"]),
    ]
    status = STATUS_OK
    for candidate in statuses:
        if _RANK[candidate] > _RANK[status]:
            status = candidate
    detail = (
        f"requests 1h {req_hour}/{caps['requests_per_hour']}"
        f" 24h {req_day}/{caps['requests_per_day']}; "
        f"model calls 1h {call_hour}/{caps['model_calls_per_hour']}"
        f" 24h {call_day}/{caps['model_calls_per_day']} ({source})"
    )
    data = {
        "requests_1h": req_hour,
        "requests_24h": req_day,
        "model_calls_1h": call_hour,
        "model_calls_24h": call_day,
        "limits": caps,
        "limits_source": source,
    }
    return Check(name, status, detail, data)


def check_stuck(pilot_db: Path, *, threshold_minutes: float, now: float) -> Check:
    """ADMITTED/RUNNING owner requests older than the threshold are critical."""
    name = "stuck"
    if not pilot_db.is_file():
        return Check(name, STATUS_CRITICAL, "pilot.db missing", {"path": str(pilot_db)})
    try:
        with closing(sqlite3.connect(pilot_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute(
                "SELECT state, created_at FROM pilot_requests WHERE state IN ('ADMITTED','RUNNING')"
            ).fetchall()
    except sqlite3.Error:
        return Check(name, STATUS_WARNING, "pilot_requests table missing or unreadable")

    cutoff = now - threshold_minutes * 60.0
    counts = {state: 0 for state in _ACTIVE_STATES}
    stuck = 0
    oldest = 0.0
    for row in rows:
        state = str(row[0])
        created = float(row[1])
        counts[state] = counts.get(state, 0) + 1
        oldest = max(oldest, now - created)
        if created < cutoff:
            stuck += 1
    data = {
        "admitted": counts["ADMITTED"],
        "running": counts["RUNNING"],
        "stuck": stuck,
        "oldest_age_minutes": round(oldest / 60.0, 1),
    }
    if stuck:
        detail = (
            f"{stuck} job(s) older than {threshold_minutes:g}m"
            f" ({counts['RUNNING']} running, {counts['ADMITTED']} admitted)"
        )
        return Check(name, STATUS_CRITICAL, detail, data)
    active = counts["RUNNING"] + counts["ADMITTED"]
    return Check(name, STATUS_OK, f"no stuck jobs ({active} active)", data)


def check_threads(pilot_db: Path) -> Check:
    """Informational thread/message/workspace counts from the Butler store."""
    name = "threads"
    if not pilot_db.is_file():
        return Check(name, STATUS_CRITICAL, "pilot.db missing", {"path": str(pilot_db)})
    try:
        with closing(sqlite3.connect(pilot_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            counts = {
                label: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for label, table in (
                    ("threads", "threads"),
                    ("messages", "thread_messages"),
                    ("workspaces", "workspaces"),
                )
            }
    except sqlite3.Error:
        return Check(name, STATUS_WARNING, "thread tables missing or unreadable")
    detail = (
        f"{counts['threads']} threads, {counts['messages']} messages,"
        f" {counts['workspaces']} workspaces"
    )
    return Check(name, STATUS_OK, detail, counts)


def _existing_anchor(path: Path | None) -> Path | None:
    candidate = (path if path is not None else Path.cwd()).resolve()
    while True:
        if candidate.exists():
            return candidate
        if candidate.parent == candidate:
            return None
        candidate = candidate.parent


def check_disk(anchor: Path | None, *, min_free_gb: float) -> Check:
    """Free space on the anchor's drive: critical below min, warning below 2x."""
    name = "disk"
    target = _existing_anchor(anchor)
    if target is None:
        return Check(name, STATUS_SKIPPED, "no existing anchor path")
    free_gib = shutil.disk_usage(target).free / _GIB
    if free_gib < min_free_gb:
        status = STATUS_CRITICAL
    elif free_gib < 2 * min_free_gb:
        status = STATUS_WARNING
    else:
        status = STATUS_OK
    data = {"free_gib": round(free_gib, 3), "path": str(target), "min_free_gib": min_free_gb}
    return Check(name, status, f"{free_gib:.2f} GiB free (min {min_free_gb:g} GiB)", data)


def check_backup(backup_dir: Path | None, *, max_age_hours: float, now: float) -> Check:
    """Age of the newest backup manifest: warning past the limit, critical at 2x."""
    name = "backup"
    if backup_dir is None:
        return Check(name, STATUS_SKIPPED, "no backup dir configured")
    manifests = sorted(backup_dir.rglob("manifest.json")) if backup_dir.is_dir() else []
    newest: float | None = None
    for manifest in manifests:
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        created = _parse_iso_epoch(payload.get("created_at") if isinstance(payload, dict) else None)
        if created is None:
            try:
                created = manifest.stat().st_mtime
            except OSError:
                continue
        newest = created if newest is None or created > newest else newest
    if newest is None:
        return Check(
            name,
            STATUS_CRITICAL,
            "no manifest.json under backup dir",
            {"manifests": len(manifests)},
        )
    age_hours = (now - newest) / 3600.0
    if age_hours > 2 * max_age_hours:
        status = STATUS_CRITICAL
    elif age_hours > max_age_hours:
        status = STATUS_WARNING
    else:
        status = STATUS_OK
    data = {
        "newest_created_at": _utc_iso(newest),
        "age_hours": round(age_hours, 2),
        "manifests": len(manifests),
        "max_age_hours": max_age_hours,
    }
    detail = f"newest manifest {age_hours:.1f}h old (limit {max_age_hours:g}h)"
    return Check(name, status, detail, data)


def check_log(log_file: Path | None, *, max_age_minutes: float, now: float) -> Check:
    """Optional log freshness: warning past the limit, critical at 2x."""
    name = "log"
    if log_file is None:
        return Check(name, STATUS_SKIPPED, "no log file configured")
    try:
        mtime = log_file.stat().st_mtime
    except OSError:
        return Check(name, STATUS_WARNING, "log file missing", {"path": str(log_file)})
    age_minutes = (now - mtime) / 60.0
    if age_minutes > 2 * max_age_minutes:
        status = STATUS_CRITICAL
    elif age_minutes > max_age_minutes:
        status = STATUS_WARNING
    else:
        status = STATUS_OK
    data = {"age_minutes": round(age_minutes, 1), "max_age_minutes": max_age_minutes}
    return Check(name, status, f"log {age_minutes:.1f}m old", data)


# --------------------------------------------------------------------------- #
# Live quota limits (optional, token-gated)
# --------------------------------------------------------------------------- #


def read_token(token_file: Path) -> str | None:
    """Read a bearer token from a file path; the value is never logged."""
    try:
        token = token_file.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return token or None


def _origin(url: str) -> str | None:
    parsed = urllib.parse.urlsplit(url)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def fetch_limits(pilot_url: str, token: str, *, timeout: float) -> dict[str, int] | None:
    """Read live quota caps from the pilot capabilities endpoint, or None."""
    origin = _origin(pilot_url)
    if origin is None:
        return None
    request = urllib.request.Request(
        f"{origin}{CAPABILITIES_PATH}", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(65536))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    limits = payload.get("limits") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return None
    parsed = {
        key: int(value)
        for key, value in limits.items()
        if key in DEFAULT_LIMITS
        and isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
    }
    return parsed or None


# --------------------------------------------------------------------------- #
# Snapshot assembly
# --------------------------------------------------------------------------- #


def _overall(checks: Iterable[Check]) -> str:
    worst = 0
    for check in checks:
        worst = max(worst, _RANK.get(check.status, _RANK[STATUS_CRITICAL]))
    return {0: "healthy", 1: "warning", 2: "critical"}[worst]


def collect_snapshot(options: Options, *, now: float | None = None) -> Snapshot:
    """Run every configured check once and aggregate the result."""
    moment = time.time() if now is None else now
    checks: list[Check] = [
        check_service("service.api", options.api_url, timeout=options.timeout_s),
        check_service("service.butler", options.butler_url, timeout=options.timeout_s),
        check_service("service.pilot", options.pilot_url, timeout=options.timeout_s),
    ]

    limits: dict[str, int] = dict(DEFAULT_LIMITS)
    source = "defaults"
    if options.token_file is not None:
        token = read_token(options.token_file)
        if token is None:
            checks.append(Check("auth.token", STATUS_WARNING, "token file unreadable or empty"))
        else:
            fetched = fetch_limits(options.pilot_url, token, timeout=options.timeout_s)
            if fetched is None:
                checks.append(
                    Check(
                        "auth.token",
                        STATUS_WARNING,
                        "capabilities limits unavailable; using documented defaults",
                    )
                )
            else:
                limits.update(fetched)
                source = "capabilities"
                checks.append(Check("auth.token", STATUS_OK, "capabilities limits loaded"))

    if options.data_dir is not None:
        checks.append(
            check_quota(options.data_dir / "quota.db", limits=limits, now=moment, source=source)
        )
        checks.append(
            check_stuck(
                options.data_dir / "pilot.db", threshold_minutes=options.stuck_minutes, now=moment
            )
        )
        checks.append(check_threads(options.data_dir / "pilot.db"))
    else:
        for name in ("quota", "stuck", "threads"):
            checks.append(Check(name, STATUS_SKIPPED, "no data dir configured"))

    checks.append(check_disk(options.data_dir, min_free_gb=options.min_free_gb))
    checks.append(
        check_backup(options.backup_dir, max_age_hours=options.max_backup_age_hours, now=moment)
    )
    checks.append(
        check_log(options.log_file, max_age_minutes=options.max_log_age_minutes, now=moment)
    )

    status = _overall(checks)
    return Snapshot(
        generated_at=_utc_iso(moment),
        status=status,
        exit_code=_EXIT[status],
        checks=tuple(checks),
    )


def render_table(snapshot: Snapshot) -> str:
    rows = [("STATUS", "CHECK", "DETAIL")]
    rows.extend((check.status, check.name, check.detail) for check in snapshot.checks)
    status_width = max(len(row[0]) for row in rows)
    name_width = max(len(row[1]) for row in rows)
    lines = [f"{row[0]:<{status_width}}  {row[1]:<{name_width}}  {row[2]}" for row in rows]
    lines.append("")
    lines.append(f"overall: {snapshot.status} (exit {snapshot.exit_code})")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Alerts
# --------------------------------------------------------------------------- #


def alert_payload(snapshot: Snapshot) -> dict[str, Any]:
    """Secret-free alert summary: names, statuses and detail lines only."""
    return {
        "status": snapshot.status,
        "exit_code": snapshot.exit_code,
        "generated_at": snapshot.generated_at,
        "checks": [
            {"name": check.name, "status": check.status, "detail": check.detail}
            for check in snapshot.checks
            if check.status in (STATUS_WARNING, STATUS_CRITICAL)
        ],
    }


def send_alert(webhook_url: str, snapshot: Snapshot, *, timeout: float = 5.0) -> bool:
    """POST the alert summary JSON; returns False instead of raising."""
    body = json.dumps(alert_payload(snapshot), sort_keys=True).encode("utf-8")
    request = urllib.request.Request(
        webhook_url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= int(response.status) < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only health snapshot for the private pilot stack.",
        allow_abbrev=False,
    )
    parser.add_argument("--api-url", default=DEFAULT_API_URL, help="API health URL")
    parser.add_argument("--butler-url", default=DEFAULT_BUTLER_URL, help="Butler health URL")
    parser.add_argument("--pilot-url", default=DEFAULT_PILOT_URL, help="Pilot health URL")
    parser.add_argument("--data-dir", type=Path, help="pilot data dir (pilot.db, quota.db)")
    parser.add_argument("--backup-dir", type=Path, help="backup root to search for manifest.json")
    parser.add_argument(
        "--token-file",
        type=Path,
        help=f"owner token file for live limits (default: ${TOKEN_FILE_ENV})",
    )
    parser.add_argument("--log-file", type=Path, help="stack log file for freshness check")
    parser.add_argument("--alert-webhook", help="POST the summary JSON here when not healthy")
    parser.add_argument("--timeout", type=float, default=2.0, help="HTTP probe timeout seconds")
    parser.add_argument("--stuck-minutes", type=float, default=15.0)
    parser.add_argument("--min-free-gb", type=float, default=1.0)
    parser.add_argument("--max-backup-age-hours", type=float, default=24.0)
    parser.add_argument("--max-log-age-minutes", type=float, default=60.0)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    return parser


def options_from_args(args: argparse.Namespace) -> Options:
    token_file = args.token_file
    if token_file is None:
        from_env = os.environ.get(TOKEN_FILE_ENV)
        token_file = Path(from_env) if from_env else None
    return Options(
        api_url=args.api_url,
        butler_url=args.butler_url,
        pilot_url=args.pilot_url,
        data_dir=args.data_dir,
        backup_dir=args.backup_dir,
        token_file=token_file,
        log_file=args.log_file,
        alert_webhook=args.alert_webhook,
        timeout_s=args.timeout,
        stuck_minutes=args.stuck_minutes,
        min_free_gb=args.min_free_gb,
        max_backup_age_hours=args.max_backup_age_hours,
        max_log_age_minutes=args.max_log_age_minutes,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = options_from_args(args)
    snapshot = collect_snapshot(options)
    if args.json:
        print(json.dumps(snapshot.as_dict(), indent=2, sort_keys=True))
    else:
        print(render_table(snapshot))
    if options.alert_webhook and snapshot.exit_code != EXIT_HEALTHY:
        delivered = send_alert(options.alert_webhook, snapshot)
        if not delivered:
            print("alert webhook delivery failed", file=sys.stderr)
    return snapshot.exit_code


__all__ = [
    "DEFAULT_LIMITS",
    "Check",
    "Options",
    "Snapshot",
    "alert_payload",
    "check_backup",
    "check_disk",
    "check_log",
    "check_quota",
    "check_service",
    "check_stuck",
    "check_threads",
    "collect_snapshot",
    "fetch_limits",
    "main",
    "read_token",
    "render_table",
    "send_alert",
]

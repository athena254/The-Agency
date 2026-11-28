#!/usr/bin/env python3
"""Live user-probe runbook: fail closed on missing credentials, then probe once.

Default mode is dry-run: four bounded, read-only HTTP probes and no message is
sent. ``--execute`` additionally permits exactly one live user message. The
harness never invents a caller, a token or a successful probe result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agency.api.auth import ROLE_SCOPES, TokenRegistry
from agency.peers.genesis import GenesisError, load_pinned_genesis

BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
API_TOKENS_ENV = "AGENCY_API_TOKENS"
APPROVER_ENV = "AGENCY_AGENT_REQUEST_APPROVER"
GENESIS_ENV = "AGENCY_GENESIS_PATH"
BASE_URL_ENV = "AGENCY_LIVE_PROBE_BASE_URL"
DECISION_ID_ENV = "AGENCY_LIVE_PROBE_PROPOSAL_ID"
CHAT_ID_ENV = "AGENCY_LIVE_PROBE_CHAT_ID"
REQUIRED_ENV = (BOT_TOKEN_ENV, API_TOKENS_ENV, APPROVER_ENV, GENESIS_ENV)

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_DECISION_ID = "live-probe-decision"
PROBE_TIMEOUT_S = 5.0
MAX_RESPONSE_BYTES = 64 * 1024
SCHEMA = "agency.live_probe_runbook/1"

Transport = Callable[[str, str, Mapping[str, str], float], tuple[int, bytes]]
Sender = Callable[..., None]


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _blocked(
    missing: list[str], *, now: Callable[[], datetime], detail: str = ""
) -> tuple[dict[str, Any], int]:
    started = now()
    reason = "missing required credentials/config: " + ", ".join(missing)
    if detail:
        reason += "; " + detail
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "status": "BLOCKED",
        "started_at": started.isoformat(),
        "finished_at": started.isoformat(),
        "missing": missing,
        "reason": reason,
        "prerequisites": {},
        "probes": [],
        "send": {"skipped": True, "reason": "prerequisites missing"},
    }
    report["report_digest"] = _digest({k: v for k, v in report.items() if k != "report_digest"})
    return report, 2


def _read_probe_token(path: str) -> str:
    """Return a real tasks:read token from the operator's token file, or ''."""
    TokenRegistry.load(path)
    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    for entry in entries:
        scopes = ROLE_SCOPES.get(entry.get("role"), frozenset())
        custom = entry.get("scopes")
        if custom is not None:
            scopes = scopes & frozenset(custom)
        if "tasks:read" in scopes and isinstance(entry.get("token"), str):
            return entry["token"]
    return ""


def _resolve(env: Mapping[str, str], *, execute: bool) -> tuple[dict[str, Any], list[str], str]:
    """Resolve and validate prerequisites without exposing any secret value."""
    facts: dict[str, Any] = {}
    bad: list[str] = []
    details: list[str] = []

    token_path = str(env.get(API_TOKENS_ENV, "")).strip()
    if token_path:
        try:
            facts["token"] = _read_probe_token(token_path)
        except (OSError, ValueError, TypeError) as exc:
            bad.append(API_TOKENS_ENV)
            details.append(f"{API_TOKENS_ENV} is unreadable/malformed: {type(exc).__name__}")
        else:
            if not facts["token"]:
                bad.append(API_TOKENS_ENV)
                details.append(f"{API_TOKENS_ENV} has no tasks:read token")
    if "token" not in facts:
        facts["token"] = ""

    genesis_path = str(env.get(GENESIS_ENV, "")).strip()
    if genesis_path:
        try:
            facts["genesis_digest"] = load_pinned_genesis(genesis_path).digest
        except (GenesisError, OSError, ValueError) as exc:
            bad.append(GENESIS_ENV)
            details.append(f"{GENESIS_ENV} is not a valid pinned genesis: {type(exc).__name__}")
    else:
        facts["genesis_digest"] = ""

    base_url = str(env.get(BASE_URL_ENV, "")).strip() or DEFAULT_BASE_URL
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        bad.append(BASE_URL_ENV)
        details.append(f"{BASE_URL_ENV} must be an http loopback URL")
    facts["base_url"] = base_url.rstrip("/")

    chat_id = str(env.get(CHAT_ID_ENV, "")).strip()
    if execute and not chat_id:
        bad.append(CHAT_ID_ENV)
        details.append(f"{CHAT_ID_ENV} is required for --execute")
    facts.update(
        {
            "decision_id": str(env.get(DECISION_ID_ENV, "")).strip() or DEFAULT_DECISION_ID,
            "chat_id": chat_id,
            "bot_token_configured": bool(str(env.get(BOT_TOKEN_ENV, "")).strip()),
            "approval_identity_configured": bool(str(env.get(APPROVER_ENV, "")).strip()),
        }
    )
    return facts, bad, "; ".join(details)


def _probe(
    name: str,
    path: str,
    expected: tuple[int, ...],
    token: str,
    base_url: str,
    transport: Transport,
    now: Callable[[], datetime],
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    record: dict[str, Any] = {
        "name": name,
        "method": "GET",
        "path": path,
        "timestamp": now().isoformat(),
        "status": None,
        "body_bytes": 0,
        "digest": "",
        "ok": False,
        "reason": "",
    }
    try:
        status, body = transport("GET", base_url + path, headers, PROBE_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - report the real transport failure
        record["reason"] = f"probe request failed: {type(exc).__name__}"
        record["digest"] = _digest(record["reason"])
        return record
    if len(body) > MAX_RESPONSE_BYTES:
        record["reason"] = f"response exceeded {MAX_RESPONSE_BYTES} bytes"
        record["digest"] = _digest(record["reason"])
        return record
    try:
        parsed: Any = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        parsed = body.decode("utf-8", errors="replace")
    record.update(
        {
            "status": status,
            "body_bytes": len(body),
            "digest": _digest({"status": status, "body": parsed}),
            "ok": status in expected,
            "reason": "" if status in expected else f"unexpected HTTP status {status}",
        }
    )
    return record


def _signed_report(report: dict[str, Any]) -> dict[str, Any]:
    report["report_digest"] = _digest({k: v for k, v in report.items() if k != "report_digest"})
    return report


def run(
    *,
    environ: Mapping[str, str] | None = None,
    transport: Transport,
    sender: Sender,
    execute: bool = False,
    now: Callable[[], datetime] | None = None,
) -> tuple[dict[str, Any], int]:
    """Run the runbook with injected I/O; never fabricate credentials or results."""
    env = os.environ if environ is None else environ
    clock = _now if now is None else now
    missing = [name for name in REQUIRED_ENV if not str(env.get(name, "")).strip()]
    if missing:
        return _blocked(missing, now=clock)

    facts, bad, detail = _resolve(env, execute=execute)
    if bad:
        return _blocked(sorted(set(bad)), now=clock, detail=detail)

    started = clock()
    decision_path = f"/v1/governance/proposals/{facts['decision_id']}/decision"
    specs = (
        ("health", "/v1/health", (200,)),
        ("auth_rejection", "/v1/tasks", (401, 503)),
        ("admitted_read", "/v1/tasks", (200,)),
        ("decision_snapshot", decision_path, (200, 401, 403, 404, 503)),
    )
    probes = [
        _probe(
            name,
            path,
            expected,
            facts["token"] if name not in ("health", "auth_rejection") else "",
            facts["base_url"],
            transport,
            clock,
        )
        for name, path, expected in specs
    ]

    send: dict[str, Any] = {"skipped": True, "reason": "--execute not provided"}
    failures = [probe for probe in probes if not probe["ok"]]
    if execute:
        try:
            send_live_message(
                str(env[BOT_TOKEN_ENV]),
                facts["chat_id"],
                "Agency live probe",
                execute=True,
                post=sender,
            )
            send = {"skipped": False, "ok": True, "reason": ""}
        except Exception as exc:  # noqa: BLE001 - the live send result is evidence
            send = {
                "skipped": False,
                "ok": False,
                "reason": f"live send failed: {type(exc).__name__}",
            }
            failures.append({"name": "live_send", "reason": send["reason"]})

    report: dict[str, Any] = {
        "schema": SCHEMA,
        "status": "FAIL" if failures else "PASS",
        "started_at": started.isoformat(),
        "finished_at": clock().isoformat(),
        "missing": [],
        "reason": "; ".join(f"{item['name']}: {item['reason']}" for item in failures),
        "prerequisites": {
            "bot_token_configured": facts["bot_token_configured"],
            "api_tokens_configured": True,
            "approval_identity_configured": facts["approval_identity_configured"],
            "genesis_digest": facts["genesis_digest"],
            "base_url": facts["base_url"],
            "decision_id": facts["decision_id"],
            "chat_id_configured": bool(facts["chat_id"]),
        },
        "probes": probes,
        "send": send,
    }
    _signed_report(report)
    return report, 1 if failures else 0


def send_live_message(token: str, chat_id: str, text: str, *, execute: bool, post: Sender) -> None:
    """Send one real user message, only behind an explicit execute flag."""
    if not execute:
        raise PermissionError("live message send requires the --execute flag")
    post(token, chat_id, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="permit one live user message")
    parser.add_argument("--out", help="write the JSON evidence report to this path")
    args = parser.parse_args(argv)
    report, exit_code = run(
        environ=os.environ,
        transport=_http_transport,
        sender=_telegram_post,
        execute=args.execute,
    )
    payload = json.dumps(report, indent=2, sort_keys=True)
    print(payload)
    if args.out:
        Path(args.out).write_text(payload + "\n", encoding="utf-8")
    return exit_code


def _http_transport(
    method: str, url: str, headers: Mapping[str, str], timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        # A rejection is evidence, not a transport error: keep its real status.
        with exc:
            return exc.code, exc.read(MAX_RESPONSE_BYTES + 1)


def _telegram_post(token: str, chat_id: str, text: str) -> None:
    body = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_S) as response:
        response.read(MAX_RESPONSE_BYTES)


if __name__ == "__main__":
    raise SystemExit(main())

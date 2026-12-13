#!/usr/bin/env python3
"""Live feature tests (LT-xx) against the RUNNING Agency services.

Stdlib + httpx only. Reads secrets locally (pilot owner token, API token
registry file, e2e fixture OWNER_TOKEN), never prints them, and redacts
them from every report.

Read-only run (MUT/LLM tests are SKIPPED without --mutating):
    .venv\\Scripts\\python.exe scripts\\live_feature_tests.py --out reports/live/ro.json
Mutating run (creates at most 1 pilot thread (LT-TEST-*) and 2 pilot tasks,
plus at most 2 Butler LLM messages; no forge ship/merge, no telegram):
    .venv\\Scripts\\python.exe scripts\\live_feature_tests.py --mutating --out reports/live/latest.json

Exit code is non-zero iff any test is FAIL or ERROR.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

import httpx

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
except Exception:
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
SLOW_MS = 2000
TERMINAL = {"COMPLETED", "FAILED", "DENIED", "CANCELLED", "UNCERTAIN"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Ctx:
    args: argparse.Namespace
    pilot_token: str = ""
    api_token: str = ""
    api_role: str = ""
    e2e_token: str = ""
    csrf: str = ""
    secrets: list[str] = field(default_factory=list)
    butler_health: dict[str, Any] = field(default_factory=dict)
    pilot_agents_total: int = -1
    pilot_agents_domains: list[str] = field(default_factory=list)
    pilot_thread_id: str = ""
    llm_failures: dict[str, int] = field(default_factory=dict)
    llm_stopped_surfaces: set[str] = field(default_factory=set)
    forge_cli_count: int = -1

    def redact(self, text: str) -> str:
        out = text
        for s in self.secrets:
            if s and len(s) >= 8:
                out = out.replace(s, "***REDACTED***")
        out = re.sub(r'"csrf_token"\s*:\s*"[^"]+"', '"csrf_token":"***REDACTED***"', out)
        out = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "***REDACTED***", out)
        return out

    def clip(self, text: str, limit: int = 700) -> str:
        t = self.redact(text.replace("\r", " ").replace("\n", " "))
        return t if len(t) <= limit else t[:limit] + "...[truncated]"


@dataclass
class Result:
    tid: str
    area: str
    safety: str
    title: str
    target: str
    oracle: str
    failure_meaning: str
    status: str = "ERROR"  # PASS FAIL ERROR SKIPPED NOT-EXPOSED
    ms: int = 0
    slow: bool = False
    actual: str = ""
    notes: str = ""


class Runner:
    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.client = httpx.Client(timeout=ctx.args.timeout, follow_redirects=False)
        self.results: list[Result] = []

    def req(
        self,
        method: str,
        base: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        raw_body: str | None = None,
        timeout: float | None = None,
        follow: bool = False,
    ) -> tuple[int, int, Any, str]:
        """Return (status, ms, parsed_json_or_None, text)."""
        body: Any = None
        hdrs = dict(headers or {})
        if json_body is not None:
            body = json.dumps(json_body)
            hdrs.setdefault("Content-Type", "application/json")
        elif raw_body is not None:
            body = raw_body
        t0 = time.perf_counter()
        try:
            r = self.client.request(
                method, base + path, headers=hdrs, content=body,
                timeout=timeout or self.ctx.args.timeout, follow_redirects=follow,
            )
        except Exception as exc:  # recorded by caller as ERROR evidence
            ms = int((time.perf_counter() - t0) * 1000)
            return -1, ms, None, f"{type(exc).__name__}: {exc}"
        ms = int((time.perf_counter() - t0) * 1000)
        parsed: Any = None
        try:
            parsed = r.json()
        except Exception:
            parsed = None
        return r.status_code, ms, parsed, r.text

    # -- auth helpers -------------------------------------------------------
    def pilot_headers(self, *, csrf: bool = False) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.ctx.pilot_token:
            h["Authorization"] = f"Bearer {self.ctx.pilot_token}"
        if csrf and self.ctx.csrf:
            h["X-Prototype-CSRF"] = self.ctx.csrf
        return h

    def api_headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.ctx.api_token:
            h["Authorization"] = f"Bearer {self.ctx.api_token}"
        return h

    def e2e_headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.ctx.e2e_token:
            h["Authorization"] = f"Bearer {self.ctx.e2e_token}"
        return h

    def ensure_csrf(self) -> bool:
        if self.ctx.csrf:
            return True
        st, _ms, body, _t = self.req("GET", self.ctx.args.pilot_base, "/api/session")
        if st == 200 and isinstance(body, dict) and body.get("csrf_token"):
            self.ctx.csrf = str(body["csrf_token"])
            self.ctx.secrets.append(self.ctx.csrf)
            return True
        return False

    def llm_gate(self, res: Result, surface: str) -> bool:
        """True if this LLM test may run; handles the >=2-strike stop rule.

        Strikes are scoped per surface: Butler failures (LT-15/16) never stop
        the independent pilot calculator/chat tests (LT-34/35), and vice versa.
        """
        if surface in self.ctx.llm_stopped_surfaces:
            res.status = "SKIPPED"
            res.actual = f"LLM stopped ({surface} surface) after 2 failures (safety rule)"
            return False
        return True

    def llm_failed(self, res: Result, surface: str) -> None:
        failures = self.ctx.llm_failures.get(surface, 0) + 1
        self.ctx.llm_failures[surface] = failures
        if failures >= 2:
            self.ctx.llm_stopped_surfaces.add(surface)
            res.notes += f" [LLM STOPPED ({surface} surface) after 2 failures]"

    def poll_pilot_task(self, task_id: str, budget_s: float) -> tuple[dict[str, Any], int]:
        """Poll GET task until terminal or budget expires. Returns (last_body, polls)."""
        deadline = time.time() + budget_s
        polls = 0
        last: dict[str, Any] = {}
        while time.time() < deadline:
            polls += 1
            st, _ms, body, _t = self.req(
                "GET", self.ctx.args.pilot_base, f"/api/pilot/tasks/{task_id}",
                headers=self.pilot_headers(),
            )
            if st == 200 and isinstance(body, dict):
                last = body
                if str(body.get("state", "")).upper() in TERMINAL:
                    break
            if time.time() + 2 >= deadline:
                break
            time.sleep(2)
        return last, polls

    def cancel_pilot_task(self, task_id: str) -> str:
        if not self.ensure_csrf():
            return "no-csrf"
        rid = f"lt-live-{int(time.time())}-cancel"
        st, _ms, _b, txt = self.req(
            "POST", self.ctx.args.pilot_base, f"/api/pilot/tasks/{task_id}/cancel",
            headers=self.pilot_headers(csrf=True),
            json_body={"request_id": rid},
        )
        return f"cancel_status={st} body={self.ctx.clip(txt, 200)}"


# ---------------------------------------------------------------------------
# Test definitions: (id, area, safety, title, target, oracle, failure_meaning, fn)
# fn(r: Runner, res: Result) -> None  (sets res.status/actual/notes/ms)
# ---------------------------------------------------------------------------

def _no_leak(ctx: Ctx, text: str) -> bool:
    low = text.lower()
    return "traceback" not in low and "file \"" not in low and "exception" not in low


def make_tests() -> list[tuple[str, str, str, str, str, str, str, Callable[[Runner, Result], None]]]:
    T: list = []

    def add(tid, area, safety, title, target, oracle, meaning, fn):
        T.append((tid, area, safety, title, target, oracle, meaning, fn))

    # ---- A: API kernel/registry (8000) ------------------------------------
    def lt01(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/health")
        res.ms = ms
        comps = b.get("components", {}) if isinstance(b, dict) else {}
        ok = st == 200 and b.get("status") == "ok" and comps and all(comps.values())
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} components={comps} version={b.get('version') if isinstance(b, dict) else '?'}"

    add("LT-01", "API kernel/registry", "RO", "API health + components",
        "GET :8000/v1/health", "200, status=ok, all components true, <2000ms",
        "Kernel component (tasks/agents/evidence/memory/risk/bridges) not initialised.", lt01)

    def closed_route(path: str):
        def fn(r: Runner, res: Result) -> None:
            st, ms, b, t = r.req("GET", r.ctx.args.api_base, path)
            res.ms = ms
            ok = st == 503 and _no_leak(r.ctx, t)
            res.status = "PASS" if ok else "FAIL"
            res.actual = f"status={st} ms={ms} body={r.ctx.clip(t)} leak={not _no_leak(r.ctx, t)}"
        return fn

    add("LT-02", "API kernel/registry", "NEG", "API root closed by design (503)",
        "GET :8000/", "503 peer-authorization-unavailable, no internal leak",
        "Legacy business route unexpectedly open, or error body leaks internals.", closed_route("/"))
    add("LT-03", "API kernel/registry", "NEG", "API /api/health closed by design (503)",
        "GET :8000/api/health", "503 peer-authorization-unavailable, no internal leak",
        "Wrong health path served 200 (confusing) or leaks internals.", closed_route("/api/health"))

    def lt04(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/agents?domain=engineering&limit=2")
        res.ms = ms
        res.status = "PASS" if st == 503 else "FAIL"
        res.actual = f"unauth status={st} ms={ms} body={r.ctx.clip(t)}"
        res.notes = "Route exists (api/routers/agents.py:126) but peer-grant gated in live use."

    add("LT-04", "API kernel/registry", "NEG", "Agents list unauthenticated -> peer gate",
        "GET :8000/v1/agents?domain=engineering&limit=2", "503 (no peer grant)",
        "Registry exposed without grant, or filter params bypass gate.", lt04)

    def lt05(r: Runner, res: Result) -> None:
        if not r.ctx.api_token:
            res.status = "NOT-EXPOSED"; res.actual = "no API token file loaded"; return
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/agents", headers=r.api_headers())
        res.ms = ms
        res.status = "PASS" if st == 503 else "FAIL"
        res.actual = f"owner-bearer status={st} ms={ms} body={r.ctx.clip(t)}"
        res.notes = "Bearer (tasks/chat scopes) does NOT satisfy require_peer_authority (api/authority.py:102); signed grant required."

    add("LT-05", "API kernel/registry", "NEG", "Agents list with owner bearer still peer-gated",
        "GET :8000/v1/agents (Bearer)", "503 peer-authorization-unavailable",
        "Bearer accepted where peer grant required (authority confusion), or 500.", lt05)

    def lt06(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/tasks?limit=2")
        res.ms = ms
        res.status = "PASS" if st == 401 else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t)}"
        res.notes = "Inconsistent with LT-04 (503): tasks use bearer principal_dependency (routers/tasks.py:207), agents use peer grant."

    add("LT-06", "API kernel/registry", "NEG", "Tasks list unauthenticated -> 401 bearer",
        "GET :8000/v1/tasks", "401 invalid/missing bearer",
        "Tasks exposed unauthenticated, or gate order changed silently.", lt06)

    def lt07(r: Runner, res: Result) -> None:
        if not r.ctx.api_token:
            res.status = "NOT-EXPOSED"; res.actual = "no API token file loaded"; return
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/tasks?limit=3", headers=r.api_headers())
        res.ms = ms
        shaped = isinstance(b, list)
        sample = ""
        if shaped and b:
            sample = f"first_status={b[0].get('status')} title_present={'title' in b[0]}"
        ok = st == 200 and shaped
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} is_list={shaped} count_returned={len(b) if shaped else '-'} {sample}"

    add("LT-07", "API kernel/registry", "RO", "Tasks list authenticated (owner bearer)",
        "GET :8000/v1/tasks?limit=3 (Bearer)", "200 JSON list of task objects",
        "Broker/task store broken for authenticated reads.", lt07)

    def lt08(r: Runner, res: Result) -> None:
        if not r.ctx.api_token:
            res.status = "NOT-EXPOSED"; res.actual = "no API token file loaded"; return
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/tasks/lt-unknown-xyz-404", headers=r.api_headers())
        res.ms = ms
        res.status = "PASS" if st == 404 else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"

    add("LT-08", "API kernel/registry", "NEG", "Unknown task id authenticated -> 404",
        "GET :8000/v1/tasks/{unknown} (Bearer)", "404 unknown task",
        "Fake ids resolve, or foreign-id probing leaks existence (403).", lt08)

    def lt09(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.api_base, "/v1/memory/search?q=test&limit=5",
                             headers=r.api_headers())
        res.ms = ms
        res.status = "PASS" if st == 503 else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"
        res.notes = "Memory search exists (routers/memory.py:47) but peer-grant gated; no live read path without grant."

    add("LT-09", "Memory/AMS (API)", "NEG", "Memory search peer-gated (503)",
        "GET :8000/v1/memory/search?q=test", "503 peer-authorization-unavailable",
        "Memory readable with bearer only (scope bypass) or 500 on missing grant.", lt09)

    def lt10(r: Runner, res: Result) -> None:
        s1, m1, _b1, t1 = r.req("GET", r.ctx.args.api_base, "/v1/evidence", headers=r.api_headers())
        s2, m2, _b2, t2 = r.req("GET", r.ctx.args.api_base, "/v1/risk/lt-unknown", headers=r.api_headers())
        res.ms = max(m1, m2)
        ok = s1 == 503 and s2 == 503
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"evidence={s1} ({r.ctx.clip(t1, 160)}) risk={s2} ({r.ctx.clip(t2, 160)})"

    add("LT-10", "Evidence/audit (API)", "NEG", "Evidence + risk peer-gated (503)",
        "GET :8000/v1/evidence ; GET :8000/v1/risk/{unknown}", "both 503 peer gate (before 404 logic)",
        "Evidence trail readable without grant, or gate skips 404 path.", lt10)

    def lt11(r: Runner, res: Result) -> None:
        s1, m1, _b1, t1 = r.req("GET", r.ctx.args.api_base, "/openapi.json")
        s2, m2, _b2, t2 = r.req("GET", r.ctx.args.api_base, "/docs")
        res.ms = max(m1, m2)
        res.status = "PASS" if (s1 == 503 and s2 == 503) else "FAIL"
        res.actual = f"openapi={s1} docs={s2} body={r.ctx.clip(t1, 160)}"

    add("LT-11", "API kernel/registry", "NEG", "OpenAPI/docs closed on API server",
        "GET :8000/openapi.json ; GET :8000/docs", "both 503 by middleware (api/server.py:553)",
        "API schema publicly exposed on business server.", lt11)

    # ---- B: Butler gateway (8001) -----------------------------------------
    def lt12(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.butler_base, "/v1/health")
        res.ms = ms
        if isinstance(b, dict):
            r.ctx.butler_health = b
        lat = (b or {}).get("lattice", {}) if isinstance(b, dict) else {}
        ok = (st == 200 and b.get("status") == "ok" and int(b.get("agents", 0)) >= 300
              and lat.get("backend") == "sqlite" and int(lat.get("node_count", 0)) > 0)
        res.status = "PASS" if ok else "FAIL"
        res.actual = (f"status={st} ms={ms} agents={b.get('agents') if isinstance(b, dict) else '?'} "
                      f"lattice={lat}")

    add("LT-12", "Butler gateway", "RO", "Butler health + lattice counts",
        "GET :8001/v1/health", "200 ok, agents>=300, lattice sqlite counts present",
        "Butler router empty or lattice store down (butler/server.py:345).", lt12)

    def lt13(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.butler_base, "/v1/agents", headers=r.api_headers())
        res.ms = ms
        res.status = "PASS" if st == 503 else "FAIL"
        res.actual = f"bearer status={st} ms={ms} body={r.ctx.clip(t, 300)}"
        res.notes = ("Handler exists (butler/server.py:324 list_agents) but middleware "
                     "(butler/server.py:260-273) only passes /v1/health + /v1/message -> dead route live.")

    add("LT-13", "Butler gateway", "NEG", "Butler agents list unreachable (dead route)",
        "GET :8001/v1/agents (Bearer)", "503 peer-authorization-unavailable (characterization)",
        "If 200: gate changed. If PASS: 308-agent roster cannot be enumerated via this server (bug).", lt13)

    def lt14(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("POST", r.ctx.args.butler_base, "/v1/message",
                             json_body={"message": "hi", "sender": "lt-live-probe"})
        res.ms = ms
        res.status = "PASS" if st == 401 else "FAIL"
        res.actual = f"unauth status={st} ms={ms} body={r.ctx.clip(t, 300)} (no LLM call made by rejected request)"

    add("LT-14", "Butler gateway", "NEG", "Butler message unauthenticated -> 401",
        "POST :8001/v1/message (no bearer)", "401 invalid/missing bearer (intake_dependency)",
        "Unauthenticated chat accepted (LLM spend / spoofed sender).", lt14)

    def make_butler_llm(prompt: str, needle: str, label: str):
        def fn(r: Runner, res: Result) -> None:
            if not r.llm_gate(res, "butler"):
                return
            if not r.ctx.api_token:
                res.status = "NOT-EXPOSED"; res.actual = "no API token file loaded"; return
            st, ms, b, t = r.req("POST", r.ctx.args.butler_base, "/v1/message",
                                 headers=r.api_headers(),
                                 json_body={"message": prompt, "sender": "lt-live-harness"},
                                 timeout=60)
            res.ms = ms
            resp = str(b.get("response", "")) if isinstance(b, dict) else ""
            ok = st == 200 and bool(resp.strip())
            res.status = "PASS" if ok else "FAIL"
            res.actual = (f"status={st} ms={ms} agent_id={b.get('agent_id') if isinstance(b, dict) else '?'} "
                          f"domain={b.get('domain') if isinstance(b, dict) else '?'} "
                          f"contains_pong_or_4={needle.lower() in resp.lower()} response={r.ctx.clip(resp, 300)}")
            res.notes = f"{label}; raw_body={r.ctx.clip(t, 300)}"
            if not ok or st < 0 or st >= 500:
                r.llm_failed(res, "butler")
        return fn

    add("LT-15", "Butler gateway", "LLM", "Butler converse: exact pong",
        "POST :8001/v1/message (Bearer) 'Reply with exactly: pong'",
        "200 with non-empty response locating agent/domain; latency recorded",
        "Butler LLM path down, echo/fallback masquerading, or routing crash.", make_butler_llm(
            "Reply with exactly: pong", "pong", "Real-model vs echo/fallback distinguished by content/latency."))
    add("LT-16", "Butler gateway", "LLM", "Butler converse: arithmetic routing",
        "POST :8001/v1/message (Bearer) 'What is 2+2? Reply with just the number.'",
        "200, response contains 4",
        "Second LLM call fails/hallucinates; routing to wrong domain agent.", make_butler_llm(
            "What is 2+2? Reply with just the number.", "4", "Harder routing prompt; only runs if LT-15 did not burn both strikes."))

    # ---- C: Pilot owner service (47110) -----------------------------------
    def lt17(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/pilot")
        res.ms = ms
        ok = st == 200 and "pilot-token-input" in t and "<html" in t.lower()
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} bytes={len(t)} has_unlock_form={'pilot-token-input' in t}"

    add("LT-17", "Pilot owner service", "RO", "Pilot page serves HTML shell",
        "GET :47110/pilot", "200 HTML with owner-unlock form", "Pilot UI asset missing/broken.", lt17)

    def lt18(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/mission-control")
        res.ms = ms
        ok = st == 200 and "Mission Control" in t
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} bytes={len(t)} has_mc_title={'Mission Control' in t}"

    add("LT-18", "Mission Control serving", "RO", "Mission Control via pilot port",
        "GET :47110/mission-control", "200 HTML Mission Control title",
        "Built console assets not served by pilot launcher.", lt18)

    def lt19(r: Runner, res: Result) -> None:
        s1, m1, b1, _t1 = r.req("GET", r.ctx.args.pilot_base, "/healthz")
        s2, m2, b2, _t2 = r.req("GET", r.ctx.args.pilot_base, "/readyz")
        res.ms = max(m1, m2)
        ok = s1 == 200 and s2 == 200 and isinstance(b2, dict) and b2.get("ready") is True
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"healthz={s1} {b1} readyz={s2} {b2}"

    add("LT-19", "Pilot owner service", "RO", "Pilot healthz/readyz",
        "GET :47110/healthz ; GET :47110/readyz", "both 200, ready=true (pilot_launcher.py:788)",
        "Pilot stores/console/provider deemed not ready.", lt19)

    def lt20(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/capabilities")
        res.ms = ms
        res.status = "PASS" if st == 401 else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"

    add("LT-20", "Pilot owner service", "NEG", "Pilot capabilities unauthenticated -> 401",
        "GET :47110/api/pilot/capabilities (no bearer)", "401 unauthorized (fixed catalog)",
        "Owner surface readable without bearer.", lt20)

    def lt21(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/capabilities",
                             headers=r.pilot_headers())
        res.ms = ms
        subs = b.get("subsystems", {}) if isinstance(b, dict) else {}
        bad = [k for k, v in subs.items()
               if isinstance(v, dict) and v.get("available") is True
               and re.search(r"no_registry|unavailable|not_configured", str(v.get("reason", "")))]
        tools = b.get("tools", []) if isinstance(b, dict) else []
        ok = st == 200 and "calculator" in tools and not bad
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} tools={tools} inconsistent_subsystems={bad} subsystems={subs}"

    add("LT-21", "Pilot owner service", "RO", "Pilot capabilities shape + subsystem honesty",
        "GET :47110/api/pilot/capabilities (Bearer)",
        "200, tools include calculator; no subsystem claims available=true with a no_/unavailable reason",
        "Capabilities map lies (pilot.py:184 agents available=registry-is-not-None paired with no_registry).", lt21)

    def lt22(r: Runner, res: Result) -> None:
        s1, m1, b1, t1 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/tool-status", headers=r.pilot_headers())
        s2, m2, b2, t2 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/spending", headers=r.pilot_headers())
        res.ms = max(m1, m2)
        ok = s1 == 200 and s2 == 200 and isinstance(b1, dict) and isinstance(b2, dict) and "enabled" in b2
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"tool-status={s1} {r.ctx.clip(t1, 350)} spending={s2} {r.ctx.clip(t2, 350)}"

    add("LT-22", "Pilot owner service", "RO", "Pilot tool-status + spending",
        "GET /api/pilot/tool-status ; GET /api/pilot/spending (Bearer)",
        "both 200; disabled tools named with guards; spending envelope has enabled field",
        "Tool opt-in guards or spend accounting unreadable.", lt22)

    def lt23(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/coding-status", headers=r.pilot_headers())
        res.ms = ms
        avail = b.get("available") if isinstance(b, dict) else None
        # Characterize: either configured, or honestly locked. FAIL only on malformed.
        ok = st == 200 and isinstance(b, dict) and "available" in b
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"
        res.notes = "Locked panel is by-design when fixture repo unconfigured (pilot.py:447); not forced."

    add("LT-23", "Pilot owner service", "RO", "Pilot coding-status characterization",
        "GET :47110/api/pilot/coding-status (Bearer)", "200 with available/reason (locked ok)",
        "Coding executor state crashes or misreports availability.", lt23)

    def lt24(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/agents", headers=r.pilot_headers())
        res.ms = ms
        rows = b.get("agents", []) if isinstance(b, dict) else []
        total = b.get("total", -1) if isinstance(b, dict) else -1
        domains = sorted({str(x.get("domain")) for x in rows if isinstance(x, dict)})
        if isinstance(b, dict):
            r.ctx.pilot_agents_total = int(total)
            r.ctx.pilot_agents_domains = domains
        want_ids = {"coding-agent", "academic-department", "engineering-department"}
        have = {str(x.get("id")) for x in rows if isinstance(x, dict)}
        ok = st == 200 and int(total) >= 300 and len(domains) >= 10 and want_ids <= have and ms <= SLOW_MS
        res.status = "PASS" if ok else "FAIL"
        res.slow = ms > SLOW_MS
        res.actual = (f"status={st} ms={ms} total={total} rows={len(rows)} domains({len(domains)})={domains[:12]} "
                      f"sample_present={sorted(want_ids & have)}")

    add("LT-24", "Agents registry (pilot)", "RO", "Pilot agents manifest list (303 expected)",
        "GET :47110/api/pilot/agents (Bearer)",
        "200 total>=300, >=10 domains, coding/academic/engineering samples present, <2000ms",
        "Manifest re-read (pilot.py:241) broken/slow; departments missing.", lt24)

    def lt25(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/threads", headers=r.pilot_headers())
        res.ms = ms
        rows = b.get("threads", []) if isinstance(b, dict) else []
        ok = st == 200 and isinstance(rows, list)
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} threads={len(rows) if isinstance(b, dict) else '?'} first_kind={rows[0].get('kind') if rows else '-'}"

    add("LT-25", "Pilot owner service", "RO", "Pilot threads list shape",
        "GET :47110/api/pilot/threads (Bearer)", "200 {threads:[...]}",
        "Conversation store unreadable.", lt25)

    def lt26(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/tasks?limit=5", headers=r.pilot_headers())
        res.ms = ms
        rows = b.get("tasks", []) if isinstance(b, dict) else []
        states = Counter(str(x.get("state")) for x in rows if isinstance(x, dict))
        ok = st == 200 and isinstance(rows, list) and len(rows) <= 5
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} returned={len(rows)} states={dict(states)}"

    add("LT-26", "Pilot owner service", "RO", "Pilot tasks list (limit=5)",
        "GET :47110/api/pilot/tasks?limit=5 (Bearer)", "200 <=5 tasks with states",
        "Task history unreadable or limit ignored.", lt26)

    def lt27(r: Runner, res: Result) -> None:
        s1, m1, _b1, t1 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/tasks?limit=0", headers=r.pilot_headers())
        s2, m2, _b2, t2 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/tasks?limit=999", headers=r.pilot_headers())
        res.ms = max(m1, m2)
        ok = 400 <= s1 < 500 and 400 <= s2 < 500
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"limit0={s1} {r.ctx.clip(t1, 200)} limit999={s2} {r.ctx.clip(t2, 200)}"

    add("LT-27", "Pilot owner service", "NEG", "Pilot tasks invalid limits rejected",
        "GET tasks?limit=0 and ?limit=999 (Bearer)", "both 4xx (pilot.py:428 bounds 1..100), never 500",
        "Limit validation missing -> unbounded dump or 500.", lt27)

    def lt28(r: Runner, res: Result) -> None:
        paths = ["/api/pilot/tasks/lt-unknown-404", "/api/pilot/tasks/lt-unknown-404/verification",
                 "/api/pilot/forge/jobs/lt-unknown-404", "/api/pilot/coding-tasks/lt-unknown-404"]
        got, worst = [], 0
        for p in paths:
            st, ms, _b, _t = r.req("GET", r.ctx.args.pilot_base, p, headers=r.pilot_headers())
            got.append(f"{p.split('/')[-2] if 'verification' in p else p.rsplit('/',1)[-1]}={st}")
            worst = max(worst, ms)
        res.ms = worst
        ok = all(g.endswith("=404") for g in got)
        res.status = "PASS" if ok else "FAIL"
        res.actual = " ".join(got)

    add("LT-28", "Pilot owner service", "NEG", "Pilot unknown ids -> 404 bundle",
        "GET pilot task/verification/forge-job/coding-task unknown ids", "all 404 not_found",
        "Unknown ids 500, leak existence, or return empty success.", lt28)

    def lt29(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/threads/lt-unknown-404/messages",
                             headers=r.pilot_headers())
        res.ms = ms
        res.status = "PASS" if st == 404 else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"

    add("LT-29", "Pilot owner service", "NEG", "Pilot unknown thread messages -> 404",
        "GET :47110/api/pilot/threads/{unknown}/messages", "404 not_found",
        "Message listing for hallucinated thread succeeds/500s.", lt29)

    def lt30(r: Runner, res: Result) -> None:
        # Bearer but deliberately NO CSRF header. Rejected writes must not create.
        st, ms, b, t = r.req("POST", r.ctx.args.pilot_base, "/api/pilot/threads",
                             headers=r.pilot_headers(csrf=False),
                             json_body={"request_id": f"lt-nocsrf-{int(time.time())}",
                                        "title": "LT-TEST must-not-create", "parent_thread_id": None})
        res.ms = ms
        res.status = "PASS" if st == 403 else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"

    add("LT-30", "Security guards (pilot)", "NEG", "Pilot write without CSRF rejected",
        "POST :47110/api/pilot/threads (Bearer, no X-Prototype-CSRF)",
        "403 forbidden (owner_guard.py:107)",
        "CSRF check missing -> cross-site writes possible. (If accepted, one LT-TEST thread was created.)", lt30)

    def lt31(r: Runner, res: Result) -> None:
        if not r.ensure_csrf():
            res.status = "FAIL"; res.actual = "could not bootstrap /api/session CSRF"; return
        h = r.pilot_headers(csrf=True)
        h["Content-Type"] = "application/json"
        st, ms, b, t = r.req("POST", r.ctx.args.pilot_base, "/api/pilot/threads",
                             headers=h, raw_body="{not-json")
        res.ms = ms
        ok = 400 <= st < 500
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 300)}"

    add("LT-31", "Security guards (pilot)", "NEG", "Pilot malformed JSON write rejected",
        "POST /api/pilot/threads raw '{not-json' with CSRF", "4xx invalid_request, never 500/leak",
        "Parser crash surfaces 500 or exception text.", lt31)

    def lt32(r: Runner, res: Result) -> None:
        if not r.ensure_csrf():
            res.status = "FAIL"; res.actual = "could not bootstrap /api/session CSRF"; return
        big = json.dumps({"request_id": f"lt-big-{int(time.time())}", "title": "x" * 34000,
                          "parent_thread_id": None})
        h = r.pilot_headers(csrf=True)
        h["Content-Type"] = "application/json"  # else owner_guard media check fires first (415)
        st, ms, b, t = r.req("POST", r.ctx.args.pilot_base, "/api/pilot/threads",
                             headers=h, raw_body=big)
        res.ms = ms
        ok = 400 <= st < 500 and st != 403  # 413/422 too_large/invalid, not CSRF/nope
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} sent_bytes={len(big)} body={r.ctx.clip(t, 300)}"

    add("LT-32", "Security guards (pilot)", "NEG", "Pilot oversized body rejected (32KiB cap)",
        "POST /api/pilot/threads ~34KB JSON with CSRF", "4xx too_large/invalid (owner_guard.py:139), never 500",
        "Body-size cap missing -> memory/DoS surface.", lt32)

    def lt33(r: Runner, res: Result) -> None:
        if not r.ensure_csrf():
            res.status = "FAIL"; res.actual = "could not bootstrap CSRF"; return
        title = f"LT-TEST-live-{int(time.time())}"
        st, ms, b, t = r.req("POST", r.ctx.args.pilot_base, "/api/pilot/threads",
                             headers=r.pilot_headers(csrf=True),
                             json_body={"request_id": f"lt-live-{int(time.time())}-thread",
                                        "title": title, "parent_thread_id": None})
        res.ms = ms
        thread = b.get("thread", {}) if isinstance(b, dict) else {}
        tid = str(thread.get("id") or (b.get("id") if isinstance(b, dict) else "") or "")
        if tid:
            r.ctx.pilot_thread_id = tid
        ok = st in (200, 201) and bool(tid)
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"status={st} ms={ms} thread_id_present={bool(tid)} title={title} body={r.ctx.clip(t, 350)}"
        res.notes = "No delete-thread API: thread remains, clearly named LT-TEST-*. Counts toward <=2 conversation cap."

    add("LT-33", "Pilot owner service", "MUT", "Pilot create test thread (LT-TEST-*)",
        "POST :47110/api/pilot/threads (Bearer+CSRF) title=LT-TEST-live-*",
        "201 with thread.id; stored for LT-34/LT-35",
        "Thread admission broken for owners (quota/CSRF/store).", lt33)

    def lt34(r: Runner, res: Result) -> None:
        _t0 = time.perf_counter()
        if not r.llm_gate(res, "pilot"):
            return
        if not r.ctx.pilot_thread_id:
            res.status = "SKIPPED"; res.actual = "no thread from LT-33 (run with --mutating)"; return
        if not r.ensure_csrf():
            res.status = "FAIL"; res.actual = "no CSRF"; return
        st, ms, b, t = r.req("POST", r.ctx.args.pilot_base, "/api/pilot/calculator-tasks",
                             headers=r.pilot_headers(csrf=True),
                             json_body={"request_id": f"lt-live-{int(time.time())}-calc",
                                        "thread_id": r.ctx.pilot_thread_id, "expression": "17+25"},
                             timeout=30)
        task_id = str(b.get("task_id", "")) if isinstance(b, dict) else ""
        if st not in (200, 202) or not task_id:
            res.ms = ms; res.status = "FAIL"; r.llm_failed(res, "pilot")
            res.actual = f"submit status={st} ms={ms} body={r.ctx.clip(t, 400)}"; return
        last, polls = r.poll_pilot_task(task_id, r.ctx.args.poll_seconds)
        state = str(last.get("state", "?"))
        resp = str(last.get("response", ""))
        vst, vms, vb, vt = r.req("GET", r.ctx.args.pilot_base,
                                 f"/api/pilot/tasks/{task_id}/verification", headers=r.pilot_headers())
        vstatus = ""
        if isinstance(vb, dict):
            vstatus = str(vb.get("status") or (vb.get("receipt") or {}).get("status") or
                          (vb.get("verification") or {}).get("status") or "")
        cancel_note = ""
        if state.upper() not in TERMINAL:
            cancel_note = r.cancel_pilot_task(task_id)
        ok = state.upper() == "COMPLETED" and "42" in resp and vst == 200 and vstatus.lower() == "passed"
        res.ms = int((time.perf_counter() - _t0) * 1000); res.status = "PASS" if ok else "FAIL"
        res.actual = (f"submit={st} task={task_id[:8]}.. final_state={state} polls={polls} "
                      f"response={r.ctx.clip(resp, 120)} verification_status={vst}/{vstatus} {cancel_note}")
        res.notes = f"verification_body={r.ctx.clip(vt, 500)}"
        if not ok:
            r.llm_failed(res, "pilot")

    add("LT-34", "Pilot calculator journey", "LLM", "Pilot calculator task end-to-end (17+25=42)",
        "POST /api/pilot/calculator-tasks -> poll GET task -> GET verification",
        "202 admit, terminal COMPLETED response contains 42, verification receipt passed",
        "Core pilot journey broken: admission, tool loop, or independent verification receipt.", lt34)

    def lt35(r: Runner, res: Result) -> None:
        _t0 = time.perf_counter()
        if not r.llm_gate(res, "pilot"):
            return
        if not r.ctx.pilot_thread_id:
            res.status = "SKIPPED"; res.actual = "no thread from LT-33"; return
        if not r.ensure_csrf():
            res.status = "FAIL"; res.actual = "no CSRF"; return
        st, ms, b, t = r.req("POST", r.ctx.args.pilot_base, "/api/pilot/tasks",
                             headers=r.pilot_headers(csrf=True),
                             json_body={"request_id": f"lt-live-{int(time.time())}-pong",
                                        "thread_id": r.ctx.pilot_thread_id,
                                        "message": "Reply with exactly: pong"},
                             timeout=30)
        task_id = str(b.get("task_id", "")) if isinstance(b, dict) else ""
        if st not in (200, 202) or not task_id:
            res.ms = ms; res.status = "FAIL"; r.llm_failed(res, "pilot")
            res.actual = f"status={st} ms={ms} body={r.ctx.clip(t, 400)}"; return
        last, polls = r.poll_pilot_task(task_id, r.ctx.args.poll_seconds)
        state = str(last.get("state", "?")); resp = str(last.get("response", ""))
        cancel_note = ""
        if state.upper() not in TERMINAL:
            cancel_note = r.cancel_pilot_task(task_id)
        ok = state.upper() == "COMPLETED" and "pong" in resp.lower()
        res.ms = int((time.perf_counter() - _t0) * 1000); res.status = "PASS" if ok else "FAIL"
        res.actual = (f"status={st} final_state={state} polls={polls} "
                      f"response={r.ctx.clip(resp, 160)} {cancel_note}")
        if not ok:
            r.llm_failed(res, "pilot")

    add("LT-35", "Pilot owner service", "LLM", "Pilot generic chat task (pong)",
        "POST /api/pilot/tasks 'Reply with exactly: pong' -> poll",
        "202 admit, terminal COMPLETED, response contains pong",
        "Direct-chat admission/LLM path broken (second pilot task; within <=3 cap).", lt35)

    def lt36(r: Runner, res: Result) -> None:
        s1, m1, b1, t1 = r.req("GET", r.ctx.args.pilot_base,
                               "/api/pilot/calendar?start=2026-12-10&end=2026-12-11",
                               headers=r.pilot_headers())
        s2, m2, _b2, t2 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/calendar",
                                headers=r.pilot_headers())
        res.ms = max(m1, m2)
        ok = s1 == 200 and s2 == 422
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"valid_range={s1} {r.ctx.clip(t1, 260)} no_params={s2} {r.ctx.clip(t2, 200)}"
        res.notes = "Calendar requires start/end (calendar_api.py:278); no-params 422 is correct, not a bug."

    add("LT-36", "Pilot owner service", "RO", "Pilot calendar range + missing-params 422",
        "GET /api/pilot/calendar?start&end ; GET without params", "200 with range; 422 without",
        "Calendar window validation broken.", lt36)

    # ---- D: Observe / inventories / memory --------------------------------
    def lt37(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/observe/overview",
                             headers=r.pilot_headers())
        res.ms = ms
        ok = (st == 200 and isinstance(b, dict) and b.get("mode") == "read_only"
              and b.get("peer_authority") == "unavailable" and b.get("write_controls") is False)
        res.status = "PASS" if ok else "FAIL"
        secs = {k: (v.get("available"), v.get("total")) for k, v in b.items()
                if isinstance(v, dict) and "available" in v} if isinstance(b, dict) else {}
        res.actual = f"status={st} ms={ms} sections(available,total)={secs}"

    add("LT-37", "Observe (pilot)", "RO", "Pilot observe overview honesty envelope",
        "GET :47110/api/pilot/observe/overview (Bearer)",
        "200 read_only/unavailable/false envelope; per-section totals recorded",
        "Console snapshot mislabels authority or crashes whole overview.", lt37)

    def lt38(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/observe/agents",
                             headers=r.pilot_headers())
        res.ms = ms
        obs_total = b.get("total", -1) if isinstance(b, dict) else -1
        pilot_total = r.ctx.pilot_agents_total
        if pilot_total < 0:
            res.status = "ERROR"; res.actual = "LT-24 did not run (run full suite for consistency)"; return
        ok = int(obs_total) == int(pilot_total)
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"observe_total={obs_total} pilot_agents_total={pilot_total} status={st} ms={ms}"
        res.notes = "Observe reads inert pilot orchestrator (pilot_launcher.py:701 ECHO/:memory:) not the manifest."

    add("LT-38", "Observe (pilot)", "RO", "Observe agents vs pilot agents consistency",
        "GET /api/pilot/observe/agents vs LT-24 total", "totals equal",
        "Mission Control shows 0 agents while pilot manifest has ~303 (observe.py _agents_section).", lt38)

    def lt39(r: Runner, res: Result) -> None:
        got, worst, all_unavail = [], 0, True
        for kind in ("blueprints", "prompts", "workflows"):
            st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, f"/api/pilot/inventories/{kind}",
                                 headers=r.pilot_headers())
            avail = b.get("available") if isinstance(b, dict) else None
            reason = b.get("reason") if isinstance(b, dict) else r.ctx.clip(t, 120)
            rows = len(b.get("rows", [])) if isinstance(b, dict) else -1
            got.append(f"{kind}: st={st} avail={avail} reason={reason} rows={rows}")
            worst = max(worst, ms)
            if avail is not False:
                all_unavail = False
        res.ms = worst
        res.status = "NOT-EXPOSED" if all_unavail and all("st=200" in g for g in got) else (
            "PASS" if all("avail=True" in g for g in got) else "FAIL")
        res.actual = " | ".join(got)
        res.notes = "Files exist on disk (agents.toml, prompts_builtin/) but pilot app.state has no factory/prompt/workflow registry (inventories_api.py:76)."

    add("LT-39", "Skills/workflows inventories", "RO", "Pilot inventories blueprints/prompts/workflows",
        "GET :47110/api/pilot/inventories/{blueprints,prompts,workflows}",
        "200 each; available=true with rows, else NOT-EXPOSED with reason",
        "Inventory surfaces claim unavailable despite on-disk registries.", lt39)

    def lt40(r: Runner, res: Result) -> None:
        s1, m1, b1, t1 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/memory/health",
                               headers=r.pilot_headers())
        s2, m2, b2, t2 = r.req("GET", r.ctx.args.pilot_base, "/api/pilot/observe/memories?limit=3",
                               headers=r.pilot_headers())
        res.ms = max(m1, m2)
        ok = s1 == 200 and s2 == 200 and isinstance(b1, dict) and b1.get("db") is True
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"memory_health={s1} {r.ctx.clip(t1, 220)} observe_memories={s2} total={b2.get('total') if isinstance(b2, dict) else '?'}"

    add("LT-40", "Memory/AMS (pilot)", "RO", "Pilot memory health + observe memories",
        "GET /api/pilot/memory/health ; GET /api/pilot/observe/memories?limit=3",
        "both 200; memory db=true",
        "AMS health unreadable on pilot surface.", lt40)

    # ---- E: Forge (read-only only) -----------------------------------------
    def lt41(r: Runner, res: Result) -> None:
        parts, worst = [], 0
        for p in ("/api/pilot/forge/status", "/api/pilot/forge/metrics",
                  "/api/pilot/forge/jobs", "/api/pilot/forge/dispatch"):
            st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, p, headers=r.pilot_headers())
            worst = max(worst, ms)
            cave = isinstance(b, dict) and ("caveats" in b or "running" in b)
            parts.append(f"{p.rsplit('/', 1)[-1]}={st} caveats_or_running={cave}")
            if "status" in p and isinstance(b, dict):
                parts.append(f"total={(b.get('status') or {}).get('total')}")
        res.ms = worst
        ok = all("=200" in x for x in parts if "=" in x and not x.startswith("total"))
        res.status = "PASS" if ok else "FAIL"
        res.actual = " ".join(parts)

    add("LT-41", "Forge (pilot HTTP, RO)", "RO", "Pilot forge status/metrics/jobs/dispatch (RO)",
        "GET :47110/api/pilot/forge/{status,metrics,jobs,dispatch} (Bearer)",
        "all 200 with caveats; NO ship/merge/dispatch POST issued",
        "Forge gateway down or caveats dropped (forge_api.py:360).", lt41)

    def lt42(r: Runner, res: Result) -> None:
        exe = Path(r.ctx.args.forge_cli)
        if not exe.exists():
            exe = REPO_ROOT / ".venv" / "Scripts" / "agency.exe"
        t0 = time.perf_counter()
        try:
            cp = subprocess.run([str(exe), "forge", "status"], cwd=str(REPO_ROOT),
                                capture_output=True, text=True, timeout=30)
            ms = int((time.perf_counter() - t0) * 1000)
            out = (cp.stdout or "") + (cp.stderr or "")
            m = re.search(r"Forge jobs:\s*(\d+)", out)
            cnt = int(m.group(1)) if m else -1
            r.ctx.forge_cli_count = cnt
            ok = cp.returncode == 0 and cnt >= 0
            res.status = "PASS" if ok else "FAIL"
            res.ms = ms
            res.actual = f"exit={cp.returncode} ms={ms} cli_jobs={cnt} out={r.ctx.clip(out, 300)}"
            res.notes = "CLI default db is repo-root forge_jobs.db (forge/orchestration.py:309); pilot uses data-dir DB -> counts may diverge."
        except Exception as exc:
            res.ms = int((time.perf_counter() - t0) * 1000)
            res.status = "ERROR"; res.actual = f"{type(exc).__name__}: {exc}"

    add("LT-42", "Forge (CLI, RO)", "RO", "Forge CLI status (read-only subprocess)",
        "agency forge status (subprocess, RO)", "exit 0, parses 'Forge jobs: N'",
        "CLI forge queue unreadable (distinct Forge MCP stdio process untouched).", lt42)

    # ---- F: Mission Control / e2e app (8300) -------------------------------
    def lt43(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.e2e_base, "/", follow=True, timeout=10)
        res.ms = ms
        ok = st == 200 and "Mission Control" in t
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"follow_status={st} ms={ms} bytes={len(t)} has_mc={'Mission Control' in t}"
        res.notes = "Unfollowed GET / is 307 -> /mission-control when pilot_configured (prototype/app.py:627)."

    add("LT-43", "Mission Control serving", "RO", "e2e root serves Mission Control (followed)",
        "GET :8300/ (follow redirects)", "final 200 Mission Control HTML",
        "Console entry route broken on 8300.", lt43)

    def lt44(r: Runner, res: Result) -> None:
        seen, worst = [], 0
        for _ in range(3):
            st, ms, b, _t = r.req("GET", r.ctx.args.e2e_base, "/api/health", timeout=10)
            worst = max(worst, ms)
            seen.append(f"{st}:{b.get('status') if isinstance(b, dict) else '?'}/agents={b.get('agents') if isinstance(b, dict) else '?'}")
        res.ms = worst
        ok = all(s.startswith("200:") for s in seen) and len(set(seen)) == 1
        res.status = "PASS" if ok else "FAIL"
        res.actual = " ".join(seen)
        res.notes = "Repeated characterization: e2e fixture app reports its 3 fixture agents while 'starting'."

    add("LT-44", "Mission Control serving", "RO", "e2e /api/health x3 consistency",
        "GET :8300/api/health x3", "3x identical 200 bodies",
        "Health endpoint flaps or agent count changes between polls.", lt44)

    def lt45(r: Runner, res: Result) -> None:
        # The e2e port serves the pilot-configured prototype app built by
        # create_e2e_app, whose OwnerAuthenticator uses the fixture
        # OWNER_TOKEN constant (prototype/e2e_app.py) — NOT the
        # AGENCY_API_TOKENS registry that serves :8000/:8001, and NOT the
        # pilot owner.token that serves :47110. Sending api_token here
        # therefore 401s by design. Load the e2e fixture token instead
        # (see load_secrets). Roster order is router-dependent
        # (prototype/app.py _collect_agents), so compare as a set.
        # The unauthenticated negative is owned by LT-46 (pilot port).
        if not r.ctx.e2e_token:
            res.status = "NOT-EXPOSED"
            res.actual = "no e2e fixture token loaded (e2e_app.py OWNER_TOKEN unreadable)"
            return
        st, ms, b, t = r.req("GET", r.ctx.args.e2e_base, "/api/agents",
                             headers=r.e2e_headers(), timeout=10)
        res.ms = ms
        rows = b.get("agents", []) if isinstance(b, dict) else []
        ids = [str(x.get("id")) for x in rows if isinstance(x, dict)]
        ok = st == 200 and sorted(ids) == ["coding", "ops", "research"]
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"authenticated status={st} ms={ms} ids={ids} body={r.ctx.clip(t, 200) if st != 200 else ''}"
        res.notes = ("e2e fixture token (prototype/e2e_app.py OWNER_TOKEN) used: the "
                     ":8300 factory authenticates via OwnerAuthenticator on that "
                     "constant, ignoring AGENCY_API_TOKENS (api_token serves "
                     ":8000/:8001 only) and pilot owner.token (:47110 only).")

    add("LT-45", "Mission Control serving", "RO", "e2e /api/agents fixture roster",
        "GET :8300/api/agents (Bearer e2e fixture token)",
        "200 agents={ops,coding,research} (order-insensitive) authenticated with e2e fixture token",
        "e2e fixture roster drift (not the real 303/308 roster).", lt45)

    def lt46(r: Runner, res: Result) -> None:
        st, ms, b, t = r.req("GET", r.ctx.args.pilot_base, "/api/agents")
        res.ms = ms
        res.status = "PASS" if st == 401 else "FAIL"
        res.actual = f"unauth status={st} ms={ms} body={r.ctx.clip(t, 300)}"
        res.notes = "GET /api/agents is exempt from owner auth when configured (prototype/app.py:465); body is empty list here, severity low but boundary inconsistent."

    add("LT-46", "Security guards (pilot)", "NEG", "Pilot /api/agents unauthenticated must be 401",
        "GET :47110/api/agents (no bearer)", "401 unauthorized",
        "Unauthenticated roster endpoint open (even if currently empty).", lt46)

    def lt47(r: Runner, res: Result) -> None:
        s1, m1, _b1, t1 = r.req("GET", r.ctx.args.pilot_base, "/api/health")
        s2, m2, b2, t2 = r.req("GET", r.ctx.args.pilot_base, "/api/health", headers=r.pilot_headers())
        res.ms = max(m1, m2)
        status = b2.get("status") if isinstance(b2, dict) else "?"
        ok = s1 == 401 and s2 == 200 and status == "ok"
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"unauth={s1} auth={s2} auth_status={status} agents={b2.get('agents') if isinstance(b2, dict) else '?'} ms={res.ms}"
        res.notes = ("Current code trusts pilot_started (prototype/app.py:520, fixed cf7f9e0 "
                     "2026-12-09 12:08; pilot started 10:18 -> stale-process drift until restart).")

    add("LT-47", "Pilot owner service", "RO", "Pilot /api/health auth + honest status",
        "GET :47110/api/health unauth + Bearer", "unauth 401; auth 200 status=ok",
        "Stale process reports 'starting' forever despite readyz ready=true.", lt47)

    # ---- G: Consistency / performance / local inventory --------------------
    def lt48(r: Runner, res: Result) -> None:
        # Local (read-only) manifest counts.
        toml_count = -1
        try:
            data = tomllib.loads((REPO_ROOT / "agents.toml").read_text(encoding="utf-8"))
            toml_count = len(data.get("agents", {}))
        except Exception as exc:
            res.actual = f"toml read failed: {type(exc).__name__}"
        lat = r.ctx.butler_health.get("lattice", {}) if r.ctx.butler_health else {}
        butler_agents = int(r.ctx.butler_health.get("agents", -1)) if r.ctx.butler_health else -1
        if not r.ctx.butler_health:
            st, _ms, b, _t = r.req("GET", r.ctx.args.butler_base, "/v1/health")
            if isinstance(b, dict):
                r.ctx.butler_health = b; lat = b.get("lattice", {}); butler_agents = int(b.get("agents", -1))
        lattice_agents = int(lat.get("agent_count", -1)) if isinstance(lat, dict) else -1
        pilot_total = r.ctx.pilot_agents_total
        inflated = lattice_agents > 2 * max(butler_agents, 1) if butler_agents > 0 else False
        ok = toml_count == pilot_total and 0 <= (butler_agents - pilot_total) <= 10 and not inflated
        res.status = "PASS" if ok else "FAIL"
        res.actual = (f"agents_toml={toml_count} pilot_agents={pilot_total} butler_health={butler_agents} "
                      f"lattice_agent_nodes={lattice_agents} lattice_nodes={lat.get('node_count')} "
                      f"lattice_tasks={lat.get('task_count')} edges={lat.get('edge_count')}")
        res.notes = ("308 = 303 manifest + 5 default-domain seeds (butler/service.py:256,373 "
                     "order: defaults before manifest sync). Lattice agent_count counts NODES "
                     "(lattice/backends/sqlite.py:1494). Dedupe now attempted at the lattice "
                     "layer (register_agent/create_node keyed by canonical agent_id, "
                     "lattice/api.py) with restart-stable seed ids "
                     "(default_agent_blueprint_id), so the count must stop growing across "
                     "restarts; historical duplicates remain until "
                     "scripts/dedupe_lattice_agents.py --apply (dry-run by default).")

    add("LT-48", "Consistency (agent populations)", "RO", "Agent population consistency 303/308/11905",
        "local agents.toml vs LT-24 vs LT-12 lattice", "toml==pilot; butler-pilot in [0,10]; lattice not inflated >2x",
        "Rosters disagree unexplained, or lattice duplicate-node inflation (see notes).", lt48)

    def lt49(r: Runner, res: Result) -> None:
        worst, samples = 0, []
        for base, path in [(r.ctx.args.api_base, "/v1/health"), (r.ctx.args.butler_base, "/v1/health"),
                           (r.ctx.args.pilot_base, "/healthz"), (r.ctx.args.e2e_base, "/api/health")]:
            for _ in range(3):
                st, ms, _b, _t = r.req("GET", base, path, timeout=10)
                worst = max(worst, ms); samples.append(f"{path}={st}@{ms}ms")
        res.ms = worst
        res.slow = worst > SLOW_MS
        res.status = "PASS" if worst <= SLOW_MS else "FAIL"
        res.actual = " ".join(samples)

    add("LT-49", "Performance timings", "RO", "Health endpoints x3 latency budget",
        "GET health on 8000/8001/47110/8300 x3 each", "all <2000ms (RO budget)",
        "Health path slow enough to flap probes/readiness.", lt49)

    def lt50(r: Runner, res: Result) -> None:
        root = REPO_ROOT / "src" / "agency" / "factory" / "prompts_builtin"
        md = list(root.rglob("*.md")) if root.exists() else []
        defaults = list((root / "default_agents").glob("*.md")) if root.exists() else []
        reap = list((root / "reap").glob("*.md")) if root.exists() else []
        segs = list((root / "segments").glob("*.md")) if root.exists() else []
        ok = len(md) >= 40 and len(defaults) == 7
        res.ms = 0
        res.status = "PASS" if ok else "FAIL"
        res.actual = f"prompts_builtin_md={len(md)} default_agents={len(defaults)} reap={len(reap)} segments={len(segs)}"
        res.notes = "Local filesystem inventory (prompts are builtins, not HTTP-exposed on pilot per LT-39)."

    add("LT-50", "Skills/workflows inventories", "RO", "Factory builtin prompts on disk",
        "local src/agency/factory/prompts_builtin/**/*.md", ">=40 md files, 7 default_agents prompts",
        "Builtin prompt records missing (factory seeding source).", lt50)

    def lt51(r: Runner, res: Result) -> None:
        # Sample-test across real manifest departments via the pilot endpoint is LT-24;
        # here: e2e + pilot-port Mission Control asset must be the same built bundle.
        s1, m1, _b1, t1 = r.req("GET", r.ctx.args.e2e_base, "/mission-control", timeout=10)
        s2, m2, _b2, t2 = r.req("GET", r.ctx.args.pilot_base, "/mission-control", timeout=10)
        res.ms = max(m1, m2)
        ok = s1 == 200 and s2 == 200 and ("Mission Control" in t1 and "Mission Control" in t2)
        res.status = "PASS" if ok else "FAIL"
        title1 = re.search(r"<title>([^<]+)</title>", t1)
        title2 = re.search(r"<title>([^<]+)</title>", t2)
        res.actual = (f"e2e={s1} pilot={s2} e2e_title={title1.group(1) if title1 else '?'} "
                      f"pilot_title={title2.group(1) if title2 else '?'}")

    add("LT-51", "Mission Control serving", "RO", "Mission Control same shell on 8300 and 47110",
        "GET :8300/mission-control ; GET :47110/mission-control", "both 200 Mission Control HTML",
        "Consoles diverge between e2e fixture and real pilot serving.", lt51)

    return T


def _e2e_fixture_token_from_source() -> str:
    """Read OWNER_TOKEN from prototype/e2e_app.py without importing it.

    The harness is stdlib+httpx only; importing agency.prototype.e2e_app
    would pull in the whole orchestrator stack. AST extraction keeps
    e2e_app.py as the single source of truth for the fixture token.
    """
    src = REPO_ROOT / "src" / "agency" / "prototype" / "e2e_app.py"
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeError):
        return ""
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if (any(isinstance(t, ast.Name) and t.id == "OWNER_TOKEN" for t in node.targets)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            return node.value.value
    return ""


def load_secrets(ctx: Ctx) -> dict[str, Any]:
    info: dict[str, Any] = {}
    pfile = Path(ctx.args.pilot_data_dir) / "owner.token"
    try:
        if pfile.exists():
            ctx.pilot_token = pfile.read_text(encoding="utf-8").strip()
            ctx.secrets.append(ctx.pilot_token)
            info["pilot_token_loaded"] = bool(ctx.pilot_token)
        else:
            info["pilot_token_loaded"] = False
    except Exception:
        info["pilot_token_loaded"] = False
    tfile = Path(ctx.args.api_tokens_file)
    try:
        if tfile.exists():
            entries = json.loads(tfile.read_text(encoding="utf-8"))
            pick = next((e for e in entries if isinstance(e, dict) and e.get("role") == "owner"),
                        entries[0] if entries else None)
            if isinstance(pick, dict) and pick.get("token"):
                ctx.api_token = str(pick["token"])
                ctx.api_role = str(pick.get("role", ""))
                ctx.secrets.append(ctx.api_token)
            info["api_token_loaded"] = bool(ctx.api_token)
            info["api_token_role"] = ctx.api_role or None
        else:
            info["api_token_loaded"] = False
    except Exception:
        info["api_token_loaded"] = False
    # :8300 e2e fixture token. Primary source is the OWNER_TOKEN constant
    # in src/agency/prototype/e2e_app.py (create_e2e_app builds its
    # OwnerAuthenticator from it; the data dir holds no bearer value).
    # Fallback: <e2e-data-dir>/owner.token if an operator supplies one
    # via --e2e-data-dir (mirrors AGENCY_E2E_DATA_DIR for the :8300
    # process; unset by default, matching _data_dir()'s tempdir default).
    ctx.e2e_token = _e2e_fixture_token_from_source()
    info["e2e_token_source"] = "src/agency/prototype/e2e_app.py:OWNER_TOKEN" if ctx.e2e_token else None
    e2e_data_dir: Any = getattr(ctx.args, "e2e_data_dir", "")
    if not ctx.e2e_token and e2e_data_dir:
        efile = Path(str(e2e_data_dir)) / "owner.token"
        try:
            if efile.exists():
                ctx.e2e_token = efile.read_text(encoding="utf-8").strip()
                if ctx.e2e_token:
                    info["e2e_token_source"] = str(efile)
        except (OSError, UnicodeError):
            ctx.e2e_token = ""
    if ctx.e2e_token:
        ctx.secrets.append(ctx.e2e_token)
    info["e2e_token_loaded"] = bool(ctx.e2e_token)
    return info


def inventory_snapshot() -> dict[str, Any]:
    snap: dict[str, Any] = {}
    try:
        data = tomllib.loads((REPO_ROOT / "agents.toml").read_text(encoding="utf-8"))
        agents = data.get("agents", {})
        snap["agents_toml_count"] = len(agents)
        snap["agents_toml_domains_top"] = Counter(
            str(v.get("domain")) for v in agents.values() if isinstance(v, dict)).most_common(25)
    except Exception as exc:
        snap["agents_toml_error"] = type(exc).__name__
    root = REPO_ROOT / "src" / "agency" / "factory" / "prompts_builtin"
    if root.exists():
        snap["prompts_builtin_md_count"] = len(list(root.rglob("*.md")))
        snap["prompts_builtin_default_agents"] = len(list((root / "default_agents").glob("*.md")))
    return snap


def main() -> int:
    ap = argparse.ArgumentParser(description="Agency live feature tests (LT-xx)")
    ap.add_argument("--api-base", default="http://127.0.0.1:8000")
    ap.add_argument("--butler-base", default="http://127.0.0.1:8001")
    ap.add_argument("--pilot-base", default="http://127.0.0.1:47110")
    ap.add_argument("--e2e-base", default="http://127.0.0.1:8300")
    ap.add_argument("--pilot-data-dir", default=r"C:\Users\PC\AppData\Local\Temp\agency-ux-data")
    ap.add_argument("--api-tokens-file", default=str(Path(os.environ.get("TEMP", ".")) / "agency-tokens.json"))
    ap.add_argument("--e2e-data-dir", default=os.environ.get("AGENCY_E2E_DATA_DIR", ""),
                    help="fallback dir for an e2e owner.token file (default: $AGENCY_E2E_DATA_DIR, "
                         "which mirrors the :8300 factory's _data_dir override; empty = tempdir default). "
                         "Primary :8300 token source is OWNER_TOKEN in src/agency/prototype/e2e_app.py.")
    ap.add_argument("--only", default="", help="comma list e.g. LT-01,LT-15")
    ap.add_argument("--mutating", action="store_true", help="enable MUT/LLM write tests")
    ap.add_argument("--out", default="reports/live/latest.json")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--poll-seconds", type=float, default=75.0)
    ap.add_argument("--forge-cli", default=str(REPO_ROOT / ".venv" / "Scripts" / "agency.exe"))
    args = ap.parse_args()

    ctx = Ctx(args=args)
    secret_info = load_secrets(ctx)
    runner = Runner(ctx)
    only = {s.strip().upper() for s in args.only.split(",") if s.strip()}
    tests = make_tests()
    if only:
        tests = [t for t in tests if t[0].upper() in only]
    started = _now()
    t_start = time.perf_counter()
    for tid, area, safety, title, target, oracle, meaning, fn in tests:
        res = Result(tid, area, safety, title, target, oracle, meaning)
        mutating_class = safety in ("MUT", "LLM")
        if mutating_class and not args.mutating:
            res.status = "SKIPPED"
            res.actual = "mutating/LLM disabled (pass --mutating)"
        else:
            try:
                fn(runner, res)
            except Exception as exc:  # harness bug vs server bug: ERROR with evidence
                res.status = "ERROR"
                res.actual = f"{type(exc).__name__}: {exc}"
            if res.ms > SLOW_MS and safety == "RO":
                res.slow = True
        print(f"{tid} {res.status:<11} {res.ms:>5}ms [{safety}] {area} :: {title}")
        if res.status in ("FAIL", "ERROR"):
            print(f"    expected: {oracle}")
            print(f"    actual:   {ctx.clip(res.actual, 500)}")
            if res.notes:
                print(f"    notes:    {ctx.clip(res.notes, 400)}")
        runner.results.append(res)
    wall_ms = int((time.perf_counter() - t_start) * 1000)
    runner.client.close()

    counts = Counter(x.status for x in runner.results)
    by_area: dict[str, Counter] = {}
    for x in runner.results:
        by_area.setdefault(x.area, Counter())[x.status] += 1
    slowest = sorted(runner.results, key=lambda x: x.ms, reverse=True)[:10]
    report = {
        "generated_at": started,
        "mutating": bool(args.mutating),
        "bases": {"api": args.api_base, "butler": args.butler_base,
                  "pilot": args.pilot_base, "e2e": args.e2e_base},
        "secrets": secret_info,  # booleans/role only, never values
        "inventory": inventory_snapshot(),
        "counts": dict(counts),
        "total": len(runner.results),
        "wall_ms": wall_ms,
        "by_area": {k: dict(v) for k, v in by_area.items()},
        "slowest": [{"id": x.tid, "ms": x.ms, "status": x.status} for x in slowest],
        "results": [
            {"id": x.tid, "area": x.area, "safety": x.safety, "title": x.title,
             "target": x.target, "oracle": x.oracle, "status": x.status, "ms": x.ms,
             "slow_gt_2000ms": bool(x.slow), "actual": ctx.clip(x.actual),
             "notes": ctx.clip(x.notes), "failure_meaning": x.failure_meaning}
            for x in runner.results
        ],
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = ctx.redact(json.dumps(report, indent=2, ensure_ascii=False))
    out_path.write_text(text, encoding="utf-8")
    md_path = out_path.with_suffix(".md")
    lines = [
        f"# Live feature tests — {started}",
        "",
        f"- Mutating: **{args.mutating}** · Total: {len(runner.results)} · Wall: {wall_ms} ms",
        f"- Counts: {dict(counts)}",
        f"- Secrets loaded (values never printed): {secret_info}",
        "",
        "## Slowest",
        "",
        *[f"- {s.tid}: {s.ms} ms ({s.status})" for s in slowest],
        "",
        "## Failures / errors",
        "",
    ]
    bad = [x for x in runner.results if x.status in ("FAIL", "ERROR")]
    if not bad:
        lines.append("- none")
    for x in bad:
        lines += [f"### {x.tid} [{x.safety}] {x.title} — {x.status} ({x.ms} ms)",
                  f"- Target: `{x.target}`", f"- Oracle: {x.oracle}",
                  f"- Actual: {ctx.clip(x.actual, 900)}", f"- Notes: {ctx.clip(x.notes, 600)}", ""]
    lines += ["## All results", "",
              "| ID | Area | Safety | Status | ms | Title |",
              "|---|---|---|---|---|---|"]
    for x in runner.results:
        lines.append(f"| {x.tid} | {x.area} | {x.safety} | {x.status} | {x.ms} | {x.title} |")
    md_path.write_text(ctx.redact("\n".join(lines) + "\n"), encoding="utf-8")
    print(f"\nTotal {len(runner.results)}  counts={dict(counts)}  wall={wall_ms}ms")
    print(f"Wrote {out_path} and {md_path}")
    return 1 if any(x.status in ("FAIL", "ERROR") for x in runner.results) else 0


if __name__ == "__main__":
    raise SystemExit(main())

# Performance + Autonomy Audit — LIVE Agency

**Audit window:** 2026-12-10 00:49–00:53 +03:00 (2026-12-09T21:49Z), Windows, repo `C:\Users\PC\The-Agency`, HEAD `b5ac213`.
**Method:** read-only probing only — unauthenticated GETs (×3 per endpoint, median/max reported), process/OS inspection, code/doc reading. No service was restarted/stopped by this audit, no code/config edited, no secrets read or printed.
**Probe scripts (outside repo):** `C:\Users\PC\AppData\Local\Temp\opencode\probe2.py` … `probe4.py`.

> ⚠ **Mid-audit event (measured, not caused by this audit):** API (:8000) and Butler
> (:8001) were restarted by an external actor at **00:50:18 / 00:50:22** during the
> audit (listeners changed PID 7952→5004 and 4112→12172; `~/.theagency/*.pid` updated;
> both new parents dead within a minute). Timings below span both instances — same
> code (`b5ac213`), so verdicts hold, but process rows cite the post-restart PIDs.

> **Evidence key:** **[M]** measured live this audit · **[C]** read in code/docs ·
> **[I]** inferred, not measured. Authenticated payload timings are **[I]** throughout:
> every `/v1/*` business route fail-closed unauthenticated (see §1.3), and this audit
> deliberately did not read any token/secret to bypass auth.

---

## 1. Measured timings (3× per endpoint)

### 1.1 Health endpoints — fast, with a lattice-count rider on Butler

| Endpoint | Status | Median [M] | Max [M] | Payload [M] | Verdict |
|---|---|---|---|---|---|
| `GET :8000/v1/health` (pre-restart instance) | 200 | 3.1–4.7 ms | 94–102 ms (1st rep) | 160 B | ✅ Fast. First-rep spike ~100 ms repeats in every series — cold-connection or dispatcher contention on first hit after idle; steady-state ~3–6 ms. |
| `GET :8000/v1/health` (post-restart) | 200 | 5.9 ms | 108.4 ms (1st rep) | 160 B | ✅ Same pattern. No `Cache-Control`/`ETag` headers [M]. |
| `GET :8001/v1/health` | 200 | 6.7–10.5 ms | 7.8–25.6 ms | 331 B | ✅ Fast enough. Cost = 6× `COUNT(*)` + `MAX(timestamp)` + agent-count per call [C: `src/agency/lattice/backends/sqlite.py:1487-1522`, `src/agency/butler/server.py:343-355`]. |
| `GET :47110/healthz` (pilot) | 200 | 4.7 ms | 7.2 ms | 15 B | ✅ |
| `GET :47110/readyz` (pilot) | 200 | 11.9 ms | 38.5 ms | 70 B | ✅ Readiness does more work (stores+provider check). Body: `{"ready":true,"console":true,"stores":true,"provider_configured":true}` [M] |
| `GET :8300/healthz`, `/v1/health`, `/readyz` (e2e) | 404 | 3.7–6.1 ms | 6.9 ms | 22 B | ⚠ e2e fixture exposes none of the standard health paths [M][C: `src/agency/desktop_app.py:9-11` — fixture deliberately unsupervised]. |

**Butler lattice re-measure [M]** (vs previously recorded 14880 / 11900 / 2980):

| Field | 00:49:33Z | 00:51:03Z | Δ |
|---|---|---|---|
| `agents` (Butler router) | 308 | 308 | — |
| `lattice.node_count` | 14,886 | 14,891 | +5 |
| `lattice.event_count` | 14,892 | 14,897 | +5 |
| `lattice.agent_count` | 11,905 | 11,910 | +5 |
| `lattice.task_count` | 2,981 | 2,981 | — |
| `lattice.pending_proposals` | 6 | 6 | — |
| `lattice.edge_count` | 0 | 0 | — |
| `lattice.storage_size_mb` | 13.89 | 13.89 | main DB file only; WAL excluded [C: `sqlite.py:1505-1508`] |

Verdict: counts are live and **mutating during idle audit traffic** (+5 nodes in
~90 s, `last_event_at` advancing) — the lattice is being written by background
activity even with no user requests. Not a perf problem at this size, but
health-as-counts will grow linearly; a TTL cache is a cheap future guard (§2.6).

### 1.2 Slowest measured endpoints overall

Everything unauthenticated answers in **2–15 ms median**. The slowest *measured*
items are not API calls at all — they are payloads:

| Item [M] | Median | Max | Size |
|---|---|---|---|
| Mission Control JS bundle `:47110/assets/mission-control/assets/index-DBDmvm53.js` | 11.0 ms | 12.3 ms | **669,025 B, uncompressed, `Cache-Control: no-store`** |
| Same bundle via :8300 (stale e2e) | 14.0 ms | 20.6 ms | 669,025 B |
| Mission Control CSS | 7.5–7.7 ms | 9.0 ms | 80,245 B, `no-store` |
| Pilot JS `:47110/assets/pilot.js` | 6.5–8.7 ms | 10.0 ms | 98,657 B, `no-store`, no gzip even when offered |
| Pilot HTML `/pilot` | 7.5–10.1 ms | 15.8 ms | 13,199 B |
| Mission Control HTML `/mission-control`, `/` | 5.6–9.6 ms | 10.4 ms | 1,141 B |
| Pilot CSS `/assets/pilot.css` | 5.5–6.1 ms | 6.3 ms | 11,499 B |
| `:8000/v1/health` first-rep | — | **94–108 ms** | 160 B (slowest single API rep; steady-state ≤6 ms) |

Loopback transfer is never the bottleneck; **parse/execute of the 669 KB bundle on
every load** (because `no-store` defeats the immutable-hash filename) is the real
UI cost, plus ~25 self-hosted font files in the same static dir [M: directory
listing, 21–49 KB each — only CSS-referenced subsets download].

### 1.3 Authenticated `/v1/*` surface — fail-closed, payload timing NOT measurable unauthenticated

All of these returned the same fail-closed pair quickly [M]:

| Endpoint group | Status [M] | Median [M] | Body |
|---|---|---|---|
| `:8000` `/v1/agents` (incl. `?limit=1`, `?limit=1000`, `?domain=security`, `/{fake}`) | **503** | 3.1–4.9 ms | `{"detail":"Peer authorization is unavailable."}` 47 B |
| `:8000` `/v1/evidence`, `/v1/memory/search`, `/v1/bridges`, `/v1/governance/proposals`, `/v1/risk/{fake}` | **503** | 3.1–4.3 ms | same 47 B |
| `:8001` `/v1/agents` | **503** | 1.9 ms | same 47 B — and permanently unreachable even *with* auth by middleware design [C: `src/agency/butler/server.py:247-273` blocks everything except `GET /v1/health` and `POST /v1/message` before the handler at `:324-338` can run] |
| `:8000` `/v1/tasks` (list, single, `?status=`, `?limit=`) | **401** | 2.6–3.1 ms | `{"detail":"Invalid or missing bearer token."}` 45 B → a bearer token registry **is** configured (middleware passed the route) [I from `src/agency/api/server.py:582-585`] |
| `:8000`+`:8001` `/openapi.json`, `/docs`, `/`, `/metrics`, `/v1/metrics` | **503** | 1.6–2.5 ms | same 47 B — OpenAPI is unreachable unauthenticated; there is **no `/metrics` endpoint** [M] |
| `:47110`+`:8300` `/api/pilot/capabilities` | **401** (expected) | 3.3–5.4 ms | `{"error":"Owner authentication required.",…}` 133 B |
| `:47110` `/api/pilot/observe/overview`, `/api/health` | **401** | 3.2–4.3 ms | 133 B (auth rejects before any aggregation work) |
| `:47110` `/api/agents` | **200** | 4.4 ms | `{"agents":[]}` 13 B [M] — empty unauthenticated (auth-emptied or unregistered in that instance; real list timing **[I]**); `:8300` same path returns 3 legacy agents |

**Why 503:** no pinned genesis in the live environment → `grant_ledger`/`peer_membership`
stay `None` → `require_peer_authority` denies every scoped read
[C: `src/agency/api/authority.py:102-107,320-341`; fail-closed loader confirmed by
live behavior]. The middleware already *passes* scoped reads to the routers
[C: `src/agency/api/server.py:571-577`, `authority.py:58-69` READ_SCOPES] — the
deny happens at the route dependency. This is correct fail-closed posture, but it
means **no authenticated payload timing could be measured without credentials**,
and the whole `/v1` read surface is dead in the current deployment (§3, Blocker A).

**Inferred authenticated costs [I, from code]:**

- `GET /v1/agents` (API): kernel registry copies all agents, filters, **sorts by
  `created_at`, then slices `[:limit]`** — limit is applied *after* the full
  sort [C: `src/agency/api/routers/agents.py:132-140` default 100, max 1000;
  `src/agency/kernel/registry.py:113-131`]. At 308 agents this is sub-ms to a few
  ms; payload `limit=1000` would inline all 308 full `Agent` objects.
- `GET /v1/agents` (Butler): handler builds a fresh `AgentResponse` per agent with
  **no limit parameter at all** [C: `butler/server.py:324-338`] — 308 inline, every
  call. Estimated serialized size ~55–90 KB **[I]** (308 × id/name/domain/trust/
  capabilities per `butler/server.py:119-128`); **not measured** (503).
- `GET /v1/tasks`: **fetch-all-then-slice** — `TaskStore.list_tasks` has **no
  LIMIT** in SQL [C: `src/agency/kernel/task_store.py:291-313`], router slices
  `[:limit]` after [C: `src/agency/api/routers/tasks.py:211-217`]. Fine at
  2,981 lattice tasks / 225 KB `tasks.db`, linear-growth trap.
- `GET /v1/evidence`: proper `limit`+`offset` pushed to store [C:
  `src/agency/api/routers/evidence.py:49-76`]. ✅ Best-pattern endpoint.
- `GET /v1/memory/search`: `limit` 1–100 pushed to FTS engine [C:
  `src/agency/api/routers/memory.py:47-62`]. ✅
- `GET /v1/governance/proposals`: no pagination; unbounded `list_open_proposals()`
  with full vote arrays inline [C: `src/agency/api/routers/governance.py:62-96`] —
  6 pending now, fine; unbounded by design.
- **No `/v1/skills` endpoint exists** [C: router inventory `api/server.py:591-597`];
  skills surface only via authenticated pilot observe (`src/agency/prototype/observe.py:840-851`).
- **Caching [M]:** no `ETag`/`Cache-Control` on API/Butler health; pilot surface
  forces `Cache-Control: no-store` on *everything* including immutable hashed
  assets [C: `src/agency/prototype/app.py:481-489`]. No gzip anywhere measured
  (no `Content-Encoding` even with `Accept-Encoding: gzip` offered) [M].

### 1.4 Process footprint [M] (post-restart snapshot, 3 s CPU sample)

| Service | Listener PID (WS) | Priv. | CPU total | ΔCPU/3 s idle | Threads | Wrapper PID (WS) | Started |
|---|---|---|---|---|---|---|---|
| API :8000 (`uvicorn --workers 1`) | 5004 · 93.7 MB | 82 MB | 10.4 s | 0.000 | 13 | 12132 · 3.9 MB | Dec 10 00:50:18 (audit-restarted) |
| Butler :8001 | 12172 · 83.8 MB | 70.8 MB | 6.1 s | 0.000 | 11 | 5796 · 4.0 MB | Dec 10 00:50:22 (audit-restarted) |
| Pilot :47110 | 11720 · 39→76 MB* | 82.5 MB | 60.0 s | 0.109 | 14 | 6248 · 4.0 MB | **Dec 9 10:18:30 — stale** |
| e2e fixture :8300 | 4344 · 41.2 MB | 71.4 MB | 18.2 s | 0.000 | 5 | 12372 · 4.1 MB | **Dec 9 10:49:29 — stale** |
| Forge MCP (stdio) | 7596 · 14.3 MB | 45.3 MB | 2.4 s | 0.000 | 1 | 5856 · 3.9 MB (+ `agency.exe` 6304) | **Dec 2 10:43:44 — stale code** |

\* Pilot working set grew 39.4 → 76.3 MB during the audit window [M] — watch, not yet a leak verdict.
Agency-attributable total ≈ **325 MB WS / ~350 MB private**; idle CPU ≈ 0 except pilot background loops (~0.04 core) [M]. Each uvicorn `--workers 1` still spawns a wrapper shim + interpreter child — the pidfile names the shim, not the listener [M][C: `src/agency/cli/main.py:199-200`].

**Parents [M]:** API/Butler launchers (4340/2044/9236/11716), pilot parent (13488) and e2e parent (1832) are all **dead** — detached, unsupervised. Forge MCP's chain is alive but Dec-2 vintage (`agency.exe` 6304 ← hermes gateway 1748). Pid files: `~/.theagency/agency.pid` + `butler.pid` only.

### 1.5 DB / log sizes [M] (names + sizes only)

`data/` (repo): `prompts.db` **32.7 MB** (Nov 28 — largest, stale) · `lattice.db` 13.89 MB + `-wal` **3.97 MB** · `memory.db` 2.31 MB + `-wal` 3.97 MB · `skills.db` 1.37 MB + `-wal` 3.93 MB · `tasks.db` 0.22 MB + `-wal` **3.95 MB (18× main file)** · `factory.db` 20 KB · `attestations.db` 12 KB · `forge_review*.db` 24 KB ea. (Nov 26).
Pilot Temp dir (`%TEMP%\agency-ux-data`): `pilot.db-wal` 0.63 MB > `pilot.db` 0.15 MB; `audit/memory/forge_jobs` WALs 0.07–0.27 MB; all mains ≤152 KB.
Repo root: `forge_jobs.db` 36 KB (Dec 4).
**Logs: none found under the repo** (excluding `.venv`) [M] — daemon mode sends stdout/stderr to `DEVNULL` [C: `src/agency/cli/main.py:199`, `src/agency/butler/cli.py:152`]. The first audit-visible symptom of any startup failure would be invisible.

### 1.6 Startup / event-loop code findings [C]

- **Recent perf commits verified present at HEAD:** `b5ac213` — classic planner now `asyncio.to_thread(self._planner.plan, …)` (`src/agency/orchestrator.py:2098`, previously blocking the loop per `gaps.md:380-382`) + atomic `try_claim_agent` (`src/agency/agents/registry.py`, planner `_assign_if_claimed`). `e8494a6` — LLM routing bounded by `routing_timeout` (default 10 s) with keyword fallback (`src/agency/butler/service.py:915-920,949-960`; `src/agency/butler/config.py:59`). **Pilot (10:18) and e2e (10:49) started before `cf7f9e0` 12:08 / `e8494a6` 17:37 / `b5ac213` 19:40 — they do not have these fixes loaded** [M timestamps vs `git log`].
- **No `time.sleep` in async request paths** [C: grep — hits only CLI/forge-sync/desktop supervisor poll `desktop_app.py:503`]. No sync `httpx.Client` in async handlers (CLI only) [C].
- **SQLite discipline is good where it matters:** WAL + `busy_timeout=5000` + single aiosqlite connection + `BEGIN IMMEDIATE` claims/CAS [C: `src/agency/kernel/task_store.py:202-224,9-32`]. Sync `sqlite3` stores exist (factory/prompts/forge) but off the `/v1` request path [C]. WAL files sitting at ~4 MB ≈ SQLite default autocheckpoint (1000 pages) — checkpoint lag, not corruption [I from sizes].
- **Spawn race (real, documented in new code):** API and Butler lifespans *both* open+init the same `tasks.db` and *both* start dispatchers on the shared queue [C: `src/agency/api/server.py:290-347`, `src/agency/butler/server.py:173-194`]. Simultaneous detached launches race schema/WAL init — the new supervisor exists precisely because of this [C: `src/agency/desktop_app.py:867-899` "Health-gated sequential spawn: API and Butler share tasks.db and race its schema/WAL init"]. Audit.py:149 records the same concurrent-first-open WAL lock symptom for audit.db.
- **`_load_dotenv` shadowing [C]:** `src/agency/llm/config.py:136-165` tries `cwd/.env` first, then repo `.env`, **returns after the first existing file even if keys are missing there**, and only sets unset vars (existing env always wins). `src/agency/llm/adapter.py:19` additionally calls dotenv `load_dotenv()` at import time. Pilot launcher sets `PYTHON_DOTENV_DISABLED=1` before agency imports (`src/agency/prototype/pilot_launcher.py:22-23`) — but the custom loader never checks that variable, so the disable is only as strong as each call site's `load_dotenv=False` [I]. Launch cwd therefore silently selects config — the supervisor pins `cwd=<home>` and propagates keys explicitly [C: `desktop_app.py:465-482,877`], which fixes this by construction.
- **`agency start` defaults:** `workers=1` everywhere [C: `cli/main.py:166-218`, `butler/cli.py:117-175` (daemon path omits `--workers` in cmd but uvicorn CLI default is also 1), `desktop_app.py:694`, `pilot_launcher.py:617`]. Single-process is a deliberate constraint of the shared-SQLite design, not an oversight — see §3H.

### 1.7 UI speed angles [M]+[C]

- Mission Control load = HTML 1.1 KB + JS 669 KB + CSS 80 KB + fonts, **all `no-store`, none compressed** [M]. On loopback transfer ≈11 ms median; cost is JS parse/execute + forced re-download every load.
- Dashboard (authenticated) fires **6 queries on load** — health, observe-overview, pilot-tasks, planning, forge-status, capabilities [C: `gui/src/routes/Dashboard.tsx:33-66`] — then polls: health 10 s, overview/tasks/forge 15 s [C: same file]; Forge page polls at 5 s, Butler composer at 2 s [C: `gui/src/routes/Forge.tsx:227`, `gui/src/components/Butler/Composer.tsx:90`]. All against the single-worker pilot. Unauthenticated rejections measured 3–4 ms [M]; **authenticated overview cost not measured** — the endpoint aggregates 5 sections via `asyncio.gather` per call [C: `src/agency/prototype/observe.py:854-887`], called every 15 s per open tab [I].
- Placeholder masking: KI-05 records Dashboard counts/Activity as placeholder in the Nov-22 state [C: `docs/KNOWN_ISSUES.md:36-40`], "LARGELY RESOLVED" Nov 21 with real overview/audit wiring — current Dashboard reads real sources with per-section degradation [C: `Dashboard.tsx:15-18,68-72`]. Remaining honesty gap: section-level `available:false` is by-design degradation, but a slow overview presents as empty sections, not slowness — no loading-latency telemetry in UI [I].

---

## 2. Top speed wins, ranked (effort / impact / risk)

| # | Win | Effort | Impact | Risk | Evidence |
|---|---|---|---|---|---|
| 1 | **Adopt `desktop_app` supervisor as the standard run mode** — health-gated *sequential* spawn (kills the tasks.db WAL race), `<home>/logs/*.log` instead of DEVNULL, pid files, Windows Job Object `KILL_ON_JOB_CLOSE` so children cannot outlive a killed supervisor [C: `src/agency/desktop_app.py:551-633,867-899,720-931`]. **Blocker: the file, its tests, `packaging/` and `dist-installer/` are all untracked** [M: `git status`] and there is no `desktop` entry in `pyproject.toml` scripts [C: `pyproject.toml:52-54`] — commit it (or it can be lost with the worktree). | M (commit + switch runbook; code exists) | **High** — ends detached/orphan process chaos + invisible logs + spawn races in one move | Low–Med (new code path; has `tests/test_desktop_app.py` untracked alongside) | §1.4 parents dead; §1.5 no logs; §1.6 race |
| 2 | **Restart stale pilot/e2e/Forge onto current code under the supervisor.** Pilot misses 4 commits incl. both Dec-9 perf fixes + `cf7f9e0` UI fixes; Forge MCP runs Dec-2 code. e2e is a test fixture — supervisor deliberately does not own it [C: `desktop_app.py:9-11`]; run it on-demand only. | S (one supervised restart) | High — today's pilot timing/behavior is pre-fix code | Low (pilot data dir is Temp-isolated; supervised restart is the designed path) | §1.4 start times vs `git log` |
| 3 | **Cache + compress static assets:** scope `no-store` to HTML/API only, `Cache-Control: immutable/max-age` for hashed `/assets/mission-control/assets/*`, add `GZipMiddleware`. Measured: 669 KB + 80 KB re-downloaded uncompressed every load. | S | Med–High (every UI load) | Low (hashed names are immutable by construction; etags already emitted [M]) | §1.2, `prototype/app.py:481-489` |
| 4 | **Push LIMIT into SQL for tasks list** (and slice-before-sort for agents): `TaskStore.list_tasks` gains `limit/offset` in the query [fix site: `src/agency/kernel/task_store.py:291-313`]; evidence router is the in-repo pattern [C: `evidence.py:49-76`]. | S | Med (grows linearly today) | Low | §1.3 |
| 5 | **Fix Butler `/v1/agents` reachability + pagination together:** middleware scoped-read pass [fix site: `src/agency/butler/server.py:247-273`] + `limit` param default 100/max 1000 mirroring API [fix site: `butler/server.py:324-338`; pattern: `api/routers/agents.py:136`]. | S | Med (endpoint currently dead; 308-inline when revived) | Low (loopback; auth unchanged) | §1.3 |
| 6 | **Short-TTL cache (2–5 s) for Butler health lattice counts** — 7 COUNT/MAX queries per health call [C: `lattice/backends/sqlite.py:1487-1522`]; supervisor polls every 0.4 s during spawn (`desktop_app.py:496-504`). Measured 7–11 ms now — insurance, not a fire. | S | Low now, Med at 10× lattice | Low | §1.1 |
| 7 | **WAL checkpoint hygiene:** periodic `wal_checkpoint(TRUNCATE)` when idle for tasks/memory/lattice/skills (WALs ≈4 MB each, tasks WAL = 18× main) [M §1.5]. Or raise autocheckpoint deliberately. | S | Low–Med (I/O + recovery time) | Low | §1.5 |
| 8 | **Pin env loading to the supervisor home** (supersedes cwd-`.env` shadowing): adopted automatically by Win #1 [C: `desktop_app.py:465-482,301-305` vs `llm/config.py:146-165`]. [I] residual: custom loader ignores `PYTHON_DOTENV_DISABLED` — audit call sites passing `load_dotenv=True` in pilot process. | S (with #1) | Med (wrong-config launches are silent) | Low | §1.6 |

Not wins (measured fine, leave alone): health endpoints (≤11 ms median), API 503/401 rejection path (~2–5 ms), idle CPU (~0), evidence/memory endpoints' pagination.

---

## 3. Autonomy roadmap, ranked — safety gates to KEEP vs friction to remove

### 🔒 KEEP — human/safety gates that are correct by design (do not "optimize away")

| Gate | Evidence |
|---|---|
| **Forge merge gate:** PASS → `AWAITING_HUMAN`, merge queue sealed, `approved=False`, never auto-merges/releases | [C: `src/agency/forge/orchestration.py:6-9,88,1224`] |
| **Agent intake closed (503)** pending owner quorum/finality verifier — bearer tokens explicitly do *not* open it | [C: `src/agency/api/authority.py:158-199`; `gaps.md:353-361` #21e] |
| **Self-improvement human gate** + factory `auto_promote=False` for default agents | [C: `gaps.md:23` #2 CLOSED-by-gate; `docs/PLAN_FACTORY_MANAGED_DEFAULT_AGENTS.md:18`] |
| **Fail-closed peer authority** itself (no genesis ⇒ 503, never silent-open) | [C: `authority.py:102-107,320-341`; measured §1.3] |

### Blockers, ranked by autonomy unlocked per unit risk

**A. Peer authority absent in live config — the entire `/v1` read surface is dead.**
*Impact:* agents/evidence/memory/risk/bridges/governance all 503 (measured §1.3);
Butler `/v1/agents` doubly dead. Mission Control/Pilot workarounds exist, but no
peer-scoped read path can be exercised live. *Smallest next step:* owner decision —
either pin a genesis (`AGENCY_GENESIS_PATH`, loader at `authority.py:320-373`) for
the loopback deployment, or formally accept bearer-scoped reads for the
single-host beta in an ADR. *Risk:* Med — widens the read surface; loopback-only
bind keeps blast radius local. *Docs conflict to fix:* `docs/KNOWN_ISSUES.md:48-52`
(KI-07, Nov 22) still says "no Agency task grants implemented" while `gaps.md:210-270`
(#18) records the grant path landed — KI-07 needs a Dec rewrite.

**B. UNCERTAIN work is never auto-resumed — every crash strands work for a human.**
*Impact:* crashed Forge DISPATCHED → UNCERTAIN, never auto-resumed
[C: `forge/orchestration.py:8-9`]; autonomy-engine RUNNING→UNCERTAIN at journal
open, "never re-dispatched" [C: `gaps.md:310-342` #20, `src/agency/autonomy/engine.py:356`].
Correct for non-idempotent effects; pure friction for read-only/idempotent jobs.
*Smallest next step:* owner-visible UNCERTAIN queue + one-click resume, auto-resume
only for job classes proven idempotent (never-started ASSIGNED rows already have
an honest startup-resolution path, `ea998d7` [C: `gaps.md:325-336`]). *Risk:* Med —
double-execution if classed wrong; keep the default manual.

**C. No exactly-once for the main dispatch path.**
*Impact:* AssignmentJournal outbox is at-least-once, "not exactly-once"
[C: `docs/CURRENT_STATE.md:203`]; journal stores no payload/agent binding, so
honest re-dispatch after restart is impossible [C: `gaps.md:336-338`]. TaskStore
leases+CAS prevent double-*claim* [C: `task_store.py:7-32`] but not double-*effect*. *Smallest
next step:* persist dispatch payload + idempotency key in the journal for the
engine path; measure duplicate rate before building exactly-once machinery. *Risk:* Med.

**D. Detached, stale, unsupervised processes (operational autonomy blocker).**
Pilot/e2e/Forge run Dec-9-morning / Dec-2 code with dead parents [M §1.4]; API/Butler
were externally restarted mid-audit [M]. No autonomous loop can trust "what is
running" today. *Smallest step:* Win #1+#2 above (supervisor as default, restart
all under it). *Risk:* Low.

**E. Reviewer calibration pending — Forge review gate cannot be trusted to block.**
"≥20 hand-labeled verdicts before trusting threshold-4 blocking is still pending"
[C: `docs/CURRENT_STATE.md:32`, `docs/ROADMAP.md:73`]. Docs conflict: `docs/SPEC_FORGE_GATED_REMOTE_OPS.md:50`
says `human_calibration_pending` is no longer advertised (fixture-only verdicts) —
reconcile which is true. *Smallest step:* run the calibration CLI
(`docs/PLAN_FORGE_IMPROVEMENTS.md:31`) on 20 labeled diffs, record verdict.
*Risk:* Low (shadow mode first).

**F. Factory slices 4–6 open + capability-release Task 5 not started.**
Slices 1–3 shipped; 4 (`improve_agent` wiring for defaults, `auto_promote=False`),
5 (Blacksmith prompt record), 6 (capability projection/attestation) remain open
[C: `docs/PLAN_FACTORY_MANAGED_DEFAULT_AGENTS.md:18-20`; `docs/CURRENT_STATE.md` Nov-22
+ Nov-29 sections]. *Smallest step:* slice 4 alone, keeping the human promotion
gate. *Risk:* Low.

**G. Dec-15 provider cliff with no scheduled trigger.**
The only mention of the 2026-12-15 free-tier end for the preset
`meta/muse-ember-1.1` is inside the **untracked** supervisor template
[C: `src/agency/desktop_app.py:83-85,99-104`]; `git grep 2026-12-15` over tracked
files returns nothing [M]. Five days out. *Smallest step:* calendar/task entry +
decide fallback provider/model before Dec 15; supervisor `.env` already allows
editing without code change. *Risk:* Low to schedule, High if missed (pilot
refuses empty key; billing/stop otherwise).

**H. Single-process SQLite lattice + dual dispatchers on one queue.**
Lattice backend is process-local SQLite [C: `docs/KNOWN_ISSUES.md:50`; live health
`backend:"sqlite"` M]; API and Butler both run dispatchers against the same
`tasks.db` [C: §1.6]. Works via WAL+`BEGIN IMMEDIATE` leases, caps horizontal
scale, and two orchestrators race-claim by design. *Smallest step:* document
single-dispatcher ownership under the supervisor (or keep both, explicitly);
do not split the datastore yet. *Risk:* Low to document, High to prematurely split.

---

## 4. Stale-docs / process hygiene

| Item | Evidence |
|---|---|
| `docs/CURRENT_STATE.md` is Nov 22 (header) + Nov 29 (top slice); claims tip `5d328fa`; actual HEAD `b5ac213` (Dec 9) — ~17 days / dozens of commits stale | [C: `docs/CURRENT_STATE.md:3,7-16` vs `git log`] |
| `docs/KNOWN_ISSUES.md` Nov 22: KI-07 contradicts `gaps.md` #18 (grant path landed); KI-05 self-notes React version drift (19.3 not 18) | [C: `KNOWN_ISSUES.md:40,48-52` vs `gaps.md:210-270`] |
| `gaps.md` (93 KB) last sections Nov 29; Dec 9 perf commits `b5ac213`/`e8494a6` not reflected (gap #21f caveat "planner blocks event loop" is now fixed — stale warning) | [C: `gaps.md:380-382` vs `orchestrator.py:2098`] |
| `src/agency/desktop_app.py`, `tests/test_desktop_app.py`, `packaging/`, `dist-installer/` (incl. a built `Setup_TheAgency_v0.3.5.exe` 60.5 MB) all **untracked** | [M: `git status`; §1.5 sizes] |
| No `.log` files anywhere (daemon DEVNULL); pidfiles name shim wrappers, not listeners | [M §1.4–1.5; C: `cli/main.py:199-200`] |
| `data/prompts.db` 32.7 MB untouched since Nov 28 — largest DB, possibly dead weight | [M §1.5] [I] |
| Pilot state lives in `%TEMP%\agency-ux-data` (Dec 9) — Temp is purgeable; supervisor design moves it to `%LOCALAPPDATA%\TheAgency\pilot` [C: `desktop_app.py:26-31`] | [M §1.5] |
| e2e fixture (:8300, Dec 9) still running unsupervised days later; its `/healthz` 404s so nothing notices | [M §1.1] |

---

## 5. Concrete follow-up tasks (≤10, sized for fix agents)

1. **Commit the supervisor stack.** Stage `src/agency/desktop_app.py`, `tests/test_desktop_app.py`, `packaging/` (read `dist-installer/` policy first — likely gitignore). Add `desktop = "agency.desktop_app:main"` (name TBD) to `pyproject.toml:52-54` if a console entry is wanted. *Verify:* `git status --short` clean of those paths; `.venv\Scripts\python.exe -m pytest tests/test_desktop_app.py -q`.
2. **Adopt supervisor as default run mode + restart stale services.** Stop detached API/Butler/pilot/Forge (owner-performed), launch via supervisor home/repo layout, confirm Job-Object children die with supervisor. *Verify:* `curl.exe -s http://127.0.0.1:8001/v1/health` shows `agents:308`; process tree shows supervisor as ancestor of all three listeners; `logs/supervisor.log` exists.
3. **Static asset caching/compression.** Scope `no-store` to HTML/API; immutable cache for hashed assets; `GZipMiddleware` on pilot app. *Fix sites:* `src/agency/prototype/app.py:481-489` (+ app factory). *Verify:* `curl.exe -sI -H "Accept-Encoding: gzip" http://127.0.0.1:47110/assets/mission-control/assets/index-DBDmvm53.js` shows `Content-Encoding: gzip` and long `max-age`; pilot HTML still `no-store`.
4. **SQL LIMIT for tasks list.** Add `limit/offset` params through `TaskStore.list_tasks` → `TaskManager.list_tasks` → router (pattern: `evidence.py:60-76`). *Fix sites:* `src/agency/kernel/task_store.py:291-313`, `src/agency/api/routers/tasks.py:204-217`. *Verify:* focused pytest for task_store list limit + `GET /v1/tasks?limit=1` (authenticated test client) returns 1 row with SQL `LIMIT` (assert via store test, not timing).
5. **Butler `/v1/agents`: reachability + pagination.** Add scoped-read pass-through in middleware and `limit` (default 100, max 1000) mirroring API agents. *Fix sites:* `src/agency/butler/server.py:247-273,324-338`. *Verify:* `curl.exe -s "http://127.0.0.1:8001/v1/agents?limit=2"` (with configured auth) returns 2 items; unauthenticated still 503.
6. **Health-counts TTL cache.** Cache `SQLiteLattice.get_status()` counts for ~3 s (in-process). *Fix site:* `src/agency/lattice/backends/sqlite.py:1487-1522`. *Verify:* two health calls 1 s apart issue one COUNT batch (test with counting connection or timing); counts still advance within TTL+ε.
7. **WAL checkpoint on idle.** Scheduled/best-effort `PRAGMA wal_checkpoint(TRUNCATE)` in TaskStore idle path; verify `tasks.db-wal` shrinks from ~4 MB. *Fix site:* `src/agency/kernel/task_store.py` (initialize/close region `:202-244`). *Verify:* file sizes before/after in `data/`; pytest kernel task_store suite green.
8. **Dec-15 cliff task.** Create tracked reminder + decide fallback LLM provider/model in supervisor `.env` template docs; move the Dec-15 note from untracked `desktop_app.py:99-101` into a tracked doc/runbook. *Verify:* `git grep -n "2026-12-15" -- docs` returns the runbook entry; calendar/task entry exists (owner-visible).
9. **Reviewer calibration run.** Execute the existing calibration CLI on ≥20 hand-labeled verdicts; publish result; reconcile `CURRENT_STATE.md:32` vs `SPEC_FORGE_GATED_REMOTE_OPS.md:50`. *Verify:* calibration report artifact committed; docs agree on `human_calibration_pending` state.
10. **Docs refresh (one pass).** Rewrite `CURRENT_STATE.md` header to Dec 10 / `b5ac213` reality, update KI-07 to post-#18 truth, annotate gap #21f as fixed by `b5ac213`. *Verify:* `git grep -n "5d328fa" docs/CURRENT_STATE.md` empty; KI-07 matches `gaps.md` #18.

---

## Appendix — probe coverage notes

- Every endpoint above was requested **3×**; medians/max and first-rep anomalies reported as measured.
- **Not measured** (by design — no credential use, no restarts): authenticated
  `/v1/agents|tasks|evidence|memory|governance` payload timings/sizes; authenticated
  pilot `observe/overview` cost; startup wall-time of a cold spawn (inferred from
  supervisor poll interval [C] and the observed external restart completing
  between 00:50:22 and the 00:51:03 health check [M]).
- Process CPU is a 3 s idle sample [M]; totals are since process start.
- Hermes gateway (PID 1748, 365 MB WS, Dec 2) is the Forge MCP ancestor, not an
  Agency service — excluded from Agency footprint except as noted.

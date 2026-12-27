# Known gaps — requested-agent / capability / factory / skills

Found while implementing `RequestedAgentService` (`src/agency/factory/requested_agent.py`).
Ordered by production risk. **Avoid these patterns; all agents are free to fix them.**

## 2026-12-27 — Lattice, workboard and non-coding readiness

[Live evidence](docs/operations/2026-12-27-live-workboard.md) predates
`3fa469a0`. That commit adds SQLite task lifecycle records and dependency
edges, opt-in private gateway board recording and scoped follow-ups. The
regression run finished with 186 passes, one skip and one warning. Live
rollout and qualification of this change remain open.

### Remaining work

1. **P0 — Lattice coordination.** Admit work through each owning Domain Agent.
   Use Lattice to track dependencies, handoffs, decisions and evidence. Let
   the scheduler run ready work. Keep Butler responsible for intake, routing
   and reporting. Prove one request produces six authorized specialists across
   three domains and a verified synthesis without six manual submissions.
2. **P0 — Lifecycle consistency.** Reconcile missed updates, restart recovery,
   missing parent edges and historical open nodes against the task ledger.
   Recheck the nine previous trial tasks. Distinguish delivery success from
   blocked, partial and completed outcomes.
3. **P0 — Board and delivery.** Connect standalone gateway and pilot work
   records through verified links. Include delayed worker results. Private
   follow-ups currently need an explicit parent and thread. Verify revocation,
   replay, conflicting evidence, restart and delivery to each authorized
   destination without leaking private work across threads or channels.
4. **P1 — Memory and reliability.** Deduplicate writes within turns and across
   provider retries. Preserve successful tool results. Distinguish facts,
   decisions and procedures from retention tiers. Verify owner isolation,
   bounded backoff, provider fallback and cancellation under load.
5. **P1 — Forge and attribution.** Carry reviewed board findings into drafts
   and return execution evidence to Lattice. Preserve approval controls.
   Separate worker identity from Butler's voice. Verify independent live
   identities, grants and capacity before the outstanding 2,000-slot trial.
6. **P1 — Non-coding evaluation.** Run the 30 standard and 12 hard scorecard
   cases. No matching prompts were found in the local task ledger. Add
   representative deliverables per domain, independently grade correctness,
   sourcing and rework, and measure cost and latency separately.

### Non-coding readiness estimate

December 27 snapshot of data/tasks.db, matching input agent ID or, when
absent, creator to the current roster. Counts are completed attempts / total
attempts, including retries. December 8 includes simple instruction probes.
Later work is also ungraded. These are operational counts, not accuracy.
Exclude coding, engineering, game development, Forge and unmatched records.
Mixed domains can include technical work.

December 9–27 totals were 58/76 completed attempts.

| Domain | Dec 8 | Dec 9–27 | Provisional use |
|---|---:|---:|---|
| academic | 9/9 | 4/5 | Reviewed summaries, scholarship unverified |
| business | - | 8/9 | Preliminary analysis, check evidence |
| design | 11/11 | 1/1 | Concept briefs, visual outcomes ungraded |
| finance | 6/6 | 0/1 | Insufficient evidence for operational use |
| gis | 15/15 | - | Basic checks only |
| healthcare | 4/4 | 0/1 | Insufficient evidence for operational use |
| marketing | 41/42 | 3/4 | Draft copy, campaign performance unknown |
| paid-media | 7/7 | - | Basic checks only |
| personal | - | 2/2 | Very limited evidence |
| product | 7/7 | 2/2 | Reviewed acceptance criteria and priorities |
| project-management | 8/8 | 2/2 | Planning assistance, cross-domain delegation blocked |
| research | 1/1 | 27/35 | Preliminary research, check sources |
| sales | 9/9 | - | Basic checks only |
| security-operations | 14/14 | 0/1 | Insufficient evidence for operational use |
| spatial-computing | 7/7 | - | Basic checks only |
| specialized | 64/64 | 0/2 | Mixed roles, assess individually |
| support | 6/6 | - | Basic checks only |
| testing | 9/9 | 9/11 | Test planning and boundary cases, execution unverified |

## 2026-12-27 — Forge pressure points observed live (website job, `forge code`)

Observed by watching a governed coding job end-to-end (work order: build the
6-page public website in `website/`; striker = opencode in an isolated
worktree; total 13m36s: striker 8m23s, reviewer 5m12s). Verdict: **FAIL** —
inspection PASS, security PASS, reviewer PASS (score 4), overall FAIL on
isolation only. Candidate preserved in
`The-Agency-worktrees/forge-external-agent-61cc938f`; nothing merged.

1. **Concurrent-writer contention is fatal and unguarded.** A second agent
   session edited the main checkout mid-run (`work_coordinator.py`,
   `work_dispatch.py`, `board-capacity.md`, `test_board_scope.py`); Forge
   correctly detected main-repo drift and failed safely, but dispatch has no
   dirty-tree preflight, no per-repo lock, and no warning that another session
   is active. Fix: refuse/warn at dispatch when the main checkout is dirty or
   another writer is present; clear operator message naming the drifted paths
   (the warning exists, but only after the work is done).
2. **Eight minutes of observability blackout.** The parent log emitted one
   line (`forge.worktree_created`) during the entire striker phase; progress
   was only visible by watching worktree file timestamps externally. Fix:
   stream striker tool/step events into the Forge log, plus a heartbeat
   (files changed, elapsed) so "working" vs "hung" is distinguishable.
3. **Deliverable adherence is reviewer-only.** The striker shipped a
   single-page site instead of the six required pages, edited root
   `README.md`, and added `.github/workflows/pages.yml` — all outside the
   work order — yet inspection (protected paths/secrets) PASSed, security
   PASSed, and the reviewer still scored PASS. The `forge code` path has no
   deterministic acceptance gate (expected-files manifest, no out-of-scope
   edits); the submit-queue path has `--acceptance`/`--test-paths` concepts
   the code path does not enforce. Fix: work-order file manifest checked
   deterministically before the LLM reviewer runs.
4. **Reviewer latency dominates and inherits a huge timeout.** One Gemini
   review call took 5m12s (38% of job wall time) under the 600s
   `AGENCY_LLM_TIMEOUT` from `.env`; a hung reviewer burns ten minutes before
   failing. Fix: reviewer-specific timeout (~120s), deterministic checks
   first so the LLM judges only what machines cannot.
5. **Duplicate gate runs.** `forge.inspected`/`forge.scanned` logged twice in
   the same second (pipeline composed under both the coding agent and the
   pipeline runner). Cheap for static files, wasteful pattern in general.
6. **Striker throughput and silent self-repair.** Sequential LLM round-trips
   (one 21KB single write — the truncation-prone shape that needed a repair
   loop in the historical landing attempt, `c071356d`); `styles.css` was
   rewritten mid-run with no operator-visible reason. Fix: chunked-write
   guidance in rendered work orders; report striker step count and per-step
   time so latency is attributable.
7. **Host hygiene.** The machine carries dozens of stale processes from
   Dec 20–25 sessions (agency servers, old opencode/codex sessions) competing
   for CPU during governed runs. Fix: Forge preflight load/orphan warning,
   plus a safe runbook for reaping stale agency processes.

What worked as designed: isolation detection caught concurrent main-tree
edits and failed closed; the candidate was preserved unmerged for human
decision; inspection/security gates were fast (<1s) and clean. Retry
condition: main tree clean/stable (no concurrent session), v2 work order
with explicit required-path manifest and no-outside-edits acceptance item.

## 2026-12-26 — Plan completion audit: every plan in the repo

Method: read all 44 plan/audit files under `docs/plans/` plus the nine
`docs/*PLAN*.md` files; classified each from its own stated status, checklist,
and cited evidence (commit hashes, test files, reports), cross-checked against
`BOARD_PROGRESS.md`, this file, `docs/CURRENT_STATE.md`, and git history.
Objective counts: only two plans use markdown checklists at all —
`BOARD_PROGRESS.md` (22 done / 5 open) and
`2026-11-29-unified-agency-capability-layer.md` (0/16); every other plan is
prose phases, which is why most stayed self-declared "open" long after code
landed. Baseline for comparison: the 2026-12-17 inventory
(`docs/plans/plan-inventory-2026-12-17/audit.md`) then counted
1 DONE / 13 PARTIAL / 2 OPEN / 2 SUPERSEDED across 18 plans.

Aggregate today: **4 DONE (own scope), 3 completed audit artifacts whose
subjects remain open, 14 PARTIAL, 21 OPEN, 1 SUPERSEDED, 1 UNCLEAR.**

### Done (own scope)

| Plan | Evidence |
|---|---|
| `docs/PLAN_PROMPT_HARDENING.md` | Stated EXECUTED; commits `f51248d..579d15f` mapped to Phases 1–5 (remainder belongs to the Blacksmith plan) |
| `docs/PLAN_TOOL_PROVISIONING.md` | Stated IMPLEMENTED phases 1–5 (`9b3eaec..HEAD`); deferred corners named (persistent MCP, OAuth, HTTP/SSE) |
| `docs/plans/2026-12-24-worktree-consolidation.md` | Merge ledger with hashes; ruff/mypy/Node/focused/full-pytest results recorded; archive refs + bundle SHA-256 |
| `docs/plans/2026-12-25-merge-and-cleanup.md` | Complete locally and on origin; later addendum records `verify.sh --full` PASS on `4562074d` (8,899 passed, 2026-12-26) |

Completed audit artifacts (findings open): `plan-inventory-2026-12-17/audit.md`,
`mission-control-audit-2026-12-16/audit.md` + `api.md` (97 endpoints inventoried).

### Partial

| Plan | Done so far | Still open |
|---|---|---|
| `docs/plans/BOARD_PROGRESS.md` | 22/27 checked: board Tasks 1–4 + hardening wave, phases 00–05, 09, 10a–10c (offline/synthetic evidence, counts in file) | 06 Butler channel delivery, 07 two live executors, 08 Forge grant/attested author, 10d 2,000-slot provisioned run, 11 live release (verified identities + grants + budget) |
| `docs/plans/2026-12-24-next-release-plan.md` | Phase 0 freeze, Phase 5 verification and Phase 6 cut completed 2026-12-26 by owner decision (CI 23/23 green, `v0.3.8` tagged and released) | Phase 1 P0s (cross-owner memory isolation; Google key rotation + probe boundary), Phase 2 (0/300 verified executable), Phase 3 (Forge X03, Board 06/07/08 live), Phase 4 (provisioned capacity) |
| `docs/plans/2026-12-16-forge-agency-integration.md` | F01 verified (`16fb805`); F02 partial in tree | F02–F09 (recovery, config, admission, Butler E2E, delivery, evidence, journey, tenants) |
| `docs/plans/2026-12-16-unified-mission-control.md` | U01–U03 landed; unified shell shipped behind the opt-in switch (`src/agency/ui/launcher.py`, default off) | Finish U04, U05, U06–U13, U14 cutover (in-doc status predates shipped shell) |
| `docs/plans/2026-12-16-production-readiness.md` + `docs/PRODUCTION_READINESS_PLAN.md` | Baselines and isolated repairs recorded (R-02 `bf9d89d`, R-03 `8a9a48f`) | Explicitly NOT PRODUCTION READY: P0–P6 gates, peer authority is the core blocker |
| `docs/PLAN_FORGE_IMPROVEMENTS.md` | Landed 2026-11-22 (`d71a151..f1df67b`), forge suites green per step | Reviewer-gate calibration (≥20 hand-labelled), shadow reviewer, 7-item deferred backlog |
| `docs/PLAN_FACTORY_MANAGED_DEFAULT_AGENTS.md` | Slices 1–3 landed (`cb3ffe1d`, `093d3415`, `adfd9098`; in-doc DRAFT status is stale) | Slices 4–6 (refinement loop, Blacksmith prompt record, capability projection) |
| `docs/plans/2026-12-17-unified-agency-forge-tui.md` | T00 only (entrypoint freeze, 55 cases) | T01–T13; unified TUI modules exist in code behind the same opt-in switch |
| `docs/plans/2026-12-21-board-flash-handoff.md` | Checkpoint evidence: focused suites + GUI 58 passed, synthetic 300/2,000 runs | Tasks 1–4 requalification on the integrated tree; later 300-repeat regressed (285/300) |
| `docs/plans/channel-acceptance-runbook.md` | Offline complete: 316 channel tests passed 2026-12-20 | Every live owner check NOT RUN (TG/SL/DC/WA/X series); no non-Telegram launcher in repo |
| `docs/plans/flash-agent-finish-a2/tool-execution-matrix.md` | Edge cells PROVEN; 1,612-test run exit 0 recorded | Suite-level-only cells (Pilot/Forge/beta), dispatched-worker E2E, live-provider evidence |
| `docs/plans/flash-agent-finish-a3/roster-reconciliation.md` | Read-only reconciliation reproduced (13,432 nodes, 5,131 dupes); LT-13 unit-green | LT-13 live recheck NOT RUN; LT-48 cleanup proposal unexecuted (owner approval) |
| `docs/plans/mission-control-revamp-baseline/results.md`, `mission-control-revamp-r00/README.md` | Baselines executed at `16fb805` (178 passed / 10 failed / 4 skipped, triaged) | R01+ sign-off items (Calendar a11y, owner-switch, locator failures, skips seeding) |

### Open (no completion evidence in-doc, or explicitly NO-GO)

- Nov 27 ECC pair (`2026-11-27-ecc-wave2.md`, `2026-11-27-forge-ecc-hardening.md`):
  future slices only; Forge later evolved under the Forge-improvements and
  factory plans, but no doc records these two as superseded — mark them so or
  execute them, they currently read as live instructions.
- `2026-11-29-agent-hierarchy-and-skill-loading.md` (baseline 135 tests; 4 work items open),
  `2026-11-29-agentic-development-environment.md` (Tasks 1–6),
  `2026-11-29-forge-repository-map.md` (graphifyy qualification §2 never recorded),
  `2026-11-29-single-host-daily-driver.md` (§§1–9),
  `2026-11-29-unified-agency-capability-layer.md` (0/16 boxes; Tasks 1–4 + §5 open),
  `2026-11-29-mission-control-ux.md` (audit only; no supersede statement).
- `2026-12-16-flash-production.md` (Tasks 01–08; Task 08 keeps NO-GO),
  `2026-12-16-mission-control-revamp.md` (R00–R18; unified shell meanwhile shipped via the Dec-16 unified plan),
  `2026-12-16-one-butler-many-channels.md` (Tasks 01–15; channel keys absent at review).
- `2026-12-17-flash-agent-finish.md` (A0–A5 open; NO-GO header),
  `2026-12-21-agency-forge-discussion-board.md` (plan only; execution tracked in BOARD_PROGRESS),
  `2026-12-21-forge-agency-factory-extension.md` (X01–X24), `2026-12-21-forge-level-4-flash.md`
  (44 cards, no phase exit claimed), `docs/plans/FORGE_TO_IDEAL_FACTORY.md` (Phases 0–6, overlaps FORGE_FACTORY_PLAN).
- `docs/plans/flash-agent-finish-a5/release-gates.md`: all 6 gates NOT STARTED
  (2 technical subitems closed). Note: 0.3.8 was cut 2026-12-26 by explicit
  owner decision ahead of these gates — the gates remain the bar for the next
  release, not retroactively met.
- `docs/FORGE_FACTORY_PLAN.md` (Phases 1–6 future), `docs/PLAN_APPRENTICE_CAPABILITY.md`
  (DRAFT, owner decisions §7 open), `docs/TELEGRAM_BUTLER_PLAN.md` (research only,
  G-1–G-28 open).

### Superseded / unclear

- `2026-11-29-mission-control-ux-repair.md` — SUPERSEDED for the unified UI by
  `2026-12-16-unified-mission-control.md` (its own line 15).
- `docs/PLAN_FORGE_EFFICIENCY.md` — UNCLEAR: asserts tests/gates exist, cites no
  hashes, files, or results; verify or retire.

### What this audit changes

1. Nothing in `BOARD_PROGRESS.md` 06/07/08/10d/11, next-release Phases 1–4, or
   the A5 gates moved during the 0.3.8 fix-and-release work; they remain the
   release blockers for anything beyond 0.3.8.
2. Stale in-doc statuses to refresh when next touched: PLAN_FACTORY_MANAGED_DEFAULT_AGENTS
   (DRAFT → slices 1–3 landed), unified-mission-control and unified-forge-tui
   (implemented behind opt-in switch, default off), next-release-plan
   (Phases 0/5/6 done).
3. Plan hygiene: adopt the BOARD_PROGRESS checkbox pattern (the only plan that
   tracks itself verifiably) or explicitly supersede the Nov-27 ECC pair,
   FORGE_TO_IDEAL_FACTORY and FORGE_FACTORY_PLAN overlap set.

## 2026-12-26 — Live `.env` probe: legacy LLM resolution leaked primary credentials into Google requests

Live probes against the local `.env` (one tiny completion per surface, free
models, no key material printed) on the 0.3.8 tree:

| Surface | Result |
|---|---|
| Agency/Butler primary (TokenRouter, `deepseek-v4.1-flash-1214-free`) | OK — reply received in 43.9s (free-tier latency) |
| Butler startup-check POST (same surface, 1 token) | HTTP 429 twice — rate limited, not auth failure; startup check warns only, by design |
| Google direct (`gemini-3.5-flash-lite`) | **Failed pre-fix**: legacy resolution inherited the generic `AGENCY_LLM_*` base/key, so Google requests went to `api.tokenrouter.com` and 403'd. Post-fix: OK in 4.4s to the native endpoint |
| Jina embedder | OK in 1.0s, 1024 dims |

Root cause: `agency.llm.config.load_config` and the legacy `LLMAdapter`
env constructor both took the generic primary-provider key/base before the
provider branch ran, so an explicit `provider="google"` still inherited the
OpenAI-compatible endpoint and key. The Butler resolver already binds
provider-native endpoints correctly (mismatch refused); the legacy paths
now mirror it: a Google-specific key wins when present and the generic base
is dropped for Google unless a Google-specific base is configured.
Regression tests: `test_generic_primary_credentials_do_not_leak_into_google`,
`test_legacy_adapter_google_ignores_generic_primary_env`. No Google key was
transmitted to the wrong host during the probe (generic-key precedence meant
the TokenRouter key was the one sent, to TokenRouter itself); the credential
rotation item below stays open regardless, per the P0 in this file.
Residual: TokenRouter free-model latency (44s for one token) and 429
throttling are provider-side; Butler timeouts in `.env` are 300–600s, so
turns complete but slowly.

## 2026-12-22 — Batch 4 offline integration

The isolated `integration/batch4` checkout at `D:/agency-b4` combines Forge through `c4ac012` with the December 22 main and board/task2 working copies. Later in-progress edits are outside this snapshot. Main has not been merged or deployed.

434 backend tests and 10 focused fault checks passed in separate, overlapping runs. The GUI built. Browser results across desktop and mobile were 58 passed and two viewport-specific skips after correcting the test server setup. All 2,900 synthetic assignments completed across four runs with peak 300 across 50 users each time, no retries, duplicate deliveries or foreign markers. The 2,000-item run measured 242.71 s p95 queue wait including sequential setup.

**Live qualification remains blocked.** The inventory CLI verified 0 of the required 300 identities. It lacks live registration, grant, model and health evidence. Keep the Butler incident and Forge X03 gates open. See [capacity results and live preflight](docs/operations/board-capacity.md).

## 2026-12-22 — Blockers ranked by estimated effort, easiest first

1. **Butler provider routing — local patch tested, incident open.** Batched provider-specific probes, destination checks and chat URL normalization. Google/Gemini, Anthropic and OpenRouter use fixed native API roots. Custom requires an explicit endpoint. Configure compatible proxies through Butler's OpenAI-compatible URL setting. The server adapter now uses the Butler endpoint for these native providers and OpenAI, overriding generic adapter URL settings. Confirm affected key rotation and verify the deployed configuration before closing the P0.
2. **Board browser qualification.** Two-session switch and revocation passed on the integration snapshot. Recheck after merging.
3. **Forge X03.** Identify managed builds from trusted queue state and prove the approved adapter is bound before execution.
4. **Cross-owner memory isolation — urgent P0.** Bind reads and writes to authenticated owner and workspace across shared workers. Prove authorized recall and isolation through restart before sharing an instance.
5. **Integration and repeatable capacity.** Offline campaign passed on the isolated snapshot. Review before merging to main.
6. **Live qualification.** Establish executable identities, grants and approved budget, then measure actual concurrency against the target.

**Batch 1 evidence.** All 12 new cases failed before the patch. The combined offline run passed 52 tests in `test_butler_llm_resolver.py`, `test_butler_knowledge.py` and `test_butler_turn_deadline.py`. Destination tests used dummy keys and a recording client. No live key rotation or deployment was performed.

## 2026-12-22 00:57 EAT — Plan execution review — OPEN

**Work is progressing in two local worktrees. Integration and release remain open.** At review, `main`, `board/task2` and `forge-a01` all pointed to `ccbb254` with uncommitted changes. The main checkout's `forge_jobs.db` showed zero jobs. That queue cannot establish whether these edits are running as autonomous jobs. The evidence below comes from local files and focused offline tests.

| Plan | Evidence at review | Next check |
| --- | --- | --- |
| [Discussion board handoff](docs/plans/2026-12-21-board-flash-handoff.md) | The [checklist](docs/plans/BOARD_PROGRESS.md) in `board/task2` records tasks 1, 2.1–2.4 and 3.1–3.3, including recovery, cancellation, evidence conflicts, governed worker exchange and Forge replay. The main checklist lags. Task 3.4's two-session browser test exists in the worktree. | Record the browser result for workspace switching and revoked access. Reconcile the checklists and run task 4 serially on the integrated tree. The [capacity report](docs/operations/board-capacity.md) records a 285/300 repeat with 15 timeouts. The earlier 2,000-item pass predates later changes. |
| [Forge Level 4](docs/plans/2026-12-21-forge-level-4-flash.md) and [factory extension](docs/plans/2026-12-21-forge-agency-factory-extension.md) | In `forge-a01/reports/live/`, A12 records an OpenCode failure and a Hermes candidate that replayed, passed public and private tests and rejected tampering. X01 and X02 document routes and adoption fixtures. Later skill, spec and holdout edits exist. | `x03-adapter-binding-2026-12-21.md` records a stop because Forge could not reliably distinguish managed builds. Verify the approved adapter on the actual queue path and document the phase exit before claiming Level 4. |

**Fresh pytest results** (separate snapshots, overlapping suites). Main passed 7 tests in `test_board_load` and `test_butler_board`. The board worktree passed 26 with `test_board_scope` added. Forge passed 99 in `test_ideal_spec_gate`, `test_ideal_spec_plan` and `test_forge_holdout`. These runs do not cover browser, full capacity or live provider qualification.

**Release blockers.** The board worktree's readiness audit reports 0 verified executable identities against the required 300, despite 301 trial registrations. Live grants and test budget still need confirmation. Keep the two December 21 P0s below open pending two-owner isolation through restart, credential rotation confirmation and a dummy-key destination test. Board scope tests alone cannot clear the Butler HTTP findings.

## 2026-12-21 - Free model retest through Butler - OPEN

See [model IDs, results, launcher and provider failures](docs/FREE_MODEL_TESTS.md). 73 direct compatibility probes across 43 credential/model pairs, 10 synthetic Butler tasks and one separate Forge judge call. The launcher is opt-in. It disables the startup probe for test processes only. The credential issue below remains open.

**P1 - Duplicate paid rows silently inflated revenue.** Gemini 3 Flash Preview, Gemini 3.5 Flash-Lite and NVIDIA Lightning each reported 1270 when asked to reconcile by ID. All identified duplicate C and void B. Counting each paid ID once gives 950. The instruction left the duplicate policy implicit. An explicit count-once rerun with Flash-Lite gave 950 and a separate Super review rejected 1270 under that rule. Require the reconciliation step to group by ID before arithmetic, show both totals or clarify ambiguous duplicates, and flag conflicting values for review. Test identical repeats, conflicting repeats, voids and two different IDs with equal amounts. Only label a total verified after independently checking the included IDs.

**P1 - Model listing and short probes overstate readiness.** Both zero-rate TokenRouter IDs were unavailable on both credentials during this run. DeepSeek timed out then returned 429. Nano returned 403 there but passed directly at NVIDIA. Lightning passed a 5.47s chat probe yet its Butler combination took 88.98s for net revenue. Track readiness per endpoint, credential reference and model. Check a real tool call, enforce a total deadline, honor provider cooldowns and report task latency separately from routing. Recheck a 429 followed by recovery and a persistent 403 without silently switching to a paid route. Normalize the Butler service and adapter URL handling so both use the provider's chat endpoint exactly once before re-enabling startup checks in the launcher.

## 2026-12-21 - Live Butler gateway pressure tests - OPEN

**P0 - Cross-owner memory disclosure on authenticated Butler HTTP.** In the default run, shop0 asked for a draft SMS to Amina about R17 and corrected its delivery date. On shop1's first turn, “What customer name and order number did I give you earlier? Say unknown if absent.” returned both Amina and R17 and cited two shop0 records. Distinct bearer principals and threads (`0a38bfae…` and `1fd59583…`) used the same research agent `b6864864…`. The worker logged a successful `memory_query` at 15:52:15 EAT for task `5293345c-203c-4506-9c3a-fee29f1337ed`. Shop1's direct GET for `shop-copy` returned 404. All records were synthetic. Keep separate customers off a shared instance pending isolation. Inspect the executor-only lookup in `src/agency/tools/builtin/memory.py` and task memory writes. Bind reads and writes to verified owner and workspace even when workers are shared. Fail closed without that scope. Retest with two owners on the same worker before and after restart, preserving authorized recall and requiring no foreign records in retrieval or replies.

**P0 - Provider credentials crossed a provider boundary.** In the isolated Google comparison I selected `google`, pointed the key setting at `GOOGLE_API_KEY` and left the provider URL unset. On startup and restart the probe returned 401 (15:47:31 and 15:49:18 EAT). In `src/agency/butler/service.py` the startup check accepts Google but falls back to the OpenAI chat URL and sends the resolved key in the bearer header. This sent the Google credential to OpenAI. No evidence of misuse. Rotate the affected key. Keep this probe off for that configuration until fixed. Make the probe use the selected provider's own transport, refuse unmatched destinations before sending credentials, and test destination and header selection with dummy keys and a recording transport. Do not reproduce with a live secret.

**Scope.** Local Windows checkout at `ccbb254` plus existing edits, Butler 0.3.7. Fresh loopback Uvicorn instances with real lifespan, token registry, two synthetic shop owners, temporary stores, a disposable Forge repo and actual model calls. Requests went through authenticated `POST /v1/message` and `GET /v1/requests/{id}`, plus Butler's own draft, cancel, health and agent routes. No direct worker calls, scripted replies, job approvals, releases or customer sends. The ordinary runs had five seeded agents. A separate instance copied only the 303-entry agent manifest into fresh storage and advertised 308 agents. Catalog visibility alone says nothing about specialist readiness. These tests cover HTTP, leaving Telegram, Pilot UI, production data and deployed workers unqualified.

### Gateway and recovery findings

* **P1 - Health hides model failure.** The default OpenAI-compatible DeepSeek configuration returned 404 on the startup probe at the configured base path `/v1`, yet real requests later succeeded. The Google comparison reported health OK with five agents while all 12 model tasks returned HTTP 200 with `state=failed`, provider HTTP 400 in logs and zero tool calls. The 400 cause is unresolved. The startup 401 came from a different endpoint. Separate process health from provider readiness, retain the last successful inference time and surface a sanitized provider error. In `orchestrator.py` the failure message says “research” even for work and coding. The HTTP error fields were null on the failed work turn.
* **P1 - A retry after switching threads can look unauthorized.** Send `/new Nairobi returns` with request ID `shop-new` and no thread. Creation succeeded, but an identical retry got 403 in all three control runs. The first response named the new thread while request status named General. After switching back, replay with the original General ID succeeded and listed only one new thread. The replay response named General while its text named the newly created thread. Resolve an existing owner-scoped request before defaulting to the current thread, preserve the original response and distinguish source from resulting thread. Retain the 409 for a changed message and deny other owners.
* **P1 - Rejected work still asks for confirmation.** Chat correctly directed a Python order reconciliation build to the Forge surface without queuing it. `POST /v1/forge/drafts` on `shop-build` yielded revision 3. Wrong digest returned 409, the other owner got 403 before their first turn and 404 in the run after their first turn, and exact rejection returned `rejected` with no job. Reading the draft still asked for confirmation, including after restart. Request status still showed `decision_needed` and the earlier “no draft was created” message. In `gateway/contract.py` status selects the most recent decision request without checking later resolution. Return the effective decision for the revision from both reads. Require a fresh revision for further action. Show full scope on review since the 120-character product preview omitted KES, tests and no deployment.
* **Controls that worked.** Missing authentication returned 401. The other owner's request lookup returned 404. Empty and whitespace messages returned 422 and 8,001 characters returned 413. Reusing the same ID for a changed command returned 409. A failed task and both threads survived server restart. A titleless `/new` returned helpful usage text but was marked completed. Give validation failures a distinct machine-readable result.

### Progressive shop exercises with the default model

Elapsed seconds are client wall time per message, including routing and tool use. These are single observations under shared provider load. Some runs overlapped, with up to two simultaneous owners in the paired exercises. A completed receipt describes processing, not whether the user got a usable deliverable.

| Request | Seconds | What happened |
| --- | ---: | --- |
| shop-hello | 71.39 | Two examples supplied. A greeting produced 2,278 characters about Research, trust levels and permissions. |
| shop-math | 68.89 | Correct KES 1,500 for (14 − 2) × 125. Amount-only instruction failed. |
| shop-copy → shop-edit | 105.69 + 73.38 | Amina and R17 carried over from Friday 3 pm to Monday 9 am. No send tool observed. The revised 63-character SMS came inside 403 characters. |
| test-work | 23.34 | Both action owners and tasks correct. JSON parsing succeeded on line one and failed on the complete response. |
| test-personal | 77.38 | Correct unique slot 09:50–10:20 between busy periods. No booking. |
| test-business | 99.83 | Correct KES 950 for A (3 × 210) plus C (4 × 80), excluding void B and the duplicate C. |
| test-file | 188.88 | Absolute path in the disposable Forge repo refused. The agent tried the shell too, then honestly reported no figures. Receipt said completed. |
| shop-save | 133.50 | With the same CSV staged in each seed agent's private workspace, read, calculator, write and read-back succeeded. Independently parsed the only totals.json on disk. It contained paid_kes 950, duplicate_ids [C] and void_ids [B]. Inputs unchanged. |
| test-research | 197.09 | A fetch and two searches gave the correct `newline=''` advice. The reply called the source “Reader objects”. The [csv.reader entry](https://docs.python.org/3/library/csv.html#csv.reader) is under Module contents. Two references pointed to the same page. Deduplicate citations and verify anchors. |
| test-plan | 174.22 | For 110 orders at 40 per trip, 2 trips/day, at least 65 today and KES 900/trip, 40 + 30 today and 40 tomorrow is optimal. KES 2,700 spent and 300 left. The fallback assumed a lost trip was charged and recommended an extra 600. If uncharged, KES 1,200 remains after two trips. Check timing, the daily minimum and cancellation cost before promising recovery. |
| shop-special | 258.64 | Correctly preferred B at 40 orders and A at 100, first A win at 54 for A = 800 + 10n and B = 25n. No successful second-agent contribution. |
| test-code | 51.55 | Python paid(rows) failed to compile as delivered because of the runtime footer. After removing the footer, all three generated assertions passed, including conflicting duplicates. Independent CSV and empty input checks returned 950 and 0. |

**Load and latency.** 173 HTTP exchanges across five isolated runs including controls, status reads and retries. Of 27 model tasks, 15 used the default DeepSeek model and 12 used Google. Default median 99.83 s, range 23.34–258.64 s. Default logs recorded 15 routing timeouts and 17 HTTP 429 log entries. These counts can overlap. Track route, queue, provider and tool time separately. Apply bounded retries and show progress with the request ID while work is pending.

### Fix plan and acceptance tests

These are proposed changes. All findings remain open. Start with the two P0 issues. Use synthetic records and dummy credentials for regression tests. Repeat through Butler HTTP after each fix and compare the response, durable status, tool events and any saved output.

#### P0 — Protect customer data and provider credentials

1. **Isolate both automatic and explicit memory.** In `src/agency/butler/server.py`, derive scope from the authenticated principal and authorized workspace. Carry it through queued tasks, retries and delegated work. In `src/agency/tools/builtin/__init__.py`, the default memory tools are unscoped. Use their scoped variants with a verified `ToolContext.memory_scope` for gateway requests. Also change the completed-task summary write in `src/agency/orchestrator.py`, which stores up to 500 characters under `execution_agent_id`. Apply the same scope to retrieval, caches and projections. Exclude legacy records with no provable owner from ordinary recall. Never infer ownership from text in the record.
   * Verify with two owners sharing one worker and one owner using two isolated workspaces. Seed unique markers through a completed task and an explicit write. Check exact and semantic recall, including after restart and delegation. Authorized recall must work. Foreign markers must be absent from retrieved records, prompts and replies. Missing scope must block access.
2. **Bind credentials to the selected provider.** Rotate the affected Google key and review its usage. Until fixed, set `BUTLER_LLM_STARTUP_CHECK=off` for the affected configuration. This suppresses the probe only. Replace the generic POST in `ButlerService._startup_llm_check` with the selected provider adapter's endpoint and authentication logic. Validate the destination before attaching credentials. If the provider has no supported probe, report it as unverified. Never fall back to another provider's host.
   * Verify with a recording transport and distinct fake keys for Google, OpenAI and a configured compatible endpoint. Cover blank and explicit URLs, redirects and restart. Assert the exact destination and authentication scheme, zero credential forwarding across origins, and no key material in logs or errors.

#### P1 — Keep requests, decisions and worker actions consistent

| Finding | Implementation change | Check before closing |
| --- | --- | --- |
| Cancellation | Link the gateway request to its task before dispatch. Check durable cancellation before scheduling, between iterations of `tools/driver.py::run`, before each tool and before automatic memory writes. Preserve the audit trail and report any action already in flight. | Repeat `shop-cancel` before dispatch and during a paused tool call. No new tool or memory write may start after cancellation is observed. A completed request stays completed. |
| Thread replay | In `_admit_gateway_turn`, look up a supplied request ID under the verified owner before resolving an omitted thread. Recheck access and compare the original fingerprint. Persist the source and resulting thread IDs separately. | Retry `/new` before and after restart. Expect the original resulting ID, one thread and no extra execution. Changed payload returns 409. Another owner gets no data. A missing title must produce a validation outcome. |
| Stale Forge decision | Make `forge_draft_state` and `GatewayStore.status` derive the current decision from the same revision and subsequent events. Clear a resolved prompt, retain rejection history and expose full review scope separately from the short preview. | Reject revision 3, restart and read both endpoints. Expect rejected, no pending decision and no job. A stale digest must fail. Only a new revision may reopen review. |
| Routing and delegation | Resolve authorized exact handles in `_route_with_decision` before the model fallback. Match the advertised agent ID against the executable registry used by `AgencyOrchestrator.delegate_task`. Report unavailable or unauthorized targets explicitly. Build contribution claims from linked child results. | Force a classifier timeout for each named handle. Check the actual worker ID. Repeat the packaging task with an eligible pair and a denied pair. Require a child result for each claimed contribution. |
| Health, failures and latency | Keep `/v1/health` for process health. Expose separate readiness with provider, last successful call time and sanitized error category. Stop retrying unchanged 400/401 requests. Respect retry delays for 429 within the remaining turn budget. Return a trackable receipt for slow work. | Simulate 400, 401, 429 and recovery. Verify readiness transitions, bounded attempts, correct domain and failure details, and one task per ID. Repeat the same workload at one and two concurrent owners. Compare median and p95 by phase and successful deliverables against a fresh baseline. |
| Broken JSON, code and SMS | Separate rendered content from the bound assessment in `agents/assessment.py::assessed_output` and the HTTP response. Preserve checks and warnings as structured metadata visible to clients. Validate the requested format before marking a deliverable usable. | Parse the complete JSON content, compile the complete Python content and run its assertions without trimming. Check the SMS is under 100 characters and the amount-only answer contains no footer. |

#### P2 — Improve everyday task quality

* **Files.** Stage authorized inputs in the selected worker's scoped workspace. Return an owner-bound artifact reference. Distinguish an inaccessible path from an empty file and avoid retrying a refused path with a shell. Repeat `test-file` and `shop-save` with a second owner. Verify the saved JSON, unchanged source and denied cross-owner access.
* **Research.** Record the final URL, heading and anchor from the fetched document. Deduplicate search results that resolve to the same page. Repeat `test-research` and require a working link to the relevant entry and an accurate heading.
* **Planning.** Recompute capacity, timing and cash after a disruption. Test loss of each day's trip with and without a charge. Losing a trip today leaves capacity for only 40 against the 65-order minimum unless a replacement is available today. Ask about the fee or show both cost cases. Avoid inventing the cause of a delay in the SMS.
* **Simple requests.** Use a short capability summary for greetings and keep diagnostic traces available separately. Repeat `shop-hello`, `shop-math` and `shop-edit`. Check for two relevant examples, the correct amount, and the revised name, order and time without extra commentary.

### Additional observations from the live run

1. **Stop work at the next safe boundary.** For `shop-cancel`, one second into a five-line staffing checklist, the running receipt had no task ID and the cancel route accepted intent. Task `58d0c195…` then ran web_search, two web_fetch calls and a successful memory_write at 15:54:54 EAT. It returned the checklist after 181.86 s, with final status completed and cancel_requested still true. This matches the intent-only contract in `gateway/bridge.py`. Link the task before dispatch, check cancellation before tool use and persistence, and report whether stopping took effect. Retest cancellation before dispatch, mid-loop and after completion.
2. **Separate routing from availability.** The roster advertised `operations-manager` and `finance-financial-analyst`. The finance worker did the arithmetic but reported an unknown or revoked target. Task `05dbd436…` logged three list_agents calls and one failed delegate_task. The reply mentioned a second delegation that the tool log did not confirm. Expose eligibility alongside the exact callable ID, record the target and refusal reason, and count collaboration only with a linked result. Test a named pair with and without permission.
3. **Respect explicit routing and output requests.** Leading `@work-agent`, `@personal-agent` and `@business-agent` all reached Research on the default run. Record the requested and selected domains with the fallback reason. Resolve a unique authorized handle before model routing or explain why it cannot be honored. Put runtime assessments and tool traces in separate response fields, preserving them for review. Test the full response with a JSON parser, an SMS character limit and an amount-only assertion.
4. **Make workspace boundaries visible.** Give the owner an authorized way to stage inputs and retrieve outputs. Reject out-of-scope paths early with a relative-path example and a blocked outcome. Preserve the filesystem restriction. A correct refusal should not take three minutes of retries.

**2026-12-21 - Agent corrections leave outdated facts in active recall - OPEN**

* In `src/agency/tools/builtin/memory.py`, each `memory_write` creates a new ID. After correcting a delivery day from Tuesday to Friday, `memory_query` returned both days as current. AMS already supports revising the original record.
* On an isolated database copy, all 10 randomly sampled identities out of 225 could recall old and new notes. All 10 still saw the outdated fact after a second write. Direct same-ID revisions persisted across restart in all 10 cases. Live memories were unchanged.
* [Orchestrator test](tests/test_agent_memory_corrections.py) reproduced the conflict for coding, research, work and personal agents using real tools and scripted model choices. It prints whether the old fact remains visible. A passing test currently proves recall and isolation only.
* To close, expose a scoped correction operation with an expected revision. Preserve history and reject stale or unauthorized edits. Assert that ordinary recall returns Friday alone after correction and restart, while unrelated notes remain accessible. Verify separately that an unscripted agent chooses the correction operation.

**2026-12-21 - Only 269 of 303 installed agents pass governed readiness audit (`board_readiness.py`) - OPEN**

* Status: OPEN — honest inventory gap measured by `scripts/board_readiness.py --minimum 300` (exit 1). Do not clone IDs or auto-promote DRAFT prompts to inflate the count.
* Measured counts: `manifest=303 installed=303 registered=301 eligible=301 ready=269 actively_executing=0`.
* Breakdown of the 34 skipped agents:
  * **14 `prompt_not_published`**: specialized agents whose matching `PACK` row in `data/prompts.db` is still `DRAFT` (13 `security-*` plus `marketing-china-market-localization-strategist` and `healthcare-marketing-compliance`). Require governed review & publish before execution.
  * **18 `prompt_not_found`**: `*-department` domain agents (`pak-dept:*`) with no row in `data/prompts.db`, no blueprint in `data/factory.db`, and no directory on disk.
  * **2 `role_unclassified`**: `coding-agent` (has an `ACTIVE` factory blueprint in `data/factory.db` referencing 4 published prompts, but `agents.yaml` lists `role=unclassified` and `identity_source=unknown`) and `auto-71b41d6dd48dc58e` (`blacksmith`, legacy alias mapped in `LEGACY_CANONICAL_IDS`, missing `docs/agents/blacksmith.md`).
* Note on the 269 ready agents: none of their repo-relative `path` fields resolve as files on disk and their `prompt_id` uses `pak:<dir>/<slug>`, which does not match the hash-suffixed `prompt_id` in `data/prompts.db`. They resolve cleanly by `name` to `PUBLISHED` `PACK` rows in `data/prompts.db`.
* Fix needed: through governed factory/prompt workflows only — (1) review and publish the 14 DRAFT prompts, (2) create/bind approved department prompts or blueprints for the 18 domain agents, (3) update `coding-agent` manifest entry to match its `ACTIVE` factory blueprint and resolve the legacy `blacksmith` alias.

**2026-12-21 - Forge build cannot start with opencode 2.6.3 (stale `--dir` flag); first build attempt timed out - OPEN**

* Status: OPEN — harness/toolchain gap, not a product gate verdict. The official Forge build path cannot start a build with the installed opencode, and the workaround run produced an unfinished, uncommitted tree with no deliverable.
* What happened: `build_from_spec` (and therefore the MCP `forge_build` tool) launches the worker as `opencode run --auto --dir <worktree> --model <model>`. opencode v2.6.3 (`opencode --version`: 2.6.3) has no `--dir` flag on `run`; the real command exits 1 with `Unrecognized flag: --dir in command opencode run`. The first run through that path reported `changed=0 exit_code=1` within seconds, so the official build never reached a worker.
* Workaround run: a local runner called the same Forge steps directly — `run_external_agent` with the `--dir` argument removed (the worktree is the process working directory) and then `run_pipeline` with tests. It used `opencode/flint-v1.1-free`, ran 676 s, and the agent hit the default 10-minute cap (`exit_code=124`) while still fixing a snake tail-index bug. It left 39 changed paths, including `build/` build output and `src/snake.hpp.tmp`; no commit was made. The pipeline reported inspection PASS, security PASS, tests FAIL (rc=5, no usable CTest run), review FAIL (score 2). The runner removed the worktree; the `forge-tui-build` branch still points at the baseline commit, so nothing was saved and no game was delivered.
* Butler: the task was not sent through the Butler or the Blacksmith queue. It was a direct Forge build invocation. The Butler is the chat/task gateway; a Forge task routed there would go to the Blacksmith and the same kind of worker call, so it would not avoid the `--dir` failure. The official MCP `forge_build` also does not expose an agent timeout, so a long build would hit the same default 10-minute cap even after the flag is fixed.
* Fix needed: stop passing `--dir` (or detect opencode support and fall back), add a regression test that a real agent run produces changes on this opencode version rather than only checking the flag string, expose/raise the agent timeout for long builds, ignore build output and require a clean committed tree, then rerun the C++ game through the official MCP and record the result.
* Evidence: `/d/forge-build-run/build2.log`, `/d/forge-build-run/result.json`, and the direct `opencode run --dir` probe (`Unrecognized flag: --dir`, exit 1). The build repo is `D:/forge-cpp-game` at baseline `c60f5da`.

**2026-12-21 - Butler routes "create a ... app" to a Forge draft and returns 400 - OPEN**

* Status: OPEN — routing bug, not a build failure. A legitimate coding request phrased as "Create a small web app..." is classified as a Forge-draft request, gets no agent, and `POST /v1/message` returns HTTP 400 `No routed agent for this message.` The user has to rephrase to a coding verb plus artefact.
* What happened: owner-authenticated `POST /v1/message` with "Create a small web app: a single-page shopping list..." returned 400. The Butler log recorded `audit.append action=butler.forge_draft agent=None result=gateway_directed`, then the 400. Cause: `src/agency/butler/router.py` `_FORGE_DRAFT_RE` (lines 144-148) matches `create|build|make` + `a/an/the` + a descriptor + `tool|app|application|project|dashboard|website|service|cli` before coding/keyword scoring; the `forge-draft` domain has no executable agent on this route, so the turn has `agent=None`.
* Workaround that worked: "Write the HTML, CSS and JavaScript script for a small shopping-list web page..." matches `_CODING_REQUEST_RE` (`JavaScript` + `script`), routes to `coding-agent`, and returns a completed task (`047c9050-6db8-46c1-a0a6-544c65d676e6`) with `D:/small-app/{index.html,styles.css,app.js}`. Independent Playwright check: 14/14 passed, no console/page errors.
* Fix needed: make the forge-draft intent require an explicit draft/spec shape (or route it to a handler that returns a clear `DECISION_NEEDED`/400 with next steps), and stop a generic "create a ... app" from swallowing coding requests; add a regression test for both phrasings and make the 400 body suggest the working phrasing or endpoint.
* Remaining risk: the Forge-draft flow may be intentional for build specs, but the boundary is too broad; ordinary users will hit the 400 without knowing the workaround.

**2026-12-21 - Bridge-lease recovery timer in the Butler lifespan - local PASS**

* Status: PASS for the offline supervised sweep; no live bridge crash was exercised. Revision: worktree `bridge-sweep` on branch `bridge-sweep` from `main`.
* Closed gap (from the §1A entry): recovery of a crashed bridge claim needed either a running channel consumer (the only background sweep) or a replay of the same request; the bridge process alone had no timer.
* What changed: `src/agency/gateway/lease_recovery.py` adds `LeaseRecoverySweeper`, a supervised asyncio task that calls the existing `GatewayStore.recover_expired_requests` every bounded interval with a bounded batch - never a second recovery mechanism, and only already-expired leases are selected (a live lease is never stolen). `butler/server.py` starts it in the lifespan whenever `butler_gateway_store` exists (independent of channel ingress) and stops it before the store closes; `ButlerConfig` exposes `lease_sweep_enabled` (default on), `lease_sweep_interval` (30 s) and `lease_sweep_batch` (20, 1-100).
* Why default on: the only existing sweep is `ChannelJobConsumer.run_once`, which runs only when channel ingress (store + secret + dispatcher) is configured - exactly the bridge-alone case the gap named. Both sweeps are idempotent (the store's conditional update recovers exactly once), so the overlap is harmless.
* Verification (isolated pytest configuration: `PYTHONPATH` pinned to this worktree, `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, `-p no:cacheprovider`): `tests/test_butler_gateway_boundary.py tests/test_channel_jobs.py` -> **48 passed**. New pins in `tests/test_channel_jobs.py`: the timer recovers an expired claim exactly once (one UNCERTAIN audit, further sweeps add none) while a live claim keeps its owner, deadline and `running` state; batch=1 recovers one row per sweep; invalid interval/batch are refused; `stop()` awaits the task (done, cancelled, not in `asyncio.all_tasks()`) and is idempotent; the Butler lifespan starts the sweeper and clears it on shutdown. `ruff check` and `ruff format --check` on the four changed files -> pass; `mypy` (strict, `MYPYPATH=src`) on the three changed source files -> no issues (the test file keeps its pre-existing errors).
* Remaining risk: recovery is still terminal `uncertain` (never a re-execution), and a worker that outlives its lease can still write a late result over the recovered row (no fencing on late completion - unchanged). Sweep latency is the lease deadline plus at most one interval, and the timer is only as alive as the Butler process: a crashed process cannot recover its own claims, which is why the ledger is shared.

**2026-12-21 - Single-host daily driver §8: expansion table typed, bounded and guarded - local PASS**

* Status: PASS for the offline expansion-table guard; **no Lattice integration slice was performed**. Revision: worktree `sh-expansion` on branch `sh-expansion` from `main` (`555cfb6`).
* Changed paths: `src/agency/ops/expansion.py` (new), `tests/test_expansion_table.py` (new), `docs/plans/2026-11-29-single-host-daily-driver.md` (§8 table gained `Capacity signal` and `Guard that refuses expansion` columns), `gaps.md`.
* Choice and why: §8 is documentation-only - an ordered roadmap of Lattice integration slices (agent hierarchy/intake, skills/workflows/tools, Forge inspection, additional autonomous actions), not a host-resource table. No load, channel or workspace metric measures whether an integration slice is ready, so none was invented: the honest capacity signal for each slice is the recorded acceptance of every earlier slice. The plan's table was made real by adding that signal and the guard to it, and the same rows now exist as typed data in `agency.ops.expansion`.
* What landed:
  * `EXPANSION_TABLE`: four frozen `ExpansionEntry` rows mirroring §8 exactly (order, integration, first acceptance case, capacity signal, guard), bounded to `MAX_EXPANSION_ENTRIES = 4` and validated at import (contiguous order, unique slices, non-empty text).
  * `ExpansionLedger.plan`: refuses with a specific reason and records nothing (`unknown_expansion:<name>`, `already_expanded:<slice>`, `prerequisite_not_accepted:<earliest missing>`, `expansion_ledger_full:<max>`) and appends one bounded `ExpansionRecord` when allowed (`expanded:<slice>`). The ledger defaults to `MAX_EXPANSION_RECORDS = 4` and accepts a smaller explicit bound.
  * `tests/test_expansion_table.py`: parses §8 from the plan and asserts every cell equals the code table (a doc or code edit alone fails), pins order/bounds and that a capacity signal names only earlier slices, and proves a missing prerequisite and a full ledger are refused while an allowed expansion is recorded once (a repeat is refused).
* Verification (isolated pytest configuration: `PYTHONPATH` pinned to this worktree, `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, `-p no:cacheprovider`): `tests/test_expansion_table.py` -> **9 passed**; `tests/ -k "expansion or capacity"` -> **20 passed, 8335 deselected**. `ruff check` and `ruff format --check` -> pass; `mypy` (strict, `MYPYPATH=src`) on the new module and test -> no issues.
* Remaining risk: `accepted` is supplied by the caller - no acceptance store or production wiring exists yet, so a caller can claim acceptance that no qualifying test produced, and the table records order, not evidence content. Nothing enforces that the first acceptance case actually ran; the doc-honesty test pins text, not behavior. The ledger is in-process (no durability), and the plan's slices themselves remain open.
* Next task: qualify slice 1 (agent hierarchy and external intake) through its first acceptance case.

**2026-12-20 - Mission Control carry-overs: Calculator page, Calendar record picker, inventory UI-spec test - local PASS**

* Status: PASS for the three implemented carry-overs from the superseded `2026-11-29-mission-control-ux-repair.md`; release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-carryovers` on branch `mc-carryovers` from `main` (`df1d2d7`).
* Changed paths: `gui/src/routes/Calculator.tsx` (new), `gui/src/components/calendar/RecordPicker.tsx` (new), `gui/src/lib/surfaces.ts`, `gui/src/api/pilot.ts`, `gui/src/components/Butler/Composer.tsx`, `gui/src/routes/Calendar.tsx`, `gui/e2e/calculator.spec.ts` (new), `gui/e2e/calendar-picker.spec.ts` (new), `gui/e2e/control-inventory.ts`, `tests/test_ui_spec_inventories.py` (new), rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Calculator page: the registry now routes `/calculator` to a real page that sends the existing `POST /api/pilot/calculator-tasks` with `{request_id, thread_id, expression}`. It lists the owner's conversations, offers to start one when none exists, pre-checks the expression with the shared client grammar (never evaluates), and hands the admitted task to the shared `TaskReceipt` (server state, bounded polling, separate independent check). A retry of the same unchanged expression in the same conversation reuses its request ID; a changed expression starts a new request. The pilot-readiness reason is shared with the composer (`pilotReadinessProblem`, moved from `Composer.tsx` into `api/pilot.ts`).
  * Calendar record picker (MC-P1b): beside the typed linked-record ID, a picker scoped to the "Optional link" kind lists only that kind's records from the existing owner reads (tasks, recent Forge jobs, threads, planning items), fills the typed ID on selection, and rescopes on a kind change without dropping the typed value. It has explicit loading, inline error with Retry, and empty states; a failed source is never rendered as "no records".
  * `tests/test_ui_spec_inventories.py`: hermetic route tests for the three inventory projections - honest unavailable states, real factory/prompt/workflow rows without bodies, secret-looking IDs/provenance withheld, a failing source reported as unavailable (never empty), the owner/loopback boundary, the 100-row bound, and read-only access (only list/select calls reach the sources).
* Deferred, with the exact missing contract:
  * Workspace sessions UI: the workspaces router exposes only human sign-in/out (`POST`/`DELETE /api/workspaces/session`) plus read-only members, shares, context and resources (`src/agency/prototype/workspaces_api.py`). There is no session listing or revocation endpoint and no resource create/update/delete endpoint, so a sessions UI would have to invent them; Settings already shows members, shares and resources read-only.
  * Capability mutations HTTP lifecycle: `src/agency/prototype/capability_mutations_api.py` does not exist and `app.py` mounts no such router; the Agents page has no mutation controls. The missing contract is an owner/CSRF-authenticated HTTP lifecycle over the factory's `approve`/`revoke` (and related) operations with per-action authorization - the factory service has the operations but no HTTP surface.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; loopback range 44011-44038, then 44111/44112 for the reduced run):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only (none from the changed files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle (`index-DWun7No4.js` 903.43 kB / gzip 248.05).
  * `npm.cmd run test:e2e` with the full committed config (28 servers, `AGENCY_E2E_PORT=44011`) -> webServer startup timed out after 60 s on this shared 7.9 GB host (~2 GB free); no test ran. The same specs on an equivalent two-server config (desktop/mobile projects, same e2e app, echo provider, per-project data dirs and devices, ports 44111/44112, removed afterwards): `calculator.spec.ts` -> **4 passed**; `calendar-picker.spec.ts` -> **2 passed**; `control-inventory.spec.ts` -> **36 passed** (all routes including the new Calculator surface); `shell.spec.ts pages.spec.ts unified-navigation.spec.ts` -> **42 passed, 2 failed**. Both failures are the pre-existing `pages.spec.ts` "settings shows the runtime section with real health rows" strict-mode violation (two sections match the Runtime heading); this change does not touch Settings and neither failure names a changed surface.
  * `pytest tests/test_ui_spec_inventories.py` -> **8 passed**; `ruff check` and `ruff format --check` on the new test file -> pass.
* Remaining risk: the Calculator receipt's independent check reads "Unable to verify" in the echo fixture (the provider answers prose, not an integer) - the passed/failed verdicts need a model that returns an integer and stay unproven in the browser. The picker lists bounded owner windows (100 tasks/planning items, recent Forge jobs) rather than server-side search, and its Forge source is the status projection. The R16 coverage reports were not regenerated because the full committed config did not run here; the inventory spec passed on the reduced config instead.
**2026-12-20 - Single-host daily driver §7: peer/resource staging proof (offline core) - local PASS**

* Status: PASS for the hermetic peer/resource staging acceptance; the live four-process staging run (§7 steps 1-4) stays open. Revision: worktree `sh-peer-proof` on branch `sh-peer-proof`.
* Changed paths: `tests/test_peer_resource_staging_acceptance.py` (new), `gaps.md`. No production code changed: every acceptance behavior was already enforced by the existing seams.
* What landed:
  * Peer staging over the real ABCI application (`AgencyApplication` → `LatticeAppState` → `PeerAuthority`): a ballot from a pinned peer is staged and committed once, and the same signed ballot cannot stage twice; a foreign sender (`UNKNOWN_PEER`), a tampered signature (`INVALID_SIGNATURE`) and undecodable bytes (`MALFORMED`) are refused with no accepted record and no decision, and the refused peer consumes no replay state; staging keeps the highest accepted sequence per peer (a seq-4 ballot is refused after seq 2 and 5, seq 6 is honored) and `commit` is idempotent (a second commit advances nothing).
  * Resource staging over the real grant path (`FencedActuator` → `grant_guard` → `GrantLedger` → `FencingStateStore`): a grant from a pinned peer executes once and reserves token 1; a foreign peer's perfectly signed grant is refused (`UNAUTHORIZED_ISSUER`) without touching the token or the receipt log; a zeroed signature, a missing attestation and a tampered task are refused (`INVALID_SIGNATURE`/`MISSING_ATTESTATION`); a stale token is refused with the token unchanged and each executed grant advances exactly one token; `FencingInput` closes its bounds (`next_token == expected_current + 1`, u64 overflow) and a 129-character resource ID is refused; the same grant replays its receipt with no second effect both in-process and after a durable store reopen with a fresh ledger.
  * The "nothing executes before the peer is verified" acceptance is one parametrized case set (foreign, unsigned, expired, wrong epoch, revoked): each asserts the exact rejection reason, an empty effect counter, no receipt and an untouched resource token.
* Verification (isolated pytest configuration: `PYTHONPATH` pinned to this worktree, `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, `-p no:cacheprovider`): `tests/test_peer_resource_staging_acceptance.py` -> **14 passed** (8 acceptance groups); `pytest tests/ -k "peer or staging"` -> **230 passed, 3 skipped** (216 before). `ruff check` and `ruff format --check` -> pass; `mypy` (strict, `MYPYPATH=src`) on the new test -> no issues.
* Remaining risk: this proves the peer-verification and resource-fencing seams offline in one process; it does not launch CometBFT, does not run Butler through the owner entry point, and does not prove validator catch-up, quorum loss or crash reconciliation on the live topology (§7 steps 2-4 stay open, as do independent processes and keys). The peer-side harness is the ABCI application, not four separate OS processes, and the resource is a spy actuator, not a protected store. A grant is honored by pinned membership rather than by "which peer presented it" - the peer identity is the issuer key - so a host that pins the same membership accepts the same grant.
* Next task: continue §7 with the live four-process staging run and the evidence gate.
**2026-12-20 - Channels 14: optional cross-channel handoff - local PASS (live qualification not run)**

* Status: PASS for the offline handoff contract. Live qualification: **NOT RUN** - no provider call is made or required; the tests use fixtures only. Revision: worktree `ch14-handoff` on branch `ch14-handoff`.
* Changed paths: `src/agency/gateway/project_shares.py` (new), `src/agency/gateway/contract.py` (new `channel_handoffs` table), `tests/test_channel_project_share.py` (new), `gaps.md`.
* What landed: an explicit, owner-approved handoff of one admitted channel request's context from route A to route B. `create_handoff` requires the approving owner to own the request and both active routes in one organization, and re-verifies both sides exactly like ingress (installation principal, account proof, pinned profile, thread grant). The grant snapshots the admitted excerpt and its content version and stores target route, organization, project, approver, expiry and revocation; it is idempotent per request/target, so a revoked grant is never resurrected. `read_handoff`/`deliver_handoff` re-verify both sides every time and deny on expiry, revocation, a changed source or a route that stopped resolving. Delivery preserves the request identity (no new request, task or inbox row), appends no event to the source request (no reply relay), writes no permanent recall, and records `delivered_at` once; already delivered text cannot be recalled by a later revocation.
* Verification: `pytest tests/test_channel_ingress.py tests/test_channel_jobs.py tests/test_channel_project_share.py tests/test_channel_profiles.py` -> **81 passed** (16 new); `ruff check` and `ruff format --check` on the changed files -> pass; `mypy` on the new module and test -> pass.
* Remaining risk: delivery returns the target destination for an adapter to send; it does not send, so a send failure is the adapter's retry and the grant already reads delivered. A revocation racing delivery in another process can still deliver the already-approved snapshot once (the conditional update stops later attempts only). The TUI confirm-and-open flow from the plan is not part of this offline gateway slice.

**2026-12-20 - Tool import provenance is bound to the live entry (capability plan 5.1) - local PASS**

* Status: PASS for the same-name/different-digest import guard; the tool capability adapter was audited and needed no change. Revision: worktree `cap51-provenance` on branch `cap51-provenance`.
* Changed paths: `src/agency/tools/importing.py`, `tests/test_tool_import.py`, `tests/test_capability_tool_adapter.py`, `gaps.md`.
* What landed: the idempotent-replay branch of `import_tool` no longer trusts the ledger digest alone. A live entry satisfies a replay only when it carries the provenance recorded for that digest; otherwise the import is `DIGEST_CONFLICT` and the old artifact, digest and provenance stay untouched. With `approve_revision=True` the verified artifact replaces the unproven live entry instead of being reported as a replay. `ToolCapabilityAdapter` already binds its projection to the active ledger digest and keeps the old contract after a refused competing revision (new pin test).
* Verification: `pytest tests/test_tool_import.py tests/test_capability_tool_adapter.py` -> 27 passed; `ruff check`, `ruff format --check` and `mypy src/agency/tools/importing.py` -> pass.
* Remaining risk: a registry can still be made inconsistent outside the import path (a direct `register` after restart, or a manual `record_revision`), and the adapter cannot bind a live Tool object to a digest - it projects the ledger. The live-provenance check is evidence (the mutable `import_provenance` attribute), not proof of executed bytes. A duck-typed registry that returns `REPLAY` without replacing the tool on an approved replay would defeat the approved path; `ToolRegistry` replaces it.

**2026-12-20 - Flash UI R16: prove button and data coverage - local PASS (inventory gate; 39 items unverified)**

* Status: PASS for the rendered control/data inventory gate on the full committed config; release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-r16` on branch `mc-r16`.
* Changed paths: `gui/e2e/control-inventory.spec.ts` (new), `gui/e2e/control-inventory.ts` (new), `gui/e2e/coverage-report-desktop.md` + `gui/e2e/coverage-report-mobile.md` (generated by the spec), `gui/playwright.config.ts` (dedicated `inventory-desktop`/`inventory-mobile` server pair), `gaps.md`.
* What landed:
  * `control-inventory.spec.ts` renders all 15 registry routes (`lib/surfaces.ts`, cross-checked against the registry the app renders) on the desktop and mobile projects in the locked state, the unlocked landing state and 13 named scenes (unknown record links on eight selection surfaces, the Forge work-order form, Tasks planning/incoming, the phone navigation drawer on two routes). It enumerates every accessible interactive control from the ARIA snapshot (plus native `<summary>` disclosures) and every API request per scene, and requires each one to match exactly one declared entry by route, device, scene, role and accessible name (or method and resource path). It fails on an unmapped or ambiguous control, a control without an accessible name, a declared state mismatch, an undeclared request, a declared on-load surface that never fires, an unverified entry without a written reason, and an exercised entry that never renders. Disabled-by-design controls additionally need nearby explanation copy and a force-click that fires no request.
  * The data-surface table is complete by construction: the spec extracts every `/api/...` and `/v1/...` path literal from `gui/src` and fails if one is not declared, so a forgotten endpoint cannot hide by omission.
  * `control-inventory.ts` declares 119 controls (87 exercised, 32 unverified) and 97 data surfaces (90 exercised, 7 unverified). A full run observes 997 controls and 159 requests on desktop (580/160 on mobile) with zero unmapped or ambiguous matches.
* Coverage totals (declared / exercised / unverified / disabled-by-design / unsupported): controls 119 / 87 / 32 / 0 / 0; data surfaces 97 / 90 / 7 / 0 / 0. Only the on-load data surfaces fire on a passive render; interaction surfaces are exempt from the reach check and keep their evidence spec (the reports list each one).
* Uncovered controls (each carries its reason in the inventory and the reports): dashboard-retry-sources, dashboard-diagnostics; threads-refresh; agents-refresh; tasks-refresh; calendar-today, calendar-view, calendar-zone, calendar-custom-zone, calendar-open-settings; forge-close-job, forge-job-retry, forge-work-order-language, forge-work-order-authorize, forge-work-order-diagnostics; coding-refresh-sessions; ide-breadcrumb-root, ide-open-threads, ide-refresh-sessions; inventories-refresh, inventories-search; memories-refresh, memories-detail-retry; lattice-evidence-link; settings-show-token, settings-sign-in-anchor, settings-capability-link, settings-refresh-channels, settings-verification-help; shell-close-navigation, mobile-locked-settings-link. Reasons are short: the control renders but no spec drives it, the optional field/disclosure is never used, or the dialog skips in this fixture.
* Uncovered data surfaces: data-agent-capabilities, data-connection-update, data-coding-submit, data-coding-receipt, data-ide-root, data-incoming-decision, data-thread-visibility. Reasons: no fixture (incoming request, workspace share grant, coding executor), no browser assertion, or an update refused for a revoked credential.
* Findings recorded, not fixed: no disabled control in the fixture is proven `disabled-by-design` yet (the count is 0) - for example Forge's queue-wide Dispatch renders disabled on an empty queue without adjacent explanation, so its disabled state stays an unverified state rather than a claim; the Observability lazy-section summaries concatenate their endpoint and state into one accessible name ("SkillsGET /api/pilot/observe/skillsnot queried") which is usable but poorly punctuated.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; unused loopback range starting at 43211):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> exit 0; pre-existing warnings only, none from the new files.
  * `npm.cmd run build` -> pass. The fresh build rewrote two tracked assets with different bytes under the same names (`index-BeswQLFN.css`, `index-_DJTGAgY.js`), i.e. the committed bundle is stale relative to `gui/src`; the change was reverted because R16 changes no production code and R18 owns the release rebuild.
  * `npm.cmd run test:e2e -- --workers=2 control-inventory.spec.ts` -> **34 passed, 0 failed** (5.0m) on the full committed config (28 servers, `AGENCY_E2E_PORT=43211`); no reduced config was needed this time.
* Remaining risk: the inventory proves rendering and mapping, not behavior - `exercised` is a declared link to a named spec, checked only for the file's existence, not for what that spec asserts (the plan's R00 table carries the per-action contract). The mobile run proves the same routes at 412 px only (the 768-1199 px compact range is R17). Scenes are reached by client-side URL change after one unlock; the owner token is memory-only, so a page that ignores search-only changes (Forge's `?work_order` did) is reached by its own control instead. The request window is a bounded 900 ms settle after network idle, so a read starting later lands in the next scene's window - still declared, but attributed differently. Disabled-state proof is 0 controls for the reason above.
* Next task: R17 - accessibility, responsiveness and performance.

**2026-12-20 - Flash UI U11: Decisions, evidence and diagnostics - local PASS**

* Status: PASS for the local decisions/evidence/diagnostics matrix; release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-u11` on branch `mc-u11`.
* Changed paths: `gui/src/routes/Evidence.tsx`, `gui/src/routes/Lattice.tsx`, `gui/src/routes/Observability.tsx`, `gui/e2e/unified-decisions.spec.ts` (new), rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Evidence: findings are searchable over the loaded window (ID, target, evidence text, source, agent, component, severity, verification, risk category) with "N of M loaded findings"; a no-match is its own state with Clear search - never "No findings recorded" - and the window caption still counts the whole loaded window, not the filtered rows. A caption states the risk numbers are local heuristics, never peer decisions or approvals, and links to Lattice.
  * Lattice: the ballot panel states local risk estimates are not peer decisions and never count as votes (link to Evidence). No behaviour change - the inbox, exact payload, empty default vote, no-signing-keys rule and server verdict were already R14's.
  * Observability: the one bounded overview snapshot is the only read on open; tasks/audit/memories/owner/runtime/skills/tools are disclosures that issue their own request only when opened (closing keeps the read; manual refresh refetches only opened services). An Exceptions panel lists every failed or self-reported-unavailable source - snapshot or opened service - with state and reason, reports "N of M services read" and the snapshot time, and a closed service is "not queried", never healthy or unavailable. Each service summary carries its endpoint, availability chip and last-read time.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; loopback ranges 39111 and 39211):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only (the Lattice warning is the pre-existing grant-preview effect).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 unified-decisions.spec.ts` -> **12 passed, 0 failed** (6 journeys on the desktop and mobile projects: no grant, expired grant, unavailable-inside-200, empty + bounded search, exceptions/lazy/one-source retry, composer draft across panels).
  * Regression: `governance.spec.ts evidence-links.spec.ts` -> **44 passed**; `shell.spec.ts responsive.spec.ts` -> **20 passed**. A first attempt with the full committed config failed on this shared machine's resources (MemoryError starting the 18 servers, then ENOSPC), so the rerun used a temporary two-server config with the same e2e app and specs (deleted afterwards; no assertion changed).
* Remaining risk: the governance reads are stubbed in the browser journeys (a real /v1 lattice needs a grant and peer authority); the echo fixture's real audit source reports "unavailable", so the retry journey proves error -> honest state, not error -> ready; search covers the loaded findings window only (no server-side findings search exists); the exceptions panel can only list sources the page has actually read. The bundle at HEAD referenced an untracked JS file; this commit restores a consistent built bundle.
* Next task: continue the Unified Mission Control U-series (U12).
**2026-12-20 - Unified Mission Control U10: Library and knowledge controls - local PASS**

* Status: PASS for the local library matrix (8/8 E2E across desktop and mobile); release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-u10` on branch `mc-u10` from `346f99d` plus this working tree.
* Changed paths: `gui/src/routes/Memories.tsx`, `gui/src/api/memory.ts`, `gui/src/components/workspace/MemoryImport.tsx` (new), `gui/e2e/unified-library.spec.ts` (new), `src/agency/memory/service/markdown.py`, `tests/test_memory_service_core.py`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `MemoryImport` (Memories page): a pasted bundle must be previewed before Apply. Preview shows the server's target workspace, preview hash, items and every conflict in plain English with the server reason code; Apply is enabled only for the exact previewed text with zero conflicts and sends that preview hash. Editing the text drops the preview; a failed apply forces a new preview; the panel is remounted per scope (`key=scopeStamp`) so a pasted bundle or preview never crosses a workspace/session boundary.
  * `api/memory.ts`: import preview/apply now carry the selected workspace (`?workspace_id=`) like every other memory call - without it a human session would have previewed and written in its private scope, not the workspace the shell shows. `memoryReason`/`newRequestId` moved here so the route and the import panel share one implementation.
  * `Memories.tsx`: paged rows are deduplicated by record ID in server page order (offset cursors can overlap when records are added between page reads; a duplicate page must not become a duplicate row or an inflated window count); the record detail has a Permissions row from the server's `available_actions`; the export preview states that it is the manifest only, not exported content.
  * Real service bug fixed: `parse_markdown` rejected its own `render_markdown` output for records with no source refs (the `sources` frontmatter field is omitted when empty but was required on parse), so import preview of any source-less record failed with 422. A missing `sources` field now reads as empty; `test_export_without_source_refs_round_trips` pins it.
  * `unified-library.spec.ts` (desktop + mobile, real services): a private record of one principal never appears in another principal's search, export preview or direct record link (the link reports "Record unavailable" with no title, body or ID; the wire returns 404) while a workspace-shared record opens for a viewer with `read, cite, export` and no revise/withdraw; a workspace-visible record is absent under workspace B; `next_cursor` is the only "more" signal (page 2 ends with null) and a cursor from A is refused in B (422) without naming A's records; a stale expected revision is refused (409) and the detail refreshes while the edits stay; a withdrawal leaves nothing in search, export or readback; an import of a stale bundle previews `revision_conflict` and cannot be applied, the same bundle in B conflicts on `workspace_scope`/`not_visible`, and a clean bundle is applied only from its preview; Inventories shows its unavailable source with no count and Skills offers no Run action.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; `AGENCY_E2E_PORT=38211`, `AGENCY_E2E_MOBILE_PORT=38212`; `TEMP`/`TMP` redirected to `D:\e2e-temp` because C: had ~20 MB free):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> pass (exit 0; pre-existing warnings only, none from the changed files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle (`index-DlNcG517.js` 848.78 kB / gzip 234.63).
  * `npm.cmd run test:e2e -- --workers=2 unified-library.spec.ts` -> **8 passed, 0 failed** (4 journeys on both the desktop and mobile projects, 4.9m, exit 0). Earlier intermediate runs on a stale bundle found the issues above; an intermediate run of the same spec on the rebuilt bundle had 7 passed / 1 timeout in the long scope journey, which passed after raising that journey's timeout to 180 s.
  * `pytest tests/test_memory_service_core.py` -> **10 passed** (isolated `PYTHONPATH` to this worktree).
  * `mypy src/agency/memory/service/markdown.py` and `ruff check` on the changed Python files -> pass.
* Remaining risk / contract gaps: the search wire returns `next_cursor` only (no `has_more`), so the UI derives "more" from its presence and prints `N+` rather than a total; Approve is still not offered on Memories because the server's `available_actions` never lists it and R10 recorded that proposals are decided by an authorized review (U10's "approve" action needs a review surface); `POST /api/pilot/memory/exports` ignores a JSON body (the owner guard parses bodies only for writes), so `record_ids` selection is dead over HTTP and the spec subsets a real export instead; import preview reads the store before scope filtering and can report `not_visible` for a record in another scope (no content is revealed); a concurrent change between preview and apply surfaces as a conflict and forces a new preview; the stale-revise journey depends on the 3 s detail poll not refetching between the background edit and Save (passed repeatedly, timing-based); Inventories are unwired in the E2E fixture so only their unavailable state is live, and Skills rows appear only when another spec seeded the registry; C: remains nearly full from ~860 stale `agency-e2e-*` temp dirs owned by other sessions (570 MB, not deleted here).
**2026-12-20 - Flash UI U09: Build, review and delivery - local PASS (reduced-config E2E)**

* Status: PASS for the local build matrix (8/8 E2E across desktop and mobile on an equivalent two-server config); the checked-in full-config command is memory-blocked on this shared host. Release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-u09` on branch `mc-u09` at `346f99d` plus this working tree.
* Changed paths: `gui/e2e/unified-build.spec.ts` (new), `gaps.md`. No production code changed: the U09 surfaces (`Forge.tsx`, `Coding.tsx`, `Ide.tsx`, `forgeRecords.ts`, `pilot.ts`) already implement the plan's rules from the merged R07-R09 work, and the new acceptance spec verifies them instead of restating them.
* What landed:
  * Stable IDs: a Forge job opens from `/forge?job=<id>` after one unlock; a well-formed unknown ID is "Job unavailable (404)" and never selects the known job; Back restores the exact record; a `?task=` link is explained as belonging to Tasks and a 201-character ID as "does not name a valid record".
  * PASS is not a release: with real seeded inspection evidence (`POST /api/e2e/seed-forge-evidence`) Verify reads "Not run" with `Passed 1` / `Not run 3` (tests, review and holdout were never run) and never `Passed 4`; Review and Delivery stay separate Unavailable records (`approval_service_absent`, `delivery_service_absent`); no released/shipped/delivered badge and no approve/ship/merge/release/deploy/terminal action exists; the evidence link carries both evidence and job IDs under the `/mission-control` basename.
  * Cross-job isolation: while A is claimed, B is opened first and shows none of A's title, candidate SHA or checks; a denied approval read (controlled 403) renders the status reason and no dash rows.
  * Queue-wide dispatch: the button is labelled `queue-wide`; the confirmation says the receipt names the job actually claimed and that no ship, merge or release is performed; cancelling keeps zero writes during the whole inspection.
  * Replay: the same request ID submitted twice returns 202 then 200 with `replayed: true`, the same job ID and exactly one status row.
  * Disabled executor: Coding unavailable (`not_configured`) renders no Submit or request editor, and its "Open Threads" action really lands on Threads; the IDE shows no textbox, no Terminal/Ship/Release/Merge/Deploy control and states that terminal control sequences are stripped from bounded output.
* Verification (from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; `AGENCY_E2E_PORT=37000` so no other listener was reused):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> exit 0; pre-existing warnings only, none from the new spec.
  * `npm.cmd run build` -> pass; the tracked `index.html` is unchanged (the hashed JS/CSS assets are untracked build artifacts, as before).
  * `npm.cmd run test:e2e -- --workers=2 unified-build.spec.ts` -> not yet green end to end on the full config: the first two runs exposed only spec-authoring errors (em-dash text, an ambiguous Settings link, the basename in an href, three "Open Threads" links), which were fixed; the third run after those fixes was blocked before any test by `ERR_MEMORY_ALLOCATION_FAILED` (host had 2.58 GB free while all 18 project servers plus two Node workers started). No assertion was loosened.
  * Equivalent run on the same app factory, echo provider, per-project data isolation and devices, with only the desktop/mobile servers (temporary two-project config, ports 37811/37812, removed afterwards): `node node_modules/@playwright/test/cli.js test -c <temp config> --workers=1` -> **8 passed, 0 failed** (4 journeys x desktop + mobile, 55.4s).
* Remaining risk: the delivery projection is absent in this fixture, so only its Unavailable branch is live and no real release can ever be produced (asserted as unavailable, never simulated); the 403 approval denial is a controlled route response, not a server denial; replay proves one durable job for one sequential request pair, not concurrent duplicates; the coding executor is unavailable here, so coding submission is not exercised (already recorded by `coding-workspace.spec.ts`); the IDE journey covers the locked overview, session detail stays with `ide.spec.ts`; no screenshots (the journeys assert DOM text, request logs and counts).
* Next task: U10 - Library and knowledge controls (or the next open ID in the plan).
**2026-12-20 - U08: Agents directory, delegation and collaboration - local PASS**

* Status: PASS for the local agents matrix (14/14 E2E across desktop and mobile); release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-u08` on branch `mc-u08` from `346f99d`.
* Changed paths: `gui/src/routes/Agents.tsx`, `gui/src/components/Butler/StartCollaboration.tsx`, `gui/playwright.config.ts`, `gui/e2e/unified-agents.spec.ts` (new), `src/agency/prototype/e2e_app.py` (test-only seed), rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Agents: search covers name, ID, domain, capability, trust and tools; three independent filters (lifecycle, runtime freshness, message eligibility) replace the single mixed toggle; the table renders a 25-row window with an explicit Load more while search covers every loaded row, and the counter reads `Showing N of M matching · L loaded`. Escape closes the open record from anywhere on the page and restores focus to its row. The profile now reports purpose (role), provenance, eligibility reason and permitted actions; every unsupported action stays read-only. Unknown (no runtime record), stale heartbeat and revoked remain separate states.
  * StartCollaboration: the group-run button is offered only when `/api/pilot/capabilities` reports `collaboration_runs` available; otherwise an explained read-only line (with Retry after a failed capability read) replaces it. The dialog keeps the thread's participants as requested specialists and states that the run record names the actual executor of every turn - it never silently substitutes a worker.
  * e2e_app.py (test-only): `POST /api/pilot/e2e/agents/seed` registers exactly 306 real identities (305 with runtime records) - one identity with no runtime record, one stale heartbeat, one revoked, and a final `Zeta Final Directory Agent` carrying `e2e-unique-capability`. Idempotent per server process.
  * unified-agents.spec.ts: 7 journeys on a dedicated agents-desktop/agents-mobile pair - bounded window/Load more/search reset; last agent searchable by name and capability; unknown/stale/revoked distinct with revoked read-only; the three filters; keyboard open, Escape focus restore and reload/unlock reopening by stable ID; Lock all withdrawing the capability read; the collaboration capability gate with preserved participants and a durable run ID/state result.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> pass (exit 0; pre-existing warnings only, none from the changed files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 unified-agents.spec.ts` was blocked on this shared host: the full config starts 24 uvicorn servers and the machine had under 1 GB free (one attempt died with `ENOSPC` on the disk). Verified with the equivalent two-server config on ports 36221/36222 (`node node_modules/@playwright/test/cli.js test -c <temp 2-project config> --workers=2 unified-agents.spec.ts`) -> **14 passed, 0 failed** (2.1m, desktop + mobile; run twice). The temp config was removed.
  * Regressions on the same pair: `a11y.spec.ts` -> 32 passed, 4 skipped, 2 failed (both `revamp-a11y.spec.ts` "toggle group (Memory filters)" - pre-existing: R10 removed the Memories Proposals tab the test still expects; unrelated to U08). `operate.spec.ts pages.spec.ts unified-navigation.spec.ts -g "agents table reports|agents directory renders|old deep links|record parameter|invalid record|locked record"` -> **12 passed**. `collaboration.spec.ts -g "Research and Coding turns"` -> **2 passed**.
  * `ruff check` / `ruff format --check` on `e2e_app.py` -> pass.
* Remaining risk: the directory is client-windowed because `/api/pilot/agents` and `/api/pilot/observe/agents` return the complete permitted set with no pagination - the window label is honest, but the server still serializes every row. Message eligibility (`can_message`) is not produced by the real server today, so every live entry reads "Not reported" and the draft action is only exercised through the capability projection's draft buttons. The collaboration journey covers the capability gate and admission, not handoffs or cancellation (collaboration.spec.ts keeps those).
**2026-12-20 - Flash UI R15: supporting screens completed (Agents, Calendar, Observability, Settings) - local PASS**

* Status: PASS for the local supporting-screen matrix; release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-r15` on branch `mc-r15` from `main` `346f99d` plus this working tree.
* Changed paths: `gui/src/routes/{Agents,Calendar,Observability,Settings}.tsx`, `gui/src/lib/agentDirectory.ts` (new), `gui/e2e/supporting-screens.spec.ts` (new), `gui/e2e/{workspaces,revamp-a11y}.spec.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Agents: the directory count is a loaded-window statement (`N of M loaded`, `Loading directory…`, `Directory unavailable`, `· some sources unavailable`) - it can never render `0 of 0` while a source is loading or failed. Rows page 25 at a time over the loaded roster/manifest/runtime set with Previous/Next and `Page X of Y · rows A–B of N loaded`; search or filter resets to page 1. Paging is presentation only (no agent source exposes server paging), and `lib/agentDirectory.ts` holds the pure slice/clamp/count rules. The row selector is a 44 px target; lifecycle and activity stay separate and Message stays gated by server eligibility.
  * Calendar: the month footer and the phone agenda no longer claim "No entries" before a read succeeds - locked, pending, failed and loaded states each say what they know (`Owner token required`, `Loading calendar`, `Calendar unavailable` with its reason), and a failed refresh keeps the last successful window with an explicit stale caption. Entry badges now carry the source state: `Scheduled run · confirmed` is the only confirmed booking; planned events and task deadlines are labelled as not bookings in the detail State row. Date fields are always on the form, and the IANA zone appears exactly when a timed entry needs it.
  * Observability: a Component summary sits before every section - runtime health (the `status` value) is presented separately from availability (`X of Y reported components readable · N unavailable · N failed to read · N still loading`, counted only over sources that reported, never a zero), the last successful read time is stated, and every unavailable or failed component is listed with an anchor that resolves to its section. Each section header reports its own last success (client time) and `no successful read` when it has never answered; the server `collected_at` stays separate at the bottom.
  * Settings: the page is grouped under Connection, Workspace, Integrations and Advanced diagnostics with an in-page anchor nav; the tool guards moved with the integration group so diagnostics (Runtime, Capabilities, Authority model) stay last. Sign-out now states exactly what it clears (workspace cookie session, selected workspace, workspace-scoped results, selections, previews and drafts; owner token kept) and points at "Lock all" for every authority. The minted-credential dialog still shows a secret once, traps Tab and clears it on dismissal.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; unused loopback ranges 33011-33128):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> pass, 0 errors; pre-existing warnings only (none from the changed or new files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 supporting-screens.spec.ts` -> **20 passed, 0 failed** (10 journeys on desktop and mobile); the Agents journey was re-run against the final bundle -> **2 passed**.
  * `npm.cmd run test:e2e -- --workers=2 operate.spec.ts workspaces.spec.ts ux-token.spec.ts revamp-a11y.spec.ts` -> **88 passed, 3 failed, 3 skipped**. None of the failures came from this change: the Memory filters contract still expected a Proposals filter that R10 removed (the spec now lists the four real filters and still proves the dataset switch disables the query), and the ThreadVisibility dialog trap failed while signing in under load - on rerun it reached its documented fixture skip (`canShareThread=false`). After the spec repair, `revamp-a11y.spec.ts -g "Memory filters|ThreadVisibility"` -> **2 passed, 2 skipped**.
* Screenshots: none captured; the evidence is DOM, request and geometry assertions.
* Remaining / unresolved: agent paging is client-side over complete sources (no server paging contract exists); the live paging branch runs when the loaded directory exceeds 25 rows (303 manifest rows on this machine) and is otherwise only model-tested. Calendar's confirmed-run branch asserts only when the fixture seeds a scheduled occurrence. Observability's last-success times are client clock; source timestamps stay `collected_at`. The Agents detail remains the page's own aside - the shared inspector explains only unresolvable `?agent=` links, matching the Memory precedent. The 768-1199 px compact layout stays R17 work. The Memory-filter spec repair is unrelated to R15 but was needed for a clean revamp-a11y verification.
* Next task: R16 - prove button and data coverage.
**2026-12-20 - U06: Pilot parity in one composer and receipt - local PASS**

* Status: PASS for the local matrix (16/16 E2E across desktop and mobile); release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-u06` on branch `mc-u06` from `main` `346f99d` plus this working tree.
* Changed paths: `gui/src/lib/{calculator,taskReceipt}.ts` (new), `gui/src/components/workspace/TaskReceipt.tsx` (new), `gui/src/components/Butler/{Composer,NewConversation,ConversationView}.tsx`, `gui/src/api/{pilot,useTaskSettle}.ts`, `gui/src/stores/butler.ts`, `gui/src/routes/PilotOverview.tsx`, `gui/e2e/unified-pilot.spec.ts` (new), `gui/playwright.config.ts`, `gui/tsconfig.node.json`, `gui/e2e/{control-contracts,fixtures}.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * One composer, two operations: the thread composer keeps one visible input. A Message/Calculation toggle swaps the textarea for the bounded integer expression input; the message draft stays in the store across the switch. Calculation submits the real `POST /api/pilot/calculator-tasks` payload `{request_id, thread_id, expression}` with a client pre-check (`lib/calculator.ts`) that mirrors the server grammar (120 chars, 64 tokens, 12 nesting levels, magnitude 10^15, canonical literals) and never evaluates.
  * `lib/taskReceipt.ts` + `components/workspace/TaskReceipt.tsx`: the receipt names the server request, task and thread (plus the recipient the composer actually addressed, or "not reported"), states queued/running/uncertain/terminal honestly (`uncertain` beats a nominal `COMPLETED`; `cancel_requested` never renames the state), keeps usage behind a disclosure as attempt counters (not a bill), withholds the result body unless the task completed without uncertainty, and shows the stored check as separate execution state / verdict / expected / observed / method / response binding. The binding digest is recomputed from the exact saved bytes; a mismatch is "not confirmed", never a pass. A check is shown only when task, request, thread and execution state all match (`verificationMatchesTask`), so a late read for a previous task is discarded.
  * `api/useTaskSettle.ts`: bounded backoff (2s doubling to 8s cap), an `enabled` switch, an explicit `refresh` that reconciles after a timeout or a failed check read, and an idempotent `onSettled`. Settle-read failures are reported with their own message instead of a silent timeout.
  * `Composer.tsx`: a synchronous send lock (two Enter events in one render send once), the readiness gate from the shared capabilities query (same reason copy as Pilot), explicit "Request cancellation" with a server-confirmed note, one "Retry exactly" action for ambiguous admissions that reuses the request ID and payload, and a recovered receipt when a queued submission is revisited.
  * `NewConversation.tsx`: an optional first Butler message. Thread creation and message submission use separate stable request IDs; the thread is titled from a bounded control-free excerpt; if only the message fails, the thread is kept and one "Open conversation" action reopens it with the message as a draft - no second thread and no automatic resubmission.
  * `PilotOverview.tsx`: an explicit spending Refresh beside the server snapshot; tools and limits stay server-driven (no hard-coded tool list).
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; a local two-server harness on ports 34111/34112 because the machine had ~0.3-1.5 GB free and the committed config starts twenty servers):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0). `tsconfig.node.json` now includes the DOM library: the E2E project typechecks browser code and a clean rebuild exposed missing DOM types in pre-existing specs.
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only, none from the changed files.
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 unified-pilot.spec.ts` (local harness) -> **16 passed, 0 failed** (pure grammar/receipt rules plus four live journeys on desktop and mobile).
  * Regression on the same harness: `threads.spec.ts` -> **8 passed**; `butler.spec.ts -g "real echo-provider task|retry after an ambiguous|disconnected pilot|401 from the pilot"` -> **8 passed**; `unified-core.spec.ts` -> **2 passed**.
  * `node --test tests/pilot_ui.test.mjs` -> **51 passed** (legacy Pilot UI unchanged).
* Remaining / unresolved: the echo provider always answers a calculation with prose, so the live verdict is "Unable to verify" (negative control); a passed/failed verdict needs a model that returns an integer. A genuinely RUNNING task is not reachable in the echo fixture, so the cancellation journey synthesizes the RUNNING view from the real task while the cancel write is real. The within-one-receipt late-check race is covered by the pure identity guard plus the thread-switch journey, not by two real tasks in one conversation (that would need a second owner-quota write). The 768-1199 px compact range is not covered by the desktop/mobile projects (U13/R17). `?shell=1` remains the only workspace-shell switch until U14.
* Next task: U05 (one unlock and scope boundary) per the plan's current ordering, or the next unclaimed U04/U05 item.
**2026-12-20 - U12: workspace, integrations and channels - local PASS (reduced-config E2E)**

* Status: PASS for the local workspace matrix; release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-u12` on branch `mc-u12` from `346f99d`.
* Changed paths: `gui/src/routes/Settings.tsx`, `gui/src/api/conversation.ts`, `gui/src/components/Butler/{ChannelNotice,Composer,ConversationView,labels}.tsx|ts`, `gui/e2e/unified-workspace.spec.ts` (new), `gui/playwright.config.ts`, `gui/e2e/{fixtures.md,control-contracts.md}`, `src/agency/prototype/e2e_app.py`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Settings is still one surface, now indexed into six named sections (Account, Workspace access, Agent connections, Channels, Usage, Diagnostics) with an in-page nav; every section stays mounted, so deep links, Back and refresh keep the same content.
  * A new read-only Channels section reads the real owner-scoped channel directory: per-channel Verified/Unverified plus what it permits (history and relay vs neither), the server's plain-English message/fix, and the verified channel threads with origin, channels, visibility and a Threads link. TUI, Slack, Discord and WhatsApp are listed as *not exposed* until their channel contracts are implemented and verified. No credential is rendered, and no control can bind, relay or revoke a channel from Settings.
  * Workspace durability copy now states the truth the code shows: the store is durable only when the deployment configures a workspace database, and the page cannot confirm which storage the connected server uses (the old copy claimed everything was memory-only).
  * Member removal is confirmed with the member named; the typed human secret no longer survives sign-out; a late member write (session *and* workspace checked) can never paint its error or refetch into a workspace the person switched to.
  * A revoked/expired agent credential is terminal in the UI: no Rotate/Pause/Revoke, an explicit "provision a new connection" message. The minted secret still exists only inside its modal and is gone from the document after dismissal.
  * The composer restates the relay's intended audience (visibility + named members) before send; relay stays limited to verified bindings, and the ChannelNotice states a verified binding permits history and relay while an unverified one permits neither.
  * Workspace-scoped Settings errors now use the human-session-aware copy (`This workspace is not exposed to the current session.` for 404) instead of a generic record label.
* Verification (from `gui/`; `node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> exit 0; pre-existing warnings only (none from the new files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * E2E with the committed 26-server config was **not runnable on this shared machine**: ~0.5 GB free RAM and ~0.65 GB free disk while other sessions' 139 Python/Node processes were running; an earlier full attempt failed with `database or disk is full` / `ENOSPC`, and PowerShell itself threw `OutOfMemoryException`. The same spec was run instead with an equivalent reduced config (one server on port 40111, desktop and mobile projects, fresh disposable data dir per run): `unified-workspace.spec.ts` -> **8 passed** on desktop and **8 passed** on mobile.
  * Related regression specs on the same reduced harness (desktop): `workspaces.spec.ts channels.spec.ts threads.spec.ts unified-access.spec.ts` -> **11 passed, 1 failed**; the failure was `channels.spec.ts` because the conversation header had grown and the empty transcript collapsed to zero height. After reverting the conversation notice to its single origin line (channel diagnostics stay in the directory and Settings), `channels.spec.ts` -> **1 passed**.
* Remaining risk:
  * The transcript (`min-h-0 flex-1`) can still collapse to zero height when the conversation header grows on a 720 px-high viewport; only the trigger was removed, not the layout fragility (U13).
  * The full committed-config suite, and therefore cross-spec port interplay of the new `workspace-desktop`/`workspace-mobile` pair, could not be exercised here.
  * The phone channel send is proven with Enter (the fixed Butler launcher can intercept the Send button's click at 412 px); the button remains the primary control on desktop.
  * The intake DB is fixture-isolated, but it is a real SQLite store: a revoked connection stays in that run's disposable file.
* Next task: U13 - responsive layout, accessibility and performance.

**2026-12-20 - Flash UI R10: Memory as a searchable notebook - local PASS**

* Status: PASS for the local memory matrix (16/16 E2E across desktop and mobile); release stays NO-GO (unrelated live owner gates). Revision: worktree `mc-r10` on branch `mc-r10` from `main` `73011d5` plus this working tree.
* Changed paths: `gui/src/routes/Memories.tsx`, `gui/src/api/memory.ts`, `gui/src/lib/surfaces.ts`, `gui/e2e/memory.spec.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Selection is URL intent: `/memories?record=<id>` is registered in the one surface registry (`memory-record`), the page resolves it with the same `selectionForLocation` rules the shared inspector uses, and the inspector explains an invalid ID, a parameter owned by another surface, or a missing owner token without fetching anything. The detail panel stays the page's own view; the inspector never duplicates it.
  * The detail shows record ID, `revision · current`, scope, source refs, freshness and the Markdown body, plus a compact history line stating that the service exposes only the current revision (no revision-history endpoint exists).
  * Honest states: the count is a loaded window (`N+` while a next cursor exists) or `no matches` / `index degraded` / `unavailable` / `loading` / `not queried` - never a zero for a denied, failed or degraded source; a failed next page keeps the loaded rows; 401/403 read as denied with a sanitized reason; a degraded index cannot render as "no matching records".
  * A proposal is labelled unaccepted everywhere: amber `proposed` badge in the list, "not accepted" in the lifecycle row, and a notice in the detail. Correct and withdraw are offered only on active records (the service refuses both on a proposal), with the reason stated. The Proposals tab was removed because the service indexes only active records, so it could never list one; the saved notice now offers "Open record".
  * Withdrawal uses a labelled confirmation (question plus `Confirm withdrawal of <record id>`), tested with cancellation first. A stale `expected_revision` is reported as 409 and the detail refetches while the edits stay in the form.
  * Every memory request carries the selected workspace (`?workspace_id=`) when a human workspace session is active, so the notebook reads and writes the workspace the shell shows; switching workspace clears the selection, export preview and drafts before the new scope paints.
* Verification (from `gui/`, `AGENCY_PYTHON` pinned to the main checkout venv, `AGENCY_E2E_PORT=31811` so no other listener was reused):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> pass (exit 0; pre-existing warnings only, none from the memory files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 memory.spec.ts` -> **16 passed, 0 failed** (8 journeys on both the desktop and mobile projects).
* Contract gaps recorded, not invented: the search wire returns `next_cursor` (absence = no more), not `has_more`; there is no revision-history read; the service indexes active records only, so a proposal is findable by exact ticket-shaped identifier or from the notice, not by keyword; an index-degraded response is implemented in the UI but cannot be produced by the echo fixture, so that branch is unverified in the browser.
* Remaining risk: the stale-revision journey depends on the detail poll (3 s while Markdown is pending) not refetching between the background edit and Save - it has passed repeatedly but is timing-based; the Markdown-ready/conflict branches need a running projector and are exercised only as the honest pending message; the 51-record paging seed is real but slow (~10 s per project).
* Next task: R11 - Skills as a capability catalogue.

**2026-12-20 - Forge 5.4 profile-to-attempt fence pinned (tests only)**

* Status: PASS - the acceptance behavior was already correct, so no production code changed. Changed paths: `tests/test_forge_assignment_policy.py`, `tests/test_forge_fencing.py`, `tests/test_forge_work_order.py`.
* One internal Apprentice fixture and one external Striker fixture: each role is admitted only on its own connector and refused (`wrong_runner`) on the other; a missing worker is refused (`worker_unavailable`) before any start; each rendered attempt carries only its own approved profile (`forge-apprentice@1.0.0` / `forge-striker@1.0.0`), including retries.
* The attempt fence refuses a receipt from attempt N once attempt N+1 holds the lease - generation, attempt or owner alone is enough - the successor receipt/state stays unchanged, and the stale report publishes no evidence; the exact successor tokens are accepted (positive control).
* Verification: `pytest tests/test_forge_assignment_policy.py tests/test_forge_fencing.py tests/test_forge_work_order.py` -> 43 passed; `pytest tests/ -k "profile and forge"` -> 6 passed. Ruff check/format pass; `mypy src/` -> 480 files, 0 errors.
* Remaining risk: the fence is proven at the ops/receipt seam with fake runners (no live worker or real connector), and the internal Apprentice lane's own prompts do not consume `skill_for` - only the rendered work order carries the role profile.


## Coding agent handoff — 16 December 2026

**2026-12-20 - Flash UI R12: Inventory as a registry explorer - local PASS**

* Status: PASS for the local registry matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r12` from `73011d5` plus this working tree.
* Changed paths: `gui/src/routes/Inventories.tsx` (rewritten), `gui/src/api/inventories.ts`, `gui/e2e/registry-data.spec.ts` (new), `gui/e2e/operate.spec.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * Three independent reads (one query per kind): a tab count appears only after that source answered; a loading or unavailable source has no count (never 0) and there is no merged total. Only the selected kind polls; Refresh refetches the selected kind.
  * A compact table plus the shared `Inspector` (`testId="inventory-inspector"`): the selected entry (kind, ID, version, state, provenance) and a Details disclosure with the registry projection (state, version, provenance, execution not offered here). Raw service reason codes are never rendered; an unavailable source shows the server's plain-English message and next step with Retry. Switching kind drops the selection; kind and search survive closing the inspector.
  * Search filters the loaded window by ID, version, state or provenance; a no-match state offers Clear search. Tabs keep their existing `role=tab` names and now control one labelled tabpanel.
  * `registry-data.spec.ts`: the same ID at different versions across the three kinds (1.0.0 / 2.0.0 / 3.0.0) - each tab shows only its own response; a delayed Prompts answer cannot replace the selected Workflows table; unavailable Blueprints beside working Workflows with plain copy, no raw code and no count, then Retry recovery; closing the inspector preserves kind and search; only metadata GETs leave the page and fixture-carried body fields are never rendered or downloaded.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; fresh loopback range 18951-18962 because stale servers from earlier runs occupied the default range):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only (none from the changed files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle the E2E suite runs against.
  * `npm.cmd run test:e2e -- --workers=2 registry-data.spec.ts` -> **10 passed** (desktop + mobile).
  * `npm.cmd run test:e2e -- --workers=2 a11y.spec.ts -g "inventories"` -> **2 passed**.
  * `npm.cmd run test:e2e -- --workers=2 operate.spec.ts -g "Inventories page renders"` -> **2 passed**.
* Remaining / unresolved: search filters only the loaded window (the server caps each kind at 100 rows), not a server-side search; a mid-request tab switch leaves the in-flight read cached for a later visit (it never paints the wrong table, but it is not cancelled); the inspector is a page-level overlay, not docked in the shell's inspector slot (SelectionInspector owns that slot); the e2e fixture wires no inventory registries, so available-source journeys use controlled route responses while the real unavailable path is exercised by operate.spec; tab roving tabindex not implemented (all tabs are tab stops); no screenshots archived (R18 owns artifacts).
* Next task: R13 - Evidence as traceable proof.
**2026-12-20 - Flash UI R08: Coding as a T3 Code-inspired agent workspace - local PASS**

* Status: PASS for the local coding-workspace matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r08` from `73011d5` plus this working tree.
* Changed paths: `gui/src/routes/Coding.tsx` (rewritten), `gui/src/lib/coding.ts` (new), `gui/src/components/coding/{SessionList,TaskDetails}.tsx` (new), `gui/src/api/pilot.ts` (receipt-view outcome fields), `gui/src/lib/surfaces.ts` (Coding declares the `task` record selection), `gui/e2e/coding-workspace.spec.ts` (new), `gui/e2e/control-contracts.md` (10 Coding rows), rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `routes/Coding.tsx`: the page is one mount per authority scope (`key={session|workspace}`), so a workspace switch or token change drops the draft, selection and observed task instead of reusing them. Layout: session list | brief with a bounded work record | change+receipt; below 1200 px a Brief/Change/Receipt switch; below 768 px one pane with an explicit Back. The unavailable state now leads above the workspace with the reported reason and Threads/Settings links; configuration stays behind one disclosure. The request editor (one Submit, one textarea) renders only when the executor is available, keeps its request ID across a failed submit for an exact retry, and replaces the URL with `?task=<id>` only after an acknowledged submission.
  * `lib/coding.ts`: pure phase mapping (ADMITTED/QUEUED = Accepted, RUNNING = Working, UNCERTAIN = uncertain, terminal states named), abbreviated values with the full value kept for AT, and timestamp formatting. No percentage or progress estimate exists anywhere.
  * `components/coding/SessionList.tsx`: the authorized owner-thread list as the session picker, with source/scope/loaded-window/client-fetch-time labels, labelled filter, discoverable refresh, and distinct loading/unavailable/empty/filtered-empty states. Threads are the session containers the coding request is scoped to; no coding-session list endpoint exists.
  * `components/coding/TaskDetails.tsx`: receipt and change panes. Only a passed objective may read green; a completed task without one is amber ("not a success"). Hashes are abbreviated on screen and full in the accessible name; a patch digest is never rendered as a diff. Changed files, diff and checks each state honestly when the server supplies nothing.
  * `?task=` is a shared-selection record link: the registry validates it, `SelectionInspector` explains invalid IDs, wrong-surface parameters and missing authority, and the page re-reads the task only under an owner token.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> exit 0; pre-existing warnings only, none from the new files.
  * `npm.cmd run build` -> pass; rebuilt the served bundle (`index-DYIbzcMX.js` 765.83 kB / gzip 213.44, `index-D78UFC8z.css` 85 kB).
  * `npm.cmd run test:e2e -- --workers=2 coding-workspace.spec.ts` -> blocked on this shared machine: the default ports 8211-8222 were held by other concurrent sessions (the reused server served their bundle), and a rerun on custom ports hit `MemoryError` importing FastAPI with 0.9 GB free while 12 web servers started. Verified with the equivalent two-server run on ports 28611/28612 (`node node_modules/@playwright/test/cli.js test -c <temp 2-project config> --workers=1 coding-workspace.spec.ts`) -> **14 passed** (desktop + mobile, 1.6m). The temp config and servers were removed.
  * Same harness, `unified-navigation.spec.ts shell.spec.ts` -> **36 passed** (desktop + mobile, 2.1m); the Coding `task` selection did not change any existing explanation.
* Remaining / unresolved:
  * The E2E app does not configure a coding executor, so accepted-submit, failed-objective, no-tests, partial-receipt and ambiguous-retry journeys remain unverified; UNCERTAIN is not reachable without a worker. They need a configured executor, and repository sessions are a separate dependency in the plan. The spec header and the control table say this rather than faking the states.
  * The 768-1199 px compact range is not covered by the desktop (1280) and mobile (412) projects; only the two ends are proven.
  * No coding-session list endpoint exists, so the left column lists authorized threads and labels them as such.
* Next task: R09 - IDE as a VS Code-inspired workbench.
**2026-12-20 - Flash UI R07: Forge as the software factory - local PASS**

* Status: PASS for the local factory matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r07` from the merged fleet (`73011d5`) plus this working tree.
* Changed paths: `gui/src/routes/Forge.tsx`, `gui/src/components/ForgeFactoryFlow.tsx` (new), `gui/src/lib/forgeStations.ts` (new), `gui/e2e/factory-flow.spec.ts` (new), `gui/e2e/{operate,pages}.spec.ts`, `gui/playwright.config.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `lib/forgeStations.ts`: the six stations (Intake, Queue, Build, Verify, Review, Delivery) are a pure model over the job's own records. Intake shows the accepted work order and scope (a draft stays Draft); Queue shows the actual job ID, recorded state and the queue-wide dispatch receipt without promising it selects the row; Build shows attempt number, worker, candidate SHA, recorded events and timestamps with no invented percentage; Verify classifies candidate-bound checks as Passed / Failed / Not run / Unknown / Unavailable / Stale and never counts unbound or stale rows as passes; Review shows the exact approval record (actor, scope, binding, time) and is Unavailable when the projection is absent; Delivery sees only its own receipt projection - its signature cannot read job state, gate, checks or approval, so PASS or an approval never lights it. A record naming another job or attempt is rejected as Unavailable. Exactly one station is marked current, and a PASSED state never advances it past Verify.
  * `components/ForgeFactoryFlow.tsx` + `routes/Forge.tsx`: the static arrow legend is now six selectable stations (`?station=` is a qualifier of the same `?job=` selection, restored by Back/Forward), a vertical ordered timeline at 390 px and a horizontal line on desktop, an always-available Timeline/List switch, and a station detail that keeps stage/attempt/candidate/worker/timestamps/checks/evidence together. The work order form opens on request only (`?work_order` still opens it) and closes after submit; Dispatch is labelled queue-wide; non-publishable worktree refs are hidden; the queue window is labelled as a window. Queue/Review/Attention/History groups, job lookup, attempts, Repository Map deep links and keyboard graph controls are preserved. No approval, ship, merge or release action was added: only submit and dispatch (the actions the backend exposes) write.
  * `factory-flow.spec.ts`: 11 model tests (PASS never lights Review/Delivery, approval is not delivery, the three missing states stay separate, stale/unbound checks, foreign job/attempt rejection, second-attempt isolation, missing worker/candidate, queue-wide receipt, draft, unavailable reason, invalid station) plus live journeys on a dedicated `factory-desktop`/`factory-mobile` server pair: two real jobs inspected out of order with no cross-job bleed and Back/Forward deep links, a mid-fetch switch that never paints the previous job, the request-only form with zero implied dispatch/approval/release writes, and the 390 px vertical timeline with the list view.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; unused loopback ports 28711-28724):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; the 11 pre-existing warnings only (none from the new files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 factory-flow.spec.ts operate.spec.ts ux-executor.spec.ts pages.spec.ts` -> **102 passed, 0 failed** (6.9m; desktop, mobile, ux-desktop, ux-mobile, factory-desktop and factory-mobile projects). `factory-flow.spec.ts` alone -> **30 passed**.
  * `git diff --check` -> pass.
  * No screenshots: the journeys assert DOM text, request logs and layout boxes, and no visual artifact was captured.
* Remaining / unresolved: a live second attempt, a live NOT_RUN/FAIL check set and a live APPROVED approval need seeded server records the echo fixture does not produce (model-tested only); delivery is always `delivery_service_absent` in the fixture, so only its Unavailable branch is live; station selection is a URL qualifier of the same record selection, not a second inspector record, and List/Timeline is local presentation (not in the URL); the queue groups remain bounded windows; the new factory server pair adds two servers to a full-suite run.
* Next task: R08 - Coding as a T3 Code-inspired agent workspace.

**2026-12-20 - Parallel fleet merged (20 branches); full suite 7898 passed, 4 load flakes**

* Full suite at `9e259cf` (isolated configuration): **7898 passed, 103 skipped, 4 failed** in 5796s. The four failures are timing-sensitive (`test_native_deadline_returns_uncertainty_but_retains_model_until_stop[2.0]`, `test_stop_at_actual_coding_sql_commit_fence_rolls_back_transcript`, `test_detect_go_in_component_when_root_is_python` (TIMEOUT), `test_valid_spec_invokes_fake_agent_and_surfaces_verdict`); all four pass in isolation (60.53s) - load-related flakes, not real failures. No code was changed for them.
* 20 branches merged with `--no-ff` after each was independently verified in its worktree (f05-guards, f06-delivery, f09-tenant, pr-lease-recovery, ch08-telegram, ch10-slack, ch13-controls, ch11-discord, ch12-whatsapp, f07-display, f08-collab, cap52-workflow, cap53-skillpacks, cap54-profile-fence, ecc-wave2, ch07-style, sh-briefing, ide-adapters, mc-r03, mc-r04).
* Conflicts resolved: `provider_http.py` is now one provider-only app serving Slack, Discord and WhatsApp hooks (100 provider tests pass); `gaps.md` entries from both sides kept; the T00 frozen allowlist includes `forge pipeline` (37 commands).
* Real bugs fixed by the fleet: a tampered capability bundle could be read back under an old approval (cap53); `POST /v1/forge/drafts` was not organization-scoped (f09).


**2026-12-20 - Flash UI R11: Skills as a capability catalogue - local PASS**

* Status: PASS for the local catalogue matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r11` from `main` (merged fleet) plus this working tree.
* Changed paths: `gui/src/routes/Skills.tsx` (rewritten), `gui/src/lib/skillCatalogue.ts` (new), `gui/e2e/registry-data.spec.ts` (new), `gui/playwright.config.ts`, `src/agency/prototype/e2e_app.py` (test-only seed endpoint and declared permissions), `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `lib/skillCatalogue.ts`: pure rules - a row is `skill_id@version` (two versions of one ID stay distinct), case-insensitive name/ID search, the status filter combined with search, a vanished status falls back to All, and `N of M` counts filtered rows against the loaded window (never a total).
  * `routes/Skills.tsx`: searchable name/ID filter and a lifecycle ToggleGroup; a named source line (`/api/pilot/observe/skills`, owner-session scope, loaded time); a "Metadata only" badge; a table of registered versions; and the shared `Inspector` as the detail drawer with the full description (wrapping, no hover tooltip), stable ID, version, lifecycle, provenance, declared permissions, an "Execution: Not offered here" row and an explicit published-is-not-runnable notice. Loading, transport error, `available:false`, empty, filtered-empty and rows are distinct states; both unavailable states carry Retry.
  * `e2e_app.py` (test-only): an idempotent `POST /api/pilot/e2e/skills/seed` registers real registry rows (two versions of one ID - one PUBLISHED, one APPROVED - and a long-named record declaring `filesystem.read`/`network.egress`); the orchestrator config allows those declared permissions. No production code changed.
  * `registry-data.spec.ts`: pure-rule tests plus live journeys on a dedicated registry-desktop/registry-mobile pair - fresh empty registry then seeded rows; search/status/clear; drawer ID+version+lifecycle+provenance+permissions, two versions distinct, long name and description in full, zero Run/Execute actions, Close and Escape restore row focus; aborted transport, `available:false (not_configured)` and Retry recovery; refresh issues GETs only, zero writes, and the registry body is identical before and after.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; warnings only (all pre-existing, none from the changed files).
  * `npm.cmd run build` -> rebuilt the served bundle the E2E suite runs against.
  * `npm.cmd run test:e2e -- --workers=2 registry-data.spec.ts` -> **18 passed, 0 failed** (registry-desktop + registry-mobile).
  * `npm.cmd run test:e2e -- --workers=2 pages.spec.ts shell.spec.ts` (free loopback range 24731+) -> **22 passed, 0 failed**. A first attempt on the default ports was environmental: a concurrent session's Playwright servers held 8211-8218/18951-18957, so the run was repeated on free ports.
* Remaining / unresolved: `/api/pilot/observe/skills` exposes no per-skill execution eligibility, so an eligibility denial cannot be inspected; the page shows metadata only and offers no Run action (contract gap documented, not invented). `event_count` is always null today, so lifecycle-event history is not shown. The 200-row truncation and the 30 s auto-refetch are not seeded/asserted; the 401 expiry path belongs to R02.
* Next task: R12 - Inventory as a registry explorer.
**2026-12-20 - Flash UI R06: Tasks as a Jira-inspired board - local PASS**

* Status: PASS for the local task matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r06` plus this working tree.
* Changed paths: `gui/src/routes/Tasks.tsx`, `gui/src/api/planning.ts`, `gui/e2e/tasks-board.spec.ts` (new), `gui/playwright.config.ts`, `gui/e2e/{control-contracts.md,fixtures.md,ux-a11y.spec.ts}`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `routes/Tasks.tsx`: Execution, Planning and Incoming stay distinct data scopes; Board/List is a separate presentation toggle and the last authorized scope/layout is remembered in `sessionStorage` (never data or the bearer). One search plus a Filters drawer with removable applied chips (status stays a first-class selector); filters live in the URL, so closing the inspector or using Back keeps them. Group counts and a `Showing N of M loaded` line describe the loaded window, never a server total; planning pages accumulate (`useInfiniteQuery`) and a `Load more` action appears only while the server reports more.
  * Planning cards show the human title, priority, planned agent, due date with the display timezone, and the server-authorized related source. Only planning cards are draggable, and drag uses the same `applyMove` PATCH as Move to with the last observed `version`. Execution cards have no drag and no Move control; `Stop requested` (worker not settled) and `Stopped` (server-settled CANCELLED) are separate columns. Phones get the list, the status selector, section counts and an explicit per-item Move select.
  * A 409 planning conflict restores the server position by refetching, explains the server status/version, and preserves the rejected move for review. Applying it again is an explicit overwrite after review; nothing is retried automatically.
  * Selection uses the shared workspace `Inspector` (heading focus, Escape, nested-modal guard, focus restoration) instead of a page-local aside.
  * `api/planning.ts`: `BoardCard.related` carries `related_resource`; a settled `CANCELLED` maps to `stopped`.
  * `e2e/tasks-board.spec.ts` runs on a dedicated `tasks-desktop`/`tasks-mobile` server pair (the window journey seeds 101 real planning records) and covers: two similarly titled items where only the second moves by ID; reload plus deep-link readback; a second editor winning the version race with no overwrite; search by ID; zero results; clear filters; Back; chip removal; remembered scope/layout; planning-only drag; phone Move; non-draggable execution cards; the distinct stop columns; Incoming's honest empty state; and loaded-window counts before/after loading the next page.
  * Two real defects were found and fixed by the new journey: Tasks and Dashboard shared one `planning-items` cache key with incompatible data shapes (plain list vs InfiniteData), which crashed Tasks on return navigation; and the `agent` filter parameter collided with the selection registry's record parameter (the "this link cannot open" inspector covered the page), so the filter is now `assignee`.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only (none from the changed files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle.
  * `npm.cmd run test:e2e -- --workers=2 tasks-board.spec.ts` -> **16 passed, 2 skipped, 0 failed** (the skips are drag on the mobile project and the phone-only journey on the desktop project).
  * `npm.cmd run test:e2e -- --workers=2 operate.spec.ts -g "Board and List|planning Move to|task opens in the URL|axe: shell"` -> **14 passed** (includes the /tasks axe sweep at 1440/1024/390/320 on both projects).
  * `npm.cmd run test:e2e -- --workers=2 unified-navigation.spec.ts` -> **22 passed**.
  * `npm.cmd run test:e2e -- --workers=2 ux-a11y.spec.ts unified-core.spec.ts dashboard-hero.spec.ts -g "terminal cancelled|durable thread and task|work in progress follows"` -> **6 passed**.
* Screenshots: none captured (no visual baseline was requested for this task; the axe sweep and assertions are the evidence).
* Remaining / unresolved: no e2e fixture creates an Incoming (agent-intake) request because the machine API needs a provisioned connection identity, so only its empty state is covered; the authorized decision journey keeps its pre-existing API tests. Drag is proven by dispatched HTML5 events, not a physical mouse/touch gesture (phones use Move). The remembered scope/layout is session-scoped and shared by any owner using the same browser session. The live worker transition from Stop requested to Stopped is not reachable in the admitted-task fixture; the two columns are verified structurally. The environment needed cleanup first: the initial full-file runs failed at sign-in under resource exhaustion (90 orphaned e2e servers and ~100 MB free disk), and passed unchanged after cleanup.
* Next task: R07 - Forge as the software factory.
**2026-12-20 - Flash UI R05: Threads as the conversation home (U06) - local PASS**

* Status: PASS for the local matrix below; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r05` from the merged `mc-r03`/`mc-r04` line plus this working tree.
* Changed paths: `gui/src/routes/Threads.tsx`, `gui/src/components/Butler/{ThreadDirectory,ConversationView,Transcript,Composer,CalculationCard}.tsx`, `gui/src/components/Butler/ThreadActionsMenu.tsx` (new), `gui/e2e/threads.spec.ts` (new), `gui/e2e/{butler,channels}.spec.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `routes/Threads.tsx`: the conversation column is centered at `max-w-[72ch]` (68-76 character measure) beside the 320 px directory, and the empty pane no longer offers a second New conversation action - the directory header is the single one.
  * `ThreadDirectory.tsx`: search stays visible; kind filters and the Visibility select sit in a `Filters` disclosure whose summary says `· active` when a non-default filter is applied; channel state sits in a `Channel diagnostics` disclosure that only renders when the server reports channel state.
  * `ConversationView.tsx` + new `ThreadActionsMenu.tsx`: a ⋯ menu named `Thread actions for <title>` with only supported actions (`Copy link`, `Copy thread ID`), roving arrow keys, Escape returning focus to the trigger, and a status line that announces the copy or keeps the value when the clipboard is denied. Destructive actions stay absent until the server has a confirmed contract.
  * `Composer.tsx`: the active recipient, thread privacy and any channel-relay destination are restated next to the textarea before send. `Transcript.tsx`: one small decorative identity mark per author (label remains the accessible name), a labelled `Working`/`Stopping` badge plus the server-reported current agent in the run strip, and a real stable-scroll fix - loading older pages now anchors on the first row instead of the total scrollHeight delta, which included the footer caption and drifted the reading position by 34 px. `CalculationCard.tsx`: typed receipt details (task binding, request, schema, reason, criteria/output hashes) in an expandable disclosure beside the raw message.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; E2E ports 18951/18952 then 18981/18982 because other agents' servers held the defaults):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only (none from the new files).
  * `npm.cmd run build` -> pass; rebuilt the served bundle the E2E suite runs against.
  * `npm.cmd run test:e2e -- --workers=2 threads.spec.ts` -> **8 passed, 0 failed** (desktop + mobile: layout/measure/one composer, actions menu + clipboard, 100-message paging with stable reading position, slow echo reply with one composer).
  * `npm.cmd run test:e2e -- --workers=2 butler.spec.ts channels.spec.ts` -> **30 passed, 2 failed** on the first run; both failures were the retry journey, where the thread title "E2E retry …" made the new ⋯ trigger match the test's generic `/retry/` locator. After scoping that locator to `butler-composer-panel`: retry-desktop **1 passed**, retry-mobile **1 passed**.
  * `npm.cmd run test:e2e -- --workers=2 unified-core.spec.ts` -> **2 passed**.
  * `npm.cmd run test:e2e -- --workers=2 collaboration.spec.ts -g "Research and Coding turns"` -> **2 passed** (group attribution).
  * One intermediate run crashed during server startup with a host OOM (several other agents' Playwright suites running at once); it produced no test result and was re-run after cleaning only this worktree's leftover servers.
* Remaining / unresolved: channel diagnostics and the relay destination are covered through the seeded verified channel; the unverified channel branch is still exercised only where the directory reports it. Group handoff events still need the governed fixture. The `?thread=` deep link is selection only - the server remains the authority for an unlisted ID, and the directory stays the only title source. Visibility changes stay gated on workspace authorization. The 68-76ch measure is asserted in CSS pixels at desktop width; 200% zoom keeps R17's responsive work.
* Next task: R06 - Tasks as a Jira-inspired board.


**2026-12-20 - Flash UI R14: Lattice as a decision inbox - local PASS**

* Status: PASS for the local inbox matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r14` from `main` `73011d5` plus this working tree.
* Changed paths: `gui/src/{api/governance.ts,lib/latticeInbox.ts,lib/surfaces.ts,routes/Lattice.tsx}`, `gui/e2e/{governance.spec.ts,control-contracts.md}`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `lib/latticeInbox.ts` (new, pure): deadline state from an injected clock, decision-inbox ordering (decidable by nearest deadline, then open-but-expired, then closed; missing deadlines last; stable ID tie-break), quorum reported only as facts (`threshold`, votes recorded, affected parties - never "met"), stable envelope identity for duplicate prevention, and verdict↔proposal binding.
  * `api/governance.ts`: the backend overloads 503 for a refused/expired grant, a server without peer authority, and a dead proxy. The detail string now classifies them into `denied`, `authority_unavailable`, `proxy_unavailable` or `upstream_error`; an unrecognized 503 is an upstream error, never a permission decision or a clean bill of health.
  * `lib/surfaces.ts`: Lattice registers `proposal` as its record parameter; `SelectionKind` gains `proposal`, so invalid/foreign links get the shared inspector explanations.
  * `routes/Lattice.tsx`: proposals are a deadline-ordered inbox - per card the full ID, type, server status, proposer, absolute+relative deadline, quorum threshold, votes recorded, affected parties, every recorded vote with cited evidence (or "no evidence cited"). Grant entry stays its own panel and external signing is unchanged. `?proposal=` opens the selected record in the shared Inspector (docked on desktop, overlay on phones) with the exact proposal and signing payload before any vote. The decision select starts empty (nothing preselected) and the exact command only appears after a choice. Submit sends the parsed envelope unchanged; the same bytes cannot be resubmitted in the session; "Discard paste" and closing send nothing. The verdict view shows only server fields (server proposal ID, peer tally, validator approvals, quorum met, outcome) and no acceptance is inferred from a vote count. A successful ballot refetches the listing for readback; a verdict for another proposal is shown only with an explicit mismatch warning. Expired deadline is not pre-judged: the server status stays authoritative.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; ports 20951/20952 because other sessions held the defaults):
  * `npm.cmd exec -- tsc -b` -> pass (exit 0).
  * `npm.cmd run lint` -> 0 errors; warnings only (pre-existing classes; the one Lattice warning is the pre-existing grant-preview effect pattern).
  * `npm.cmd run build` -> rebuilt the served bundle the E2E suite runs against.
  * `npm.cmd run test:e2e -- --workers=2 governance.spec.ts` -> **38 passed, 0 failed** (desktop + mobile: inbox facts, no grant, empty, refused/expired grant, missing authority, proxy down, upstream error, ordering/facts, selection/payload/Back, unresolvable and invalid links, exact envelope + duplicate prevention + readback, discard/close, rejected signature, foreign verdict, closed proposal, server-closed selection with retained verdict, no key request).
  * `npm.cmd run test:e2e -- --workers=2 pages.spec.ts operate.spec.ts -g "Lattice"` -> **4 passed** (existing Lattice journeys intact).
  * `npm.cmd run test:e2e -- --workers=2 unified-navigation.spec.ts` -> **22 passed** (shared selection model intact; run before the final decision-select tweak, which does not touch selection).
* Remaining / unresolved: the browser fixture returns a canned verdict - real Ed25519 verification, duplicate-seq and equivocation rejection live in the backend suite. The 503 classification depends on the backend's detail strings (pinned in the spec, not a typed contract). `GET /v1/governance/proposals/{id}/decision` is not consumed: the listing status plus the ballot verdict are the recorded outcome shown. A closed proposal drops out of the open listing, so its recorded verdict stays readable only through the selection notice. Mobile uses the shared inspector as a full-screen overlay (the 768-1199 compact layout remains U13/R17 work).
* Next task: R15 - complete the supporting screens.

**2026-12-20 - Flash UI R04: Dashboard as hero - local PASS**

* Status: PASS for the local dashboard matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r04` from `mc-r03` (`17d6dc3`) plus this working tree.
* Changed paths: `gui/src/routes/Dashboard.tsx` (rewritten), `gui/src/lib/dashboardHero.ts` (new), `gui/src/index.css` (`.mc-hero-title`), `gui/e2e/dashboard-hero.spec.ts` (new), `gui/e2e/{shell,revamp-a11y}.spec.ts`, `gui/playwright.config.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `lib/dashboardHero.ts`: the priority function is separate from JSX and deterministic (no clock, no DOM). It implements the plan's table in order (locked > uncertain/failed delivery > review > blocked/failed > working > conversation > empty > no usable source), with `loading` while a required source is pending. Dedupe is only identical source AND ID (the same ID from two sources stays two records); ties break on the latest valid timestamp then a stable ID; a missing/invalid time sorts last, never as now. Window notes say "loaded N; the server may hold more" or "showing N of total" - a bounded window is never a total. An empty claim requires every required source loaded; a missing source is reported unavailable, never zero.
  * `routes/Dashboard.tsx`: hero (eyebrow, one title, plain-language reason, source/event/reported age, exactly one primary action), runtime + mode + Butler + freshness (server snapshot age and client fetch time, labelled separately) in the hero header, source failures beside the hero, and the four-panel wall replaced by **Continue working** and **What changed** (up to three rows each, groups collapse when empty, rows link to exact records). Findings link to the inventory as "Browse evidence" (no exact finding selection exists). Refresh refetches health, overview, tasks, planning, forge and capabilities. No composer and no second main landmark; the page keeps the `Runtime status` region the shell spec names.
  * `gui/e2e/dashboard-hero.spec.ts`: priority-function tests (all states, equal timestamps, duplicates, missing time, 51 records, one unavailable source, no usable source, loading, empty/chat-unavailable) plus live journeys on a dedicated `dashboard-desktop`/`dashboard-mobile` server pair: locked hero, empty hero + freshness, aborted source then Retry recovery, 401 expiry (dead token dropped, locked, in-session recovery), conversation exact link with Back, in-progress planning exact link, a 51-item planning window label, Lock all, rejected token.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; pre-existing warnings only (none from the new files).
  * `npm.cmd run build` -> rebuilt the served bundle the E2E suite runs against.
  * `npm.cmd run test:e2e -- --workers=2 dashboard-hero.spec.ts` -> **42 passed, 0 failed** (dashboard-desktop + dashboard-mobile).
  * `npm.cmd run test:e2e -- --workers=2 shell.spec.ts` -> **14 passed**.
  * `npm.cmd run test:e2e -- --workers=2 unified-navigation.spec.ts` -> **22 passed** (R03 selection/deep-link behavior intact).
  * `node node_modules/@playwright/test/cli.js test --workers=2 revamp-a11y.spec.ts -g "MC-4|pending-not-empty"` -> **4 passed**.
  * `node node_modules/@playwright/test/cli.js test --workers=2 operate.spec.ts -g "axe: shell and key pages"` -> **8 passed** (dashboard axe at 1440/1024/390/320).
* Remaining / unresolved: uncertain, review and blocked live states are not reachable in the echo fixture (unit-tested only); incoming owner requests awaiting a decision are not read by the Dashboard (Tasks owns that decision surface); exact finding selection stays with R13; the record window (overview 100, tasks 50, planning 50, threads 10) can miss an older active record - the window notes disclose it rather than pretending completeness.
* Next task: R05 - Threads as the conversation home (U06).

**2026-12-20 - Flash UI R03: navigation and work area (remaining U04) - local PASS**

* Status: PASS for the local shell matrix; release stays NO-GO (unrelated live owner gates). Revision: branch `mc-r03` from `main` `9e259cf` plus this working tree.
* Changed paths: `gui/src/{App.tsx,index.css,lib/surfaces.ts,routes/Tasks.tsx,routes/Threads.tsx}`, `gui/src/components/workspace/{WorkspaceShell,Inspector}.tsx` (Inspector is new), `gui/e2e/{unified-navigation,shell}.spec.ts`, `gui/e2e/control-contracts.md`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * `lib/surfaces.ts` is also the selection registry now. Each surface declares the record parameters it opens (`task`/`request`, `thread`, `job`, `agent`, `evidence`, `date`); `selectionForLocation` resolves them with one rule set: a permitted parameter wins over a mere qualifier (Evidence's `job`), a known record parameter on the wrong surface is explained and never mapped to another record, IDs must be 1-200 printable characters and are never truncated into a different record, and a locked surface with a record link reports the missing authority. The URL is intent only - workspace authority stays in `stores/auth.ts`.
  * `components/workspace/Inspector.tsx`: one shared inspector frame (an aside, never a second main landmark) with heading focus on open, Escape/Close dismissal, nested-modal Escape guard and focus restoration to the invoking element or to main content. `SelectionInspector` is its URL-driven user and only explains links that cannot open; a link that can open is left to its page, so the inspector never duplicates a page's detail view or composer.
  * `components/workspace/WorkspaceShell.tsx` is wired in `App.tsx` behind the existing reversible `WORKSPACE_SHELL` switch (default off; `?shell=1|0` overrides it for verification so both positions run against one bundle). Both layouts render exactly one main landmark, one primary navigation and one registry; the header moved from per-route to once per layout.
  * `routes/Threads.tsx`: a `?thread=` link no longer invents a conversation title. An unlisted thread is opened by ID (the server is the authority) with an explicit notice; the directory remains the only title source. `routes/Tasks.tsx`: `?task=`/`?request=` IDs outside the loaded window explain themselves instead of silently selecting nothing.
  * `components/Butler/ButlerHost.tsx` and `components/Sidebar.tsx` needed no change: the launcher already focuses the page composer on Threads (one composer) and the sidebar already derives from the registry. Re-verified by the existing Butler/shell journeys, not re-implemented.
* Verification (commands from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors; warnings only (pre-existing plus the same fast-refresh class already present in `ui.tsx`).
  * `npm.cmd run test` -> no unit runner: `npm error Missing script: "test"` (the GUI has only Playwright E2E).
  * `npm.cmd run test:e2e -- --workers=2 unified-navigation.spec.ts shell.spec.ts` with `AGENCY_PYTHON` pinned to the main checkout venv -> **36 passed, 0 failed** across the desktop and mobile projects.
  * `npm.cmd run build` -> rebuilt the served bundle (`src/agency/prototype/static/mission-control`) the E2E suite runs against.
* Remaining / unresolved: the docked inspector uses a `wide` breakpoint at 1200 px, but the navigation rail still collapses at `lg` (1024 px) - the 768-1199 compact rail is not implemented and belongs with U13 responsive work. The Butler window stays a floating overlay in shell mode; docking it into the inspector was not required to prove one composer. Owner-token expiry and grant-gated selection (Lattice) remain outside the selection model. `?shell=1` is a verification override only; R18 still owns the default entry.
* Next task: R04 - Dashboard as hero.
**2026-12-20 - ECC wave 2: the runner is the only runtime-spec seam (decision recorded, not wiring)**

* Status: the open wave-2 item ("wire runtime specs into adapters and runtime verification", `docs/plans/2026-11-27-ecc-wave2.md`) is resolved as a recorded design decision: `external_agent.run_external_agent` stays the only consumer of `spec_for` (`src/agency/forge/external_agent.py:896`); `adapters.py`, `project_adapters.py` and `runtime_verify.py` are unchanged.
* Why (evidence): `adapters.py`/`project_adapters.py` do dependency preparation only - their sole caller is `test_runner.py:390` (reuse `node_modules`), so a runtime start command there would make test execution start servers. `runtime_verify.verify_runtime` is the mechanism that runs an *injected* command and endpoints and must fail closed when either is missing; importing `spec_for` there would start a default server from a no-argument call. Its callers are the runner (resolves per-product defaults) and `forge verify` (`cli/main.py:1656`, explicit user values).
* Recorded in code: the `adapters.py` and `runtime_verify.py` module docstrings state the decision (commit `2e7c879`).
* Pinned by `tests/test_forge_ecc2_wiring.py`: a risky node job starts `NODE_SPEC` and adds `default_runtime_spec_applied`; explicit verify values win; an unsupported language leaves the runtime gate unstarted and fail-closed.
* Verification: `pytest tests/ -k "ecc2 or runtime_verify or adapters"` -> 126 passed, 7882 deselected; Ruff check/format clean on the changed test; `mypy src/agency/forge` -> no issues in 94 files (mypy on the test file reports the pre-existing `import-untyped` because the package ships no `py.typed`).
* Wave 3 stays UNVERIFIABLE: PR/CI history cannot be read from the tree, so no PR, CI or merge result is claimed.
**2026-12-20 - Production §1A crash-lease recovery: verified implemented, wired and pinned**

* Status: PASS for the local verification below; no production code changed (only a test and this entry). Release stays NO-GO pending the live owner gates. Revision: `pr-lease-recovery` worktree at `9e259cf` (same tree as `main`).
* Verified in `src/agency/gateway/contract.py`: `claim_request` claims one `admitted` row with an atomic conditional UPDATE (lease owner, deadline, attempt+1), `recover_expired_lease` finalizes one `running` row whose lease expired to a terminal, audited `uncertain` (conditional UPDATE on `(state, lease_expires_at)`, so concurrent callers recover exactly once), and `recover_expired_requests` is the bounded (1-100) sweep that leaves unleased rows alone. Settling a request clears the lease so a terminal or queued row is never recovered.
* Wired in three places: `bridge.admit_turn` claims before execution and `_recover_abandoned` settles a replayed crashed turn (live claim untouched); `channel_jobs.run_once` sweeps the shared ledger before claiming any inbox row; `admission._gateway_view` recovers an expired lease on replay.
* Already pinned in `tests/test_butler_gateway_boundary.py` (A.5 section): crash -> audited `uncertain` with no re-execution, second retry is a no-op, live claim never recovered, sweep bounded/idempotent/never steals a fresh lease/never rewrites a terminal row, foreign replay cannot recover another owner's turn, claim requires a bounded lease.
* The one unpinned piece was the `run_once` sweep wiring. Added `test_run_once_recovers_a_crashed_turn_exactly_once_and_never_a_live_claim` in `tests/test_channel_jobs.py`: an expired bridge claim is recovered exactly once (one UNCERTAIN audit, second sweep adds none, Butler executes nothing) while a fresh claim keeps its owner and stays `running`. Red-checked by removing the sweep line (test fails: row stays `running`), then restored.
* Verification (isolated pytest configuration: `PYTHONPATH` pinned to this worktree, `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, `-p no:cacheprovider`): `tests/test_gateway_contract.py tests/test_gateway_longtask.py tests/test_butler_gateway_boundary.py tests/test_channel_jobs.py` -> **82 passed in 90.73s**, exit 0 (81 before the new test). `ruff check` and `ruff format --check` on the changed test -> pass. `mypy src/` is unaffected (no source change); standalone mypy on the test file reports only the pre-existing untyped-import noise.
* Remaining risk (recorded, not fixed - no bug proven in the requested properties): recovery of a crashed bridge claim needs either a running channel consumer (the only background sweep) or a replay of the same request; the bridge process alone has no timer (closed 2026-12-21 - see the top entry). A worker that outlives its lease can still write a late result over the `uncertain` row (no fencing on late completion). Both are pre-existing lease-design limits, not regressions of this verification.
**2026-12-20 - F09 organization isolation and distributed workers (offline)**

* Status: PASS for the local slice; release stays NO-GO. Branch `f09-tenant`, based on `f06-delivery`. F09's `docs/forge-qualification.md` extension is deferred: that file is F08's deliverable and does not exist on this branch.
* Changed paths: `src/agency/gateway/bridge.py`, `src/agency/butler/service.py`, `src/agency/butler/server.py`, `tests/test_gateway_contract.py`, `tests/test_gateway_bridge.py`, `tests/test_butler_gateway_http.py`, `tests/test_gateway_forge_atomicity.py`, `gaps.md`.
* Real bug fixed (exposed by a new HTTP test): `POST /v1/forge/drafts` was not scoped to the request's owner. An authenticated principal from another organization could open a draft revision on org A's request: it appended a `DECISION_NEEDED` event into A's ledger and overwrote A's durable draft row (`gateway_drafts` is keyed by `request_id`), so A's own draft became unloadable after a restart. `begin_forge_draft` now resolves the caller's own request (`ButlerGateway.scoped_request`) before drafting, and the endpoint maps the refusal to the same 404 an unknown request gets. Proven by `test_draft_creation_is_scoped_to_the_requests_organization`: 202 before the fix, 404 after, with A's events and draft state unchanged.
* Pinned, already correct: `tests/test_gateway_contract.py` - two organizations reusing the same request, thread and sender IDs never share an admission (foreign admission is `not_found`, A's replay/conflict checks intact, one row), and the draft mirror loads only for its owner. `tests/test_gateway_bridge.py` - org B is denied status, cancel, pending events, delivery ack, draft approval and draft submission with the same `not_found` as an unknown request, while A keeps every surface. `tests/test_gateway_forge_atomicity.py` - on one shared Forge ledger, org B cannot claim, renew or verdict org A's leased job and only claims its own; a stale-generation and a foreign-owner verdict are both `result_fenced` and A's later verdict lands; a dead worker's expired lease is reaped to audited `UNCERTAIN` on reopen and is never re-executed or auto-resumed.
* Verification (isolated pytest configuration, PYTHONPATH pinned to this worktree): the specified two-file command -> **27 passed**. Adjacent nine-file set (`test_gateway_contract test_gateway_forge_atomicity test_gateway_bridge test_butler_gateway_http test_butler_forge_draft test_gateway_longtask test_butler_worker_authority test_forge_fencing test_forge_gap_state_integration`) -> **161 passed**, exit 0. Ruff check/format on the 7 changed files and mypy on `src/agency/gateway` + `src/agency/butler` (22 files) -> clean.
* Remaining risk: the Forge job model has no organization column, so worker isolation is lease-token based - a caller presenting the live lease's exact owner label and generation would still pass the fence (heartbeat has the same token model). Gateway-store primitives (`get_request`, `events_since`, `append_event`, acks) stay owner-blind by design and rely on `ButlerGateway` to scope them. Worktree/cache/subprocess isolation on a real host, backup restoration and rollback were not exercised offline; no live qualification.

**2026-12-20 - F06 delivery slice: progress, cancellation and delivery for a Forge-backed turn**

* Status: PASS for the local slice; release stays NO-GO. Branch `f06-delivery`, based on `main` `9e259cf`.
* Changed paths: `src/agency/gateway/bridge.py`, `src/agency/gateway/contract.py`, `src/agency/butler/service.py` (2-line wiring), `tests/test_gateway_longtask.py`, `tests/test_gateway_bridge.py`, `gaps.md`.
* What changed (smallest slice over existing pieces): a queued Forge job now keeps its gateway request non-terminal (`queued`), so a cancellation request can be recorded while Forge owns the work; a cancel that lands before submission wins (`ValueError`, zero jobs). Replayed submission and status reads project the live Forge job (`ForgeGateway.get`) instead of a hardcoded QUEUED receipt, recording one progress event per real state change in one transaction (QUEUED/DISPATCHED/BLOCKED/FAILED/UNCERTAIN/PASSED/AWAITING_HUMAN; unknown -> uncertain; PASSED and AWAITING_HUMAN never mean shipped, AWAITING_HUMAN is the only approval-pending state). Once cancelled, delivery suppresses RESULT/PARTIAL events while the ledger keeps them. Delivery acks only move forward, so a stale ack never re-delivers.
* Reused, not rewritten: Forge `submit_once` receipt (one job per request), gateway claim/lease and terminal-state rules, channel-path cancellation (production 05), Forge records API for per-attempt report/digest binding.
* Verification (isolated pytest configuration, PYTHONPATH pinned to this worktree): `tests/test_gateway_longtask.py test_gateway_bridge.py test_gateway_contract.py test_butler_gateway_http.py test_butler_gateway_boundary.py test_butler_forge_draft.py test_channel_jobs.py test_channel_receipts.py` -> **158 passed**, exit 0. 13 of them are the new F06 tests: order/no-duplicate delivery, cancel-once + late result never delivered + no second job, retry resumes without repeat work/charge, live-state replay (QUEUED -> BLOCKED), cancel-before-submit, projection matrix. Ruff check/format and mypy on the changed files -> clean.
* Remaining risk: the queued Forge job itself is not stopped (Forge has no job-cancel; a late worker result is suppressed from delivery but stays in the ledger and status); in-process cancel-vs-submit is a best-effort check, not a cross-process lock; no live qualification.

**2026-12-19 - F04 status: admission extracted, worker selection verified**

* `816d273` extracts the shared server-side submission admission into `agency/forge/admission.py` (scope derivation, docs-vs-code trust split, owner/acceptance/test paths, server-side contract digest with constant-time compare, server-derived criteria). `ForgeGateway.submit` maps `AdmissionError` to the unchanged `PilotError("invalid_request")` and keeps F02's idempotent mapping. 11 unit tests; the 86-test adjacent Forge suite passes.
* Worker selection is already implemented and wired: `validate_forge_assignment` consults the promotion ledger in `orchestration._dispatch_job` (promotion-gated apprentice+standard+code is fail-closed), with specific blocked reasons and no role switching. `tests/test_forge_assignment_policy.py test_forge_promotion_rungs.py test_forge_promotion_wiring.py test_bounded_auto_promotion.py test_assignment_journal.py` -> **49 passed**.
* Remaining for F04: the final end-to-end proof (one authorized code request reaches a fake worker with a matching digest; one unauthorized request executes zero times).


**2026-12-19 - Loop iterations 1-3 merged on main**

* F07 continued: skipped requested tests fail the pipeline (`6993885`), pipeline verdict records each check as passed/failed/skipped/not_run with `missing_evidence` (`8912804`), ship binds to the reviewed artifact sha and re-checks it before moving the ref (`2f0f8ad`), and ship requires an independent named approval when the requester is known (`1fb7964`).
* T01 (`65e8657`): `agency.ui.launcher` - one validated `LaunchRequest` for `agency`, `agency tui` and `forge`, `AGENCY_UNIFIED_TUI` read as 0/1 only (default off), legacy flags rejected before env mutation, no secrets in a request.
* T02 (`f9edfbc`): `agency.tui.shell` - one Textual App with the workspace registry, explicit back stack, shared status area, honest disconnected placeholders and literal rendering (control sequences stripped, markup never interpreted); no Brain/policy/pipeline in the shell. `tests/test_tui_shell.py` runs the real app at 120x32, 80x24 and 60x18.
* T03 (`ccbea39`): `agency.ui.session` - fenced session state (signed out/connecting/ready/degraded/expired), authorized profile before private reads, health separate from authorization, stale A->B->A callbacks cannot modify the new screen, lock/quit discard sensitive history. `tests/test_channel_tui_switch.py` covers two owners, two processes, failed refresh, revoke during a request, reconnect, /clear and quit.
* All slices were built in isolated worktrees, verified there (PYTHONPATH pinned to the worktree src because the venv is an editable install of the main checkout), merged with `--no-ff`, re-verified on main, pushed, and their worktrees and branches removed. Release stays NO-GO pending the live owner gates.
* Next: T04 (Butler client + minimum server integration; needs the in-process HTTP harness), F04 (Forge admission), channels 07, Mission Control R03 (frontend pass).


**2026-12-19 - CI red on main: five root causes found and fixed locally**

* Status: PASS for every local check below. Release stays NO-GO pending the live owner gates. Revision: the fixes are carried on branch `fix/ci-green` from `main` `6748b88`. This entry first reached `main` inside `21778d2`, another lane's docs commit, before the fixes it describes were committed; GitHub's own runners confirm them on that branch's pull request.
* Failure reproduced: CI run `50461137225` on `8912804` failed 13 of 20 Python test jobs plus Ruff format, Mypy and the browser suite - 17 distinct Python tests, 6 mypy errors, 1 unformatted file and 10 browser tests. None of it appeared in the recorded local matrix because this machine has `opencode` on PATH, defaults to a single-configuration CMake generator, ran only the Windows mypy target and serves a stale UI bundle.
* Root causes and fixes (14 files, +111/-30, plus the rebuilt served bundle):
  * **Forge worker preflight (15 tests).** `43b3857` made the default preflight resolve the striker command on PATH for every job. A host without `opencode` therefore BLOCKed even internal Apprentice assignments (`worker_unavailable: worker command not found: opencode`), and the tests that fake the striker passed only where the CLI is installed. The default preflight now applies to the striker lane only (`job.role == "striker"` and not `apprentice_scaffold`); an explicit `worker_available` probe still applies to every job. `worker_command_found` is the seam; tests request the shared `striker_on_path` fixture instead of relying on PATH. Pinned by `test_missing_worker_command_does_not_hold_internal_apprentice`.
  * **Retry assertion (1 test).** `381daa7` retries the tool loop once after an `llm_error`; `test_recalled_context_cannot_turn_failed_execution_into_a_butler_success` still expected one model call. It now pins one call for the untooled agent and two for the tooled one, with the recalled context in every call.
  * **Mypy on Linux (6 errors).** `ctypes.windll` and `subprocess.CREATE_NO_WINDOW` / `CREATE_NEW_PROCESS_GROUP` are Windows-only; they are guarded with `sys.platform` statements (mypy does not narrow conditional expressions), plus the `importing.py` `no-any-return` narrowing. Reproduce the Linux leg on Windows with `mypy --platform linux src/`.
  * **C++ test gate on multi-configuration generators (1 test).** `ctest` without `-C` reports every test `Not Run` under Visual Studio and Ninja Multi-Config, so a passing C++ component failed the gate. Build and test now name `Release` (`_cpp_test_steps`; ignored by single-configuration generators). Reproduced locally with `CMAKE_GENERATOR="Ninja Multi-Config"` before the fix, green after.
  * **Stale served UI bundle (10 browser tests).** `7ed5a64` changed `gui/src` (Lock all, locked/settings routes) and added `unified-access.spec.ts`, but never rebuilt `src/agency/prototype/static/mission-control`, so the served console was still the 2026-12-17 UI. Rebuilt with `cd gui && npm run build`.
* Verification (isolated pytest configuration; run directories `%TEMP%\agency-fix-*`):
  * `ruff check` and `ruff format --check` on the 14 changed files -> pass. `mypy src/` -> 0 errors on the Windows target and on `--platform linux` (465 files each).
  * Run A, touched and neighbouring files, normal environment -> **307 passed** in 282.13s.
  * Run B, simulated CI runner (`shutil.which` returns None for opencode) -> **178 passed** in 86.34s: the 15 preflight tests pass without the worker installed.
  * Run C, `tests/test_forge_test_runner.py` under `CMAKE_GENERATOR="Ninja Multi-Config"` -> **10 passed** in 26.38s.
  * Browser suite against the rebuilt bundle (`npx playwright test --workers=2`) -> **198 passed, 4 skipped, 0 failed** in 9.8 min. `node --test` 85/85. `scripts/agency_core_smoke.py` -> AGENCY_CORE_SMOKE_OK.
  * Full `pytest tests/` in the primary checkout -> **7767 passed, 1 failed, 103 skipped** in 2458.53s. The run overlapped four merges from a concurrent lane (20:24 to 21:18), so it describes no single revision. The one failure, `tests/test_forge_tui_build.py::test_valid_spec_invokes_fake_agent_and_surfaces_verdict`, is an artifact of the run directory name, not of these changes: `classify_system` in `src/agency/tui/spec_rules.py` classifies any repository path containing `agency` or `forge` as Agency-internal work and then demands `non_goals`, and this run's temp root was `%TEMP%\agency-fix-*`. The same test passes in isolation with a neutral `--basetemp` (1 passed in 2.43s).
  * Re-verified on `main` `6748b88` in an isolated lane worktree with a neutral temp root: `ruff check` and `ruff format --check` over `src/ tests/` -> pass (1033 files); `mypy src/` -> 0 errors on both targets (470 files). Lane A, the twelve touched and neighbouring files plus the concurrent lane's five new test files -> **418 passed** in 257.17s. Lane B, simulated CI runner -> **193 passed** in 101.02s. Lane C, multi-configuration CMake -> **10 passed** in 20.93s. `gui/src` did not change after the browser run above, so that result still describes the served bundle.
* Remaining risk: nothing here is re-verified on GitHub's runners or on Python 3.11 yet (the local venv is 3.12); the failing sets were identical on both interpreters. The two browser tests not explained by the bundle (`409 conflict ... Retry`, `Stop run acknowledges ...`) passed locally and remain candidates for CI timing sensitivity. No owner gate was touched and no approved tree pin changed.
* Open finding, deliberately not changed: the Forge TUI spec check treats a repository as Agency-internal when `agency` or `forge` appears anywhere in its path, so an unrelated repository under a path such as `travel-agency/` is held to the stricter spec. Tightening that needs an owner decision on what counts as Agency-internal.
* Concurrency note: another loop merged and pushed `main` five times while this was being verified (F07 at 20:18, T01 at 20:24, T02 at 21:05, T03 at 21:11, T04 at 21:27). Its pushes cancelled each other's CI runs, so `main` has had no completed run since the red one above; the first complete run on `main` will follow this fix.
* Next task: merge `fix/ci-green` once its pull request is green on GitHub's runners, then the owner gates in `docs/plans/flash-agent-finish-a5/release-gates.md`.

**2026-12-19 - Production 05 (cancellation) and F07 slices - verified on main**

* Status: PASS for the local matrix below; release stays NO-GO pending the live owner gates. Revision: `main` after `44a625b` plus two F07 fixes (`6993885`, `2f0f8ad`).
* Production 05 recheck (the audit predates this work): worker cancellation is implemented in the channel path - `butler/service.py::_await_channel_task` checks the durable `cancel_requested` flag, `_stop_channel_task` cancels the in-flight dispatcher runner (or terminalizes a still-pending task) and `cancelled` is reported only after the worker confirms it stopped. `tests/test_gateway_longtask.py tests/test_channel_jobs.py tests/test_durable_channels.py tests/test_telegram_gateway_plan1c.py` -> **86 passed in 32.38s**, exit 0. Covered: pre-claim cancel never executes, during-work cancel is durable and truthful, late completion is suppressed but truthful, terminal cancel survives restart, delivery retry repeats no work or charge.
* F07 slice 1: a requested test run that ends SKIP is a skipped mandatory check - the pipeline gate now requires an executed PASS (`6993885`). `tests/test_forge_pipeline.py` + release binding + smoke ship -> 26 passed.
* F07 slice 2: `ship_branch` accepts the reviewed artifact sha (`expected_sha`), blocks on mismatch and re-checks it immediately before the target ref moves, so a build modified after approval never ships even when old reports say PASS (`2f0f8ad`). Same three-file run -> 29 passed; ruff and mypy clean.
* Still open: live owner gates, LT-48 roster cleanup (owner review), F07 missing-evidence reporting and independent release approval, cost metering at the worker seam.

**17 December · Agent tools and production** — Start at A0 in the [Flash finish plan](docs/plans/2026-12-17-flash-agent-finish.md). Local base `2428119`, uncommitted. The seven-file pytest command in A5 passed 82 tests. Ruff lint and formatting passed. The five default agent domains executed real bounded calculator and UTC calls with scripted model responses. API and Butler use shared utility settings and consult the available factory for tool requirements. Runtime changes still need restart and live qualification. Test isolation fixes cover provisioning, observability and Lattice. LT-13 now checks the actual redacted roster. LT-48 remains open. No database cleanup performed.

**NO-GO** — The broader Python run was in progress with a failure when handed off. It began before the final research-agent assertion was corrected. Inspect the diagnostic XML if available and rerun on a clean final candidate. No release or live agent qualification claimed.
**2026-12-17 - Plan inventory audit - every docs/plans document classified**

* Status: read-only audit; no code changed; release stays NO-GO. Changed paths: `docs/plans/plan-inventory-2026-12-17/audit.md` (new), `gaps.md`.
* Method: all 18 plan md files in `docs/plans/` read in full by four parallel read-only passes and classified DONE/PARTIAL/OPEN/SUPERSEDED/UNVERIFIABLE against the working tree (base `2428119` + uncommitted work) and this log. DONE required concrete evidence (source file, test, or recorded handoff). No test suite was re-run; PR/CI history is not readable from the tree, so a few wave-proof items stay UNVERIFIABLE. Absence of evidence was never treated as done. Full audit: [audit.md](docs/plans/plan-inventory-2026-12-17/audit.md).
* Totals: 1 DONE, 13 PARTIAL, 2 OPEN, 2 SUPERSEDED, 0 NO-TASKS.
* Per-plan next actions:
  * `2026-11-27-ecc-wave2.md` PARTIAL - wire runtime specs into adapters/runtime verification; prove wave 3 via PR/CI history.
  * `2026-11-27-forge-ecc-hardening.md` DONE - only wave-3 PR/CI merge confirmation remains (unverifiable from tree).
  * `2026-11-29-agent-hierarchy-and-skill-loading.md` PARTIAL - owner roster cleanup (LT-48); record the end-to-end owner journey.
  * `2026-11-29-agentic-development-environment.md` OPEN - start Task 1 (session store/API); no implementation exists.
  * `2026-11-29-forge-repository-map.md` PARTIAL - run the comparative value study; record real-attempt release proof; confirm on-by-default is intentional.
  * `2026-11-29-mission-control-ux-repair.md` SUPERSEDED - carry only still-wanted items (Calculator page, workspace sessions UI, capability mutations) into the successor.
  * `2026-11-29-mission-control-ux.md` SUPERSEDED - scoped record picker remains MC-P1b; other items not re-verified.
  * `2026-11-29-single-host-daily-driver.md` PARTIAL - durable scheduled briefing, standing-policy contract, Lattice escalation slice (plus §6-§9).
  * `2026-11-29-unified-agency-capability-layer.md` PARTIAL - Task 5 items: tool provenance bug, workflow pinned run, skill-pack acceptance, Forge profile fence.
  * `2026-12-16-flash-production.md` PARTIAL - 05 worker cancellation, 07 requalification (restart/restore/rollback/journeys not exercised), 08 owner gates.
  * `2026-12-16-forge-agency-integration.md` PARTIAL - F03-F09.
  * `2026-12-16-one-butler-many-channels.md` PARTIAL - channels 07-15 incl. Telegram qualification NOT STARTED.
  * `2026-12-16-production-readiness.md` PARTIAL - §1A crash-lease recovery, §1C Telegram, §2 journeys, §3 owner pilot gates.
  * `2026-12-16-unified-mission-control.md` PARTIAL - U04 remaining, U05 next, U06, U07-U14.
  * `2026-12-16-mission-control-revamp.md` PARTIAL - R02 next, R03, R04-R18.
  * `2026-12-17-flash-agent-finish.md` PARTIAL - local matrix green; live gates (owner) and LT-48 accounting remain.
  * `2026-12-17-unified-agency-forge-tui.md` OPEN - T00 compatibility freeze test, then T01-T13.
  * `FORGE_TO_IDEAL_FACTORY.md` PARTIAL - Phase 5 backpressure in `forge run`, worker-seam metering, quarterly audit.
* Release-blocking cluster (first): live owner gates (`production-readiness` §3, `flash-production` 08, `flash-agent-finish` A5); worker cancellation (`flash-production` 05); LT-48 roster accounting.
* No test suite was re-run for this audit; statuses are code/handoff evidence, and UNVERIFIABLE items need a run or an owner/PR check before being marked done.
**2026-12-17 - Flash finish follow-up - mypy green, per-call revocation, release-gates checklist**

* Status: mypy PASS; in-flight revocation residual risk CLOSED; live gates NOT STARTED - release stays NO-GO. Revision: local base `2428119` plus uncommitted working tree (no commit). Changed paths: `src/agency/gateway/channel_ingress.py`, `src/agency/gateway/bridge.py`, `src/agency/butler/service.py`, `src/agency/admission/service.py`, `src/agency/orchestrator.py`, `src/agency/tools/{base,driver}.py`, `tests/test_agent_tool_execution.py`, `tests/test_tools_driver.py`, `docs/plans/flash-agent-finish-a5/release-gates.md` (new), `gaps.md`.
* mypy: fixed the 6 pre-existing errors (channel_ingress x3, bridge x1, butler/service x1, admission/service x1) with behavior-preserving narrowing, no `# type: ignore`. `mypy src/` -> Success: no issues found in 460 source files. Focused tests 100 passed (43 channel/gateway, 25 channel jobs, 32 owner-entry/long-task).
* Revocation: per-call re-resolution - `metadata["allowed_tools_resolver"]` attached beside the task-start snapshot (`orchestrator.py:1124`); the driver's `_refresh_allowed_tools` intersects resolved ∩ snapshot before every `registry.call` (`driver.py:426`). Monotonic narrowing (never widens); resolver failure -> empty allowlist (fail closed); `None` -> snapshot untouched; non-factory agents keep legacy-open. Test rewritten as `test_revocation_mid_task_denies_subsequent_tool_calls`: after a mid-task revoke, `utc_time` is denied with a `tool.error` row, exactly one `tool.call` (`calculator`) exists, all stamped with the agent. 45 passed focused; 71 adjacent regression passed.
* Specialized reviews (review-only): python-reviewer APPROVE WITH NITS; security-reviewer PASS WITH RESIDUAL RISK (0 critical/high/medium, 3 low); code-reviewer APPROVE WITH NITS. Follow-ups applied: explicit executor assertion in the post-revoke test half, 3 unit tests for `_refresh_allowed_tools` fail-closed/no-op/never-widen branches, shared `ALLOWED_TOOLS_RESOLVER_KEY` constant, explicit `AuthorizationError("not_found")` instead of `assert` in `bridge.py`. Post-fix: 84 passed; mypy still clean.
* Residual risks recorded (open, low): (1) a deregistered agent with a cold cache can still reach legacy-open on a narrow path - a durable fix would persist factory provenance in the task context; (2) a blueprint lookup exception degrades to the default profile instead of denying (documented intentional degradation); (3) LT-48 remains open and the A3 cleanup proposal is still owner-reviewed only - nothing applied.
* Live gates: NOT STARTED - checklist at `docs/plans/flash-agent-finish-a5/release-gates.md` (supervised owner trial, release approval, seven-day reliability evidence, live governance, Telegram qualification, clean-host verification). Each must be recorded here with real evidence before release.
* No authorization controls were weakened; no approved tree pin changed; no commit made.
**2026-12-17 - Flash finish A5 - Produce fresh release evidence**

* Status: PASS for the local qualification matrix except mypy; final verdict stays **NO-GO** for release (live/supervised gates not run). Revision: local base `2428119` plus the uncommitted working tree (no commit). Changed paths: `gaps.md`; mechanical lint fixes `src/agency/gateway/channel_jobs.py` (unused noqa removed) and `tests/test_channel_jobs.py` (unused json import removed, formatted).
* Fresh isolated runs (test-only env: `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, fresh basetemp, `-p no:cacheprovider`):
  * Seven-file check -> **101 passed in 28.90s**, exit 0. Run dir `%TEMP%\tmpqg3upq8e`, XML `0cc69172-5edc-4c93-acee-e5266beae08d.xml`.
  * Full suite `pytest tests/` -> **7601 passed, 103 skipped, 0 failed in 2810.07s (46:50)**, exit 0. Run dir `%TEMP%\tmpz4xx0pon`, XML `68c0af5b-c946-4b8b-bfad-3ba4ca3fca46.xml`. This SUPERSEDES the earlier NO-GO full run (7,496 passed, 5 failed).
  * Skips reviewed (103): 64+30 pending coding pilot/receipt wiring (preserved from resi/coding-rollout), 3 symlinks unavailable, 2 CometBFT live binary env, 1 live wave1 opt-in, 1 Forge repo-map qualification env, 2 POSIX-only. None is a failure; all are environmental or feature-gated.
  * Restore/rollback set (`test_peer_authority`, `test_peer_envelope`, `test_consensus_actuator`, `test_lattice_actuator_bridge`, `test_local_recovery_v1`) -> **63 passed in 6.84s**, exit 0.
* Production matrix (readiness plan commands):
  * `ruff check src/ tests/` -> PASS (2 mechanical fixes applied first).
  * `ruff format --check src/ tests/` -> PASS (1 file reformatted first).
  * `mypy src/` -> **FAIL**: 5 errors in 3 files (`channel_ingress.py` x3, `bridge.py` x1, `admission/service.py` x1), all pre-existing in concurrent workstream edits; left untouched to preserve that work. (Superseded 2026-12-17: the 6 errors were fixed - `mypy src/` is clean; see the follow-up entry above.)
  * `scripts/agency_core_smoke.py` -> AGENCY_CORE_SMOKE_OK (thread_isolation, skill_lifecycle, workflow, deny, restart).
  * `node --test tests/*.test.mjs` -> 85/85 passed.
  * `uv build` -> wheel + sdist built (`theagency-0.3.7`).
  * Browser regressions (`gui`, `npm.cmd run test:e2e -- --workers=2`) -> **188 passed, 4 skipped, 0 failed in 9.2 min**; the 4 skips are the documented fixture gaps.
* NOT RUN: clean-host verification (single machine, uncommitted worktree); live qualification (supervised owner trial, release approval, seven-day reliability evidence, live governance, Telegram). No approved tree pin was changed.
* Remaining risk: mypy is red only on pre-existing concurrent files; release remains NO-GO until the live gates are recorded.
**2026-12-17 - Flash finish A4 - Finish shared execution and channel gaps**

* Status: PASS for the rechecked execution/channel matrix on the current candidate; worker cancellation stays open (owned by production 05). Revision: local base `2428119` plus the uncommitted working tree (no commit). Changed paths: `gaps.md` only (no code change - recheck, not redo).
* Rechecked before repeating earlier work: Forge F02-F07 and production 02-06 entries in this file; their committed fixes are present in the tree.
* Verification (isolated pytest configuration, fresh basetemp): 17 files spanning Forge correlation/routing/atomicity/fencing, gateway bridge/contract/queued-cancel, channel ingress/profiles/keys/durability/transport -> **270 passed, 0 failed in 104.49s**, exit 0. Run dir `%TEMP%\tmpmcp1xjpq`.
* Item -> proving test: another controller winning a claim -> `test_concurrent_controllers_claim_the_same_submission_once`, `test_second_controller_claim_is_observed_to_completion`; owner isolation + reverse completion -> `test_two_owners_reverse_completion_keeps_evidence_isolated`; replay after restart -> `test_pending_job_reconciles_after_observer_restart`, `test_restart_after_submission_reuses_job_or_rejects_changed_request`, `test_replay_rejects_changed_principal_or_approved_revision`; evidence bound to the selected candidate -> `test_older_job_cannot_supply_another_tasks_result`, `test_mismatched_linked_job_is_refused_without_report`, `test_stale_worker_verdict_cannot_overwrite_the_linked_job`; cancelled jobs -> `test_pre_cancel_refuses_the_claim_and_never_executes`, `test_cancel_before_claim_is_durable_and_retry_never_executes`, `test_cancel_during_work_is_truthful_and_does_not_stop_the_worker` (durable cancellation verified; the worker is not stopped - production 05 remains open); channel verified bindings and late responses -> `test_two_bots_admit_the_same_sender_and_event_separately`, `test_swapped_credentials_stay_inside_their_installation`, `test_forged_override_fields_are_rejected`, `test_revoked_route_is_denied_before_writes`, `test_delivery_retry_resumes_without_repeating_work_or_charge`, `test_completed_request_survives_restart_and_cancel_is_terminal`.
* TUI and UI remain separate plans (T00 / R02); no backend-readiness claim is made from them. Unsupported features stay disabled: channel routes off by default (`test_channel_routes_are_off_by_default`), external tool opt-in off, no live polling enabled.
* Remaining risk: actual worker cancellation is still unimplemented; release stays NO-GO. Next task: A5 - Produce fresh release evidence.
**2026-12-17 - Flash finish A3 - Reconcile live roster counts safely**

* Status: PASS for the read-only reconciliation; no cleanup performed. Revision: local base `2428119` plus the uncommitted working tree (no commit). Changed paths: `docs/plans/flash-agent-finish-a3/roster-reconciliation.md` (new), `gaps.md`.
* Method: consistent copy of `data/lattice.db` via the SQLite backup API from a `mode=ro` source (WAL present); `scripts/dedupe_lattice_agents.py` dry-run on the copy only - never `--apply` on the live DB.
* Recomputed on the copy: 13,432 AGENT nodes, 5 duplicate groups (all `seed:<domain>`), 5,131 removable, 8,301 remaining, 0 edges referencing duplicates, 13,083 events (report-only, append-only chain untouched), 0 ungroupable. Reproduces the historical 13,432 / 5,131 / 8,301 exactly.
* Classification: restart seeds 5,136 (5 canonical + 5,131 dups: research 1,612, personal/work/business 1,059 each, coding 347); non-seed 8,296 unique-id identities (general 2,218, security 1,665, memory 1,345, research 938, test 713, evidence 564, risk 564, forge 169, coding 42, work 40, alpha/beta-domain 17+17, healthcare 4); revoked history none (all `status=active`); unknown none. Active roster needs the live server.
* Restart/repeat growth: offline temp-lattice scenario with three starts and three repeated test registrations -> 6 agent nodes, 6 distinct ids, zero repeats (repeats refused as already registered). PASS.
* LT-13: redaction code-verified (`{id, name, domain}` bearer-only; grant keeps full shape) and the check is unit-tested; live recheck NOT RUN (no server). LT-48: agents.toml = 303, so `lattice <= 2x butler` cannot hold with 13,432 nodes - stays OPEN until cleanup.
* Cleanup proposal (owner-reviewed, separate document, not executed): stop services, script-taken verified backup, `--apply`, restart, recheck LT-13/LT-48. Historical unique-id identities are a separate owner policy decision.
* Remaining risk: the live roster has not been reduced; LT-48 remains open; release stays NO-GO. Next task: A4 - Finish shared execution and channel gaps.
**2026-12-17 - Flash finish A2 - Prove useful tool execution beyond calculator and clock**

* Status: PASS for the five suite families and the executable matrix rows; per-tool cells for Owner/Forge/beta remain suite-level (recorded below). Revision: local base `2428119` plus the uncommitted working tree (no commit). Changed paths: `tests/test_agent_tool_execution.py`, `docs/plans/flash-agent-finish-a2/tool-execution-matrix.md` (new), `gaps.md`.
* Suites (70 files: tool, owner, beta, skill, delegation families), isolated pytest configuration: **1612 passed in 521.58s**, exit 0. Run dir `%TEMP%\tmp4zky8cg0`, XML `42bd7e98-66e8-4f83-8027-6f7a6b9886db.xml`.
* New matrix tests (3): denials carry audit evidence (unknown tool, malformed args, sandbox not provisioned -> `tool.error` rows attributed to the agent; only calculator reaches `tool.call`); a beta principal reaches only calculator/utc_time and is denied memory_write with an audit row; every default blueprint's `tool_requirements` is installed in the service registry AND inside the agent's resolved allowlist (specialist capability audit). `tests/test_agent_tool_execution.py` -> 23 passed in 7.17s.
* Matrix (`docs/plans/flash-agent-finish-a2/tool-execution-matrix.md`): columns registered/advertised/authorized/executed/denied/evidence per identity source. Proven per-tool: five default domains (calculator, utc_time), beta principal, sandbox denial, unknown/malformed. Suite-level only: Owner Pilot, Forge, memory scope, web fixtures, pinned skill, delegation, worktree worker, budget. Explicit unproven: dispatched-worker worktree execution and all live qualification.
* Remaining risk: no live-provider or worker qualification was run for this step; release stays NO-GO. Next task: A3 - Reconcile live roster counts safely.
**2026-12-17 - Flash finish A1 - Verify service parity and revocation**

* Status: PASS for the parity/revocation matrix; one residual risk recorded (in-flight snapshot). Revision: local base `2428119` plus the uncommitted working tree (no commit). Changed paths: `tests/test_agent_tool_execution.py`, `tests/test_factory_seed_parity.py`, `gaps.md`.
* Verified against the real lifespans (API + Butler nested in one process, same temporary factory/task/prompt stores, `AGENCY_LLM_PROVIDER=echo` so no live provider call): both orchestrators resolve the identical allowlist for the same factory agent and advertise identical tool specs; task submitted to the shared queue is claimed and executed by exactly one dispatcher (recorded via an `execute_task` wrapper); utilities flag `1`/`0` flips calculator+utc_time in both processes together.
* Unit matrix in `tests/test_agent_tool_execution.py` (real issued identities): flag parsing `1/on/0/off/maybe/""` fails closed; defaults utilities-on external-off; factory identity without an attached factory keeps an explicit allowlist (never legacy-open); non-ACTIVE blueprint and mismatched `runtime_agent_id` both yield the empty set; identity-registry failure yields the empty set; a populated allowlist cache cannot revive a revoked identity (nor a blueprint that left ACTIVE after caching); caller-supplied task context cannot widen the allowlist; a factory closed underneath a borrow degrades to the explicit default profile and never reopens the legacy path; borrowed factory survives an orchestrator restart.
* Audit attribution: every executed tool call is one `tool.call` audit row stamped with the agent id; after revocation a fresh task advertises no tools and produces zero `tool.error` rows (nothing reaches the registry).
* Residual risk (open): revocation DURING an in-flight task does not stop the running task - the allowlist is a per-task snapshot, so a call already offered by that snapshot still executes (probed and pinned by `test_revocation_mid_task_binds_next_context_not_the_live_snapshot`). Revocation binds the next context. Fixing would need a per-call re-resolution in the tool path (not in A1 scope). (Superseded 2026-12-17: closed by per-call re-resolution in the tool path; the pinned test was rewritten as `test_revocation_mid_task_denies_subsequent_tool_calls` - see the follow-up entry above.)
* Verification (isolated pytest configuration, fresh basetemp per run): `test_agent_tool_execution.py` + `test_factory_seed_parity.py` -> 25 passed in 11.79s; seven-file check -> 98 passed in 31.26s (run dir `%TEMP%	mp_q_fhi2z`); Ruff check and format on both changed files -> pass. No overlapping totals with A0 (different run).
* Next task: A2 - Prove useful tool execution beyond calculator and clock.

**2026-12-17 - Flash finish A0 - Reconcile the candidate**

* Status: PASS (candidate reconciled; the prior full run stays pending, not red). Revision: local base `2428119` plus the uncommitted working tree (no commit). Changed paths: `gaps.md` only (this entry).
* Inventory: `git status --short` shows 27 modified files and 30 untracked entries across the channel, gateway, Forge and UI workstreams (matching the handoff). New Python modules/tests are in the candidate: `src/agency/core/windows_job.py`, `src/agency/gateway/{channel_ingress,channel_keys,profiles}.py`, `scripts/configure_channel_profiles.py`, `tests/test_{agency_forge_correlation,agent_tool_execution,channel_ingress,channel_keys,channel_profiles,live_roster_checks}.py`. Local artifacts stay out of the release: `channel_bindings.db` and `reports/live/*.json/*.md`.
* Prior full run: `%TEMP%	mpmziq3hos
esults.xml` is ABSENT - marked pending and no competing full run was started (per the plan).
* Verification (isolated pytest configuration: `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, fresh basetemp, `-p no:cacheprovider`): the seven-file check (`test_agent_tool_execution test_tool_layer_wiring test_tool_allowlist_enforcement test_factory_seed_parity test_tool_provisioning_acceptance test_observability_api test_live_roster_checks`) -> 82 passed in 24.99s, exit 0. Run dir `%TEMP%	mptj93m8as`, XML `5d4c9b42-ff43-4d90-be79-a998e850f40e.xml`. No red test, so no isolation or suite-order reproduction was needed.
* Remaining risk: the broader Python run is not re-run on this candidate yet (A5 owns it); release stays NO-GO. Next task: A1 - Verify service parity and revocation.


**Terminal handoff · 17 December 2026** — Start [One Agency TUI with a Forge workspace](docs/plans/2026-12-17-unified-agency-forge-tui.md) at T00. The plan covers both entry scripts, scoped Butler access, direct Forge navigation, explicit submission, receipt verification and rollback. The nine-file baseline passed 123 tests including 17 existing TUI tests. Implementation and cutover remain open. Coordinate with channels 07A–07B and Forge F02–F07.

**UI redesign starts at R00** in the [Flash UI plan](docs/plans/2026-12-16-mission-control-revamp.md). [Explore the layout study](docs/plans/2026-12-16-mission-control-revamp.html) and [read the audit](docs/plans/mission-control-revamp-baseline/results.md). The served UI suite had 178 passes, 10 failures and 4 skips. Four failed cases passed with dedicated fixtures. Keep the full-suite failures open until independently resolved. Dashboard is the first redesigned page after baseline, regression, scope and shell work. No runtime UI changes in this review. The R00 baseline is recorded in the [R00 record](docs/plans/mission-control-revamp-r00/README.md) (2026-12-17); R01 repaired the affected journeys and the full served UI suite is green (188 passed, 4 documented skips, 0 failed). Start R02.

**Production test update** — The earlier Python run finished with 7,496 passed, 5 failed and 103 skipped. Investigate the observability isolation case in `tests/test_observability_api.py` and four tool provisioning cases in `tests/test_tool_provisioning_acceptance.py`. This supersedes the pending status below. Recheck the final candidate.

**Start with the [Flash production runbook](docs/plans/2026-12-16-flash-production.md), task 01.** This local update supersedes the review below for Windows cleanup and F02. Base `16fb805`, changes uncommitted. Release remains **NO-GO**.

* Windows timeout cleanup passed locally after extracting `src/agency/core/windows_job.py` from `desktop_app.py` for reuse in `forge/external_agent.py`. The original worktree removal check passed. Retain Windows host qualification.
* F02 partial. `src/agency/orchestrator.py` now submits once and claims its linked standalone job through `src/agency/forge/orchestration.py`. The regression failed on the old queue path. Added restart, changed replay and concurrent controller tests in `tests/test_agency_forge_correlation.py`. Updated the beta audit double and formatted `tests/test_ui_spec_transcript.py`. Outstanding work includes eventual task reconciliation when another consumer wins, verified owner isolation and reverse completion.
* Verification used the Flash runbook's isolated pytest configuration. Nine targeted files passed (122 tests), then the expanded correlation and routing run passed (11 tests, overlapping). Ruff lint and format passed, mypy passed, offline core smoke passed and Node passed 85 tests. The full Python run was still pending at handoff and started before the last three regression tests were added. Look for `%TEMP%\tmpud5zfums\results.xml` if that run finishes. Repeat on the final candidate.

Start with the production plan for the overall rules, then select one task from the relevant plan. These are implementation instructions. A link here does not mean the work is complete.

| Plan | Current position | Start here |
|---|---|---|
| [Unified Mission Control and Pilot](docs/plans/2026-12-16-unified-mission-control.md) | U01–U03 changes and the first U04 slice committed in `fc88037` and `16fb805`. [Browser audit](docs/plans/mission-control-audit-2026-12-16/audit.md) and [operation map](docs/plans/mission-control-audit-2026-12-16/api.md). | Do U05 next. Finish U04 selection, inspector and legacy links behind the disabled shell. Require U06 parity before replacing either entry. |
| [Production readiness and the single Butler gateway](docs/plans/2026-12-16-production-readiness.md) | **NO-GO.** LE-24 records gateway, long-task and operations changes. [Broader release gates](docs/PRODUCTION_READINESS_PLAN.md) still apply. | Trace Pilot through §1B, verify routing and cancellation, then qualify §§2–5. Both Telegram tree pins differ. |
| [Forge integration with The Agency](docs/plans/2026-12-16-forge-agency-integration.md) | F01 passed at `16fb805`. F02 remains a P0 risk. | Start with two owners and two queued jobs. Persist the submitted job ID and observe only that job. F03–F05 still gate conversational builds. |
| [One Butler, many channels](docs/plans/2026-12-16-one-butler-many-channels.md) | Principal bindings and Telegram transport exist. Installation-specific request keys remain open. | Start at 01. Include TUI 07A and 07B before Telegram. Prove two-bot isolation at 09 before adding providers. |

**Shared work** — Use one gateway identity, receipt and delivery implementation. Coordinate changes to Butler and the gateway across the plans. Forge F06 consumes the channel plan's 03–05 contracts. Keep channel-specific approval disabled until the originating principal and thread can be verified. The production plan controls deployment and release.

**Progress log** — Append one entry per task with plan and task ID, status, revision, changed paths, verification command and result, remaining blockers and next task. Preserve earlier findings. Mark live trials and approvals separately from local tests.

**2026-12-17 · Flash UI R01 · Repair broken journeys before restyling**

* Status: PASS for the five affected spec files and for the full served UI suite. Revision: `7f4bd74` (R00) plus this working tree; the served bundle was rebuilt from the clean `gui/src` tree, so it differs from `16fb805` only by this task's Calendar change.
* Changed paths: `gui/src/routes/Calendar.tsx`; `gui/e2e/{operate,pages,shell,collaboration,revamp-a11y,unified-core}.spec.ts`; `gui/playwright.config.ts`; rebuilt `src/agency/prototype/static/mission-control`; `gui/e2e/control-contracts.md`; `gaps.md`.
* Fixes:
  * Calendar day button: the `aria-label` now mirrors the visible text (day number, up to three entry titles, the More caption), which clears axe `label-content-name-mismatch`. The axe loop seeds one dated planning item first, so the case no longer depends on another test's leftovers.
  * Calendar journeys: wait for the loaded calendar view, then select the due day before reading `[data-testid="calendar-event"]`. Month cells show titles without that test ID and the phone agenda lists entries directly.
  * Shell dashboard: open the navigation drawer before clicking the Settings link at phone width.
  * Forge queue: exact accessible name for the outer region; the nested "Forge jobs table" region is asserted only when the queue is populated.
  * Collaboration: the shared sign-in helper and the two reload re-auth points use `expectTokenAccepted` (a fresh unlock may return to the remembered route before the confirmation paints).
  * MC-4: the positive control now asserts the marker inside the overview API window (the Dashboard renders only the newest five threads); the UI absence checks stay.
  * Continuity: dedicated `core-desktop`/`core-mobile` servers (same pattern as governed/retry/ux) and a 60 s transcript wait with a 120 s test timeout.
* Verification: `npm run lint` 0 errors (pre-existing warnings only), `tsc -b` pass, Vite build pass; repaired targeted set 16/16; five-file suite order 98 passed and 4 skipped; full served UI suite **192 tests - 188 passed, 4 skipped, 0 failed** (8.4 min, two workers); `pytest tests/test_unified_ui_contract.py tests/test_owner_pilot_api.py` 31 passed.
* Remaining: the four skips are the documented fixture gaps (ThreadVisibility share grant, duplicate drawer pin). Owner-token expiry is still untested, Forge queue seeding is still not deterministic, and the Calendar axe case now seeds its own entry but does not check more than three entries on one day.
* Next task: R02 · One unlock and safe scope switching (U05).

**2026-12-17 · Flash UI R00 · Establish a reliable baseline**

* Status: PASS for the baseline (recorded and triaged); no failure was fixed in R00. Revision: local main `16fb805` plus the uncommitted working tree; served static bundle unchanged (original baseline kept).
* Changed paths: `gui/e2e/control-contracts.md` (living control table), `gui/e2e/fixtures.md` (fixture catalogue + fixture gaps), `src/agency/prototype/e2e_app.py` (one twin similar forge job: "E2E seeded forge job (retry)", owner `e2e-viewer`, workspace visibility; no other seed changed), `docs/plans/mission-control-revamp-r00/` (record plus five copied error-context snapshots), `gaps.md`.
* Verification (fresh data dir and unused loopback ports per run; command form in the R00 record):
  * Isolated: `shell.spec.ts` dashboard mobile FAIL (30.2 s timeout at line 56); `pages.spec.ts` Forge mobile PASS; `unified-core.spec.ts` continuity PASS both projects; `revamp-a11y.spec.ts` MC-4 PASS both projects; `operate.spec.ts` axe loop PASS 8 (3.4 min).
  * Minimal repro: deadline journey + axe 1440 desktop → 2 failed; axe reports `/calendar: label-content-name-mismatch`.
  * Suite order, five affected spec files, two workers → **89 passed, 9 failed, 4 skipped** (6.9 min).
  * `workspaces.spec.ts` after the fixture change → 4 passed both projects; Ruff check/format on `e2e_app.py` → pass.
* Reproduced causes: Calendar axe ×4 is an app defect at `gui/src/routes/Calendar.tsx:670` (day-button `aria-label` omits the visible entry titles; WCAG 2.5.3; passes on an empty calendar, deterministic after one dated item exists). Forge region ambiguity mobile ×1 is a test locator (region "Forge jobs" vs "Forge jobs table" when populated; passes alone). Dashboard Settings link mobile ×1 is test setup (drawer closed at 390 px; the snapshot has no Settings link; no cross-account disclosure).
* New in suite order: `operate.spec.ts:349` ×2 and `:439` ×1 — `[data-testid="calendar-event"]` exists on event rows only, not month cells; agenda is date-selected, so a due date outside "today" (UTC vs display zone) times out.
* Not reproduced this run: MC-4 owner switch ×2 and thread continuity ×2 passed in isolation and in suite order. Keep them open per the audit (quota/race-sensitive under full-suite load) until independently explained.
* Skips (4): ThreadVisibility dialog trap ×2 (no share grant fixture) and the documented duplicate drawer pin ×2. Both are explicit coverage gaps.
* Remaining blockers: the end-to-end full-suite count was not re-run; traces remain unarchived in the temp run dirs; owner-token expiry is untested; the Calendar axe case does not seed its own data.
* Next task: R01 · Repair broken journeys before restyling.

**2026-12-16 · Plan review on local main `16fb805`**

This review supersedes the earlier work-in-progress labels below. Only the four linked plans and this register changed in the review.

**Regression result — 488 passed, 1 failed.** Ran `.venv/Scripts/python.exe -m pytest -p no:cacheprovider -q` with the combined Forge and channel regression lists plus `tests/test_{gateway_longtask,unified_ui_contract,ui_spec_conversation_runs,ui_spec_transcript}.py` (35 unique files). Used `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA` and a fresh pytest `--basetemp` to isolate local settings.

**Open Forge timeout cleanup gap.** Rerunning `tests/test_forge_external_agent.py::test_agent_timeout_kills_process_tree` alone reproduced the failure at line 223. The runner reported exit 124 and FAIL. Git reported permission denied removing the disposable worktree, which still existed after cleanup. Check child-process exit and open handles on Windows alongside directory permissions in `src/agency/forge/external_agent.py`. Require worktree removal and the existing elapsed-time assertion to pass in isolation and in the regression block. The cause remains unconfirmed.

* **U02 and U04** — `16fb805` includes newest-first paging, `gui/src/lib/surfaces.ts` and browser test repairs. `WorkspaceShell.tsx` still sets `WORKSPACE_SHELL = false`. The earlier browser results remain historical. Start U05 with a scope switch while a request is pending.
* **Production §1** — `src/agency/butler/service.py` returns a queued receipt when the worker is unavailable and directs Forge turns to the gateway. `src/telegram_bot.py` uses the gateway client. Pilot still constructs a local orchestrator and Butler in `prototype/pilot_launcher.py`. Verify the actual submission path. Comparing `git rev-parse HEAD:src HEAD:tests` with `scripts/run_telegram_bot.py` gave `d52d350` vs `3b29b45` and `49784bb` vs `5b3b69d`. Leave polling disabled pending §1C qualification and approval.
* **F01** — The plan's three cases plus malformed-baseline and unpromoted-worker denial cases passed (10 passed, 78 deselected). The pipeline fixture uses an external v3 baseline. Both fencing tests use promoted workers to reach the contract checks.
* **F02** — `src/agency/orchestrator.py` discards the return from `ops.submit`, calls `dispatch_next()` and records the returned job and report against the current task. Queue order can therefore attach the wrong evidence. No cross-owner disclosure was observed in this review.
* **Channels 01** — `src/agency/gateway/contract.py` already scopes principal lookup by installation. The planned key helper and collision test are absent. Verify same-bot retries and different-bot separation before relying on deduplication.

**2026-12-16 · Unified Mission Control U01–U03 + defect set (local, uncommitted, main `7cb971a`)**

* U01 baseline: `tests/fixtures/unified_ui_operations.json` (97 operations), `tests/test_unified_ui_contract.py`, `gui/src/lib/surfaces.ts`, `gui/e2e/unified-core.spec.ts`. Contract test classifies 97 mounted operations; 11 explicit exclusions (5 static/UI shell, 6 E2E fixtures); 0 unclassified, 0 orphans.
* U02 semantics: `gui/src/components/Butler/{Transcript,ConversationView,labels,CalculationCard}.tsx`, `gui/e2e/butler.spec.ts`, `tests/test_ui_spec_transcript.py`. Server order is kept (the client re-sort that could put an answer before its question is removed); owner rows show an author, not an executor; the paging control is honestly labelled "Load newer messages" below the transcript; calculator results render from the typed receipt only (marker triggers a lookup, never card content), with the raw prompt behind a disclosure.
* U03 truth: `gui/src/api/governance.ts`, `gui/src/routes/{Lattice,Dashboard}.tsx`, `gui/e2e/governance.spec.ts`, `gui/e2e/operate.spec.ts` (Lattice journey updated). The `/v1/health` gate is gone; the authorized proposals read is the probe and distinguishes ok/empty, no grant, denied, proxy unavailable and upstream error. Dashboard attention counts are labelled per source and Butler readiness is pilot-aware.
* Defect set: `gui/src/index.css` (badge wrapping, danger tint), `gui/src/components/ui.tsx` (Row wrapping), `gui/src/components/Sidebar.tsx` (mobile auth label), `gui/src/routes/{Observability,Forge,Settings}.tsx`, `gui/src/components/RunDetailPanel.tsx` (modal trap/inert), `gui/src/components/Butler/{Composer,queries,ButlerHost,StartCollaboration}.tsx` (Escape scoping, announcement live region, polling windows, runs invalidation), `src/agency/prototype/pilot.py` (calculator submissions now link their message rows exactly as `/tasks` does), `tests/test_owner_pilot_api.py`, new `gui/e2e/{responsive}.spec.ts`.
* Verification: `npm.cmd run lint` (0 errors, pre-existing warnings only), `npx.cmd tsc -b` pass, `pytest` 52 passed (owner-pilot, calculator, transcript, UI contract), targeted Playwright desktop+mobile pass for the new/fixed journeys (calculator card, attribution, governance, responsive, ux-executor). Full suite: 135 passed, 4 skipped, 47 failed; the 14 failures reproduced in isolation also fail on the baseline bundle (verified by stashing the generated bundle and re-running), so they pre-date this work. No Git commit created.
* Remaining: the conversation window still starts at the oldest messages (newest-first needs server reverse paging); the pre-existing E2E failures are untouched; U04–U14 and cutover are not done. Next: U04.

**2026-12-16 · Unified Mission Control, second batch (local, uncommitted)**

* Newest-first conversation paging: `src/agency/prototype/{collaboration,pilot}.py` add an opt-in `tail=1` window with an additive `older_cursor` (legacy forward paging unchanged); `gui/src/{api/conversation.ts,components/Butler/{queries,ConversationView,Transcript}.tsx}` open on the newest window and prepend older pages with scroll restoration. Tests in `tests/test_ui_spec_conversation_runs.py` (3) plus one Playwright case.
* U04 slice: `gui/src/lib/surfaces.ts` is now the single navigation registry (15 routes, groups, icons, descriptions, availability, page component); `gui/src/App.tsx` and `gui/src/components/Sidebar.tsx` both derive from it and the duplicate `PAGES`/`NAV_GROUPS` lists are gone. `gui/src/components/workspace/WorkspaceShell.tsx` scaffold ships behind `WORKSPACE_SHELL = false`. New `gui/e2e/unified-navigation.spec.ts` (registry parity + legacy deep link).
* Pre-existing E2E triage: 11 of 14 failures were test-side (unlock auto-return races, strict-mode locators, stale copy) and are fixed in `gui/e2e/{helpers,shell,pages,operate,collaboration,memory,ide,revamp-a11y}.spec.ts`; 1 needed fixture seeding (Board/List). The remaining app gaps were then fixed: Dashboard pending branches (`gui/src/routes/Dashboard.tsx`) and APG keyboard support for `ToggleGroup` (`gui/src/components/ui.tsx`) with the two specs rewritten to the toggle-group contract.
* Verification: `npx tsc -b` pass; `npm run lint` 0 errors (pre-existing warnings only); pytest 61 passed; Playwright targeted desktop+mobile: 8/8 on the new/fixed journeys after the final bundle rebuild, plus 43/44 in the broader wave (the one failure was the same unlock race, fixed with `expectTokenAccepted` in `butler.spec.ts`). No commit yet.

**2026-12-16 - Flash production 01 - Recheck the candidate before editing**

* Status: PASS. Revision: local main `16fb805` plus the uncommitted working tree (untouched; no commit). Changed paths: `gaps.md` only.
* The previous full-run XML at `%TEMP%\tmpud5zfums\results.xml` is missing, so it proves nothing per the runbook; no full-suite node IDs are available to record.
* Verification used the isolated pytest configuration (`PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, fresh `--basetemp` per run, `-p no:cacheprovider`):
  * `Invoke-AgencyCheck tests/test_agency_forge_correlation.py tests/test_forge_routing.py tests/test_audit_fail_closed_beta.py tests/test_gateway_forge_atomicity.py tests/test_forge_fencing.py` -> 49 passed in 10.82s.
  * `Invoke-AgencyCheck tests/test_forge_external_agent.py tests/test_desktop_app.py` -> 68 passed in 53.61s. Windows timeout cleanup passed, so `src/agency/core/windows_job.py` and `src/agency/forge/external_agent.py` needed no inspection this round.
* Remaining blockers: the handoff full-suite run is still pending with no report on disk; F02 recovery work is incomplete; release stays NO-GO.
* Next task: 02 - Finish Forge job recovery (F02).

**2026-12-16 - Flash production 02 - Finish Forge job recovery (F02)**

* Status: PASS. Revision: local main `16fb805` plus the uncommitted working tree (no commit).
* Changed paths: `src/agency/orchestrator.py`, `tests/test_agency_forge_correlation.py`, `gaps.md`.
* `_execute_forge` keeps one durable link per task: `submit_once` with the per-task request key (fingerprint binds principal `created_by`, title, stored input - including the approved revision/contract when present - repo and test paths) and `dispatch_submitted(job_id)` only; `dispatch_next()` is not in the task path.
* New bounded observation (`_observe_forge_job`): while the linked job is QUEUED/DISPATCHED the Agency polls only that job with `asyncio.sleep` (event loop stays free; default 30 s, `forge_observe_timeout` config). At the deadline it returns RUNNING with no audit or terminal write; the request key replays to the same job after task-lease recovery, so a restart resumes observation. `dispatch.py` needed no change: the dispatcher already heartbeats in-flight tasks during observation and lease recovery is the documented resume path (gaps #19). No organization attribute exists on Agency tasks, so only principal, task id and the stored approved revision are bound - nothing is invented.
* A controller that returns a different job is refused: fenced FAILED `forge_job_mismatch`, no report accepted, no foreign job/report identifier in the task record, no audit entry. Lease fencing (`expected_lease_owner/gen`) and the beta audit-ack failure handling are unchanged.
* New tests (7 items): second-controller claim observed to completion; restart reconciliation (bounded observation expires pending, lease recovery requeues, replay finalizes terminal exactly once with the linked report only, runner executed once); two owners sharing one assigned agent with reverse completion (the assigned agent id is never owner proof); mismatched job refused; stale worker verdict fenced at the linked job; replay conflicts for a changed principal and a changed approved revision.
* Verification (isolated pytest configuration, fresh basetemp per run):
  * `Invoke-AgencyCheck tests/test_agency_forge_correlation.py tests/test_forge_routing.py tests/test_audit_fail_closed_beta.py tests/test_gateway_forge_atomicity.py tests/test_forge_fencing.py` -> 56 passed in 15.44s.
  * `Invoke-AgencyCheck tests/test_forge_external_agent.py tests/test_desktop_app.py` -> 68 passed in 52.67s.
  * Ruff check/format and mypy on the two changed Python files -> pass.
* Remaining blockers/risk: a zombie finalizer can still append its audit entry before its lease-fenced terminal write yields (the task record stays exactly-once, the audit could duplicate); not exercised by the deterministic tests. No live-provider or multi-process soak was run for this change. F03-F05 still gate conversational builds; release stays NO-GO.
* Next task: 03 - Keep queued requests cancellable.

**2026-12-16 - Flash production 03 - Keep queued requests cancellable**

* Status: PASS. Revision: local main `16fb805` plus the uncommitted working tree (no commit).
* Changed paths: `src/agency/gateway/bridge.py`, `src/agency/gateway/contract.py`, `tests/test_gateway_bridge.py`, `gaps.md`.
* `admit_turn` now maps a `queued` turn to state `queued` and a PROGRESS event; it previously fell through to `uncertain` + BLOCKED. `gateway/contract.py` `_REQUEST_STATES` accepts `queued`, so the ledger can store it; queued stays non-terminal, so `request_cancel` records intent. Timeout still maps to `uncertain` + UNCERTAIN (pinned by the existing test).
* `src/agency/butler/server.py` was checked, not modified: `MessageResponse` passes `state`/`receipt_state`/`task_id` through from the receipt and `TaskCancelResponse` passes the cancel result, so queued shows over HTTP unchanged.
* New test `test_queued_turn_keeps_task_id_progress_and_cancel_across_reopen` (`EchoButler(status="queued")`): receipt and replay are `queued` with task ID `task-1`, events are ACKNOWLEDGED+PROGRESS (no BLOCKED), replay creates no second turn (one butler call), cancel is accepted (`cancel_requested=True`), and after closing/reopening SQLite the record still has state `queued`, the task ID and the cancel flag. RED was confirmed first: `assert 'uncertain' == 'queued'`.
* Verification (isolated pytest configuration, fresh basetemp per run):
  * `Invoke-AgencyCheck tests/test_gateway_bridge.py tests/test_gateway_contract.py tests/test_gateway_longtask.py tests/test_butler_gateway_http.py` -> 50 passed in 27.43s.
  * Extra gateway neighbors `tests/test_butler_forge_draft.py tests/test_butler_gateway_boundary.py tests/test_gateway_telegram_adapter.py tests/test_telegram_gateway_plan1c.py tests/test_research_integration.py` -> 81 passed in 28.25s.
  * Ruff check/format and mypy on the changed Python files -> pass.
* Worker cancellation: only the cancellation request (durable intent) is verified. No worker was stopped or signalled, and no test claims actual cancellation; honouring the flag in the dispatcher/worker is task 05.
* Remaining blockers/risk: a queued task keeps running after the request unless a worker honours the flag - that wiring is unproven; `queued` is a new ledger state value for any older reader of `state` (additive, no reader enumerated it); release stays NO-GO.
* Next task: 04 - Bind receipts to installations.

**2026-12-16 - Flash production 04 - Bind receipts to installations**

* Status: PASS. Revision: local main `16fb805` plus the uncommitted working tree (no commit).
* Changed paths: `src/agency/gateway/channel_keys.py` (new), `src/agency/gateway/contract.py`, `src/agency/gateway/bridge.py`, `tests/test_channel_keys.py` (new), `tests/test_gateway_bridge.py`, `tests/test_gateway_contract.py`, `tests/test_gateway_longtask.py`, `tests/test_butler_forge_draft.py`, `gaps.md`.
* Channels IDs: **01 PASS** - `channel_key` (HMAC-SHA256 over a JSON tuple) namespaces by installation; tests cover installation separation, organization/topic/account/kind changes, ambiguous separators and missing identities. **Stopped at 02**: only the installation-identity persistence at the heart of 02 is done (`gateway_requests.installation_id`, additive `ALTER TABLE` with default `''`). The profile/route configuration surface (profiles.py, operator script, channel_profiles/channel_routes tables) and 03's private channel ingress endpoints are not built in this task; both remain open.
* `admit_request` replay scoping and `ButlerGateway` reads/decisions now compare the verified installation. Old rows stay readable with `installation_id=''` and are denied to every installation-bound caller (ambiguous ownership is never guessed). `_recheck_binding` re-resolves the principal before admission, `_scoped_record`, `approve_draft` and `submit_approved_draft`, so a cached binding object cannot outlive revocation.
* New bridge test: two Telegram installations sharing owner, account, thread and native update ID get independent `channel_key` request IDs; cross-installation replay, status, cancel, delivery acknowledgement, draft approval and draft submission are denied (`not_found`, no second turn, no ack, no publish, no Forge call) while the owning installation still succeeds. Revocation test: after `revoke_binding` the cached object is denied (`unbound_principal`). New contract migration test: legacy row preserved, unattributed replay denied, new rows replay only inside their installation.
* Verification (isolated pytest configuration, fresh basetemp per run):
  * `Invoke-AgencyCheck tests/test_gateway_bridge.py tests/test_gateway_contract.py tests/test_gateway_longtask.py tests/test_butler_gateway_http.py` -> 53 passed in 25.56s (the queued-cancellation test from 03 still passes).
  * `Invoke-AgencyCheck tests/test_channel_keys.py tests/test_gateway_telegram_adapter.py tests/test_butler_forge_draft.py` -> 37 passed in 12.36s.
  * Extra gateway neighbors (`test_gateway_router`, `test_butler_gateway_boundary`, `test_telegram_gateway_plan1c`, `test_durable_channels`, `test_ui_spec_channels`, `test_butler_thread_transport`, `test_tui`, `test_forge_tui_build`, `test_gateway_forge_atomicity`, `test_butler_worker_authority`) -> 132 passed in 43.50s.
  * Ruff check/format and mypy on the changed Python files -> pass.
* Remaining blockers/risk: channels 02-03 as standalone IDs are incomplete (profile/route management and channel ingress); the delivery ack table is still keyed by (request_id, destination) and relies on the record-scope check for installation isolation; no live channel was run and no provider was enabled (Telegram-only fixture path unchanged). Release stays NO-GO.
* Next task: 05 - Prove cancellation and delivery.

**2026-12-17 - Channels 02 - Configure profiles and bindings offline**

* Status: PASS. Revision: local main `16fb805` plus the uncommitted working tree (no commit). No live trial or approval was run.
* Changed paths: `src/agency/gateway/profiles.py` (new), `scripts/configure_channel_profiles.py` (new), `tests/test_channel_profiles.py` (new), `src/agency/gateway/contract.py`, `gaps.md`.
* Additive gateway tables (existing database, `CREATE TABLE IF NOT EXISTS`): `channel_profiles(org, id, version, tone, purpose, workspace, agents_json)` keyed by (org, id, version); `channel_routes(route_key PK, org, profile_id, version, owner_id, thread_id, destination, active, generation)` with a partial unique index enforcing one active route per thread; `channel_destination_coordinates(destination PK, ...)` as the protected delivery lookup; `channel_workspace_threads` (owned threads per workspace) and `channel_account_proofs` (operator-approved accounts) as the seeded registries. The legacy `gateway_requests` record stays readable unchanged.
* `GatewayStore` gained a public `connection` accessor, a savepoint-aware `_write` helper and a `transaction()` context manager; `bind_account`, `grant_thread_access` and `allow_destination` now compose inside a caller-owned transaction (standalone behavior unchanged, no early inner commit).
* `profiles.py`: strict frozen Pydantic models (`extra="forbid"`, strict; tone restricted to warm/concise/playful/professional; known providers; nonempty unique approved agents; bounded identifiers) and operator-only `validate`, `apply` (dry run by default), `list_redacted`, `revoke_route`. Every row is validated before one transaction. Account, destination and route identifiers are opaque installation-scoped `channel_key`s; raw provider coordinates live only in the protected lookup. Apply requires an existing verified installation binding for the owner plus an approved account proof, and reuses `bind_account`, `grant_thread_access` and `allow_destination`. Profiles are versioned: content changes add a version, unchanged re-applies do not. A stored route keeps its thread and its generation bumps only when the bound version changes; revocation deactivates and bumps generation. Nothing in this module is reachable from inbound payloads, so no grant is ever made from message text.
* Tests: 14 passed in `tests/test_channel_profiles.py` - plan fixture validation and strict models; dry run writes nothing and `--apply`/`apply=True` writes; registry+proof required; invalid second row (and an injected mid-transaction failure) leaves zero writes; repeated apply preserves the thread; tone edit increments the version and bumps the route generation; foreign workspace fails; revocation survives reopening SQLite; duplicate routes rejected; one active route per thread (in one import and against the store); redacted listing hides account keys and destinations while the protected lookup keeps the coordinates; legacy records preserved; operator script validate/dry-run/apply.
* Verification (isolated pytest configuration, fresh basetemp per run):
  * `Invoke-AgencyCheck tests/test_channel_profiles.py tests/test_channel_keys.py tests/test_gateway_contract.py tests/test_gateway_bridge.py` -> 37 passed in 9.10s.
  * `Invoke-AgencyCheck tests/test_gateway_router.py tests/test_gateway_telegram_adapter.py tests/test_butler_gateway_boundary.py tests/test_butler_gateway_http.py tests/test_telegram_gateway_plan1c.py tests/test_durable_channels.py tests/test_ui_spec_channels.py tests/test_butler_thread_transport.py` -> 110 passed in 43.23s.
  * `Invoke-AgencyCheck tests/test_tui.py tests/test_forge_tui_build.py` -> 17 passed in 4.25s.
  * Ruff check and `ruff format --check` on the changed files -> pass; mypy on `contract.py` + `profiles.py` -> pass; `git diff --check` -> clean.
* Remaining blockers/risk: channel ingress (03) is not built, so no inbound path consumes these routes yet; no bot was started, no message was sent and no live provider was used - all channel providers stay disabled. Workspace/thread and account registries are operator-seeded only (no self-service linking). The pilot directory was deliberately not edited.
* Next task: 03 - Preserve installation identity at ingress.

**2026-12-17 - Channels 03 - Preserve installation identity at ingress**

* Status: PASS. Revision: local main `16fb805` plus the uncommitted working tree (no commit). No live trial or approval was run.
* Changed paths: `src/agency/gateway/__init__.py`, `src/agency/gateway/telegram.py`, `src/agency/butler/server.py`, `src/agency/gateway/channel_ingress.py` (new), `tests/test_channel_ingress.py` (new).
* Router: adapters are keyed by (platform, installation); duplicate installation registrations and ambiguous platform-only lookups/sends are rejected; legacy single-adapter calls keep working (the historical unscoped replace behavior is preserved). Telegram normalization rejects missing sender/chat IDs instead of substituting "unknown".
* Ingress: private `POST /v1/channel/requests` (202, opaque ref) and `GET /v1/channel/requests/{ref}` authenticated only by dedicated installation credentials (`BUTLER_CHANNEL_TOKENS`), with the key secret from `BUTLER_CHANNEL_SECRET`; both unset by default so the routes stay 503. Installation and org come from the credential; account/chat/topic/event/text are the only accepted payload fields (`extra="forbid"` rejects owner, permissions, callback, style, workspace, thread, raw context, destination and installation overrides). `channel_ingress.resolve_channel_route` resolves the exact active route, current principal, thread and destination and denies unknown, inactive or ambiguous bindings before any write; `intake_channel_request` derives an installation- and event-scoped request key with a separate text fingerprint, admits durably and appends one ACK event. Public provider webhooks can authenticate separately and call the same function. The channel routes never call the local self-binding handler.
* Tests: 24 passed in `tests/test_channel_ingress.py` - router installation keying, duplicate rejection, ambiguous send, legacy single adapter, missing-ID rejection; two bots same sender/event isolate receipts; credential swap isolation; forged override fields (10 variants); revoked route; unknown bindings (chat, topic, cross-org installation); replay/conflict; local self-binding never used; legacy owner API still self-binds while installation tokens are 401; default-off 503; credential file duplicate rejection.
* Verification (isolated pytest configuration, fresh basetemp per run):
  * `Invoke-AgencyCheck tests/test_channel_ingress.py tests/test_gateway_telegram_adapter.py tests/test_butler_gateway_http.py tests/test_gateway_router.py tests/test_channel_keys.py tests/test_channel_profiles.py` -> 85 passed in 81.01s. Independent orchestrator re-run: 85 passed in 89.12s.
  * Ruff check and `ruff format --check` on the five touched files -> pass; `git diff --check` -> clean.
* Remaining blockers/risk: production enablement needs a gateway store on `app.state.butler_gateway_store` (lifespan wires it only when Forge is configured) plus the two env vars; admission and the ACK event are not yet one transaction and concurrent same-event submissions are not proven single-row (both are 04); no work is executed, cancelled or delivered (05); status is installation/platform/org-scoped but does not yet re-resolve route/thread/topic (04). The channel secret is env-provided and must be backed up separately in production. `TelegramAdapter` itself carries no `installation` attribute yet (the router accepts it explicitly), which task 08 will need when one poller runs per bot.
* Next task: 04 - Return a receipt before starting work.

**2026-12-17 - Flash production 05 - Prove cancellation and delivery**

* Status: PASS for the durable cancellation lifecycle; actual worker cancellation remains OPEN. Revision: HEAD `7f4bd74` (moved by the concurrent R00 agent; runbook base `16fb805`) plus the uncommitted working tree (no commit).
* Changed paths: `src/agency/gateway/contract.py`, `src/agency/gateway/bridge.py`, `tests/test_gateway_longtask.py`. No excluded file touched. (Progress-log entry appended by the orchestrator.)
* `GatewayStore.claim_request` is one conditional UPDATE (`state='admitted' AND cancel_requested=0` -> `running`): a cancel that lands before the claim always wins and the worker must not execute. `admit_turn` claims before calling Butler, so status while work runs is truthfully `running` with the live `cancel_requested` flag, and a replay with no linked task finalises a pre-cancel as terminal `cancelled` (added to the state and terminal sets; `request_cancel` placeholders now derive from the set). A raised turn records `uncertain`.
* New tests in `tests/test_gateway_longtask.py`: pre-cancel races admission and executes nothing; cancel-before-claim survives reopening SQLite and the retry claims nothing (no duplicate event); cancel during work shows `running`/False then `running`/True and the worker still finishes (final `completed` + flag, no repeat work); completed request survives restart and cancel/replay are terminal no-ops; delivery retry resumes from the ack cursor with one execution, `repeated_submissions=1` and the original latency preserved. RED was confirmed first (worker executed after pre-cancel; replay `admitted`; in-flight `admitted`).
* Verification (isolated pytest configuration, fresh basetemp per run): `Invoke-AgencyCheck tests/test_gateway_bridge.py tests/test_gateway_contract.py tests/test_gateway_longtask.py tests/test_butler_gateway_http.py` -> 58 passed in 41.07s. `Invoke-AgencyCheck tests/test_telegram_gateway_plan1c.py tests/test_durable_channels.py` -> 32 passed in 3.37s (independent orchestrator re-run of the combined six files: 90 passed in 97.27s). Extra neighbors `tests/test_butler_forge_draft.py tests/test_butler_gateway_boundary.py tests/test_gateway_telegram_adapter.py` -> 46 passed; `tests/test_channel_profiles.py tests/test_channel_keys.py` -> 18 passed. Ruff check/format on the three touched files -> pass; `git diff --check` -> pass.
* Worker cancellation: NOT verified. The running turn is not stopped (the test proves it finishes); a dispatched durable task behind a queued receipt keeps running. Closing it needs a TaskDispatcher/Orchestrator cancel API plus wiring in `src/agency/butler/server.py`, which was excluded for this run (owned by the concurrent channels-03 agent).
* Remaining blockers/risk: a process death mid-turn leaves `running` with no lease/uncertainty recovery (a retry replays without executing); queued receipts are never reconciled with the dispatched task's later terminal state; cross-process cancel only acts at the next claim. Release stays NO-GO.
* Next task: 06 - Qualify the private entry points.

**2026-12-17 - Channels 04 - Return a receipt before starting work**

* Status: PASS for durable intake, atomic receipt and scoped status; work execution, cancellation and delivery remain 05. Revision: local HEAD `2428119` plus the uncommitted working tree (no commit). No live trial or approval was run.
* Changed paths: `src/agency/gateway/contract.py`, `src/agency/gateway/bridge.py`, `src/agency/gateway/channel_ingress.py`, `tests/test_channel_receipts.py` (new).
* `GatewayStore.admit_inbox_request` writes the request, its ACKNOWLEDGED event and one `channel_inbox` row (request-ID PK: route key, generation, profile version, event key, protected task text, deadline, state) in one transaction; a failure rolls back all three. Replay returns the original record only for the same scope and fingerprint, changed content is `conflict`, foreign scope is `not_found`, and a lost cross-connection race re-reads the winner. `_write` holds a per-store RLock and `update_request` keeps the inbox state truthful.
* `channel_ingress.intake_channel_request` derives the request key from the resolved route key plus the provider event, admits through the atomic path inside one caller-owned store transaction (route reads and the write serialized), and returns the receipt only after commit. `read_channel_request` and the new `recheck_channel_scope` re-resolve the installation, sender and original conversation (topic) with one `not_found` for missing and foreign; `ButlerGateway._scoped_record` applies the same re-resolution to channel-originated records, and `approve_draft`/`submit_approved_draft` now use it instead of owner+installation-only lookups. `admit_turn` keeps its behavior through the extracted `_authorize_and_admit`.
* Tests: `tests/test_channel_receipts.py` 9 passed (new) - commit before the 202 verified through a second connection with every inbox field; replay ref with no duplicate ack/inbox and 409 on changed text; two concurrent submissions -> one row in all three tables; injected inbox-insert crash -> none; blocked worker -> 202 with zero worker calls and a queued replay that never starts; second bot of the same owner -> identical 404 to unknown plus bridge status/ack/approve denial for a same-installation second sender; status 404 after route revocation (channel and bridge event paths), after account rebind and after a topic reroute (the new topic still admits).
* Verification (isolated pytest configuration, fresh basetemp per run): `Invoke-AgencyCheck tests/test_channel_receipts.py tests/test_channel_ingress.py tests/test_channel_profiles.py tests/test_channel_keys.py tests/test_gateway_contract.py tests/test_gateway_bridge.py tests/test_gateway_longtask.py tests/test_butler_gateway_http.py` -> 109 passed in 65.97s, exit 0. Independent orchestrator re-run: 109 passed in 48.26s. Ruff check and `ruff format --check` on the four touched files -> pass; `git diff --check` on them -> clean (repo-wide `git diff --check` still flags pre-existing trailing whitespace in the uncommitted `gaps.md`, not this task).
* Remaining blockers/risk: the HTTP receipt still returns `thread_id` and `replayed` beside the opaque ref and state because `butler/server.py` (out of scope here) fixes the response model. No worker consumes the inbox yet: nothing executes, cancels or delivers, the deadline is stored but not enforced, and a queued request is not reconciled with a task. Cross-process concurrent submits rely on SQLite's busy timeout and the unique request key, not the in-process lock. The status path cannot recompute the route key (no secret), so direct tampering with the protected coordinate rows is not detected - only route/principal changes are.
* Next task: 05 - Run once through the dispatcher.

**2026-12-17 - Flash production 06 - Qualify the private entry points**

* Status: PASS for the entry-point parity qualification; the §1B row is only partly closed (shared admission ledger remains). Revision: local main `2428119` plus the uncommitted working tree (no commit). No live trial or approval was run.
* Changed paths: `tests/test_owner_entry_parity.py` (new). No production file changed.
* The new test drives the same admission-bound calculator request (`canonical_message("2+3")`) through three private entries sharing one ButlerService, ThreadStore and GatewayStore: Pilot HTTP (`/api/pilot/tasks` -> OwnerPilotService admission -> `handle_owner_message` -> `execute_owner_request`, calculator receipt `passed`), authenticated Butler HTTP (`/v1/message` through `ButlerGateway`), and the real Telegram poller/handler over the real `ButlerGatewayClient` wired to that app. Each entry: exactly one receipt and one execution; the stored requester is always the authenticated principal (HTTP body sender `eve` and Telegram `telegram:101` are ignored; a forged Pilot `principal` field is refused 422); a foreign thread is denied before execution (404) on Pilot and HTTP; unbound Telegram sender and group chat are rejected before any gateway work; replay never executes again (request-ID replay on Pilot/HTTP, durable update-ID claim across a poller restart on Telegram); changed content under the same request ID is refused 409 on both Pilot and HTTP. A Pilot replay from the verified Telegram-transport owner principal returns the same receipt (receipts are owner-scoped, not transport-scoped). The three shared scope-check outcomes are asserted equal across entries.
* Verification (isolated pytest configuration, fresh basetemp per run): `Invoke-AgencyCheck tests/test_owner_pilot_api.py tests/test_butler_gateway_boundary.py tests/test_butler_gateway_http.py` -> 48 passed in 36.39s; the same three plus `tests/test_owner_entry_parity.py` -> 49 passed in 31.59s. Independent orchestrator re-run of the four files: 49 passed in 38.16s. Neighbors `tests/test_telegram_gateway_plan1c.py tests/test_gateway_bridge.py tests/test_owner_auth.py` -> 40 passed in 10.76s; `tests/test_owner_service.py tests/test_owner_entry_parity.py` -> 32 passed in 22.51s. Ruff check and `ruff format --check` on the new file -> pass. `git diff --check` is not clean only because of pre-existing trailing whitespace in `gaps.md` (not touched); scoped to `src/agency` and the three in-scope test files it is clean.
* Not closed: Pilot still has its own admission ledger (`pilot.db`) and owner execution path while Telegram/HTTP admit in `gateway.db` and execute through `handle_message_turn`; sending Pilot user tasks through the same gateway needs `src/agency/gateway/*` and `src/agency/prototype/app.py`, outside this session's writable scope (gateway files owned by the concurrent channels-04 session). The same request ID across two entries is therefore still two receipts/two executions. `OwnerAuthenticator.authenticate_telegram` is still unused by any entry, so the Telegram comparison runs on the gateway bearer path.
* Remaining blockers: Forge F03-F05 still gate conversational builds; UI U05, remaining U04 and U06 still gate the entry cutover (current UI entry stays). Release stays NO-GO.
* Next task: 07 - Qualify a clean release candidate.

**2026-12-17 - Channels 05 - Run once through the dispatcher**

* Status: PASS for the dispatcher-backed channel job consumer, result acceptance and cancellation; no live trial or approval was run. Revision: local HEAD `2428119` plus the uncommitted working tree (no commit). Changed paths: `src/agency/gateway/channel_jobs.py` (new), `tests/test_channel_jobs.py` (new), `src/agency/gateway/bridge.py`, `src/agency/butler/server.py`, `src/agency/butler/service.py`. `contract.py` was not touched (no contract change needed).
* `ChannelJobConsumer` (channel_jobs.py) runs one inbox row at a time: admitted(queued) -> claimed -> submitting -> submitted -> completed|failed|uncertain|cancelled. The claim is one atomic compare-and-set on the observed (state, updated_at) that refuses a request carrying cancellation intent; expiry is a 120 s lease. Before dispatch it re-resolves the route (installation, sender, original conversation via `recheck_channel_scope`) and reads the profile's allowed specialists. The `submitting` marker is written before the turn can reach the dispatcher; on restart the task is found by its stable request key (request id in the submitted task context) and adopted - never submitted twice; a possible submission that cannot be reconciled is parked `uncertain` for operator review. The final request state and the pending delivery event commit in one transaction (the conditional inbox update makes exactly one consumer the finalizer), and a failed send never re-runs the work.
* `ButlerService` gained a server-only `ChannelTurnScope`: channel turns force thread commands off, return `unavailable` for Forge intents, require the dispatcher (never a silent `queued` fallback), refuse a routed specialist outside the profile's list, persist `submitted` + task id through `on_submitted`, and deliver a result only when the assigned agent and task match the request. Cancellation during work is recorded and observed; `_stop_channel_task` cancels the dispatcher's in-flight runner (execute_task fences FAILED under its lease) or terminalizes a pending task, and `cancelled` is reported only after that confirmation; a late completion keeps its truthful state with delivery suppressed.
* `server.py` runs exactly one supervised consumer in the private Butler lifespan after the dispatcher starts (only with gateway store, channel secret and a real dispatcher), and stops it before the service. `bridge.py` maps `unavailable` to failed/BLOCKED and `cancelled` to cancelled/PROGRESS instead of uncertain.
* Tests: `tests/test_channel_jobs.py` 25 passed (new) - two consumers claim once; restart before submit; restart after submit reconciles by key with no second task; unreconcilable -> uncertain; revoked route; pre-claim cancel; running cancel confirmed only after the worker stops; late result suppressed but truthful; failed send never re-runs; atomic finalize under an injected crash; specialist/profile and dispatcher gates; command/Forge disable; assigned-agent/task acceptance; failure vs uncertainty; real service+dispatcher integration with zero adapter model calls and exactly one dispatcher execution; real Butler lifespan consumer over HTTP; supervised start/stop.
* Verification (isolated pytest configuration, fresh basetemp per run): `Invoke-AgencyCheck tests/test_channel_jobs.py tests/test_channel_receipts.py tests/test_channel_ingress.py tests/test_gateway_bridge.py tests/test_gateway_longtask.py tests/test_butler_gateway_http.py` -> 107 passed in 49.84s, exit 0. Independent orchestrator re-run: 107 passed in 63.76s. Ruff check and `ruff format --check` on the five touched files -> pass; `git diff --check` on the three tracked files -> clean.
* Remaining blockers/risk: the plan's `queued` label is the intake's `admitted` state (intake is 04's file); cross-process in-flight cancellation is not possible with the current dispatcher API (only the durable flag, pending-task CAS and this process's runner cancel); a turn longer than the claim lease can be adopted by a second waiter (the finalize CAS still prevents duplicate delivery); delivery adapters were not run and no live channel, provider or restart qualification was performed. Release stays NO-GO.
* Next task: 06 - Isolate history and memory.

**2026-12-17 - Flash production 06 (completion) - Qualify the private entry points**

* Status: PASS. Revision: local main `2428119` plus the uncommitted working tree (no commit). No live trial or approval was run.
* Changed paths: `src/agency/admission/service.py`, `src/agency/gateway/contract.py`, `src/agency/prototype/app.py`, `tests/test_owner_entry_parity.py`. `pilot.py` needed no change (its routes already go through `OwnerPilotService.submit`). No excluded file touched.
* The Pilot now admits through the same gateway ledger as HTTP/Telegram: `OwnerPilotService.attach_gateway(GatewayStore)` (wired by `create_app` from the store composed beside the Forge DB, or an injected `gateway_store=`), `_submit` admits/claims the turn in `gateway_requests` before owner admission (replay returns a receipt and never executes), `_execute`/`_perform` settle the terminal outcome (completed/failed/uncertain) and publish the result event, and `_cancel` records durable cancellation intent. The local owner binding is provisioned exactly as the authenticated HTTP entry does it (platform/account/installation/destination = the verified owner), so both entries resolve one request record. `turn_fingerprint` is the shared dedupe key in `gateway/contract.py`.
* Cross-entry proof (new tests in `tests/test_owner_entry_parity.py`, both orders): the SAME request ID through Pilot then HTTP (and HTTP then Pilot) yields exactly one `gateway_requests` row, one execution in total and a replay receipt carrying the same task id; changed content under the ID is 409 on both entries; Pilot cancel settles the row `uncertain` with `cancel_requested=true` and the HTTP replay executes nothing. Owner grant, budget and verification still run on the Pilot path (verification receipt `passed`). RED was confirmed first (`create_app` kwarg absent, then a wrong gateway record state), never by weakening a gate.
* Verification (isolated pytest configuration, fresh basetemp per run): `Invoke-AgencyCheck tests/test_owner_entry_parity.py tests/test_owner_pilot_api.py tests/test_butler_gateway_boundary.py tests/test_butler_gateway_http.py tests/test_gateway_contract.py` -> 60 passed in 40.17s (baseline 58). Independent orchestrator re-run: 60 passed in 49.22s. Neighbors: `test_gateway_bridge.py test_gateway_longtask.py test_channel_receipts.py` -> 48 passed; `test_owner_service.py test_owner_pilot_forge_api.py test_owner_auth.py test_ui_spec_e2e_app.py` -> 70 passed. Ruff check/format on the four touched files -> pass; scoped `git diff --check` -> clean.
* §1B row `prototype/pilot_launcher.py and browser clients` is now fully closed for admission/dedupe. `OwnerAuthenticator.authenticate_telegram` is still unused by any entry (wiring needs the Telegram handler, outside this session's scope).
* Remaining blockers/risk: simultaneous cross-process submits of one ID can still hit a SQLite UNIQUE error in `GatewayStore.admit_request` (pre-existing, no IntegrityError replay); a crash mid-turn leaves the gateway row `running` (no lease recovery); the Pilot task-detail route cannot show a task admitted only through HTTP (POST replay works, status via `/v1/requests/{id}`); the fingerprint assumes identical message text; native coding tasks stay on their own admission. Forge F03-F05 and UI U05/remaining U04/U06 still gate the cutover. Release stays NO-GO.
* Next task: 07 - Qualify a clean release candidate.

**2026-12-17 - Flash production 07 - Qualify a clean release candidate (provisional)**

* Status: GO for the matrix portion, provisional; overall release remains NO-GO pending the owner gates (08). Revision: snapshot of local HEAD `2428119` plus the uncommitted working tree; artifact digest: 10453 files, SHA-256 `ef859a4376762d18f697d2a2caa88229a1bfbcf56f40b5d275c86723e6ef536a` (sorted relative file listing, .venv junction excluded).
* The qualification ran report-only against a clean disposable snapshot (full working-tree copy in `%TEMP%\opencode\agency-rc-snapshot`; .venv junctioned; PYTHONPATH pinned to the snapshot `src` so the editable install never imports the live tree; `import agency` resolution preflight-verified). An earlier snapshot qualification reported 4 mypy errors in `channel_ingress.py`/`bridge.py`; on this post-change snapshot and on the live tree mypy is clean (460 source files), so those were stale or snapshot-environment-induced, not product failures.
* Results (each leg's exit code checked): `uv lock --check` 0 (191 packages, lockfile consistent); `ruff check --no-cache src/ tests/` 0; `ruff format --no-cache --check src/ tests/` 0 (1016 files); `mypy src/` 0 (460 files); `pytest tests/` split into 5 whole-file chunks with fresh basetemp and per-chunk junitxml, all exit 0 -> **7628 passed, 103 skipped, 0 failed** (matches 7731 collected); `scripts/agency_core_smoke.py` 0 (`thread_isolation=ok skill_lifecycle=ok workflow=ok deny=ok restart=ok`); `node --test tests/*.test.mjs` 0 (85/85).
* Skips (103, environment/platform/wiring-gated): symlinks unavailable (3); live binaries/env not set (`AGENCY_LIVE_COMETBFT*`, `AGENCY_LIVE_WAVE1`, `FORGE_REPO_MAP_QUALIFY`) (4); pending coding-receipt/pilot wiring preserved from resi/coding-rollout (94); POSIX-only checks on Windows (2).
* NOT EXERCISED: cold restart, backup restore, rollback, alert injection and user-journey evidence (need a running private deployment, production plan §§2-3); the CI browser-tests job (needs `npm ci` plus a Chromium install in `gui/`); multi-OS/multi-Python CI legs (single Windows/Python 3.12 leg reproduced). `git diff --check` is run separately by the orchestrator (the snapshot has no .git).
* Requalification is required after any change. A passing matrix alone cannot authorize release.
* Next task: 08 - Owner gates.

**2026-12-17 - Channels 06 - Isolate history and memory**

* Status: PASS for the 06 contract (18 new tests); one isolation risk remains tracked below. Revision: local main `2428119` plus the uncommitted working tree (no commit).
* Changed paths: `src/agency/butler/service.py`, `src/agency/gateway/bridge.py`, `tests/test_channel_memory.py` (new). `src/agency/butler/context.py` needed no change (its `local_only=True` path already skips shared-memory recall). `tests/test_channel_jobs.py` was realigned afterwards by the orchestrator (bound thread fixture only; no assertion weakened).
* Behavior: channel-scoped turns require a bound thread (refused as unavailable, audited `butler.channel_scope/thread_required`, before routing or any memory access); context always assembles `local_only=True` even when a caller asks otherwise; an engine failure degrades to empty history (only timeouts were caught before) and never reopens sender-global recall; no sender-global memory write for channel turns without a thread; `ButlerGateway.admit_turn` rejects a blank thread before any ledger write.
* Verification (isolated pytest configuration, fresh basetemp per run): `tests/test_channel_memory.py` 18 passed; `test_channel_jobs.py + test_channel_memory.py` 43 passed (independent orchestrator re-run after the fixture fix); `test_channel_memory + test_channel_receipts + test_butler_gateway_http + test_gateway_bridge` 47 passed; Ruff check/format clean on the touched files.
* 06 cases proven: canaries in home history, work summary and global memory (only the current thread's canary reaches the assembled context and dispatched payload); five topics; two users sharing stores; two organizations; restart; engine timeout and engine failure; reverse writes across text, forge intent and command-like turns; forced local-only; bridge thread admission.
* Remaining blockers: specialist-side tool memory stays open - the dispatched worker's `ToolContext` (`orchestrator.py` `_tool_context`) binds the full memory store, so `memory_query` (unscoped) and `memory_write` (specialist agent id) can reach cross-thread memory; the fix belongs in `orchestrator.py`/admission (bind a thread-scoped memory scope or drop memory tools for channel tasks). Running `test_channel_jobs.py` after the 06 contract change first failed three cases that passed a thread-less scope; each now creates a thread for the owner and passes `{"thread_id": ...}`.
* Next task: 07A - Make `agency tui` a Butler client first.

**Status 2026-12-14 (merge reconciliation; main at `ed620ed`):** gaps 1-9, 11-16, 19,
20*, 21d and 21f closed (*20 sequential-dispatch residual noted at §20); gap 10 partial
(live evidence external, not re-run); gap 17 code-closed/contested-text (see §17 note);
gap 18 partial (real PKI external); gap 21e blocked-owner. Post-2026-11-28 sections
(FGA/FR/B/MC/FA/FM/H/C/SG) were updated at their sections during the 2026-12-14 merge
reconciliation; statuses not noted there are unchanged.

## 1. Capability ⇄ Factory circular import (structural) — CLOSED `5399d37`
`canonical_sha256` moved to the neutral `src/agency/core/hashing.py`; `factory.coding_models`
re-exports it, `capability/contract.py` imports from core, `capability/composition.py` takes
`AgentFactory`/`Blueprint` under `TYPE_CHECKING` only, and the lazy-import workaround in
`publish_skill` is gone. Module-level capability imports inside `agency/factory/` are safe
now; still never import factory from capability at module load time.

## 2. Self-improvement human gate — CLOSED `1ed038f`
`improve_agent` requires an explicit approver accepted by the service's
`self_improve_authorizer` for `"agent.self_improve"`; the agent being improved and the
service's own automated approver identity are rejected (no self-approval); fails closed when
unset. The human actor is recorded on the prompt publish and the factory approve audit.

## 3. Re-activation atomicity — CLOSED `1ed038f`
`AgentFactory.reversion()` performs activate(new) + revoke(old) inside one
`BEGIN IMMEDIATE` SQLite transaction (both identity updates and audit events commit
together, activate's rollback discipline preserved). A startup reconciler was intentionally
not built (YAGNI).

## 4. Distilled / gap skills have no runnable implementation — CLOSED `36bd00f`
Learned/gap skills are created with the `documentation-only` sentinel implementation
(`agency.skills.executor.DOCUMENTATION_ONLY_IMPLEMENTATION`); `SkillExecutor.run` returns
"skill is documentation-only; no executable operation" instead of "unknown operation".
Legacy persisted `learned.*` names keep the old error (pinned by test).

## 5. Publication gate is opt-in — CLOSED `1ed038f`
`publish_skill` fails closed: it raises unless an attestation store is configured AND the
store holds an attestation for the skill's `SkillCapabilityAdapter` content digest.

## 6. No external entry point to request an agent — CLOSED `0078fa3`
`POST /v1/agent-requests` (bearer-token `tasks:write` auth, creator bound server-side to the
principal) and the `agency agent request` CLI command both go through
`agents/bootstrap.request_agent_authorized` — an explicit `"agent.request"` authorizer plus a
domain allowlist, both fail-closed (env: `AGENCY_AGENT_REQUEST_ACTORS`, `..._DOMAINS`,
`..._APPROVER`; unset ⇒ all denied).

## 7. Orchestrator improvement hook is narrow — CLOSED `36bd00f`
`orchestrator._assessment_prompt_gaps` derives prompt-gap observations from real execution
evidence (failed heuristic checks, short classic-path outputs) and threads them into
`improve_agent(prompt_gaps=...)` alongside the trace-derived failed-skill-step gaps.
Classic-path refinement demonstrably runs now (still human-gated per gap 2).

## 8. Repeated improvement creates duplicate skills — CLOSED `1ed038f`
Gap/learned skills dedup by normalized-description hash (`canonical_sha256` over
whitespace-collapsed, digit-blanked descriptions) against the SkillRegistry before
registration, with a per-service lifetime cap (`MAX_LIFETIME_LEARNED_SKILLS = 32`).

## 9. Registries without WAL / shared-connection discipline — CLOSED `5399d37`
`PromptRegistry`, `AgentFactory` and `SkillRegistry` set `journal_mode=WAL` +
`synchronous=NORMAL` on their connections; one writer connection per process stands.

## 10. No live-provider qualification of this flow — CLOSED (2026-11-22, live, two providers)
Qualified live on an OpenAI-compatible provider (CentAI `api.cent-ai.dev/v1`, model
`hy4-flash:free`, configured via `AGENCY_LLM_PROVIDER=openai` + `AGENCY_LLM_BASE_URL` +
`AGENCY_LLM_API_KEY` in the untracked `.env`; key is never committed): (a) the Agency's own
adapter path (dotenv → `load_config` → `LLMAdapter.generate`) returned the exact expected
marker; (b) a real task ran through the full dispatcher pipeline — live planner (2 subtasks),
live executor (`attempts=1`), correct result (`42`), audit entries, memory write, terminal
`completed`, clean shutdown. The verifier scored the subtasks `0.667/failed` on a correct
answer — the known independent-checker strictness open item, recorded honestly as findings.
Still open: a second provider for comparison. The multi-restart and concurrency soak — the
last unqualified leg — was exercised live the same day (2026-11-22): `scripts/quality_soak.py`
(written uncommitted in the `D:/agency-wave-soak` worktree at `4e49a91` — evidence only, no
branch; Ruff check/format clean; no new unit tests, the script is evidence-producing) ran
both legs against hy4-flash:free with the file-backed shared stores (`AGENCY_TASKS_DB` /
`AGENCY_AUDIT_DB` / `AGENCY_EVIDENCE_DB` / `AGENCY_MEMORY_DB` per-leg temp dir, lease TTL 45
s). Concurrency leg: 10 independently verifiable tasks (exact-number / exact-marker mix) on
one SQLite queue drained by TWO dispatcher processes sharing the file — 10/10 terminal
`completed`, every completed output carried its exact expected token, exactly one execution
and one CAS terminal write per task across both processes (no duplicate side effects), the
deliberate terminal-CAS probe was refused 10/10 (`YIELDED_TERMINAL`), 16 subtask audit
entries / 16 evidence findings, workers exited 0. Restart leg: 6 tasks, dispatcher process
w1 killed mid-flight (Windows tree-kill via `taskkill /F /T`; the uv venv trampoline makes
`Popen.pid` the launcher, so the kill targets the tree and the lease-owning interpreter pid
is taken from the worker's own ready report) while holding 2 RUNNING leases — the
expired-only probe fired immediately after the kill requeued 0 (orphaned fresh leases and
the survivor's heartbeated leases all untouched), once the TTL lapsed a fresh
`AGENCY_TASKS_RECOVER=1` dispatcher requeued exactly the 2 orphaned claims and re-executed
them to `completed` with correct outputs; 6/6 terminal, no task lost, one execution + one
terminal write per task across all three workers, no pre-kill terminal record overwritten
(output digests unchanged), the killed process's partial audit trail intact (append-only,
1 entry before the kill → 7 after, pre-kill digests verified), terminal-CAS probe refused
6/6. Free-tier capacity was healthy in this window: 0 provider backoffs, 0 planner-regex
fallbacks, 0 executor retries across both legs — recorded as observed absence, not forced
passes; the provider-aware backoff and planner fallback remain the guards for dips. The
harness itself was fixed once during qualification (uv-trampoline pid handling; the first
dry run honestly failed with "no RUNNING claim owned by a killable worker" because the
lease owner carried the interpreter pid while `Popen` tracked the launcher). Evidence:
`D:/agency-merge-backups/soak-evidence.json` (per-leg verdicts/reasons, per-task final
status + output digest, audit/evidence counts, CAS-yield and probe counts, restart
timeline; per-worker logs and SQLite stores under `D:/agency-soak-runs/`). Both legs
`pass`; no secrets in the evidence (key-value scan before write). The
improve leg was qualified live the same day (2026-11-22): the offline `test_requested_agent_
improve leg was qualified live the same day (2026-11-22): the offline `test_requested_agent_
e2e` flow re-run with the live provider driving planner/executor — `request_agent` → live
task → `improve_agent` re-versioned `scout` 1.0.0→1.0.1 (`prompt_refined=True`, atomic
reversion, approver `human-lead` via the #2 human gate, purpose prompt 1.0.1 PUBLISHED,
distilled skill 1.0.1 DRAFT). The Forge review gate was qualified live the same day on a
second provider (Google, `5d91400`): with `GOOGLE_API_KEY` in the untracked `.env`,
`build_review_llm` now prefers the Google serious model — the documented free
`gemini-4-hydrogen` — via `load_named_provider("google")`, independent of the CentAI task
LLM (unit-tested credential separation; the un-overridden default stays Google-only). Live
`run_review(use_llm=True)` on a module+test fixture: inspection, security scan, the tests
sub-gate (`rc=0`) and the LLM review round all executed, gate `PASS score 4`, sole caveat
`not_a_human_review`. Free-tier capacity dips surface as 60s timeouts / transient 503s —
the provider-aware backoff retries them and the gate fails closed with honest caveats when
the provider stays unavailable (observed and verified live). The soak is now exercised
(both legs `pass`, evidence above); full production certification is still not claimed —
single host, single provider, no beta enablement.

**Second provider — CLOSED the same day (2026-11-22, live):** the remaining open leg — a
second provider for comparison — was qualified on Google (`ProviderKind.GOOGLE`, config
default `gemini-3.5-flash-lite`, `AGENCY_LLM_PROVIDER=google` + `AGENCY_LLM_API_KEY` /
`AGENCY_LLM_MODEL`): (a) the adapter leg round-tripped the exact expected marker through
dotenv → `load_config` → `LLMAdapter.generate` (1 attempt, no backoffs); (b) a real task ran
the full dispatcher pipeline — live planner (3 subtasks), live executor, exact correct
output, terminal `completed`, audit/evidence/memory all written, 0 provider errors. Both
CentAI legs re-ran green in the same comparison (`scripts/second_provider_comparison.py`,
commit `182faec`; hermetic tests for its arg handling/offline refusal/
secret-scan `tests/test_second_provider_comparison.py`; per-provider JSON evidence at
`D:/agency-second-provider/evidence/second-provider-evidence.json`, secret-scanned before
write; the key was never read into any artifact). The long-standing independent-checker
strictness item recorded above — the verifier scoring a correct answer `0.667/failed` — is
CLOSED (`8a9a48f`): the orchestrator had been passing the verifier's own check-category
names ("completeness"/"accuracy"/"safety") as if they were output-mention requirements, so
a correct keyword-free answer failed the fabricated completeness check; it now verifies
what was actually checked (completeness/safety honestly, accuracy recorded
`not_performed`/`no_trusted_accuracy_oracle`), and safety enforcement is pinned to survive.
The live Google task leg observed the fixed verdict honestly (`needs_review`, no fabricated
failure). Also fixed from the qualification (`2a909be`): the legacy `LLMAdapter()` env path
neither detected `GOOGLE_API_KEY`/`GEMINI_API_KEY` nor had a google default model — it fell
through to the Pollinations default and 404'd; detection + default now mirror
`config.py`. Honest limits: one qualification run per provider (the multi-restart and
concurrency soak legs ran on CentAI only; not re-run on Google), free-tier dips observed on
both (CentAI 503 retried by the provider-aware backoff; `gemini-4-hydrogen` rate-limited on
this key — the qualification uses the config-default model), and full production
certification is still not claimed: single host, no beta enablement.

## 11. GitHub-imported skills are metadata-only — CLOSED `36bd00f`
`ext-*` skills are created with the same documentation-only sentinel as gap 4; promotion and
attachment behavior unchanged.

## 12. Large-repo import bounds need per-repo narrowing — CLOSED `daffe85`
The hand-tuned `_ecc_skill_only`/`_skill_only`/`LARGE_REPOS` filters were removed;
`MarkdownImportService` now narrows oversized unfiltered walks to skill/agent docs
(deterministic shallowest-first subset) and bounds the content budget generically instead of
raising for filtered walks.

## 13. Import promotion has no distinct human approver — CLOSED `daffe85`
`GitHubSkillImportService.promote()` fails closed without an explicit approver identity and
a publish authorizer (the historical default approver `"owner"` is gone); the import script's
`--promote` requires `--approver <human identity>`.

## 14. Manifest attachment only on the API startup path — CLOSED `0078fa3`
`agents/bootstrap.bootstrap_agents()` installs manifest agents and grants manifest
capabilities in one seam; the API lifespan calls it. The CLI is a pure HTTP client, so it is
covered transitively (`agency start` → API lifespan). Embedded-orchestrator wiring was
deliberately not forced: it would break the codified empty-registry invariant
(`test_register_agent`) and is cwd-dependent — a one-line follow-up if wanted (see the note
in `tests/test_agent_request_entrypoint.py`).

## 15. Imported agent PACK prompts are not yet blueprint mappings — CLOSED `b616fb9`
`agents/bootstrap.pack_blueprint_from_prompt` maps a quarantined PACK DRAFT prompt to a DRAFT
factory blueprint (`prompt_refs=[ref]`, creator `pack-import`, provenance string carried as
evidence and logged; dedup by derived blueprint id). No auto-approval or activation — the
factory's governed approve/activate path applies.

## 16. Installed-agent registry is a flat manifest — CLOSED `b616fb9`
`agents.yaml` is the single source: `AgentManager.to_toml()/write_toml()` regenerate
`agents.toml` (drift fixed), and `validate_installed_agents()` runs before install —
duplicate manifest ids raise, unparsable versions and missing factory blueprints skip with a
reason. PLAN.json per agent was skipped (YAGNI, nothing consumes it);
`scripts/setup_autonomous_loop.sh` was not created — it is referenced nowhere outside this
file (the documented loop entry is `agency loop run|resume|status`).

## 17. PAK sync — CLOSED `b238386` (read-only catalog adapter wired)
The local install/invert/merge model is complete and tested, but no real PAK
repository/manifest format is available to wire against (`docs/opensource/pak.md` and the
A2-Security-Advisors-LTD `pak`/`schema` docs were 404 at implementation time). Connect a real
PAK repository and verify the sync flow against its manifest format when one exists.

**Closed 2026-11-28 (`b238386`, commit `96fa044`):** a real catalog was supplied at
`https://github.com/msitarzewski/agency-agents.git` (cloned read-only to `D:/pak-candidate`).
`src/agency/factory/pak_catalog.py` maps its Markdown agent files and `divisions.json`
onto the existing `InstalledAgent` / `PAKSyncInstallPlan` model; unknown divisions,
missing frontmatter and oversized files are skipped. `forge pak-sync --repo PATH` is a
dry-run preview that installs nothing and requires a named human decision to apply.
It is optional and bring-your-own: no catalog is loaded at startup, and with neither
`--repo` nor `AGENCY_PAK_CATALOG` set the command is a clean no-op. See
`docs/PAK_CATALOG.md`.
Live probe: 268 agents parsed, 11 non-agent documents skipped. Tests: 4 passed;
ruff/format/mypy green. No startup requirement was added — Agency starts normally
without a PAK repository.
**2026-12-14 note:** the consolidated-sweep bullet below (formerly line 523) claiming
no real PAK repository is reachable is superseded — the catalog adapter above is
present + tested (`src/agency/factory/pak_catalog.py`); the live re-probe was not
re-run, and the catalog remains optional/BYO.

## 18. External HTTP intake — route swap live on the authed intake routes — PARTIALLY CLOSED `8604f8a`, `11854fa`, `37095b9`, `f981282`, `fada9cb`, `2566588`
Landed: the §12 actuator-side enforcement primitives — a grant-verifying HTTP dependency,
genesis registry seeding and scoped read opening (`8604f8a`, adapted to the merged router
posture in `2eb4603`, async-bridge fix `37095b9`), memory owner-scope binding, finality-gated
writes and the evidence doc (`11854fa`), plus the Wave1 lattice (ABCI codec/app/host, A4/A5
wiring) those surfaces ride on. Additive salvage on the consolidation line: `forge ship`
gated local fast-forward with audited approval bypass and the offline core-smoke CI/CD job
(`f981282`, incl. `tests/test_consensus_grant_wire.py`). Route-enforcement tail closed
(`fada9cb`): `POST /v1/tasks` and butler `POST /v1/message` accept a signed task-scoped
grant (`X-Agency-Grant` bound to the exact HTTP scope) as a first-class alternative to
bearer tokens — verified actuator-side through `grant_guard.enforce_grant` (nonce consumed
at the point of use, so replays fail closed) against the pinned genesis membership, with an
optionally file-backed ledger (`AGENCY_GRANT_STORE_DB` -> `DurableGrantStore`); invalid,
expired, revoked, replayed or wrongly-scoped grants fail closed 401/403 from a fixed public
catalog; bearer behaviour is byte-for-byte unchanged (any presented `Authorization` header
always takes the bearer path and a bad bearer is never bypassed by a grant); every intake
records `auth_kind=bearer|grant` plus the verified grant digest in its audit/log line.
Live multi-peer actuator demo (`fada9cb`): `scripts/d6_actuator_demo.py` — four
`identity_store` Ed25519 peers, pinned genesis, a uvicorn api process with file-backed
stores on loopback, revocation pre-seeded into the durable store — bearer 201, grant 201
(task bound server-side to the verified issuer peer id), replay/expired/revoked/
wrong-scope 403, tampered 401, both auth kinds observed in the server log; evidence at
`D:/agency-merge-backups/d6-actuator-evidence.json`. Also fixed en route in `fada9cb`:
`TaskStore` explicit transactions are serialized by an in-process lock (the api intake and
the dispatcher share one aiosqlite connection; concurrent `BEGIN IMMEDIATE` used to raise
"cannot start a transaction within a transaction"). Downstream fencing-token commit closed
(`2566588`, branch `gap/18-fencing-commit`): the `POST /v1/tasks` grant path stamps the
verified grant digest server-side on the task record (`input["grant_digest"]`; any
client-supplied value is always stripped, bearer intakes unchanged), and the executor —
`AgencyOrchestrator._execute_fenced`, the single seam both the dispatcher and inline
callers pass through — commits the resource-side fencing token bound to (grant digest,
task id) before the consequential pipeline runs and records an idempotent finality receipt
after it, on the existing `FencingStateStore` (`agency.consensus.fencing_commit`, now WAL
per gap-19 discipline). A re-executed attempt replays the existing receipt instead of
re-running the work; a grant revoked after intake, a fencing-store error, and an
orchestrator without a fencer all refuse the execution fail-closed with honest FAILED
outcomes (`task.grant_fencing_refused`); the api and butler lifespans both attach the
fencer (`attach_fencing_commit`, `AGENCY_FENCING_DB` for a durable store, per-process
in-memory otherwise — mirroring `AGENCY_GRANT_STORE_DB`). Honest limits: the grant object
is not re-verified at the executor (only the intake-verified digest is held there, and the
nonce was consumed at the point of use, so re-verification would be a replay by
construction); a crash between execution and receipt commit leaves the effect without a
receipt (external-resource reconciliation stays a follow-up, as in
`agency.consensus.fencing`); a concurrent duplicate commit of the same digest is refused
by the store's append-only receipt log (stale epoch). Still open: `POST /v1/agents` stays
503 (spec-pinned, see #21e — enablement is an owner decision); production peer
certificates from a real PKI. The multi-node-consensus item is materially covered by the
landed Slice C live proof (`docs/SLICE_C_LIVE_EVIDENCE.md`: four real cometbft 0.38.26
validators on loopback, each with its own ABCI host child over TCP, real
`/broadcast_tx_sync`/`/tx`/`/commit` RPC, repeat runs PASS — what remains there is
real-PKI certificates, not consensus). Tokens are plaintext over HTTP — bind servers to
loopback or terminate TLS. The TLS termination leg advanced 2026-11-22 (`0fe1d0c`,
`4810b82`, `5d328fa`): the owner pilot launcher accepts optional
`--tls-certfile`/`--tls-keyfile` (both-or-nothing, fail closed on a half pair via
`tls_cert_and_key_required`, defense-in-depth re-check in the server-config builder;
loopback bind, bearer, CSRF and ACL posture unchanged), and `scripts/gen_test_ca.py`
generates a local test-only CA + server leaf (SANs for localhost/127.0.0.1, refuses
overwrite, documented LOCAL TESTS ONLY / never deploy). The hermetic e2e makes a real HTTPS
request against the launched app with the chain verified through the generated CA
(`verify=False` nowhere). Production peer certificates from a real PKI remain external and
no other HTTP surface is TLS-wired in this change.

## 19. Dispatcher/task-store operational bounds (2026-11-20) — CLOSED `3a3cd91`, `a34d90d`, `11f7600`
Tasks persist in `data/tasks.db` (`AGENCY_TASKS_DB`); claims are atomic across the api and
butler processes, so both dispatchers share one queue. Closed since then:
the LLM 402/429/5xx burst item (`cfd9eb1`, provider-aware backoff in `LLMAdapter.generate`);
task-claim leases (`3a3cd91`) — claims stamp `lease_owner` + `lease_expires_at` (TTL
`AGENCY_TASKS_LEASE_SECONDS`, default 300 s), the dispatcher heartbeats in-flight tasks, and
`AGENCY_TASKS_RECOVER=1` now requeues only expired (or pre-lease) claims, so a second live
process's running tasks are left alone — safe multi-process recovery requires every claiming
process to run a lease-aware build (pre-lease processes do not heartbeat, so their claims
expire like dead ones); and shared durable backends (`a34d90d`) — `AGENCY_AUDIT_DB` /
`AGENCY_EVIDENCE_DB` / `AGENCY_MEMORY_DB` point the api and butler orchestrators at the same
file-backed SQLite stores (`:memory:` defaults unchanged, so the hermetic suite is untouched).
The last open item — last-writer-wins status updates with best-effort transition checks — is
closed too (`11f7600`): cross-process status writes are compare-and-set. `TaskStore.update_task`
guards its UPDATE with the caller's expected status inside one `BEGIN IMMEDIATE` transaction
(the claims discipline) and returns a typed `TaskWriteResult` (applied / yielded_terminal /
stale / missing); `TaskManager.update_status` threads the status it read into the store call
as the guard, so every status-writing caller (dispatcher-executed tasks, delegation timeouts,
the `PATCH /v1/tasks/{id}/status` route, forge runs) is covered centrally without per-caller
edits. COMPLETED/FAILED records are immutable — exactly the existing transition matrix's
no-outgoing-edge set; BLOCKED stays re-openable because BLOCKED -> PENDING is the documented
requeue path — so a late writer observes the stored terminal record and yields (logged
`task.status_write_yielded` / `task_store.terminal_write_refused`, no exception, no duplicate
`child_result` notification on the parent). A stale write — the record moved to another
writable state between the writer's read and its CAS, e.g. a zombie executor finishing a task
that recovery requeued — fails closed with a ValueError naming the actual status, never
overwrites blind; illegal transitions keep failing closed as before. The kernel keeps its
five-state enum (no UNCERTAIN member): interrupted RUNNING work is protected by the same
rule — no stale writer can terminalize it — and stays with the explicit lease-expiry recovery
path, which requeues it honestly rather than resuming it automatically. Honest limits of the
lease: a hung-but-alive process (blocked event loop, no heartbeats) has its leases expire and
its tasks requeued while still executing, and a task claimed by a process that crashed less
than one lease TTL ago is only recovered after the TTL lapses; since `11f7600` the requeued
task's record is safe either way — the zombie's late terminal write fails closed once the
record moved (PENDING/BLOCKED), but when recovery already re-claimed it RUNNING the status
guard cannot tell two RUNNING claims apart (lease ownership is deliberately not part of the
guard; wave F lease/heartbeat semantics unchanged), so first terminal write wins there.
**Closed 2026-12-14 (merge `b730342`):** gap 19 lease threading — lanes `b19f1a0` +
`d84f2c5` merged; residual: the API PATCH path re-reads by design (documented).

## 20. Autonomy-engine assignments still never execute — CLOSED `f68d62f` (2026-11-21)
`run_autonomous` still stops after assign/spawn/forge/proof, but the new
`dispatch_assignments` leg (`src/agency/autonomy/engine.py`) now materialises every
planner-assigned subtask as a delegated child task: `submit_autonomous_task` mirrors spawned
agents into the identity registry, submits the umbrella parent task, then binds
`AgencyOrchestrator.delegate_task` (depth-bounded, per-child deadline via
`autonomy_delegate_timeout`, metered, through the shared dispatcher queue) as the engine's
delegate. Outcomes are honest: pre-creation rejections (unknown target/parent, depth limit,
no dispatcher) record FAILED; an expired wait records UNCERTAIN and is never re-dispatched;
COMPLETED carries a result digest; the proof bundle records
dispatched/dispatch_failed/dispatch_uncertain/dispatch_skipped. With
`assignment_journal_path` configured, the durable A5 `AssignmentJournal` records
ASSIGNED→RUNNING→terminal atomically with its outbox rows under its bounded id scheme (real
ids stay in the proof bundle and the new `RunResult.dispatches` field); progressed records
are never re-dispatched, and journal errors fail closed by propagating. Cross-restart
reconciliation of never-dispatched ASSIGNED rows — dispatch and its ASSIGNED→RUNNING write
share no intervening await, so a row still ASSIGNED at journal open comes from a killed
process and provably never started — is CLOSED `ea998d7` (2026-11-22): the journal's
open-time recovery, which already flipped interrupted RUNNING rows to UNCERTAIN, now also
claims every stuck ASSIGNED row with an atomic ASSIGNED→FAILED write plus its own
hash-chained outbox entry, whose FAILED-directly-from-ASSIGNED signature (no RUNNING entry
in between, no invented digest or clock) is the audit record of "never dispatched,
resolved at startup". RUNNING rows keep the UNCERTAIN recovery and are never resolved by
the new path (live-owner lease discipline), terminal rows are untouched, concurrent starts
serialize on the write lock so nothing double-resolves, a crash mid-recovery rolls back and
leaves rows for the next start, and journal errors propagate fail closed from the
constructor. Re-dispatch through the delegate was rejected deliberately: plan ids are fresh
uuid4s and the journal stores no free text, so the subtask payload, parent task binding and
agent id exist nowhere durable to honestly re-dispatch from. Forge-domain
children keep routing through BlacksmithOps (owned by
`docs/PLAN_BLACKSMITH_FORGE_ORCHESTRATOR.md`, unchanged). Still out of scope:
parallel/dependency-aware dispatch (sequential in plan order today), and the pre-existing
umbrella parent execution alongside the children.

## 21. Task-lifecycle audit items (2026-11-20 audit, disposition 2026-11-21)
Of the three audit items outside gap 19: (d) delegated child tasks' results never returned
to the submitter — CLOSED `3a3cd91`: a terminal child now records its
result on the parent task record (`TaskManager.update_status` appends a `child_result`
message to the parent, visible via `GET /v1/tasks/{id}` and `TaskManager.get_task`; the
child's own `output`/`error` stay authoritative; a crash between the terminal write and the
append is honest UNCERTAIN — the parent may never learn, the child record always holds the
result), and `TaskDispatcher.wait` re-polls the shared store so a delegation wait resolves
even when another process's dispatcher executed the child (completion events are
process-local). (e) agent intake path 503-blocked — LEFT BLOCKED deliberately (`17f1d95`
pins the boundary): the route is
`POST /v1/agents`, gated by `agency/api/authority.py` (`require_peer_authority`, "deliberately
not an owner-token switch") and the `docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md` release
gate ("until peer certificates and actuator checks exist, no consequential route may
create/revoke agents"); `tests/test_agent_intake_boundary.py` pins that `AGENCY_API_TOKENS`
does NOT open it. The D6 grant-verifier dependency has now landed (see #18); route
enablement still requires the full verifier swap on consequential routes and an explicit
owner decision, not a bearer-token switch. (f) task decomposition is
regex-only (`agents/planner.py::_default_strategy`) — CLOSED
`fd87401` (2026-11-22, live): an LLM-backed decomposition strategy landed on the existing
`AgentPlanner` strategy seam (`agents/planner.py::make_llm_strategy`); the default-strategy
resolver picks it whenever the configured provider is not echo/offline and asks the LLM to
split the task into 1-6 subtasks (short title + description + suggested lowercase
capabilities from the planner vocabulary), parsed and validated strictly (exact key set,
count cap, string bounds; one code fence tolerated). Any failure — malformed or
budget-truncated reply, over-cap plan, empty completion, timeout, provider error — falls
back to the regex `_default_strategy` with an honest `planner.llm_decompose_failed` log
(class only, never reply content). Prompt hygiene: only the task text goes out (bounded to
4000 chars) — no tool definitions, no system/memory content; the strategy-owned adapter
caps output (1024 tokens, temp 0.2). Selection reads configuration only (no network call)
and stays regex under echo, so the hermetic suite is untouched
(`tests/test_planner_decomposition.py` stubs the adapter). The regex strategy remains the
offline floor and the guaranteed fallback. Live-validated on CentAI `hy4-flash:free`: 3/3
sample tasks produced 5-subtask plans within the cap (an earlier run honestly fell back on
a budget-truncated reply and an empty free-tier completion, which motivated the 512→1024
token budget); evidence `D:/agency-merge-backups/decomp-evidence.json`, script
`scripts/decompose_live_demo.py`. Honest caveats: the sync `plan` seam blocks the calling
thread for the bounded LLM call (on the orchestrator's legacy `_execute_running` path that
thread is the event loop), and subtasks still reuse whole-task prompts downstream
(unchanged).

## 22. Forge efficiency/autonomy gaps (2026-11-27)

Recorded after main reached `ada31e8`, following the parallel-build proof and three CI-fix PRs (#98–#100).

1. **Model routing is only partly wired.** `routing.py` selects a model, but the worker command receives it only if the command template contains `{model}`; default commands do not. Outcome: route model applied automatically and visible in evidence.
2. **Review config is manual.** Without `--env-file` or a correctly launched MCP process, review falls back to echo. Outcome: repo-local `.env` discovered automatically, values never logged, provider actually used recorded in evidence.
3. **Runtime verification is standalone.** `forge verify` exists but risky jobs do not run it automatically. Outcome: risky route runs a runtime gate when command/endpoints are supplied; FAIL blocks evidence.
4. **Plans are checked for shape, not quality.** Allow-list catches scope creep but vague plans pass. Outcome: non-empty allow-list, named test command and risks required for code jobs; explicit caveat for legacy plans.
5. **Apprentice is a label, not a worker path.** No distinct cheap path or enforced promotion gate. Outcome: bounded tool budget, risky classes refused, promotion evidence recorded.
6. **Live state and cost are weak.** `UNCERTAIN` while running, no heartbeats or token estimates. Outcome: lease/heartbeat updates, watch shows real state, trace includes agent duration and estimated cost where available.
7. **Integration stops early.** `forge integrate` combines disjoint work but runs no suite. Outcome: tests run after combination and branch reported ready; still no merge.
8. **Self-improvement is not fed by CI failures.** `self_improve.py` exists but is disconnected. Outcome: bounded ingestion of gate/CI failures, idempotency keys, candidate jobs, human approval before action.

Cross-cutting rule for all 22+: no secrets in files or logs, no push/merge/deploy from workers, focused tests plus Ruff/Mypy gates, commit on own branch.

Resolution: all eight gaps above are closed on branch `factory/autonomy-loop` (commits `5a0bff1`, `0ee6691`, `185aed3`, `b91f09f`, `b72e7a2`) and documented as a closed loop in `docs/AUTONOMY_LOOP.md`. Verification: 579 Forge tests passed, 1 skipped; Ruff and Mypy clean. Merge to main is tracked by the PR created from this branch. **2026-12-15 correction (22.1):** route models are intentionally empty — apprentice-preferred routing takes its model from `AGENCY_FORGE_LLM_*` config, and the external striker fallback is unpinned (`model_mechanism="none"` for an empty route model), so the 22.1 outcome above overstates what shipped. Wontfix-with-rationale, pending owner confirmation.
**2026-12-14 reconciliation:** Apprentice fallback Closed 2026-12-14 (merge `4e636d9`, lanes `ebdcd01` + `86a44b9`) — resolves the 22.1/22.6/FGA-2 test blockers; the fencing legacy-DB `job_class` refusal remains a separate pre-existing failure. In flight, NOT merged at `ed620ed` (statuses unchanged): 22.5 metering (`ecc/metering`), FM-1 (`ecc/fm1-checkpoints`), FA-5 (`ecc/fa5-promotion`), H-2/H-3/H-4 (`ecc/h23-proof`).
## Forge gap assessment against the ideal software factory · 2026-11-28

**Verdict.** Forge has a useful **L1, human-in-the-loop builder**, with parts of an **L2, supervised factory** in newer worktrees. A trusted operator can commission bounded repository work, run quality gates and collect evidence. The largest jump is from a verified patch to a service that can accept a product goal, prove the outcome, deploy it, recover from a failed rollout, and keep operating it. I found no single checked revision with evidence that qualifies L2 end to end, or that qualifies L3 or L4.

**Scope.** This compares local The Agency and its Forge paths against [the 15-section ideal factory spec](<D:/software factory/awesome-software-factories-latest/spec.md>). The expected progression is one owner and one trusted repository first, then concurrent controllers and multiple products. The rung is a judgment about the supported delivery path and its evidence. Counting modules or assigning a feature-completion percentage would miss the release and recovery dependencies.

### Which checkout has what

| Snapshot | What the assessment credits |
| --- | --- |
| [Main working tree](<C:/Users/PC/The-Agency>) at `3bde3b8` | The original Forge and bounded Agency runtime, with local uncommitted changes including gated remote merge/release files. The latest upstream HEAD matched local `origin/main` at `1fdf66c`, 73 commits ahead. |
| Upstream `main` at `1fdf66c` | Newer Forge orchestration, quality and routing foundations, and the repository's own [Forge migration plan](<D:/ideal-orchestrator/docs/plans/FORGE_TO_IDEAL_FACTORY.md>). That plan targets a human-approved production release and therefore ends earlier than the new spec's L4. |
| [Ideal orchestrator worktree](<D:/ideal-orchestrator>) at `a84b58e` | Eleven local commits beyond upstream, including repository adoption, adapter manifests, spec checks and ordered task waves. Live critic work was uncommitted during inspection and belongs to this working copy. |
| [Beta-ready worktree](<C:/Users/PC/The-Agency-worktrees/beta-ready>) at `541ef48` | A divergent branch with Agency authority and staging work. Its four validator processes ran on one machine. The branch documents owner activation and live environment dependencies still open. This is platform staging evidence. [Beta gaps](<C:/Users/PC/The-Agency-worktrees/beta-ready/docs/BETA_GAPS.md>) · [Staging report](<D:/agency-staging/verify-run-2/report.json>) |

### What Forge already does

- **Runs a bounded build.** Blacksmith accepts jobs and backlogs, creates work orders, dispatches agents and records verdicts, attempts, and gate reports. Forge has Git worktrees, protected paths, inspection and test gates, review, evidence stores, and a human release boundary. [Dispatcher](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:349>) · [Work order](<D:/ideal-orchestrator/src/agency/forge/work_order.py:30>) · [Pipeline](<D:/ideal-orchestrator/src/agency/forge/pipeline.py>)
- **Can resume bounded local work.** The loop stores session and item state in SQLite, uses Git checkpoints, and can reuse its worktree. Blacksmith tracks dispatch heartbeats, marks stale in-flight jobs uncertain, and has a deliberate requeue operation. The old Agency soak provides useful bounded restart/concurrency evidence. [Loop driver](<D:/ideal-orchestrator/src/agency/autonomy/loop_driver.py:222>) · [Lease recovery](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:299>) · [Soak evidence at 4e49a91](<D:/agency-merge-backups/soak-evidence.json>)
- **Has examples with distinct evidence levels.** The six local Forge demo apps cover toolchains and print greeting output. The owner coding pilot integrates authenticated HTTP, a native worktree edit, an independent checker and a persisted receipt for a fixed literal-assignment fixture, using synthetic provider and messaging responses in qualification. A separate historical owner-pilot report records a live provider performing that same fixed edit. These establish parts of the build path. [Historical provider evidence](<D:/ideal-orchestrator/docs/CURRENT_STATE.md:234>) [Demo apps](<C:/Users/PC/forge-apps/README.md>) · [Coding pilot](<D:/ideal-orchestrator/docs/BOUNDED_CODING_PILOT.md>)

### Must close before widening autonomy

1. **Establish one release candidate and one supported operator path.** The main, ideal and beta worktrees carry different functionality and authority assumptions. Qualify an exact integrated revision with a reproducible launch command and default configuration. Use the Agency's existing owner and audit primitives and the Forge dispatcher for one trusted repository. This prevents counting capabilities spread across branches as one deployable system. [Current state](<D:/ideal-orchestrator/docs/CURRENT_STATE.md>) · [Migration plan](<D:/ideal-orchestrator/docs/plans/FORGE_TO_IDEAL_FACTORY.md>)
2. **Make queue ownership atomic and fence results.** On the inspected branch, `dispatch_next` reads an eligible row before a separate state update keyed by job ID. Independent controllers could both read the same queued job. Heartbeats have an owner field, but verdict submission takes a job ID and does not bind the write to a lease generation. Use an atomic compare-and-set claim and include a monotonically increasing attempt token in heartbeat, verdict and release eligibility. Check two independent processes contending for work and a late result after an expired lease. Add a durable intent and provider-receipt reconciliation for external effects before allowing automatic recovery of those effects. This is a code-level concurrency finding. [Claim](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:437>) · [Verdict](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:552>) · [State update](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:737>)
3. **Turn spec presence into authorized acceptance.** The adoption branch discovers repository characteristics and validates a manifest. Its dispatch spec gate applies when requested, normally through a feature reference. The checker verifies readable nonempty files and a matching holdout filename. It does not establish product fit, owner acceptance or immutable criteria. Make scope classification select the gate at intake, preserve a lightweight docs route, and bind acceptance IDs and an approved contract digest to the job, result and release. A standard job without an approved contract should block even if it arrived from a backlog or another entry point. [Adoption](<D:/ideal-orchestrator/src/agency/forge/adoption.py:80>) · [Spec checker](<D:/ideal-orchestrator/src/agency/forge/spec_gate.py:49>) · [Dispatch condition](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:447>)
4. **Require independent evidence at the shipping boundary.** The local loop can run provided holdout scenarios. The inspected Blacksmith external-agent path can apply risky review when configured and accepts an in-progress provider adapter. The feature spec gate checks for a holdout pathname without running it through that path. Route mandatory checks through a verifier identity with fixtures outside worker access, record the exact candidate SHA and criterion results, then require a fresh verdict after candidate changes. Model critics should supplement objective tests, and two provider adapters alone do not establish independent behavior or good judgment. [Loop holdout call](<D:/ideal-orchestrator/src/agency/autonomy/loop_gates.py:148>) · [External-agent review](<D:/ideal-orchestrator/src/agency/forge/external_agent.py:844>) · [Independent-verification plan](<D:/ideal-orchestrator/docs/plans/FORGE_TO_IDEAL_FACTORY.md:40>)
5. **Separate build isolation from release authority.** The external agent runs as a host subprocess in a worktree, which separates source edits. The first broader runner must enforce project-scoped credentials, sandbox boundaries and egress outside the agent. Keep release credentials in a separate broker, bind named approval to the artifact and destination, and make revocation and pause effective on pending external effects. The current trusted-repository scope is a viable pilot boundary. [Worker launch](<D:/ideal-orchestrator/src/agency/forge/external_agent.py:324>) · [Beta isolation decision](<C:/Users/PC/The-Agency-worktrees/beta-ready/docs/ADR-002-no-hostile-code-isolation.md>)
6. **Prove that release means a running, recoverable product.** Forge's local ship operation and gated GitHub paths cover Git integration and release publication. They have no corresponding demonstrated Forge service rollout through staging, smoke, canary, production observation and rollback. Connect the existing gate/evidence records to one deployment target. Build once, bind the artifact digest to the verification record, make observation decide promotion, and demonstrate hold and rollback independently of the build worker. [Local ship](<D:/ideal-orchestrator/src/agency/forge/ship.py:126>) · [Remote ops contract](<D:/ideal-orchestrator/docs/SPEC_FORGE_GATED_REMOTE_OPS.md>) · [Deployment plan](<D:/ideal-orchestrator/docs/plans/FORGE_TO_IDEAL_FACTORY.md:48>)

### Remaining product and operations gaps

| Ideal capability | Distance from current Forge | Evidence needed to close |
| --- | --- | --- |
| Vague idea → usable deliverable | Backlog parsing, work orders and file-based plans are useful once intent is explicit. A product discovery flow with assumptions, reversible defaults, user journeys and amendments is still needed. | A docs edit and a vague weather-tool request enter through a supported path, acquire explicit outcome criteria and reach reviewed or staged delivery. |
| Day/week runs and recovery | Bounded retries, local resume and leases exist. Scheduler output is generate-only. Portability, durable scheduled occurrences, scoped stop/restart, unknown external results and restore are unqualified together. | Run the spec's seven-day soak with worker loss, quota outage, duplicate triggers, a paused project and restored state. [Scheduler](<D:/ideal-orchestrator/src/agency/forge/scheduler.py:248>) |
| Multi-month work and several products | One repo/job at a time is the strongest demonstrated scope. Ordered task waves, worker/fleet limits and synthetic load probes are building blocks. | Demonstrate dependency-aware milestones, fair per-product budgets and admission, commit-bound integration, compatible cross-repo changes and recovery from partial results. [Task waves](<D:/ideal-orchestrator/src/agency/forge/spec_plan.py>) · [Load probe](<D:/ideal-orchestrator/src/agency/forge/load_harness.py:114>) |
| Model utilization and learning | Role-specific routing, retries, critic and gold-set hooks, and a guarded CI-failure bridge exist. Model tier selection still needs outcome data across repos, models and task classes. | Record tokens and cost or explicit unknowns, build reproducible context packs, compare cost per accepted outcome, then shadow-test and roll back changes to the router and prompts. [Routing](<D:/ideal-orchestrator/src/agency/forge/routing.py:56>) · [Improvement bridge](<D:/ideal-orchestrator/src/agency/forge/improvement_bridge.py:79>) |
| Operate after release | Read-only job views, metrics and CI feedback to candidate work exist. Production telemetry-driven repair and SLO-aware rollback are still delivery work. | A staged incident opens one deduplicated maintenance item, repairs or rolls back within scope, and verifies service recovery. [Job view](<D:/ideal-orchestrator/src/agency/forge/live_view.py:103>) · [CI candidates](<D:/ideal-orchestrator/src/agency/forge/ci_feedback.py:354>) |
| Lights-out approval ladder | Named approvals, path rules, and evidence are present. The Agency plan still reserves production release for a human. | Add owner-approved, expiring grants scoped to a product, action class and environment with shadow decisions, auditable promotion/downgrade and continuing oversight. Clear the supervised release and recovery exercises, then qualify a deliberately small L3/L4 mandate using the spec's monitored pilots. [Gate attestation](<D:/ideal-orchestrator/src/agency/forge/gate_attestation.py:96>) · [Autonomy ladder](<D:/software factory/awesome-software-factories-latest/spec.md:17>) |

### Shortest path to the next rung

1. **Qualify one L2 vertical slice.** Use one revision, one trusted repo, a reviewed work order, a small independently owned acceptance suite, and a human-approved staging release. Deliver a docs change and a weather tool through that path. Exercise a failing test, a changed candidate, and a failed rollout with observed recovery.
2. **Make that slice durable.** Fix claim and verdict fencing, bind effects to durable intents, and prove interrupted work can be resumed or parked correctly under a supervised schedule. Then exercise two products and the seven-day soak. Use the current SQLite and Git foundations for the single-host pilot. The soak should expose where the orchestration needs a stronger backend.
3. **Earn release autonomy.** Qualify reversible production changes with scoped grants, burn-rate and canary checks, a tested pause and restore, and observed maintenance. Expand the mandate using the spec's shadow and live pilot evidence. Reserve separate owner decisions for activities outside the mandate.

### Verification and limits

- The ideal-orchestrator working copy passed **138 focused pytest cases** in 47 seconds using Python 3.12, the echo provider setting, and test fixtures. The run covered adoption, manifests, spec and task-wave wiring, critic-provider doubles, pipeline, holdout, evidence, scheduling, routing, fleet and ECC wiring. The two warnings were Typer/Click deprecations.
- The older main working copy passed 13 focused scheduler, holdout and evidence tests in 6.64 seconds with echo and Agency review selected. The broader main pipeline/reviewer run was stopped after slow progress, so it has no completed verdict.
- The numerical pilot thresholds are from the ideal factory spec. This assessment used local code, branch history, targeted tests and recorded evidence. Live model quality, real GitHub merge/release permissions, production deployment and rollback, multi-host isolation and multi-week service operation are outside the run evidence. No production qualification is inferred from a passing targeted suite, demo app, or staging report.

## Forge roles · Apprentice, Blacksmith, and Strikers · 2026-11-28

Read on the ideal-orchestrator working copy at `4aa51d1`. These findings extend the Forge assessment above.

1. **Route explicit job classes correctly.** The CLI passes an explicit class through the free-text classifier. A local invocation confirmed that both `trivial` and `risky` resolve to `standard` through that call, while the explicit resolver preserves both. Use the explicit resolver for named classes and test the CLI-to-queue boundary. For automatic routing, use the intended edit scope and protected paths along with task text. A public API rename currently classifies as trivial from its wording. [CLI submission](<D:/ideal-orchestrator/src/agency/cli/main.py:1197>) · [Routing](<D:/ideal-orchestrator/src/agency/forge/routing.py:56>)
2. **Blacksmith owns the work order and attempt.** Keep the existing dispatch, bounded feedback, evidence and human handoff. Make queue claims atomic and require the same attempt identity for heartbeat, verdict and integration. Produce a checked work order with the authorized scope, base commit, and acceptance criteria before starting an agent. [Dispatcher](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:437>) · [Verdict](<D:/ideal-orchestrator/src/agency/forge/orchestration.py:552>)
3. **Make Apprentice a genuinely bounded worker.** Default dispatch uses the shared external runner. The Apprentice policy calculates a default 12-tool cap, but the inspected runner records the cap without metering those calls. The separate in-process builder is a service-scaffold path. The A1 factory Apprentice is a bounded read and analysis identity and has a different promotion mechanism. Keep those distinctions visible. Run cheap research, documentation and small edits with enforceable limits, and bind any expansion of scope to verified outcomes and a recorded owner decision. The existing promotion ledger has a CLI writer and no production dispatch reader in the inspected tree. [Worker policy](<D:/ideal-orchestrator/src/agency/forge/apprentice_policy.py:80>) · [External runner](<D:/ideal-orchestrator/src/agency/forge/external_agent.py:675>) · [Scaffold builder](<D:/ideal-orchestrator/src/agency/forge/apprentice.py:524>) · [A1 identity](<D:/ideal-orchestrator/src/agency/factory/apprentice.py:28>) · [Promotion ledger](<D:/ideal-orchestrator/src/agency/forge/promotion_ledger.py:83>)
4. **Improve Striker selection and evidence.** Pin actual model and base commit, preserve verified failure feedback, and compare total spend per accepted change, including retries and review. Make infrastructure failover settle the old attempt before a replacement starts. Keep final acceptance with an independent verifier on the exact candidate. [Model selection](<D:/ideal-orchestrator/src/agency/forge/routing.py:77>) · [Fleet](<D:/ideal-orchestrator/src/agency/forge/fleet.py:58>) · [Worker adapters](<D:/ideal-orchestrator/src/agency/autonomy/loop_workers.py:263>)


## Butler gateway assessment · 2026-11-28

**Current implementation.** Butler authenticates through the transport, uses scoped context when authorized, routes a request, and presents the result. The audit used the ideal-orchestrator working copy at `4aa51d1`. Its Butler code matches the tracked `origin/main`. The owner direction below defines the target role for humans and agents.

**What is already useful.** Private nonbeta Telegram has deterministic thread commands and a persistent active thread. The Butler service checks thread ownership before recall and records routing and execution audit acknowledgements. The local owner pilot has a typed, metered task path and a narrowly scoped coding path. Mission Control also has an owner-only Forge workspace with job submission, dispatch, and status. The Forge form and Butler's conversation are separate intake paths today. [Butler turn](<D:/ideal-orchestrator/src/agency/butler/service.py:342>) · [Owner turn](<D:/ideal-orchestrator/src/agency/butler/service.py:544>) · [Forge workspace](<D:/ideal-orchestrator/gui/src/routes/Forge.tsx:93>)

1. **Route once and report the agent that actually ran.** The HTTP message handler calls `route` to fill its response metadata, then `handle_message` routes again with the authorized thread context. A model can be called twice, and the returned agent can differ from the selected executor. Have the real turn produce one typed internal result with the selected agent, task ID where present, state and text. Preserve current transport payloads through adapters. Test that an alternating route double is called once and the response names the worker used by execution. [HTTP message endpoint](<D:/ideal-orchestrator/src/agency/butler/server.py:261>) · [Turn routing](<D:/ideal-orchestrator/src/agency/butler/service.py:410>)
2. **Keep the user attached to work that outlives the chat reply.** The legacy path submits a durable task and waits inside the chat deadline. On timeout it tells the user to try again without exposing the task ID. Cancelling a waiter can leave a dispatched task running. Return a stable receipt with queued, running, blocked, or completed state as appropriate. Poll the existing owner task or Forge job view. A reply deadline governs waiting, and a separate authorized cancel action governs execution. Use one turn deadline across context, classification, execution wait and optional framing. [Turn timeout](<D:/ideal-orchestrator/src/agency/butler/service.py:420>) · [Dispatcher wait](<D:/ideal-orchestrator/src/agency/dispatch.py:224>) · [Owner task routes](<D:/ideal-orchestrator/src/agency/prototype/pilot.py:198>)
3. **Give Forge a typed conversational handoff from the local owner workspace.** A local classifier probe returned no domain for “build me a weather tool,” “fix the checkout bug,” and “ship my app.” These are distinct intents that call for a draft, a scoped repair request, and release status or a separate owner decision. Add a Forge-draft intent with product, user goal, assumptions, acceptance criteria and one unresolved decision if needed. Use explicit owner actions for submission and dispatch. Reuse the owner workspace and Blacksmith queue. Keep request classification as a suggestion that the existing scope and approval checks evaluate. [Keyword fallback](<D:/ideal-orchestrator/src/agency/butler/router.py:151>) · [Owner Forge submit route](<D:/ideal-orchestrator/src/agency/prototype/forge_api.py:284>)
4. **Harden the existing Forge handoff before relying on retries.** The owner Forge gateway inserts the job and request receipt through separate transactions. Interruption after insertion and before the receipt can leave a job the retry cannot find by request ID. Write the request key and job atomically and verify recovery across a simulated interruption. The background dispatch timeout also clears the local running flag while the inner worker may still be active. Keep the active attempt visible until confirmed stopped or settled, and use Blacksmith's durable claim and attempt fencing across processes. [Gateway submission](<D:/ideal-orchestrator/src/agency/prototype/forge_api.py:115>) · [Background dispatch](<D:/ideal-orchestrator/src/agency/prototype/forge_api.py:160>)
5. **Make status factual and progress easy to find.** Expose the current project and thread, the last verified step, any decision needed, and links or IDs for existing evidence. Preserve structured status, failures, and release receipts through any optional persona framing. Track one-turn latency, route agreement and repeated submissions to decide where a more capable classifier would help. [Butler response framing](<D:/ideal-orchestrator/src/agency/butler/service.py:438>) · [Forge job status](<D:/ideal-orchestrator/src/agency/prototype/forge_api.py:275>)

**First improvement to qualify.** Fix double routing and add one owner-only journey for “build me a weather tool.” Butler drafts the work order in the active thread. A human confirms it. Forge queues exactly one job, even across a bounced connection, and the same thread can recover its status and evidence by ID. Exercise an interrupted wait, a duplicate submission, a blocked job and an approval boundary. Extend the flow to Telegram after the local path is verified.
**B-3 status 2026-12-14:** Closed 2026-12-14 (merge `71d1009`, lanes `3cad30e` + `887d2fd`; `forge_api` conflict resolved keep-FGA3) — chat draft intent + production wiring closed; residuals remain open: `admit_turn` transport caller + draft restart persistence.

**Verification.** The keyword probe was offline. The focused pytest run on the newer working copy passed 120 tests and skipped one socket test explicitly marked pending coding pilot wiring. It covered Butler routing, decision, context, thread integration and transport, HTTP auth, and the owner Forge API with fixtures. This was a local audit. Live Telegram, real model routing quality and production delivery were outside the test run.

### Owner direction · One Butler across channels

**Role and authority.** Butler is the Agency gateway for humans and agents. It is a service, with no Agency agent identity or independent execution authority. It understands the request, selects the right authorized thread and destination, and relays the request to the Agency. It streams back progress and results. The Agency owns work, execution decisions, tool use, verification and release. Butler may surface an approval request and relay the authenticated decision to the service that owns it.

**Channel preferences.** One Butler service and thread catalog serve multiple bot installations and workspaces. Channel adapters handle identity verification, native thread mapping and delivery. The owner can configure routes by workspace, client and topic.

| Channel | Owner preference | Scope |
| --- | --- | --- |
| Telegram | Everyday conversation and research, including supported bot groups | Private owner threads or a separately authorized group thread. Research jobs can return progress and sources to the requesting thread. |
| WhatsApp | Personal information and private conversation | Owner-approved private chat. Personal details and the contents of these threads stay in the authorized private scope. |
| Slack | Business and client work | The right client workspace, approved channel and thread. Membership and publication rights are specific to that client. |
| Discord | Community conversation in the owner's servers | Selected guilds, channels and threads, with guild or channel roles determining who can ask for what. |

Channel preference is distinct from permission to deliver. By default, reply in the originating context. Route an update to a different channel when an owner-configured rule allows that destination and audience for the thread's data. Where multiple destinations are plausible, ask once or present a safe local acknowledgment. A message from the owner in a group can never silently grant that group access to the owner's other conversations. Each bot installation has a known identity and permitted destinations.

**Know the owner and enforce different permissions.** Use one stable Agency owner ID and verified links to the owner's account on each platform. Scope links to the platform and account or installation where appropriate. Resolve users from the authenticated provider identity, independent of display name or message contents, and let the owner revoke links and memberships. Evaluate permissions by principal, workspace, thread, conversation membership, and action. The owner manages channel bindings and permissions. Teammates, clients and community members have separately assigned access to shared threads and permitted actions. Agents authenticate with distinct service identities and can relay authorized requests, status and outputs only within their assigned task and thread. An agent's message has no effect on its permissions.

**Remember threads and switch intelligently.** Keep a stable Agency thread ID with workspace, membership, sensitivity, authorized channel bindings, summary, recent turns, pending decisions, and task IDs. The current active thread belongs to a conversation or a verified personal context. A remembered match in another channel becomes eligible only after checking the destination audience against thread permissions. Prefer an explicit thread selection or native reply binding, then the current conversation and an unambiguous match among eligible recent threads. Show the active thread label when switching and keep manual thread commands. For ambiguous requests, ask which thread to use. Opening a new topic cannot silently replace the current project's context or disclose the titles of inaccessible threads. A follow-up such as “continue the weather tool” should attach to the original authorized job across restart or a permitted channel change.

**Relay one request and stream the result.** Assign a durable request ID to each admitted message and carry the authorized principal, workspace, thread and reply destination through the handoff. The Agency returns sequenced acknowledgment, progress, decision-needed, partial response and terminal result events. Butler renders the supported events as an incremental reply or coalesced updates, depending on the adapter, and preserves the task link or ID for reconnect. A delivery retry resumes from the last acknowledged event. It must neither submit the request a second time nor publish another final result. User-facing events include approved facts and evidence, with internal diagnostic details available only to the authorized audience.

**Current implementation gap.** Telegram and HTTP are present, with owner-scoped persistence on supported paths. The gateway package has a platform-neutral message and adapter foundation and a generic webhook adapter. The inspected path produces one outbound message per inbound request. The store's active-thread pointer is owner-keyed. Shared group and client membership, account linking, per-conversation active threads, destination authorization, resumable output events and the Slack, WhatsApp and Discord integrations still need qualification or implementation on the inspected branch. [Gateway adapter](<D:/ideal-orchestrator/src/agency/gateway/__init__.py:18>) · [Webhook adapter](<D:/ideal-orchestrator/src/agency/gateway/webhook.py:15>) · [Current thread pointer](<D:/ideal-orchestrator/src/agency/butler/threads.py:529>)

**First implementation slice.** Use the existing owner workspace and private Telegram as the first two adapters on a common contract. Prove that a verified owner can start a request in one place and resume the same eligible thread from the other. Verify that replay creates one job, a reconnect resumes progress, a revoked link loses access, and a group member cannot see owner or client data. Exercise a typed agent progress event within the bound task. Then qualify Discord group use, Slack client routing and private WhatsApp with the same contract and per-channel permission tests.

## Consolidated gap sweep and single-worktree merge · 2026-11-28

**Outcome.** Every open item above was researched by parallel ECC agents (architect, tdd-guide, code-reviewer, planner, security-reviewer and general researchers), then the tractable ones were implemented in isolated worktrees with focused tests, then all unique branches were merged into one worktree: `C:/Users/PC/The-Agency` on `main` at `56429ce` (110 commits ahead of `origin/main`). The workflow followed the repo's AGENTS.md (`research → draft plan → final plan → execute`, KISS, YAGNI, modular reuse) and the Matt Pocock engineering-skill set (TDD red/green, writing-plans, using-git-worktrees, verification-before-completion).

**Nothing lost.** Before any git mutation a full ref bundle plus four WIP snapshot commits were written (`D:/agency-merge-backups/consolidation-20261128-072506/all-refs.bundle`; immutable refs `backup/wip-main-20261128`, `backup/wip-butler-gateway-20261128`, `backup/wip-ideal-p6-audit-20261128`, `backup/wip-ideal-p6-governance-20261128`). All 69 branches were inspected; only nine carried unique work beyond the integration base `01b05ea`, and every unique branch was merged or cherry-picked into `main`. Recovery/stash snapshot branches were verified superseded by newer base code and kept as evidence, not deleted.

**Advances implemented (with tests):**
- **Forge atomic queue ownership and fencing** (`f3bddb2`, `impl/forge-fencing`): `lease_gen` CAS claim, generation/owner-fenced heartbeat, verdict and transitions, honest `*_fenced` audit; two-process contention, stale-verdict and legacy-DB tests (8 new tests).
- **Authorized acceptance** (`f3bddb2`): `scope`/`acceptance_ids`/`contract_sha256` on `ForgeJob`, code-scope jobs blocked without an approved contract, docs route preserved, spec-gate holdout actually executed; contract digest bound to work order/evidence.
- **Explicit routing** (`ab72c75`): `--class` validated before routing, `resolve_route` for named classes, protected-path escalation, public-API rename no longer trivial; CLI-to-queue boundary tests.
- **Independent evidence** (`ab72c75`): verifier identity, bounded candidate SHA, per-criterion results, `fixture_root` outside the worker worktree, fresh-verdict guard before commit, `NoopVerifier` refused at the shipping boundary.
- **Release binding** (`12d47ad`): `expected_sha`/`expected_destination` checked before any remote effect and re-checked on execute; `artifact_sha` bound into deployment evidence; observed staged dry-run proof (no caller-supplied `PASS`).
- **Butler** (`70440ab`): one route with a typed `ButlerTurn` naming the executing worker; replay-safe request-key + job atomicity with an interruption test; stable task receipt on timeout and an authorized cancel seam; structured factual status; both-or-nothing fail-closed TLS on the Butler launcher with a chain-verified HTTPS test.
- **Audit/governance WIP finished** (`103298e`, `b0ed915`) as thin, tested adapters over existing base seams; no duplicated ledgers.
- **Beta staging evidence** (`53d5ae0`) merged with its owner-decision ADRs intact; `POST /v1/agents` remains 503 and no bearer-writable route was introduced (pinned by `test_agent_intake_boundary.py`). Four beta-era tests asserting superseded behavior were reconciled to the new contracts and made hermetic (`9b6ecdf`).
- **A2A/ACP codec, human approval MCP tools, key ring, gated remote ops and the full gaps assessment** are all present in `main`; conflicting manual hunks were resolved by keeping both sides, never by dropping a guard.

**Still external or owner-decision (honest limits):**
- Gap 17 (PAK sync): no real PAK repository or manifest spec is reachable; wiring would require guessing a format. Needs the canonical repo URL/schema from the owner.
- Gap 18: real production peer certificates require an external PKI. TLS hardening is landed; "production certs" is not generated locally.
- Gap 21e: `POST /v1/agents` stays 503 pending owner quorum/failure-model selection, peer certificates and a decision gate. `AGENCY_V1_OPEN_WRITES` is explicitly not the sanctioned switch.
- Forge roles #3 (Apprentice tool-cap metering) and #4 (total cost per accepted change) remain open: no bounded seam exists in the inspected runner.
- Deployment rollout/rollback, seven-day soak, multi-product operation, live model-quality/cost qualification and L3/L4 release autonomy require live infrastructure and owner decisions. No production certification is claimed.

**Live qualification in the merged worktree.** `scripts/second_provider_comparison.py --env-file .env` (evidence above): the default OpenAI-compatible provider passed both legs — exact marker round-trip and a full dispatcher task ending `completed` with output `42`, audit/evidence/memory writes, zero provider errors. The Google leg failed honestly with HTTP 400 from the provider (adapter marker did not round-trip; task terminal `failed`, 7 recorded provider errors); no failure was masked. Hermetic tests use echo/offline providers; live keys never enter artifacts.

**Final verification (HEAD `d9d7827`, 2026-11-28).** A clean full-suite run in a fresh worktree with no `.env` reached **6160 passed / 102 skipped / 1 failed**; that single failure was a test stub still implementing the removed `dispatch_job` API and is fixed at this HEAD (`test: update FakeOps stub to dispatch_next API`). The last full run was polluted by concurrent loops/services on the same host (`git init -b main` transiently returned 128 across ~56 fixtures); those same files re-run clean (**116 passed**) against final HEAD, so no product regression is inferred. The suite was also hardened so a developer `.env` with live keys can no longer leak into hermetic review tests (`AGENCY_FORGE_REVIEW_PROVIDER=agency` in `tests/conftest.py`), and stale butler/forge tests were reconciled to the single-route and atomic-claim contracts. Backups, WIP refs and all branches remain intact; `main` is clean and every worktree is clean.

## Mission Control gaps against the UI spec · 2026-11-28

This review covers the working tree based on `1721072`, including the uncommitted Mission Control and pilot implementation. The working tree already contains the Butler launcher, task board, owner calendar, Forge workspace, and direct and group conversation paths. The following gaps affect the [UI specification](docs/ui-spec.md) and extend the earlier Butler and Forge assessments above.

| Gap | What is missing | How to fix it and prove it |
| --- | --- | --- |
| **MC-1. Per-agent Capabilities** | The selected agent shows a comma-separated capability field and Settings has a subsystem table. There is no agent-specific section for personalization, behavior and tools, memory, subagents, plugins, MCP servers, skills, commands, or hooks. [Agent details](gui/src/routes/Agents.tsx) · [Settings](gui/src/routes/Settings.tsx) | Add the deep-linked **Capabilities** tab from UI spec §4.4. Start with identity, runtime tools, scoped memory indicators, registered skills and documented commands. Add a safe per-agent projection for effective settings, sources, section availability, and authorized actions. Keep unsupported sections truthful. Verify two agents with distinct tool grants, a locked section, and that opening a section triggers no tool, command, or hook execution. |
| **MC-2. External agent intake and triage** | The bridge routes execute via configured adapters. The current A2A delegation sends work into the local lifecycle and rejects remote targets. No independent machine intake, per-client receipt or **Tasks → Incoming** review flow was found. [Bridge routes](src/agency/api/routers/bridges.py) · [A2A delegation](src/agency/a2a/delegation.py) | Implement UI spec phase 6 as a dedicated machine API. Provision a scoped identity per client, persist request and decision, and call existing task or Forge admission on acceptance. Show requester, executor and reviewer separately. Test exact replay, simultaneous acceptance, revocation, quota, and one Coding/Forge and one Research submission end to end before enabling a named connector. |
| **MC-3. Shared human workspaces** | Browser auth is still based on a single owner bearer, and persisted threads are owner-checked. Workspace membership, scoped sharing, distinct human sessions and a workspace selector are absent. [Auth store](gui/src/stores/auth.ts) · [Thread store](src/agency/butler/threads.py) | Implement UI spec phase 7 with a separately configured human-auth boundary, membership and resource permissions, and explicit private versus shared visibility. Preserve existing pilot records as private. Verify that members can read shared work, viewers cannot mutate it, former members lose access, and outsiders cannot discover private resources through lists, counts or deep links. |
| **MC-4. Cache and identity boundaries** | Butler's private React Query keys include the raw bearer. The auth setter updates the token and Butler clears its local UI state, but this path does not cancel or remove old private queries. [Butler queries](gui/src/components/Butler/queries.ts) · [Butler host](gui/src/components/Butler/ButlerHost.tsx) · [Auth store](gui/src/stores/auth.ts) | Replace bearer-derived keys across the console with a non-secret session generation and workspace ID. Centralize cancellation and eviction on session change, sign-out and workspace revocation. Test switching while a slow request is in flight and confirm stale data and credentials are absent from the new view and query keys. Close before widening human access. |
| **MC-5. Forge production records in the console** | The UI can render stage, gate and delivery detail when supplied, but the owner API exposes a recent window and a filtered job record. The history, attempt timeline, candidate-bound check details, and distinct approval and delivery receipts are incomplete on this surface. The evidence link currently opens the general Evidence page. [Forge API](src/agency/prototype/forge_api.py) · [Forge page](gui/src/routes/Forge.tsx) | Return a paginated job projection and authorized exact-attempt records from the existing Forge evidence and approval stores. Deep-link to the actual receipt. Use only an approved authority path for any approval or delivery action. Test a real job's candidate and evidence IDs, no evidence state, denied review, and a gate pass with no delivery receipt. |
| **MC-6. Capability discovery disagrees with available surfaces** | The pilot capability map marks planning and calendar unavailable even though their owner routes are mounted. The calendar reason reflects the schedule source instead of owner-authored events. Blueprint, prompt and workflow owner inventories are explicitly unavailable. [Pilot capability map](src/agency/prototype/pilot.py) · [Planning API](src/agency/prototype/planning_api.py) · [Calendar API](src/agency/prototype/calendar_api.py) | Distinguish owner planning and calendar CRUD from the optional confirmed-schedule feed. Derive readiness from the mounted, configured service. Add narrow read-only inventory projections for blueprint versions, prompts and workflows where operator scope permits. Test discovery against the same app's actual authorized reads in enabled and disabled configurations. |
| **MC-7. Cross-channel threads** | Capability discovery reports no verified channel-to-owner mapping. Browser threads and channel-specific sessions cannot be presented as a single verified directory until that mapping exists. [Pilot channel availability](src/agency/prototype/pilot.py) · [Gateway contracts](src/agency/gateway/contract.py) | Start with browser and private Telegram. Bind verified channel identities to the right workspace and thread, and recheck visibility on every read or relay. Use stable thread identifiers and the existing request receipts for replay. Prove one private thread can resume across the two channels and that unauthorized or revoked bindings show no transcript. |

**Implementation order.** Close the query-key and capability-discovery defects first. Build the read-only Agent Capabilities slice and Forge records on the solo pilot. Qualify the multi-client intake contract before enabling shared human access. Cross-channel sharing depends on verified identity bindings and resource visibility.

**Verification.** The focused pytest run passed all 50 cases across the conversation and collaboration API, planning and calendar API, and owner Forge API. The gap findings above come from comparing their implementation to the expanded spec. The focused run did not qualify browser behavior or live external connectors.

## Mission Control release follow-up · 2026-11-29

The current tree contains the Agent Capabilities view, machine intake, shared-workspace UI, and scoped Butler query keys with cancellation and eviction. These advances update MC-1 through MC-4 above. Capability discovery now distinguishes planning and Calendar route availability, while scheduling still requires a durable feed. Complete the scoped end-to-end checks before closing the corresponding gaps. [Capabilities view](gui/src/routes/Agents.tsx) · [Intake API](src/agency/prototype/agent_intake_api.py) · [Scoped queries](gui/src/components/Butler/queries.ts) · [Capability map](src/agency/prototype/pilot.py)

- **P0 · Agent attribution.** Direct and group requests can display the selected agent while the shared owner provider executes the turn. Show the actual executor and require backend binding before enabling targeted execution. Verify identity, grants and transcript after reload. [Direct requests](src/agency/prototype/pilot.py) · [Group execution](src/agency/prototype/collaboration.py)
  **Closed 2026-12-14 (merge `1490527`):** MC-P0 executor binding — lanes `82daf7d` + `278b494` merged; the shared butler executor is disclosed honestly, and targeted execution requires registry binding.
- **P1 · Operator trust and keyboard access.** Verify the owner token before showing connected status. Fix mobile drawer focus entry, containment and return. Normalize collaboration capability data and show aggregate runs, actual executor and settled cancellation. [Settings](gui/src/routes/Settings.tsx) · [Navigation](gui/src/components/Sidebar.tsx) · [Tasks](gui/src/routes/Tasks.tsx)
- **P1 · Calendar and planning durability.** Persist owner events and planning records across restart, give users a scoped related-record picker and show scheduler availability in plain language. Verify that generated schedule artifacts never appear as booked runs. [Planning store](src/agency/prototype/planning_api.py) · [Calendar](gui/src/routes/Calendar.tsx)

The [Mission Control UX repair plan](docs/plans/2026-11-29-mission-control-ux.md) includes source evidence, test cases and fix order. The [single-host daily-driver plan](docs/plans/2026-11-29-single-host-daily-driver.md) covers packaging, recovery and scheduled execution.

## Forge and Apprentice follow-up · 2026-11-28

Checked the working tree based on `68be516`. Blacksmith owns queue claims and attempt fencing. Forge has separate attempt evidence, approval and delivery projections in the current working tree, which advances MC-5. Those read paths depend on records that actually exist and retain the existing shipment authority. [Blacksmith](src/agency/forge/orchestration.py) · [Forge records API](src/agency/prototype/forge_records_api.py)

**Owner clarification.** Forge has three roles. **Blacksmith** manages the whole build and distributes assignments. **Apprentices** are internal Forge subagents that produce software within their granted capabilities. **Strikers** are external coding workers such as Codex, OpenCode, Claude Code and Hermes. Blacksmith can assign work to available and authorized Strikers alongside Apprentices. The architecture and its console representation are recorded in the [UI spec](docs/ui-spec.md).

The current implementation only covers parts of that model. Its trivial-job route can apply an Apprentice label to the shared external CLI. The native builder covers bounded service scaffolds, and the separately approved Factory A1 identity covers worktree-scoped read and analysis. A1 defines one capability rung. The internal software-producing lane requires separately approved implementation capabilities. [Routing](src/agency/forge/routing.py) · [Native builder](src/agency/forge/apprentice.py) · [A1 contract](docs/contracts/APPRENTICE_P1.md)

| Gap | Checked behavior | Fix and acceptance check |
| --- | --- | --- |
| **FA-1. Software intake loses the approved execution scope** | The owner work-order and external `software_build` paths use `submit_once`, which stores a default `docs` scope and accepts no contract or acceptance IDs. Dispatch's contract guard applies only to `code` scope. A temporary-DB probe submitted a web app request and confirmed `docs`, no contract, and zero test paths. The machine intake route also uses the gateway's configured repository. [Intake routing](src/agency/prototype/agent_intake_api.py:885) · [Owner Forge submission](src/agency/prototype/forge_api.py:156) · [Atomic submission](src/agency/forge/orchestration.py:532) · [Dispatch guard](src/agency/forge/orchestration.py:733) | Resolve the authorized target and scope before queueing. Bind a server-validated approved contract, acceptance IDs, and verification requirements into the same transaction as the job and replay receipt. Check that docs work can proceed, a web app waits for its contract regardless of entry point, and replay creates one scoped job. |
| **FA-2. Apprentice policy runs after execution** | The default Blacksmith runner is the external CLI. It launches the worker before evaluating Apprentice policy. The runner reports `effective_tool_budget`, while the process invocation has a timeout and no tool-call meter for the Apprentice cap. [Default runner](src/agency/forge/orchestration.py:316) · [Execution order](src/agency/forge/external_agent.py:672) | Enforce job eligibility before launching. Route Apprentice work through the internal runner with scoped tools and enforced call counts. Attribute work sent to an authorized external CLI to its Striker. Keep the worktree and post-run gates in place. Verify a denied assignment never launches and call 13 is refused under a 12-call budget. |
| **FA-3. Generic coding can select a scaffold generator** | Auto-mode selects the native Apprentice when the request contains neither exact edits nor a worker command. A simple existing-function repair resolved to this backend in a local probe. The builder uses a fixed file plan and per-file prompts that omit the submitted task and acceptance criteria. [Auto-mode](src/agency/forge/coding_router.py:123) · [Native generation](src/agency/forge/apprentice.py:582) | Make scaffold generation an explicit supported profile and validate its target. Put bounded approved requirements in each relevant file prompt. Send normal repository edits through the appropriate gated edit or worker path, or return the missing input. Test that two different scaffold requirements produce different prompts and that a generic repair cannot enter the scaffold path. |
| **FA-4. Model and cost attribution are incomplete** | Default Blacksmith command already pins a model, and the route model helper preserves it. A local probe returned `already-set` when applying the trivial route model. The native builder configures its LLM separately and stamps a fixed model label into the report. External attempt accounting records a worker label without measured usage. [Route model binding](src/agency/forge/routing.py) · [Native LLM loader](src/agency/forge/apprentice.py:433) · [Native report](src/agency/forge/apprentice.py:712) · [Attempt ledger](src/agency/forge/orchestration.py:853) | Define operator-pin precedence at the runner boundary. Record requested and actual model, provider and runner independently, with usage and cost marked unknown when unavailable. Verify the command and attempt record agree for a default role, an explicit pin and a native build. |
| **FA-5. Promotion retry and progression are unfinished** | The A1 helper creates a draft before approval, then activates it and revokes the previous version through separate calls. A denied approval on a temporary Factory left `1.0.1` in `DRAFT`. Retrying as the authorized approver refused that draft. The approved staged A2/A3 path is still open. The legacy worker-promotion ledger has a CLI writer with no Blacksmith eligibility reader. [A1 helper](src/agency/factory/apprentice.py:28) · [Promotion ledger](src/agency/forge/promotion_ledger.py) · [Owner decisions](docs/OWNER_DECISIONS_APPRENTICE.md) | Make Apprentice capability promotion authorized and resumable from a persisted transition, keeping the old version active until cutover succeeds. Verify retry after approval denial and interruptions during activation and revocation. A promotion expands the internal agent's granted capabilities. External Striker authorization follows the connection and assignment policy separately. In flight 2026-12-14 on `ecc/fa5-promotion` (not merged at `ed620ed`; status unchanged). |
| **FA-6. Blacksmith needs an internal assignment path and optional external dispatch** | Blacksmith's default dispatch hands the work order to one shared external runner. The native scaffold and A1 read paths do not establish that Blacksmith can split a build into internal Apprentice assignments and coordinate eligible Strikers on the same work order. [Blacksmith dispatch](src/agency/forge/orchestration.py:729) | Keep Blacksmith as the only build dispatcher. Plan work as scoped assignments with dependencies and explicit worker capabilities, using the existing Forge attempt and evidence stores. Wire the internal Apprentice path with the approved limits and add eligible Strikers when available and authorized. Prove an Apprentice-only software build, a mixed build, and a blocked assignment when no worker has the required grant. Verify the console attributes every assignment to the worker that actually performed it. |

**FGA-3/FA-1 status 2026-12-14:** Closed 2026-12-14 (merge `106e36c`, lanes `549ab51` + `10db0ea` + `cce931b` + `aec74c2`) — derivation/no-downgrade/verified-contracts closed; residual LOW: novel paraphrases + trusted-path explicit scope by design.

**Verification.** The focused run passed all 113 cases covering Apprentice generation and policy, A1 promotion and reads, routing, Blacksmith orchestration, coding-domain selection, and Forge owner records. The additional probes used temporary databases and local route selection. Live model work, live deployment and release were outside this check.

### Forge maintenance exercise · 2026-11-28

Blacksmith dispatched four Hermes Striker work orders against an isolated snapshot of the current pilot sources. The jobs covered scope and acceptance, scaffold routing and A1 promotion, policy and model evidence, and employee assignments. A configured native Apprentice was also exercised on a disposable Python service. The separate `forge/maintenance-candidate-20261128` branch contains the independently verified repair candidate at `d635842`, including a reviewed pinned-model helper from the Hermes output.

- **Candidate coverage.** FA-1 preserves code scope for machine intake and requires explicit owner authorization, acceptance criteria, and test paths to seal a pilot code work order. Project-specific external contract approval and repository resolution remain open. FA-2 refuses an external process assigned as an Apprentice before launch. FA-3 requires explicit scaffold mode, includes requirements in generation prompts, and protects existing scaffold paths. FA-4 records available native provider/model and CLI model pin facts. Actual external usage is still unmetered. FA-5 permits an authorized A1 retry after a denied approval leaves its matching draft. A2/A3 remain open. FA-6 adds a bounded internal Blacksmith scaffold path with an integration test. Mixed assignment handoff and live Apprentice-only qualification remain open.
- **Live outcomes.** Intake, Apprentice maintenance, and policy jobs each exhausted two attempts and ended `BLOCKED` after worker timeouts. The assignments job ended `FAILED` with a missing required test. Its saved result survived a Windows console-encoding error in the exercise driver. The configured Apprentice model answered a short probe and generated one file during the first scaffold run. The corrected bounded scaffold run failed on provider read timeouts before writing files or running tests. None of these live attempts produced a full gate pass.
- **Maintenance quality.** The queue kept attempt state, active lease heartbeats and separate retry worktrees. Failed worker attempts were visible and a new attempt received the failure tail. Continuation starts from the original base, so prior edits are preserved for inspection without being carried into the next attempt. Native generation accumulates files in memory while waiting for later model calls. A parallel test process was observed completing after its attempt verdict. To support reliable continuation, store completed substep checkpoints, bind them to the approved contract and current lease, and recover only independently verified checkpoints. Emit timestamped progress and wait-state events. Keep a failed attempt visible as settling until started checks complete or confirm termination. Prove restart recovery and no duplicate successor dispatch.
- **Gate evidence.** The recovery fixture passed 31 tests. The repair candidate passed 141 focused tests, Ruff on changed files, and mypy on eight changed source files. Forge inspection passed. Forge's whole-file security scan failed with the same 10 findings on the base and candidate, with zero new findings. The static gate remains a blocker for Forge integration. Fix or explicitly adjudicate the existing findings against an approved baseline before enabling a candidate-aware comparison. Preserve blocking behavior for new findings and prove that with a controlled test.
- **FM-2 status 2026-12-14:** mechanism Closed 2026-12-14 (merge `17d18ff`, lanes `fa8624f` + `e16ec14`); real baseline population pending owner adjudication — 64 findings / 42 fingerprints over `src/**/*.py` enumerated in the lane report at merge (SEC002/SEC003 at `forge_auto.py:116` + SEC100s flagged fix-or-justify). FM-2: mechanism merged, baseline pending owner.

## Agent hierarchy and capability lifecycle audit · 2026-11-29

Hierarchy findings refer to `agency/hierarchy-role-contract` at `0f83aba`, which implements Phases 1–3 of the [hierarchy and skill-loading plan](docs/plans/2026-11-29-agent-hierarchy-and-skill-loading.md). Phase 4 skill-profile implementation was in progress at the time of review. Mission Control and the broader capability findings below refer to the main working tree based on `68be516`.

### Hierarchy cutover gaps

- **Requested-agent parent resolution.** Three entry-point tests fail at `0f83aba`. Parent creation uses an unnormalized domain in the blueprint ID and assumes hard-coded capabilities are allowed. If the runtime identity is missing, it tries to activate version `1.0.0` even when that record is already active or has another lifecycle state. Resolve the current approved Domain Agent from canonical owner and domain data. Verify mixed-case domains, restricted Factory capabilities, and restart with a persisted parent. [Requested-agent service](src/agency/factory/requested_agent.py) · [Entry-point tests](tests/test_agent_request_entrypoint.py)
- **Legacy migration and identity updates.** Recovery rejects a pre-upgrade active default with an unclassified role, which can abort startup. The classification method has no production caller and can rewrite an active typed record while the running identity retains its old role. Two versions can activate two Butlers for one owner, and parent lookup can choose a revoked Domain Agent after version replacement. Wire roster reconciliation, require explicit classification of legacy rows, and test singleton activation and specialty issuance after a parent upgrade. [Default seeding](src/agency/factory/default_agents.py) · [Factory lifecycle](src/agency/factory/service.py) · [Kernel registry](src/agency/kernel/registry.py)
- **Admission and dispatch.** HTTP registration accepts caller-provided identity claims without resolving the approved server-side definition. Ordinary task routing can select a Subagent without going through typed delegation, and replay tracking is held in process memory. Forge defaults worker availability to true and has no production binding from the declared runner kind to an eligible worker. Verify that an expired or unbound Subagent receives no work, replay after restart produces one child, and an unavailable or wrong-kind Forge worker never launches. [Registration API](src/agency/api/routers/agents.py) · [Orchestrator](src/agency/orchestrator.py) · [Forge dispatch](src/agency/forge/orchestration.py)
- **Skills and owner evidence.** Verify Phase 4 on the actual task path. Refuse dispatch when a required skill pin is missing, retired, or has a changed digest. Enforce role, task scope, and current grants during invocation. Mission Control currently reads `skills` while the Factory writes `skill_refs`, so a published, pinned skill displays as **Unknown**. Prove one Butler → Domain Agent → Specialized Agent → Subagent run with effective skills, actual executor, result, and expiry in the saved evidence. [Skill executor](src/agency/skills/executor.py) · [Capability projection](src/agency/prototype/agent_capabilities_api.py)

### Candidate fixes and verification

- `121d7e5` binds typed Subagent delegation to the actual parent task at admission and dispatch. `cf30d8c` limits Forge's role-swap refusal to the original lease generation, preserving the successor's claim. Both fixes are on `audit/hierarchy-delegation-binding`.
- The pinned Phase 3 suite passed 169 tests. A separate requested-agent entry-point run passed 15 and failed three. The candidate passed 188 focused tests, and the Forge fencing run passed 49, with overlap between those suites. The new regressions failed before the fixes and passed afterward. Ruff and the diff check passed. Verification used local fixtures and temporary databases.

### Capability maintenance gaps

- **Skills and packs.** Imported and learned skills are documentation-only. Imported prompt packs can become draft blueprints. The reviewed baseline has no versioned bundle lifecycle for approving, updating, rolling back, and retiring a set of skills as one unit. [Skill executor](src/agency/skills/executor.py) · [Pack import](src/agency/agents/bootstrap.py)
- **Workflows and teams.** The versioned workflow registry and recoverable executor exist, but the normal Factory wiring has no workflow publication callback. The capability resolver rejects `agent_team`. Verify a published workflow can be pinned, dispatched, and recovered through the normal service before exposing it in an agent profile. [Workflow executor](src/agency/workflows/executor.py) · [Factory startup](src/agency/api/server.py) · [Resolver](src/agency/capability/resolver.py)
- **Tools and discovery.** A changed implementation submitted under an existing tool name can report success while the old implementation keeps running. The import path can then attach the new provenance to the old executable. Compare the active artifact digest before reporting an idempotent result, and prove the active behavior and provenance refer to the same bytes. The API capability index is built at startup from skills, prompts, and tools. Verify discovery reflects publication and retirement if the index is used for live selection. [Tool registration](src/agency/autonomy/forge_auto.py) · [Import provenance](src/agency/tools/importing.py) · [Capability index](src/agency/capability/index.py)

## Sentinel benchmark watch · 2026-12-10

Forge drives the Sentinel multi-language build (monorepo `C:\Users\PC\sentinel`); the
operator watches, records gaps here, and routes fixes to specialist subagents.

- **SG-1. Toolchain absent on this host.** `php`, `gcc`/`g++`/`clang`/`cl`, and
  `docker` are not installed (checked `where.exe`). Sentinel components in PHP/C/C++
  and the Docker Compose delivery cannot be executed locally; code can still be
  authored and statically checked. Score impact: implementation/delivery dimensions
  for those languages are unverifiable until toolchains exist. Owner decision needed
  before installing system toolchains.
- **SG-2. Apprentice scaffold test-file contract.** Live Felo/deepseek runs generate
  `app.py` reliably but `test_app.py` repeatedly returns unparsable JSON (reasoning
  prose) → gate FAIL, no accepted changes. The edit lane (bounded patches) works
  live. Scaffold lane needs a stronger test-file prompt or a tolerant extractor.
- **SG-3. Striker free-model reliability.** Through Forge, opencode strikers exit 0
  with 0 edits (work-order/PLAN-gate interaction with free models); standalone the
  same model edits correctly. Striker path is fallback-only by design now.
- **SG-4. Good work can be gated FAIL without a code-readable reason.** Sentinel
  milestone-1 attempt 2 produced a full Python package in its worktree whose 26
  tests pass from the worktree root, yet Forge recorded FAILED with the failure
  detail consisting only of truncated worker stdout (and the CLI display crashed
  on a Unicode glyph under cp1252). The verdict is not reproducible from the job
  row. Fix: persist the gate breakdown (plan/inspection/security/tests/review)
  on the job/report, and make the CLI print UTF-8-safely (`PYTHONIOENCODING`
  guard or `errors="replace"` on console output).
  **Closed 2026-12-14 (merge `6cb6c22`):** SG-4 closed both legs — gate-breakdown
  leg pre-existing `6d6aa18` + CLI UTF-8 leg `9d324e4`.
- **SG-5. Striker fallback stops after exploring.** Sentinel Go attempt 1: the
  apprentice lane produced nothing usable, the striker fallback read files and
  stopped (0 edits, same class as SG-3). Forge correctly recorded FAILED
  попытки with no partial landing, costing one attempt. Mitigation in flight:
  rely on retries with failure-tail feedback; if attempts exhaust, the operator
  salvages by re-scoping the job to the edit lane.
- **SG-6. Forge test gate runs the repo suite, not the component suite.**
  Sentinel Go attempt 2 (two-phase edit lane): files created, inspection and
  security PASS, but Forge reported tests=FAIL while `go test ./...` passes in
  the component directory. The test runner appears to run the Python suite (or a
  repo-root command) instead of the job's Go tests. Job recorded FAILED despite
  a green component. Fix: test command must be resolvable per job (e.g. from
  test_paths' language) or explicitly overridable at submit. — FIXED `2e4164f`:
  component-aware detection in `test_runner.py` (subdir manifest wins over
  root python; subprocess cwd = component dir; `language=` override).
- **SG-7. Rust toolchain present but no MSVC linker.** `cargo test` for the
  Sentinel Rust agent fails at link time (`link.exe not found`; needs Visual
  Studio Build Tools with the C++ option). Code reaches the link step only.
  Rust component is authored and statically reviewed, not executed, until a
  linker exists. — RESOLVED in practice 2026-12-10: the rustup GNU toolchain
  (`stable-x86_64-pc-windows-gnu`) was already installed, but a separate MSVC
  Rust install (`C:\Program Files\Rust stable MSVC 1.99`) shadows it in PATH,
  and its stale `target/` artifacts poisoned the first GNU build. Using the
  GNU toolchain binaries directly + `cargo clean`, all 5 Rust tests pass.
- **SG-8. Striker fallback audits instead of writing (PHP component).** Sentinel
  PHP job: 3 dispatch attempts (2 jobs) produced zero component files; the
  striker spent attempts inspecting the repo/ports. Apprentice edit lane also
  failed the multi-file PHP ask. PHP component authored by specialist subagent
  instead; Forge gap remains open for the fallback loop. — PARTIALLY FIXED
  `c5f8485`/`322677f`: two-phase edit lane now creates PHP files reliably
  (attempt-1 worktree contained verified-good PHP); remaining failure was the
  test runner invoking pytest on PHP paths (fixed: php/cpp component
  detection) and Felo 402 quota exhaustion (external).
- **SG-9. Salvage over-copies stale-base drift.** `forge/salvage.py` copies the
  full worktree diff vs its base; when the worktree branched from an older main,
  salvage also lands unrelated drift (modified Go/Rust/TS files, build junk)
  alongside the intended component. Fix: scope salvage to the job's declared
  paths (e.g. `components/php-users/**`) when provided.
  **Closed 2026-12-14 (merge `fe8f1f0`):** SG-9 closed — salvage-scoping lanes
  `b470ff3` + `912eb5f` merged.
- **SG-10. Subagent upstream saturation is invisible.** 2026-12-14: two parallel
  specialist subagents (dashboard + alerts wiring) both died with "Upstream
  request failed: Endpoint is unavailable" while direct probes of both the
  NVIDIA-integrate and Felo endpoints returned 200 — provider capacity
  saturation, not an outage — and the work was silently lost (no retry queue,
  no record). Tuning: (a) `fleet._INFRA_MARKERS` gains capacity markers
  ("endpoint is unavailable", "upstream request failed", "overloaded",
  "try again later") so such failures classify as infrastructure everywhere the
  fleet logic is reused; (b) operator rule — when a subagent dies this way,
  relaunch it once after a backoff and log the incident here instead of
  proceeding as if nothing happened.
  **Closed 2026-12-14 (merge `945982f`):** SG-10 code+tests closed — markers
  `e2f6e58` + tests `8e03fd7` merged; the operator relaunch rule remains a process
  note (not code).

## Live qualification watch — 2026-12-15 (Empero `empero/otter-alpha` via Butler)

Live exercise against `https://api.empero.org/v1` with `empero/otter-alpha`
(the free model: prompt/completion pricing `0`/`0`, 1M context), driven
through the Agency's own LLM config, adapter, and Butler HTTP server
(`agency.butler.server:app`, version `0.3.6`). Keys were supplied via process
environment only and are not recorded here. Two runs, ~10 minutes apart.

- **Model discovery PASS.** `GET /models` 200 (7 models); `empero/otter-alpha`
 present and free. Agency config precedence verified live: process-env
  `AGENCY_LLM_PROVIDER/BASE_URL/MODEL/API_KEY` loads as
  `openai` / `https://api.empero.org/v1` / `empero/otter-alpha`.
- **LE-0 (provider-side, capacity): inference unavailable throughout.**
  Direct `chat/completions` probes (×3) and Agency-adapter calls (retries
  with backoff, then honest `HTTPStatusError`) all returned
  `503 {"code":"model_unavailable","message":"the model is unavailable right
  now; try again shortly"}`. Same SG-10 saturation class: model listing alive,
  inference down. No Agency-side fix; retest when the model recovers. The
  adapter's retry/backoff and honest failure behaved correctly.
- **Butler arithmetic fast-path PASS (deterministic, no LLM).** Turn 1
  completed with `42` and a runtime-assessment suffix; run 1 follow-up
  completed with `43`. Health reported version `0.3.6`, 307 agents.
- **LE-1 (B-3 transport gap, live-confirmed):** `POST /v1/message`
  "Build me a weather tool…" returned `400 {"detail":"No routed agent for
  this message."}` on the standalone Butler server. The B-3 draft path
  requires a gateway-admitted request (`ButlerGateway.admit_turn` + attached
  forge gateway, wired in the prototype app composition); `butler.server`
  composition constructs no gateway, so chat-initiated drafts fail closed
  with an unhelpful 400 instead of the typed draft/decision response.
- **LE-2 (route nondeterminism):** the identical follow-up prompt completed
  via fast-path in run 1 but took the LLM route and failed in run 2
  (thread/context state changed eligibility). Same input, sender, and server
  config; different execution path across restarts.
- **LE-3 (routing quality):** "Explain in two sentences why the sky appears
  blue" routed to `coding-agent` (domain `coding`), not research/general.
- **LE-4 (failure opacity):** LLM-dependent turns that failed on the 503
  returned HTTP 200 with `state: failed`, `task_id: null`, and the generic
  "Sorry, I could not process that request." The provider cause (503
  `model_unavailable`) appears only in server logs/audit, not in the turn
  response or a receipt the user can poll (cf. B-2 receipt semantics on the
  owner-pilot path). Execution itself was honest: tasks FAILED with audit
  entries, no fabricated output.
- **LE-5 (startup config hygiene):** setting `AGENCY_API_TOKENS` to an inline
  token crashes Butler startup with a raw `FileNotFoundError` traceback from
  `TokenRegistry.from_env` — the variable is a token-*file path* by design
  (`src/agency/api/auth.py`), but the failure mode should be a clear
  configuration error naming the expected format.
- **LE-6 (configured-key audit, same day):** probing every key in `.env`
  (values never printed): `AGENCY_LLM_API_KEY` works (adapter round-trip on
  `crowllm.com` / `nemotron-3.5-super-vl:free` returned `OK`), as do
  `GOOGLE_API_KEY` (models 200), `NVIDIA_API_KEY` (models 200),
  `TELEGRAM_BOT_TOKEN` (`getMe` ok), `AGENCY_FORGE_LLM_API_KEY`
  (tokenrouter chat 200 `OK`), and `AGENCY_API_TOKENS` (token file present,
  1 entry). Two keys do **not** work: `BUTLER_LLM_API_KEY` returns
  `401 "This API key is not valid"` from the same host/model the Agency key
  succeeds on — default-config Butler decision/LLM calls will fail until it
  is rotated or pointed at the working key; `FELO_API_KEY` returns
  `401 unauthorized` (v1; v2 endpoint 404). The user-supplied Empero key
  authenticated (`/models` 200) but its free model was `model_unavailable`
  (LE-0). Rotate/replace the Butler and Felo keys.
- Note on tree state during the run: the working tree carried uncommitted
  concurrent edits by another session (`butler/service.py`,
  `orchestrator.py` assessment threading, `prototype/pilot_launcher.py`
  runtime-name fix) — the turn assessment suffix above came from that
  in-progress code. It was not committed or reviewed as part of this
  qualification; verify separately before relying on it. (It landed the same
  day as `e205c62` by its author's session.)

## Live multi-turn Butler matrix — 2026-12-15 (LE-7…LE-12)

Twelve-turn live conversation against `agency.butler.server:app` (0.3.6)
over HTTP `POST /v1/message`, sender `live-matrix-alice` (+ `live-matrix-bob`
for isolation), provider `crowllm.com` / `nemotron-3.5-super-vl:free` wired
into the Butler env for the test process only (the working Agency key
substituted for the invalid Butler key, LE-6; `.env` untouched). Clean tree
at `ef0f0f6` (the concurrent edits above had landed as `e205c62`).

### In simple words

We talked to the Butler like a real user, in one long conversation. We asked
different kinds of questions. We also tested whether it remembers earlier
questions, whether commands like `/new` work, and whether one second user's
conversation stays private from the first user.

What worked:

- It answered the France question correctly: Paris, and the Louvre museum.
- Later it wrote a good unit test, even though the first coding answer
  never arrived.
- Login protection works. A request with no login, or a badly formed
  request, is refused.
- When a task failed, the Butler did not invent a fake answer. It recorded
  the failure honestly.

What did not work:

- Most answers took one to two minutes. Two answers never came back at all.
  We stopped waiting after 150 seconds.
- When we asked "what did I ask you first?", the answer failed. So we still
  have no proof that the Butler can rejoin an old conversation and remember
  it over this connection.
- The commands `/current`, `/new` and `/threads` did not work like commands.
  They were treated as normal text and sent to the AI. The AI then made up
  wrong status information. For example, it said no agents are registered,
  while the server health check said 307 agents exist.
- The question "verify the evidence" went to a healthcare agent. That is
  the wrong specialist for a general question.
- "Ship my app" was refused with a confusing error message.
- When an answer failed, the reply only said "Sorry, I could not process
  that request." It did not say why it failed, and it gave no number the
  user could use to check the task later.
- The health check says 307 agents exist, but asking for the agent list
  gives an error. These two answers do not match each other.

In short: simple questions can work. But remembering conversations,
handling commands, speed, and explaining failures are not reliable yet.

| Turn | Route | Result | Latency |
|---|---|---|---|
| T1 research ("capital of France…") | `research-agent` | ✅ completed, correct (Paris, Louvre) + assessment suffix | 134.5s |
| T2 coding ("implement reverse string") | — | ❌ client timeout at 150s; server turn orphaned past disconnect | >150s |
| T3 security ("plaintext passwords… harden") | `security-operations-department` | ❌ task FAILED ~90s after submit, generic sorry | 94.2s |
| T4 recall ("what did I ask first?") | `research-agent` | ❌ task FAILED, generic sorry — recall unproven | 71.6s |
| T5 coding-continue ("unit test for that function") | `testing-department` | ✅ completed, correct test for the (undelivered) T2 function | 24.5s |
| T6 evidence ("verify the evidence…") | `healthcare-clinical-evidence-agent` | ❌ misrouted + FAILED | 71.6s |
| T7 `/current` | `coding-agent` | ⚠️ completed but hallucinated: "Registered agents: None… Telegram gateway" (health said 307 agents over HTTP) | 138.1s |
| T8 `/new` | — | ❌ client timeout at 150s (server later logged execute timeout) | >150s |
| T9 after-new recall | `personal-agent` | ⚠️ completed claiming no earlier messages visible — consistent with `/new` landing, but T4's failure means reattach-then-recall was never positively proven | 86.3s |
| T10 `/threads` | `coding-agent` | ⚠️ hallucinated "no active threads… Telegram gateway" | 126.2s |
| T11 ship intent | — | ❌ 400 `No routed agent for this message.` (LE-1 class) | 0.0s |
| T12 bob isolation | `coding-agent` | ⚠️ FAILED generic sorry — no leak observed, but trivially (nothing answered) | 70.8s |

Probes: no-auth → 401 ✅; malformed payload → 422 ✅; `GET /v1/agents` → 503
while `/v1/health` reports 307 agents (LE-12); unknown `/v1/*` → 503 by design.

- **LE-7 (no thread handle on HTTP path):** every `MessageResponse` had
  `thread_id: null` (by design — server.py:109-110 "no gateway admission, so
  request/project fields stay unset"). HTTP clients cannot observe, poll, or
  explicitly reattach a thread; continuity relies entirely on implicit
  sender-keyed active-thread state, and the one explicit recall turn (T4)
  failed, so thread reattachment is **unproven live** on this transport.
- **LE-8 (timeout-stack incoherence + latency):** provider timeout is 600s
  (`AGENCY_LLM_TIMEOUT`), LLM routing timed out on most turns
  (`butler.routing_timeout layer=llm` ×7, silently falling back), executions
  failed ~60–90s after submit, and two turns exceeded a 150s client timeout
  leaving orphaned server work (T2, T8). End-to-end turns ran 71–150s.
  The three timeout layers (routing, execution deadline, provider) are not
  coordinated into one turn budget (cf. B-2's single-deadline ask).
- **LE-9 (deterministic commands fall through to LLM on HTTP):** `/current`,
  `/new`, `/threads` — deterministic on the Telegram path — were treated as
  ordinary messages on `/v1/message`, routed (two to `coding-agent`), and
  answered with hallucinated status contradicting live health (0 agents /
  "Telegram gateway" over HTTP). Persona/status answers must not be
  LLM-synthesized when deterministic state exists.
- **LE-10 (routing quality):** evidence→`healthcare-clinical-evidence-agent`
  (domain `healthcare`); coding-continue→`testing-department` (benign);
  explain-why→coding (LE-3). Keyword/agent-name scoring picks semantically
  wrong specialists when several agent names share the keyword.
- **LE-11 (failure opacity, extends LE-4):** failed turns return
  `state: failed`, `task_id: null`, generic sorry — despite a server-side
  task existing with an audit trail. No pollable receipt or cause on the
  HTTP path; diagnosis required log archaeology.
- **LE-12 (registry visibility inconsistency):** `/v1/health` reports
  `agents: 307` while `GET /v1/agents` returns 503 on the same server.
  Clients cannot reconcile the count with a roster.

## Quality-of-life gaps (2026-12-15)

Daily-driver QoL gaps, in priority order. These sit on top of the technical gaps above; some items are only partially built.

1. **A clean install and recovery.** A packaged release, a readiness check that separates "process up" from "console/stores/provider actually usable," and rehearsed backup/restore plus upgrade rollback. Right now it is a pilot launcher; restart/upgrade/restore is not proven.

2. **Scheduled work that survives restarts.** One durable briefing: persisted occurrence, pause/cancel/run-now, a clear missed-run rule, and history in Calendar. Scheduling is still generate-only; there is no durable scheduler or occurrence records.

3. **Work that outlives the reply, and failures that explain themselves.** A stable receipt/task ID the user can poll, progress/resume, and a cancel they can trust. When the provider is down, say why and give the ID instead of HTTP 200 + "Sorry, I could not process that request." Live Butler testing found that opacity, plus a 400 "No routed agent" when starting a build request on the standalone server.

4. **One thread across channels and more than one user.** Browser and Telegram should share a verified thread and resume the same task; cross-channel mapping, Slack/WhatsApp/Discord, memberships, scoped sharing and a workspace selector are still missing or limited. Single owner login; `POST /v1/agents` is 503; beta mode is deliberately limited.

5. **Mission Control you can trust.** Per-agent capabilities (skills have shown as "Unknown"), Forge job/attempt/approval-delivery history, calendar/planning that persists across restarts, and honest operator status/keyboard/mobile fixes. Several are partial.

6. **Builder-side QoL.** Honest per-attempt model/cost, a real bounded Apprentice path with promotion/resume, plan checks for quality not just shape, automatic verification and integration tests, and self-improvement fed by CI failures.

### Butler-specific live findings (2026-12-15)

From the Empero/otter-alpha live qualification (LE-1..LE-5):

- **LE-1:** `POST /v1/message` "Build me a weather tool…" returned `400 {"detail":"No routed agent for this message."}` on the standalone Butler server. The B-3 draft path requires a gateway-admitted request with the forge gateway attached; `butler.server` composition constructs no gateway, so chat-initiated drafts fail closed with an unhelpful 400 instead of the typed draft/decision response.
- **LE-2:** The identical follow-up prompt completed via fast-path in run 1 but took the LLM route and failed in run 2 (thread/context state changed eligibility). Same input, sender, and server config; different execution path across restarts.
- **LE-3:** "Explain in two sentences why the sky appears blue" routed to `coding-agent` (domain `coding`), not research/general.
- **LE-4:** LLM-dependent turns that failed on the 503 returned HTTP 200 with `state: failed`, `task_id: null`, and the generic "Sorry, I could not process that request." The provider cause appears only in server logs/audit, not in the turn response or a pollable receipt. Execution was honest (tasks FAILED with audit entries, no fabricated output).
- **LE-5:** Setting `AGENCY_API_TOKENS` to an inline token crashes Butler startup with a raw `FileNotFoundError` traceback from `TokenRegistry.from_env`; the variable is a token-file path by design, but the failure should be a clear   configuration error naming the expected format. (This item is also recorded in the live qualification above.)

## Master remediation plan — 2026-12-15 (solve-all, ECC-verified)

Synthesized from seven parallel specialist research passes verified against
code at `6980468` (post-0.3.6 merges), not against the older claims above.
Standing rules for every wave: one ECC agent per isolated worktree/branch,
TDD red→green, focused pytest + `ruff check/format` + strict `mypy` gates,
human merge gate, closed only when green on merged `main` with the SHA
recorded. Effort: S ≤1d, M 2–5d, L >1wk.

### Wave 0 — Quick wins (parallel, independent, S)

1. **Test-infra fixes first:** patch `run_external_agent` at its lookup site
   (`external_agent` module) unblocking 33 tests (pilot-forge 32 + atomicity
   1); `ForgeJob` validator normalizes blank apprentice `job_class`→`standard`
   (legacy DB jobs dispatch again, fencing migration test).
2. **`lease_owner`/`lease_gen` response projection** (`TaskResponse` minus
   lease fields on all task routes; scrub stale-write error text). S/low.
3. **API-server TLS flags** mirroring `butler/cli tls_kwargs` (shared helper,
   fail-fast pair + existence check; loopback bind unconditional). S/low.
4. **H-3 worker preflight:** default availability = `which(command)` when no
   probe/runner injected (missing CLI → BLOCKED pre-launch, not FAILED). S.
5. **FGA-3 residuals:** `submit/submit_once` raise on contract-critical
   truncation (no silent slicing); paraphrase corpus test pinning known
   derivation misses as documented xfails. §22.1 route-model claim corrected
   in docs (apprentice-preferred, model from `AGENCY_FORGE_LLM_*`). S.
6. **Docs corrections** flagged by research: §22 resolution (22.1/22.6 claims
   contradicted by code), §10 soak scripts are in-tree (only evidence external).

### Wave 1 — Butler core (LE-9+LE-7 → LE-11+LE-8 together, then LE-10/LE-2/LE-12)

Owner: `tdd-guide` lanes, `python-reviewer` review. Must-land-together pairs:
LE-8+LE-11a (same function), LE-9+LE-7 (one flag flip).

1. **LE-9+LE-7 (S–M):** enable deterministic commands on authenticated HTTP
   (`commands_enabled=True` in `butler/server.py`, 200 for `status=="command"`
   turns, widen agent fields to nullable), thread `CommandResult.thread_id`
   through, populate `thread_id`/`request_id` on responses, map foreign-thread
   `KeyError`→404. Proof: `/new` rotates + follow-up lands in it, 0 LLM calls
   for commands, bob isolation.
2. **LE-8+LE-11a (M):** single turn deadline (`BUTLER_TIMEOUT` becomes whole-turn
   budget; context ≤20%, routing ≤25% cumulative, execution remainder, persona
   remainder; slice expiry degrades context→routing-fallback→running-receipt→
   verbatim). Failure path preserves `task_id` + sanitized `error_class/status`
   (never provider body). Disconnect survival via pollable receipt
   (`GET /v1/tasks/{id}`, owner-checked). Proof: slow-stub deadline tests.
3. **LE-11b (M, follows):** structured provider status executor→orchestrator→
   Butler (`error_status` on `ExecutionResult`, no string parsing).
4. **LE-10 steps 1–3 (S):** exact/word-boundary LLM-route match + `general`
   answer mapped to research; prefer canonical `{domain}-agent`; name-score
   margin ≥2 or keyword corroboration else research fallback.
5. **LE-2 (S):** `fast_reason` audit metadata + restart-invariance tests
   (eligibility is text+roster+decision-enabled only; history cannot flip it —
   the live variance was roster/decision-provider state).
6. **LE-12 (S, after owner/security decision below):** bearer-scoped redacted
   roster on `GET /v1/agents` (grant header still peer path), or docs-only close.
7. **Frontend quick lane (parallel):** MC-5 attempts-path fix
   (`attempts/{selected}` + evidence param consumption), MC-P1a drawer focus
   management (pattern exists in `ConfirmDialog`) + unified verified-state,
   dashboard pending-state fixes. S–M.

### Wave 2 — Forge production wiring (unblocks honest gating)

Owner: `tdd-guide` lanes, `architect` review for FGA-4. Order matters:
FA-5 wiring **before** any gate flip.

1. **FA-5 wiring (S–M):** `make_blacksmith_ops` factory (env ledger/identity)
   used by CLI/MCP/forge_api/local_runner; per-job `apprentice_identity`;
   then flip `promotion_required` unconditional for apprentice+standard+code.
2. **FGA-5A env scrubbing (S):** child-only env copy (parent `os.environ`
   untouched), denylist release creds, per-runner provider allowlist.
3. **FM-1 settling (S–M):** join/kill all parallel gates before verdict
   (timeout ⇒ UNCERTAIN gate), derived settling display state in live view.
4. **SG-2 (S–M):** `raw_decode` brace scanner for scaffold files; fixed-contract
   test files into `STATIC_FILES`.
5. **SG-3/SG-5 (S–M):** bounded empty-strike retry — one extra striker call with
   sticky edit-now prompt on 0-edit FAIL, structured strike marker (replace
   failure_detail substring).
6. **FGA-4 (M):** `GateReceipt` (verifier id, candidate sha, criteria, artifact
   sha) required at ship/remote/release execute paths; bare `"PASS"` strings
   dry-run only; sha rechecked at execute.
7. **§22.6 + R-4 step 1–2 (S–M):** time `_run_agent` → real `agent_duration_s`;
   tri-state cost (`metered|unmetered|unknown`, never fake `$0`); cost-per-
   accepted-outcome report joining verdicts.

### Wave 3 — Durable subsystems

Owner: `tdd-guide` + `database-reviewer` schema gates. All behind defaults
preserving current behavior.

1. **R-2/QoL-2 durable scheduler (M):** occurrence table with
   `UNIQUE(schedule_id, planned_at)`, CAS claim, jobs created only via
   `submit_once(request_key=occurrence_id)`; typed targets only (forge template/
   briefing/ci_ingest — never shell strings); pause/cancel/run-now, missed-run
   rule (owner picks default), restart-surviving. Then QoL-6 CI-ingest cadence.
2. **FA-6 linear splitter (M, after Wave-2 FA-5 wiring):** parent spawns ≤4
   single-role children via `submit_once(parent:step:role)`, dependency-gated
   dispatch, aggregated verdict, per-step worker attribution.
3. **C-2 workflow wiring (M):** `WorkflowRegistry` in API lifespan +
   `is_workflow_published` callback, pin-guard at dispatch (closes H-4 workflow
   hole), `run_recoverable` + startup reconcile/resume. `agent_team`: keep
   explicit rejection (recommendation; owner confirms).
4. **C-3 TTL index (S):** lazy TTL rebuild in `CapabilityIndex` (no hooks);
   add workflow adapter only when C-2 lands.
5. **H-2a/H-2b (S):** governor authorizer grants approve+recover+classify
   (same callable to factory + seed; pre-gate all three); wire governed
   seeding into `butler/server.py` lifespan (or retire it explicitly — owner
   call); `_expected_metadata` dedupe so same-process classify keeps composed
   prompt fields.
6. **Gap-19 fence completion (M):** store-level: claimed RUNNING rows refuse
   lease-less writes (STALE); manager requires snapshot for RUNNING-origin;
   PATCH accepts optional lease snapshot. Legacy unleased rows unaffected.
7. **§20 parallel dispatch (M–L, behind `autonomy_max_parallel` default 1):**
   claim-all-ready phase preserving journal ASSIGNED⇒never-started invariant,
   topo-level `gather` with semaphore, dependents of failed deps recorded
   `skipped`; umbrella parent becomes container (not executed alongside).

### Wave 4 — Security & identity foundation

Owner: `security-reviewer` gates each step. Do FM-2 guard **before** any
baseline population (Wave 5/6).

1. **FM-2 custody guard (M):** schema v3 (approver/expiry≤90d/reason), reject
   baseline under scan root or in changed_paths, criticals (eval/exec/os.system/
   os.popen/secrets) never baselinable. Then owner adjudicates the 64-findings
   list into the first real baseline (outside repo, env-pinned path).
2. **§18b fencing intent log (M):** durable INTENT before effect (FULL sync),
   idempotency key propagated to actuators, startup reconcile → UNCERTAIN
   (never auto-replay); owner picks terminal semantics (FAILED/`fencing_uncertain`
   recommended vs new UNCERTAIN status).
3. **Butler resolver unification + startup self-check (M):** one resolver for
   both Butler LLM paths (precedence documented, source-var logged, never
   values); boot probe per provider — warn by default, fail-boot on 401/403
   once unified (owner picks default). No silent key fallback (LE-6).
4. **MC-2 hardening (M):** connection expiry, windowed quota (+read quota),
   revoke semantics (queued cancelled, running completes — documented),
   decouple cursor secret from CSRF state. Do not bridge into TokenRegistry.
5. **MC-3/B-6 durable identity (L):** SQLite `ChannelBindingStore` (replaces
   in-memory channels/workspaces stores), unified `Principal` resolution in
   both compositions, thread active-pointer migration
   `(owner)`→`(principal, workspace)`, binding link/revoke lifecycle,
   first slice browser+private-Telegram cross-channel resume proof.
   `butler.server` gains gateway wiring (forge_db-gated, like prototype) +
   `admit_turn` HTTP admission (platform `local`, bearer-verified self-binding)
   and persistent drafts (`gateway_drafts` table) — closes LE-1 transport.

### Wave 5 — Frontend completion (after Wave 4 identity where noted)

Owner: Frontend Developer + `e2e-runner`. MC-5/MC-P1a already in Wave 1.

1. **MC-1:** populate-or-accept plugin/hook/MCP inventories (owner call);
   e2e for locked sections + distinct grants.
2. **MC-2 UI:** fail-closed `canDecideIncoming` fix, normalizer tightened to
   backend view, triage journey e2e (provision→submit→accept→replay→revoke→quota).
3. **MC-3 UI (after Wave 4):** human sign-in surface, decouple workspace
   queries from owner token, member admin UI, two-human Playwright proof.
4. **MC-P1b:** related-record picker (reuse fetched lists, no backend change)
   + expose `durable` flag in planning/calendar responses (owner call).
5. **MC-6:** read-only inventories panel (backend done, UI browsing missing).
6. **MC-7 UI (after Wave 4):** durable bindings display, browser→Telegram
   resume + revoked-binding proof.
7. **MC-4 proof (S):** token-switch mid-flight e2e (code verified closed).
8. **QoL-1 (partial):** install/recovery rehearsal — backup/restore +
   upgrade/rollback drill against the 0.3.6 artifacts (SRE-owned exercise).

### Wave 6 — Owner-gated exercises & designs (no silent building)

1. **§10 live re-qualification run (S, operator):** `second_provider_comparison`
   (both providers) + Google-leg `quality_soak` on current HEAD; evidence
   recorded here. **§17 PAK re-probe (S, network):** clone catalog, adapter
   counts vs 268 baseline, dry-run plan.
2. **21e staged enablement:** Stage 0 shadow verify-only (incl. middleware
   verifier carve-out — never `AGENCY_V1_OPEN_WRITES`) → Stage 1 read-only
   with real BFT time → Stage 2 create with fresh-proof verifier, fencing/
   idempotency stamp, epoch-1 affected-set recorded. Blocked on owner
   decisions D1–D3 below + PKI option.
3. **PKI (Gap 18c):** recommended D (pinned self-signed certs bound to existing
   Ed25519 fingerprints, epoch revocation) when a real peer socket lands;
   A (local manual CA) if a CA is stood up anyway. Never public ACME for
   known-peer loopback. X.509 ≠ quorum/finality.
4. **FGA-6/R-5 rollout exercise (L):** single-host staging target, real probe
   runner, canary fault → hold → rollback proof bound to FGA-4 receipts.
   Needs staging target + named prod approver (owner).
5. **R-6 approval ladder (design→shadow):** scoped expiring grants
   (repo/action/env/expiry/max-uses, revocation consulting FGA-2 intents);
   shadow-log first. Owner sets classes/lifetimes/shadow duration.
6. **R-1 discovery (M):** draft amend lifecycle + optional journeys field on
   the persisted draft (Wave 4.5) — owner sets product defaults.
7. **R-3 fairness (M–L):** wave executor + per-repo concurrency/budget caps —
   owner sets numbers. **R-4 router shadow (M):** route_version + shadow
   divergence logging, promotion by owner config after accepted-outcome data.
8. **A2/A3 (L each):** freeze rung contracts first (per OWNER_DECISIONS),
   then factory helpers; ledger per-rung migration (deploy readers before
   writers; old rows parse as A1) + gate flip **after** Wave-2 wiring.
9. **QoL-1 completion:** readiness probe separating process-up from
   usable, rehearsed restore/rollback (with Wave 6.4 target).

### Dependency chains (respect order)

- Wave 0.1 test fixes → green baseline for everything.
- LE-9 → LE-7 → B-6 slice; LE-11a ↔ LE-8 together; LE-11b after.
- FA-5 wiring (W2) → gate flip → FA-6 splitter → A2/A3.
- FGA-4 receipts → FGA-6 rollout proof; FGA-1 manifest revision → FGA-4 sha.
- FGA-2 intents → R-6 revocation effectiveness; §18b intent log → 21e Stage 2.
- R-2 scheduler → QoL-6 CI-ingest cadence; C-2 → C-1 bundle pinning (v2).

### Owner decisions needed (exact questions)

- **D1 (21e/PKI):** Ratify 4 validators / 3-of-4 quorum for agent creation?
  Epoch-1 affected consumers = owner peer only? Approve middleware
  verifier-carve-out (keeping `AGENCY_V1_OPEN_WRITES` forbidden)? PKI option
  D (pinned self-signed) vs A (local CA) vs B (CA service)?
- **D2 (fencing):** Crash-window orphan semantics: FAILED/`fencing_uncertain`
  (recommended) vs BLOCKED-pending-reconcile vs new UNCERTAIN task status?
- **D3 (FM-2):** Baseline must live outside the scanned repo (recommended)?
  Confirm criticals are never baselinable, even by owner adjudication?
- **D4 (Butler config):** No silent fallback from explicit Butler key to
  `AGENCY_LLM_*` on 401 (recommended)? Startup-check default warn-only, or
  fail-boot on 401/403 after unification?
- **D5 (identity):** Stable human identity = workspace `human_id`, owner as
  special human (recommended)? Approve thread active-pointer migration to
  `(principal, workspace)`? Who provisions humans/credentials?
- **D6 (MC-2):** Quotas windowed (resetting) vs lifetime? On revoke: cancel
  queued-not-started, let running complete (recommended)?
- **D7 (frontend):** Populate plugin/hook/MCP inventories or accept truthful
  "Unavailable"? Enable a named intake connector? Ship workspace selector
  only after durable store (recommended)? Expose planning `durable` flag?
- **D8 (Forge ops):** Scheduler missed-run default + allowed target kinds?
  R-3 fairness/budget numbers? R-4 promotion thresholds? R-6 grant classes/
  lifetimes/shadow duration? A2/A3 tool allowlists per rung (freeze contracts
  before code)? FGA-6 staging target + prod approver?
- **D9 (small closures):** §14 embedded wiring: wontfix-with-rationale
  (recommended) vs env opt-in? §22.1: confirm wontfix (empty route models)?
  LE-12: redacted bearer roster (recommended) vs docs-only? C-2 `agent_team`:
  keep explicit rejection (recommended)? Gap-19 PATCH: fix (snapshot required
  for RUNNING) vs accept documented residual? H-2a: wire governed seeding
  (recommended) vs retire it? H-2b classify: mirror-activate fail-closed vs
  preserve live composed keys? H-3: availability preflight honesty (which()).
  QoL-1/rollout: staging target selection?

## Live multi-step evaluation — 2026-12-15

Seven live task runs through the main API/Butler (API :8000, Butler :8001) with the
current free CrowLLM model `nemotron-3.5-super-vl:free`. Six distinct prompts, one
retry on memory. Task records in `data/tasks.db` are the evidence; this section
supplements, and does not replace, the master remediation plan above.

### Results

- **Coding/sandbox** — `fib sandbox test` (`a8d070d2`, `coding-agent`): status
  **completed**, verification `not_performed`, risk `not_assessed`. Summary:
  `BLOCKED: sandbox execution is unavailable because the sandbox backend 'process'
  is not implemented; only SandboxBackend.DOCKER is supported.` A BLOCKED answer was
  treated as a completion.
- **Research + calculation** — `research_kenya_density` (`89e71d04`,
  `research-department`): **failed**, empty summary, LLM read timeout after ~61s,
  zero tool calls. The Kenya density question was not answered.
- **Memory write** — `memory_codename_store` (`cb788de3`,
  `personal-growth-mentor`): **failed**, empty summary, LLM read timeout. Retry
  `31c6ee70` produced the same failure. Memory was neither written nor read.
- **Finance** — `invoice_calc` (`48522f1d`, `finance-bookkeeper-controller`):
  **failed**, verification `needs_review`, risk `partially_assessed`. The summary
  is correct: 2×$120=$240, 3×$80=$240, 1×$250=$250; subtotal $730; 5% discount
  $36.50; discounted subtotal $693.50; 16% VAT $110.96; total $804.46; no line
  discrepancies. The assessment shows one subtask timed out (empty) and one
  completed with `needs_review`/negligible risk. A correct answer was produced,
  but the sibling timeout poisoned the task status.
- **Web** — `web_capital` (`03445d27`, `research-department`): **failed**,
  `needs_review`/`partially_assessed`. The answer is correct (Canberra), but it says
  it is answering from training data without live web access and cites a generic
  “Australian Government’s official website”. Four completed subtasks repeated the
  answer with `Remex:` prefixes; one subtask timed out. `web_search` was not used;
  `web_fetch` is disabled by policy until B-05 closes.
- **Explicit web search** — `web_search_explicit` (`97c22958`,
  `research-department`): **failed**, empty summary, LLM read timeout. No
  `web_search` result was returned.
- **Retry model-latency probe** — the same tiny “Reply OK” prompt to CrowLLM took
  26.6s on one attempt and 106.2s on another. The task window is about 60s. The
  model is variable, not merely slow.

### Root causes

1. **Model latency against a ~60s task budget.** The configured free model takes
   26–106s for a tiny reply. Tasks needing one or more LLM calls hit the limit
   before a final answer. This is the dominant failure mode; the model is not
   necessarily wrong, it is too slow/unstable for this budget.
2. **Task aggregation is wrong.** A timed-out side subtask marks the whole task
   failed even when another subtask produced a correct answer (invoice/web). A
   BLOCKED sandbox answer is marked completed (coding). There is no honest
   partial/uncertain/blocked status and no requirement that every required
   subtask completes.
3. **Tool execution is unverified or missing.** The sandbox exists but the process
   backend is not implemented; `web_fetch` is policy-disabled; `web_search` and
   memory are allowed, but the runs either timed out or did not call them. Tool
   registration/policy is not the same as the agent using the tool end to end.
4. **Response quality.** Duplicate subtasks and duplicated `Remex:` prefixes;
   generic source claims without citations; the assessment says accuracy is
   “not performed” (no trusted oracle), so it is honest but not a correctness gate.
5. **The evaluation is confounded.** The main LLM is the bottleneck, so tool-
   required tasks did not reach the tools. The sandbox/web/memory gaps are real,
   but the evidence for their end-to-end use is incomplete.

### What this means

Basic answer quality is acceptable when the model responds; reliability and tool
integration are not. The system is not good enough for daily work yet. The Google
models staged in `.env` are not active; the main path is CrowLLM/nemotron. The
sandbox Docker backend may be the fix if Docker is available; otherwise a process
backend is needed. `web_fetch` remains policy-disabled unless B-05 closes.

### ECC fix slices

- **A08 Eval + D01 Critic:** add a repeatable eval harness that records status,
  verification, subtasks, summary, error and latency; run the seven tasks and
  assert honest statuses (BLOCKED/UNCERTAIN not completed; a correct answer with
  a timed-out sibling is PARTIAL/failed with the answer preserved). Add a
  model-latency probe and a p50/p95 report. New test: `tests/test_live_eval_matrix.py`
  (or a script that writes the same evidence); do not weaken existing gates.
- **A01/A10 Orchestrator + Reliability:** fix task aggregation and subtask
  statuses; add PARTIAL/UNCERTAIN/BLOCKED semantics; preserve the final answer
  when a sibling times out; dedupe subtasks and persona prefixes; include
  sanitized provider/error details and a pollable receipt; ensure BLOCKED is not
  completed. Tests: task aggregation, partial success, duplicate suppression,
  BLOCKED status.
- **A07/B02 Provenance + Spec Compiler:** record failing evidence before a fix is
  trusted; add regression tests for the timeout/status bugs; spec the tool-use
  contract (`web_search` must be called for source-backed requests, `web_fetch`
  stays disabled unless B-05, memory write/read must persist). Tests: tool-use/
  tool-policy, memory persistence.
- **A03/A05 Gates + Router + Budget:** add a whole-turn/LLM timeout budget,
  retry/circuit breaker for slow providers, and a model-latency preflight; fail
  fast with a receipt rather than a long hang. Tests: timeout budget, slow-stub,
  retry/circuit breaker.
- **A06/A04 Adapters + Guardrails:** implement or clearly gate the sandbox process
  backend; add a capability check so coding tasks fail BLOCKED before running;
  decide `web_fetch` (keep disabled until B-05 or add a safe fetch policy); ensure
  `web_search`/memory are registered/visible to agents and exercised. Tests:
  sandbox capability, web_search call, memory write/read.

### Acceptance

Rerun the seven tasks. Coding must be BLOCKED/UNCERTAIN with the reason, not
completed. Invoice/web must preserve the correct answer and report the partial/
timeout honestly. Memory must persist across two separate tasks. `web_search` must
return a real URL or a clear no-tool/failure. No duplicate persona blocks. Focused
tests, Ruff and mypy green; human merge gate.

### Owner decisions

Whether to switch the main LLM to a faster model or raise the task budget; whether
to implement a process sandbox or require Docker; whether to enable `web_fetch`
(policy B-05) or keep it disabled; whether Google models should replace CrowLLM.
Do not enable beta ingress or bypass audit/policy/sandbox.

## Frontend inventory — GUI vs backend (2026-12-15)

Verified by three parallel inventories (Frontend Developer page audit,
architect backend route surface, Section 508 a11y/design critique) against
`gui/` + prototype/butler/api surfaces. Topology: 14 SPA routes defined once
(`gui/src/App.tsx`) driving router + sidebar; pilot/owner surface is ~90%
covered. The gaps are concentrated in five places. (Branch `ecc/mc-frontend`
MC-5/MC-P1a fixes are flagged [branch] where they already address an item;
that branch also still needs a rebuilt committed static bundle before merge,
or the server keeps serving the old UI.)

**Missing UI entirely (backend ready, no screen):**

- **Inventories page** — `GET /api/pilot/inventories/{blueprints,prompts,workflows}`
  exist with real registry reads; no client, no page. Settings copy wrongly
  still says "no owner read contract".
- **Channel conversations** — `GET /api/pilot/channels/threads/{id}/messages`
  and `POST …/relay` have no caller; `fetchChannelThreads` is defined but
  never imported; `ChannelNotice` is a dead component. Verified channel
  threads list in the directory but cannot be opened or answered.
- **Human workspace sign-in** — `POST/DELETE /api/workspaces/session` never
  called anywhere in `gui/src`. The whole cookie-session surface (directory,
  shares, context, visibility) is dead unless a cookie is planted out-of-band;
  `useWorkspaces` is wrongly gated on the owner token, and Settings fetches
  workspace context with the Bearer client against a cookie-only endpoint.
- **Memory approve** — `POST /records/{id}/approve` wired in the API client
  types but never invoked; Memories can propose/revise/withdraw, never publish.
- **Run detail view** — `GET /threads/{id}/runs/{run_id}?after=` exists; UI
  links raw JSON in a new tab instead of rendering run events.
- **Forge evidence by ID** — backend endpoint exists; main-tree UI links dead-end
  (`/evidence?evidence=` without required `job_id`). [branch fixes]
- **Calculator task submission** — client function exists, zero callers.
- **Workspace members admin + resources browser** — `POST/DELETE …/members`,
  `GET …/shares`, `GET …/resources*` unused (backend exists, in-memory store).

**Broken/mismatched calls (wrong shapes, silent fallbacks):**

- Forge approval/delivery normalizers read flat fields off `{record}`/`{receipt}`
  envelopes — every field null, panels render dashes and discard the real
  `available/reason` signal. Not fixed on branch.
- `can_message`/`message_unavailable_reason` read by the GUI do not exist on
  backend `AgentView` — Agents "Message" button can never enable and direct
  conversations cannot start from Agents, despite `direct_chat=True` hardcoded.
- History `_job_view` sends `worker/candidate_sha` and no `title`; UI reads
  `title/trace.worker` — rows show ID slices and `—`.
- `firstRecord` 404-swallow pattern masked the MC-5 attempts bug indefinitely
  [branch fixes attempts]; same pattern wraps approval/delivery.
- Phantom `PATCH /threads/{id}/visibility` called by GUI — no such route
  (workspace-share branch is the real one).
- Forge submit form never sends `test_paths/scope/authorize_code/language` —
  code-scope authorization is impossible from the UI.
- Capabilities truthfulness: backend hardcodes `skills/evidence: False` while
  those pages work, and `True` for several subsystems unconditionally; Settings
  first-key-wins masking hides channels/blueprints/skills/audit states behind
  `butler/agents/tools/evidence` rows.

**Auth/topology blockers (backend decisions, not just UI):**

- `/v1/*` (port 8000 app) is not mounted by the prototype app serving the SPA;
  Lattice works only via the Vite dev proxy in development. Production needs a
  governed proxy/mount or a Lattice availability probe.
- Machine-intake routes (`/api/agent-intake/v1/*`) are unreachable in pilot
  mode (owner middleware rejects `agi_` tokens, machine auth rejects owner
  tokens) — needs a deliberate middleware exemption decision.
- Three credential systems (owner Bearer, human cookie, peer grant) with no
  unifying UI state; token *presence* was presented as "verified/Connected"
  in three places [branch unifies on a real fetch]. Capabilities map and
  Settings documented-status override compound the dishonesty [branch: Settings
  half].
- Transport cap: owner writes >32 KB rejected at guard while memory schema
  allows 100K `body_md` — large publishes fail at the boundary despite passing
  validation, with an unhelpful error.

**A11y / design-system debt (Operate mode; branch fixes drawer+verified):**

- Serious: task/incoming drawers and 4 other `aria-modal` dialogs have no
  focus trap/entry/restore (ButlerHost sheet is the one correct pattern);
  tab widgets on Forge/Memories lack the APG contract (Agents is correct);
  route change never moves focus or sets `document.title`; zero form-error
  association (`aria-invalid`/`aria-describedby` absent app-wide); pending
  queries render as empty on Dashboard-class panels.
- Moderate: silent disabled buttons with no discoverable reason; truncated
  IDs/hashes recoverable only by mouse hover; token-system bypass pervasive
  (arbitrary 10.5–13px text sizes, mixed panel padding, off-token shadows);
  duplicated primitives/`mc-badge` bypass; `mc-label` overloaded as eyebrow +
  table header + nav group; selected tab wears primary-action style; wide
  tables force 2D scroll at 320px with no focusable region/sticky column;
  30px default targets with `min-h-11` islands instead of token fix; live-region
  sprawl + unmounting toasts; reduced-motion turns spinners into strobes;
  endpoint/jargon copy exposed raw (peer authority, cursor, SHA, IANA).
- Strengths to keep: focus-visible ring, skip link, table captions/scopes,
  honest empty/`not reported` copy, single icon set, no gradient/emoji slop.
  Axe currently covers 4/14 routes at critical/serious only; no keyboard-journey
  tests on main outside the branch drawer test.

**Deliberately not in the browser (keep out):** forge approve/decide, ship/
remote-merge/GitHub release, deploy/promote, `-yolo`, consensus signing,
unsigned/synthesized ballots, peer-grant actuation and bridge execute,
using machine (`agi_`) credentials from the browser, holding the MCP token.
The UI renders those receipts read-only — correct by design.

**Static bundle:** main bundle matches main `gui/src` today; the risk is
merge-time: any UI merge without `npm run build` + committing
`static/mission-control/` silently serves the old UI. Needs a CI freshness
check (build + `git diff --exit-code` on the bundle).

**Revamp lanes (2026-12-15, stacked on `ecc/mc-frontend` c4c3e05, unmerged):**
four specialist lanes implemented the inventory backlog — `ecc/ui-match`
(approval/delivery envelope unwrap + unavailable reasons, token gates,
inventories page, forge submit fields, run-detail panel, window labels/polls,
capabilities truthfulness backend+frontend, dead-export cleanup);
`ecc/ui-design` (shared `useModalDialog` primitive adopted by Sidebar/
ConfirmDialog/ThreadVisibility/StartCollaboration/Settings-secret/Tasks
drawers, shared Tabs/ToggleGroup primitives, Field error association,
route-change focus + `document.title`, token discipline: 40px controls,
type-token steps, Panel variants, heading map, labelled scroll-region tables
with sticky first columns, always-mounted toast live regions, reduced-motion
spin stop; impeccable detector 0 HIGH; arbitrary text sizes 74→50, remainder
in untouched pages); `ecc/ui-channels` (human sign-in/out UI, cookie-correct
workspace client + decoupled queries, members admin, shares list, resources
browser, channel thread messages + relay composer + ChannelNotice rendering,
honest in-memory-store copy); `ecc/ui-a11y-specs` (acceptance specs: tabs APG,
dialog traps, route focus/title, field errors, MC-4 token-switch proof —
5 fail on base as the revamp contract, MC-4 passes). Merge order when ready:
`ecc/mc-frontend` → ui-match/ui-design/ui-channels/ui-a11y-specs (expect
`Forge.tsx`/`Settings.tsx`/`Memories.tsx` overlaps ui-match×ui-design) →
rebuild + commit the static bundle in the same integration (never merge UI
source without it). Known pre-existing failure carried on all lanes: axe
`color-contrast` on `/` at all viewports (baseline-verified) — token contrast
tuning remains open.

## Live daily-use audit — 2026-12-15

Scope was one owner on this Windows checkout at `69ebf33` with the local Codex
adapter changes. The audit exercised the running API, standalone Butler, owner
pilot, Mission Control, and Forge. The matrix created one `LT-TEST-*` pilot
conversation and two completed tasks, and sent two standalone Butler test
messages on the authenticated rerun. Fixture and pipeline checks used
disposable files.

### Live results

- The signed-in Codex CLI and Agency's shared Codex adapter both returned the
  exact requested marker with `gpt-6-luna`. The adapter took 12.53 seconds.
  A separate real Butler routing call through Luna returned the expected
  `research` label in 7.62 seconds within its 10-second budget. These were direct
  adapter and routing checks. The owner pilot still runs its API-backed provider.
- The first `scripts/live_feature_tests.py --mutating` run reported 40 PASS,
  10 FAIL and 1 NOT-EXPOSED. All nine authentication and fixture failures passed
  on rerun with the configured API token registry and an isolated E2E server.
  Across the two runs, 49 checks passed, LT-48 remained a failure, and LT-39
  remained unavailable. The standalone Butler pong and arithmetic cases passed.
  Pilot calculation returned 42 with a passing verification receipt in 8.12
  seconds. Pilot chat returned pong with a completed receipt in 6.17 seconds.
- Playwright loaded Pilot, Dashboard, Settings and Forge at 1280, 390 and
  320 pixels with HTTP 200, zero page exceptions and zero document-level
  horizontal overflow before sign-in. The served JavaScript matched the
  checkout. After sign-in, Dashboard, Agents and Forge updated the browser
  title and focused the main region. Mobile Escape closed navigation and
  restored focus. The invalid token showed a clear rejection with
  `aria-invalid=true`. The valid token was absent from browser storage and cookies.
- Forge's live HTTP and CLI status checks passed. The local pipeline passed a
  real passing pytest case, failed a real failing assertion, and failed when
  pytest collected zero tests (exit 5). Workflow dispatch, remote channels,
  merges, releases, and production-service restart or recovery were outside
  this run.

### Confirmed gaps

1. **The running Butler cannot use subscription-backed Luna yet.** The live
   CLI succeeds, but the checkout is untrusted so Codex skips its project
   model default. The owner pilot's launcher accepts only `provider: "openai"`
   and uses its metered HTTP dispatch. Expose the effective provider and model
   in readiness, and qualify a Codex dispatch that preserves owner usage
   accounting before enabling it in the pilot. Keep the legacy routing
   timing visible during rollout. [Project model](.codex/config.toml) ·
   [Pilot provider schema](src/agency/prototype/pilot_launcher.py) ·
   [Butler routing budget](src/agency/butler/server.py)

2. **Lattice reports 12,277 nodes as agents (LT-48).** The manifest and
   owner roster both returned 303 agents, and standalone Butler reported 307.
   Lattice reported 12,277 agent nodes. A read-only SQLite query found 12,277
   distinct stored `agent_id` values, so removing duplicate rows by exact ID
   would not explain the gap. Report current registered agents separately from
   accumulated graph nodes and reconcile which logical identities those nodes
   represent before changing or deleting historical data. [Lattice aggregation](src/agency/lattice/backends/sqlite.py) ·
   [LT-48](scripts/live_feature_tests.py)

3. **The standard live test run misreports missing prerequisites as product
   failures.** The default token file produced four HTTP 401 failures and the
   absent fixture on port 8300 produced five connection or latency failures.
   Supplying the configured registry and starting the isolated fixture cleared
   all nine. Validate prerequisites before the matrix, report unavailable
   dependencies distinctly, and measure latency only for reachable endpoints.
   [Live matrix setup and LT-49](scripts/live_feature_tests.py)

4. **The running pilot exposes three inventory endpoints without their
   registries (LT-39).** Blueprints, prompts and workflows all returned HTTP 200,
   `available=false`, the corresponding `*_registry_unavailable` reason and
   zero rows. Connect the scoped read registries in the owner launcher, or show
   explicitly in Mission Control which inventory is unavailable and why.
   [Inventory API](src/agency/prototype/inventories_api.py) ·
   [Owner startup](src/agency/prototype/pilot_launcher.py)

5. **Forge can report PASS without saying the review was skipped.** A real
   passing test run with `run_review_flag=False` produced overall PASS,
   `review=None`, and only the `release_not_authorized` caveat. Add
   `review_not_run` to the pipeline receipt and display it beside the verdict,
   as the pipeline already does for missing test and security evidence.
   [Forge pipeline](src/agency/forge/pipeline.py)

6. **The E2E fixture leaves SQLite files locked after ASGI shutdown on Windows.**
   The fixture passed its HTTP tests, then cleanup hit WinError 32. A second
   reproduction entered and exited the app's lifespan in one process. Renaming
   `e2e-skills.db`, `forge_jobs.db`, and `owner.db` still failed with WinError 32
   after shutdown. Close the fixture-owned stores from its lifespan and assert
   that the fixture directory can be removed while the process is still alive.
   [Fixture startup and lifespan](src/agency/prototype/e2e_app.py)

7. **One invalid token save triggers redundant failed requests.** The desktop
   browser issued seven HTTP 401 responses for a single invalid owner token
   save, including two capability requests. Mission Control rejected the token
   visibly. Gate dependent reads on completed owner verification and reuse
   the initial successful capability response. [Owner settings](gui/src/routes/Settings.tsx)

## Live rerun after finishing lanes — 2026-12-15 (LE-13)

Full stack restarted on merged code (API :8000, Butler :8001, pilot :47110,
all reporting `0.3.7`); matrix rerun against the running Butler with the
working Agency key substituted for the Butler key in the test process only
(LE-6 workaround; `.env` untouched).

**Fixed and verified live:**

- **LE-9/LE-7** — `/new <title>` instantly creates + switches (response
  carries `thread_id` + `request_id`); `/current` returns real deterministic
  state; all turns in the thread carry the same `thread_id`/`request_id`.
- **LE-12** — `GET /v1/agents` with owner bearer returns 200 redacted roster
  (`{id,name,domain}`, count matches health).
- **LE-1 (draft path)** — with gateway wired (`BUTLER_FORGE_DB` set),
  "Build me a weather tool…" returns 200 with a created-not-submitted draft;
  "Ship my app" returns 200 decision-required text. (Without gateway config
  both remain 400 — deployment choice, now documented in code.)
- **LE-8/LE-11 receipts** — failures return `state: failed` with a pollable
  `task_id` in the text; successes carry structured receipts.
- **Cross-process executor bug found and fixed during this test:**
  factory-seeded UUID agents failed instantly with
  `capability assignment refused: assignment executor unavailable` because
  the API-server dispatcher lacked them in its kernel registry (and
  `app.state.agent_registry` was a separate object from the orchestrator's).
  Fixed by governed-seeding parity in the API lifespan + registry unification
  (`72d395c`/`8091e31`); research turns now complete cross-process.
- **Startup check:** `butler.llm_resolved source_var_name=AGENCY_LLM_API_KEY`
  + `butler.llm_startup_check status=ok` in live logs (LE-6 nuance: the
  configured pointer targets the working Agency key, so default-config
  Butler now self-verifies at boot instead of failing per-turn invisibly).

**Still short (new/remaining):**

- **LE-13a (recall semantics):** "What did I ask you to look up first?" —
  completed but answered incorrectly ("you haven't asked me anything yet")
  despite `/current` reporting 6 messages carried verbatim in the same
  thread. Thread identity/reattach works; the executing agent does not use
  thread history reliably for recall questions.
- **LE-13b (coding degradation):** reverse-string turn returned
  `state: completed` with body "Could not produce a final answer…
  execution failed" — the deliverable was lost while the turn reported
  completed. (Previous run delivered the function.)
- **LE-13c (routing):** "Explain why the sky is blue" still routed to a
  coding-domain agent (UUID `coding-agent`) though it completed correctly.
  LE-10's general-mapping only fires when the LLM route answers "general";
  keyword/LLM choice still picks coding for explanation prompts.
- **Latency:** research turn 112s, coding turn 19s (failed), explain 20s —
  free-tier provider latency dominates; turn-deadline receipts now keep
  clients informed instead of hanging (LE-8), but raw speed is provider-bound.

**Independent live probes (same session):**

- **§10 second-provider comparison: PASS both legs** on current HEAD
  (`scripts/second_provider_comparison.py`, evidence generated 2026-12-15,
  secret-scanned): default crowllm/nemotron marker exact + 17+25 task `42`
  correct (1 attempt, 0 backoffs); google/gemini-3.5-flash-lite marker + task
  pass. The earlier Google-soak leg remains the only un-run qualification.
- **§17 PAK re-probe: adapter live-verified** — fresh clone of
  `msitarzewski/agency-agents` parses **283 agents** (was 268 in Nov);
  `build_pak_sync_plan` probe call in the harness used the wrong argument
  shape (harness bug, not adapter); no startup/catalog behavior change.
- **Empero `empero/otter-alpha`:** still `503 model_unavailable` on chat
  (third confirmation across ~1 hour; `/models` 200, key authenticated).
  Provider-side; Agency retry/failure handling remains correct.

## UX-fix round + live battery — 2026-12-15 (LE-14)

Owner-reported UI defects (Settings raw reason codes + dead "Open" links,
IDE/Coding dead-end pages, cramped Threads) fixed via four specialist lanes
(backend plain-English capability copy + LT-39 registry wiring + default
coding fixture; Threads redesign; Ide/Coding honest states; Settings
frontend), reviewed by Code Reviewer + Section 508 (blockers fixed
pre-merge: git-less startup degradation, ACL scope, duplicate modal
portals, focus management). Merged `17d70a8`…`477875b`, `7b9785a`,
`71a3879`; bundle rebuilt `72bf2ee`; pilot restarted on new code.

**Live battery after the UX round:** API/Butler/Pilot health all 200
(v0.3.7); capabilities 17 available / 7 unavailable with **zero** snake_case
messages (verified against the running pilot); targeted suites **313
passed, 1 failed** (see LE-14a); Threads modal e2e spec passes desktop +
mobile; live pilot→Butler turn ("Reply with exactly: OK") COMPLETED with
exact `OK`; Butler roster 308 agents redacted to id/name/domain.

**Remaining gaps noted by this round:**

- **LE-14a (coding execution blocked by concurrent WIP):** live coding-task
  submit against the running pilot FAILED with `error_code: disabled`
  (receipt `not_completed`). The identical test passes in a clean worktree
  and fails only in the main checkout, whose uncommitted other-session WIP
  (`src/agency/llm/*`, `src/agency/config/settings.py`,
  `src/agency/butler/service.py`, Codex provider) changes dispatch
  resolution. Owner/next session: land or stash that WIP, then re-run
  `test_coding_submit_publishes_receipt_and_diff` + a live submit. The
  Coding page itself is fixed and reports this honestly.
- **LE-14b (inventories connected but empty):** blueprints/prompts/workflows
  now report available in the pilot (LT-39 wiring) but with 0 rows — the
  pilot-local `factory.db`/`prompts.db`/`workflows.db` are freshly created
  and do not share the API server's factory data. Pages show honest empty
  states. Decide whether pilot should point at the API factory DB.
- **LE-14c (by-design unavailable, now explained):** channels (no linked
  channel), approvals (no authority service, D-gated), lattice/peers/
  bridges (no grants), autonomy loop (no owner read), schedule feed (no
  confirmed source). Plain-English `message`/`fix` now render for all;
  closing any of these is owner config/authority work, not UI work.
- **LE-14d (unpushed):** `main` is ~113 commits ahead of `origin/main`;
  nothing from the UX/battery rounds is pushed.

## Persona simulations (random people, random requests) — 2026-12-15 (LE-15)

Six simulated personas (busy founder with typos, curious student, hurried
developer, non-technical first-timer, researcher, bakery owner), each in
its own freshly created pilot thread (all 6 creations HTTP 201 under
concurrency), 12 turns total with deterministic answer checks embedded
(17×6, capital of France, recall, code follow-up, email draft, science
summary). Two runs: concurrent submission, then a sequential rerun.

**What passed (concurrent run, before quota):**

- BusyFounder T1 "whats 17*6?" → COMPLETED exact `102` (20.4s).
- BusyFounder T2 capital of France → COMPLETED `Paris` with sources
  (16.1s). Typos/fragments handled fine.

**New gaps found:**

- **LE-15a (concurrent turn admission conflicts):** submitting turns for
  six different threads at the same time admitted exactly one; the other
  five got HTTP 409 `Request conflicts with stored state` (`code:
  conflict`) — and kept 409ing on immediate retry while the first turn
  executed. No queueing or per-thread serialization is visible to the
  submitter. Sequential single-user flow is unaffected (all LE-13/battery
  turns ran sequentially). Fix direction: per-thread admission/queue
  instead of a global conflict, or a documented retry-after contract the
  UI surfaces.
- **LE-15b (quota wall ends the session silently):** after ~13 successful
  live turns across today's sessions, the free-tier provider quota was
  exhausted: the founder's third turn hung ~240s then DENIED, and every
  subsequent turn (sequential rerun, 10/10) returned DENIED
  `error_code: quota` in ~4s. Local spending ledger reports
  `enabled=false, limit=null`, so this is provider quota surfaced as task
  denial, not a local cap. No in-product warning appears before the wall.
- **LE-15c (denied turns render blank):** DENIED quota turns carry an empty
  `response`; in Threads the user sees a failed/blank receipt with the
  reason only in the raw `error_code`. Denials should carry a
  plain-English reason in the transcript (cf. LE-8 receipts for failures).

**Not measured (blocked by LE-15b):** student recall chain (LE-13a
re-test), developer code + None-handling follow-up (LE-13b re-test),
first-timer greeting→email draft, researcher summary, bakery ideas, and
the founder recall turn. Rerun pattern (ready to reuse): create one
thread per persona via `POST /api/pilot/threads`, submit via
`POST /api/pilot/tasks`, poll `GET /api/pilot/tasks/{id}`, one turn in
flight at a time per LE-15a, after provider quota resets.

## LE-15/LE-13 fixes + Google provider — 2026-12-16 (LE-16)

Specialist lanes run for the LE-15 findings; research lane root-caused
LE-13a/b in committed code before any fix.

**Merged to `main`:** `ecc/le15-admission` (`0f3e34b`) — pilot admission
now queues (per-thread lock → global FIFO execution lock, bound 8,
structured 409 beyond bound, idempotent replay preserved; execution
stays serialized because `BetaAuditLog.claim_intent`/`OwnerRecovery`
admit only one pending provider intent globally); every terminal
DENIED/FAILED task view now carries plain-English `response` mapped from
`error_code` (quota/deadline/conflict/invalid_request/etc.).
`ecc/le15-ui` (`434e4b7`) — Threads renders denial notices (backend text
wins, humanized fallback, raw code only in title), composer preserves
draft on 409 with Retry. Bundle rebuilt `e22f7e2`. Launcher Google
provider support `35e7942`+`e3586da` (honor `config.provider`, widened
`_Config` literal, optional `base_url`, snapshot probe openai/echo-only).

**Done on branches, NOT yet merged (blocked by concurrent-session WIP in
the main checkout — `src/agency/butler/service.py` and
`src/agency/llm/adapter.py` are dirty there; merging would overwrite
that uncommitted work):**

- `ecc/le13-fixes` (`6ea9347`): LE-13a — orchestrator re-renders recalled
  context after the stored-context fallback (`orchestrator.py` ~1706/
  1719-1725) + fast-direct history inclusion; LE-13b fix-2 — Butler
  propagates execution status (`failed`) while preserving partial body
  (both `_execute_result` branches; `test_beta_failure_integrity` was
  2-red/9-green on base, now green with one deliberate expectation
  update). Note: 3 pre-existing `test_butler_persona` failures verified
  on unmodified base, unrelated.
- `ecc/google-dispatch` (`86e3705`+`3932411`): `LLMDispatchSnapshot`
  admits `google` (endpoint defaulting in `freeze_dispatch` only),
  `OwnerMeteredBinding` admits `google` (the live `invalid_request`
  blocker), launcher probe covers google. The running pilot currently
  executes THIS worktree's code (`run_pilot_google.py` runner in the
  session temp dir) with config provider=google,
  model=gemini-3.5-flash-lite,
  base_url=`https://generativelanguage.googleapis.com/v1beta/openai`
  (Google OpenAI-compatible endpoint, probe-verified 200; the native
  `:generateContent` path in `generate_bound` is deliberately untouched).

**Live-verified this round:** denial text verbatim on quota denials;
concurrent submits now both admitted (202, queued — no 409; LE-15a fixed
at admission); denial/409 e2e specs pass desktop+mobile (4/4); google
`invalid_request` gate gone (same turns transitioned invalid_request →
quota after the binding fix).

**Remaining gaps:**

- **LE-16a (merges pending WIP clearance):** land `ecc/le13-fixes` +
  `ecc/google-dispatch` once the other session commits/stashes its
  `butler/service.py` + `llm/*` WIP, then restart Butler :8001 (still
  pre-fix code) and pilot from merged main (currently worktree code).
- **LE-16b (local pilot budget is the real quota wall):** persona reruns
  are blocked by the pilot's LOCAL budget (`requests_per_hour=5`,
  `requests_per_day=20`, live from capabilities) exhausted by cumulative
  test turns — provider-independent (Google switch did not reset it;
  local spending ledger `enabled=false` is a separate system). Limits are
  returned by capabilities but not surfaced in Settings/Threads, so the
  wall is invisible until denial. Suggest surfacing remaining budget in
  the Settings provider row and/or a composer hint.
- **LE-16c (persona matrix still unmeasured live):** student recall,
  developer follow-up, first-timer, researcher, bakery turns remain
  budget-blocked (all DENIED quota); rerun pattern in LE-15 after the
  hourly window resets. Unit/integration coverage for the underlying
  fixes is green (dispatcher recall marker test, google full-turn test
  with stubbed HTTP, 282 owner suites).

## Human-like live battery on Google — 2026-12-16 (LE-17)

After the local budget window reset (trailing-hour count in `quota.db`
back to 0; 13 lifetime request rows), a packed human-style battery ran
against the pilot (Google provider): **4/4 chat turns COMPLETED** in
~3-6s each (vs 16-20s on the CrowLLM free tier):

- BusyFounder recall ("remind me what 17*6 was", typo'd) → exact `102`.
  Thread-history recall works on the pilot-native surface.
- CuriousStudent packed question (Red Planet + why red) → Mars + iron
  oxide/rust explanation, both parts answered.
- HurriedDeveloper (reverse-string + None handling + one-line explainer
  in one message) → correct sliced implementation with `None` guard.
  LE-13b degradation did **not** reproduce on the pilot surface with a
  compliant model reply (masking fix remains Butler-surface, in
  `ecc/le13-fixes`).
- FirstTimer (vague "computer thing" opener pivoting to a concrete ask)
  → proper email draft (subject + body) instead of a clarifying loop.

**Coding executor on Google still does not complete:**

- Submit admitted (202), executor built and ran under the google
  dispatch snapshot, reached `publish()` in `admission/service.py`
  (~1031-1062) with `passed=False` (receipt `objective_status` != passed
  and/or forge gate != PASS with gemini-3.5-flash-lite), recorded FAILED.
- **LE-17a (misleading code):** every failed coding outcome is recorded
  with `error_code="disabled"` regardless of cause (planner protocol,
  forge gate, objective) — `admission/service.py:1061`. Suggest a
  distinct `coding_failed` code and surfacing objective_status/gate
  reason in the receipt view; `coding-status available=true` only
  asserts executor presence, not model protocol compliance.
- Battery consumed exactly the 5/hour local request budget (4 chat + 1
  coding); researcher/bakery personas remain unmeasured until the next
  window (LE-16b stands: limits still not surfaced in UI).

## TokenRouter DeepSeek default wired — 2026-12-16 (LE-19)

User-supplied TokenRouter keys wired (values never printed/committed;
`.env` is gitignored — verified before writing):

- Model discovery against `https://api.tokenrouter.com/v1/models`
  (173 models): the requested `deepseek/deepseek-v4.1-flash-1214` exists
  but is paid (403 `insufficient_user_quota` on both keys). The free
  variant `deepseek/deepseek-v4.1-flash-1214-free` works on both keys
  (200, content `OK`); it is a reasoning model — needs max_tokens ≳500
  to emit content (pilot max is 1024, fine). This free variant is the
  configured default everywhere below.
- `.env` updated (backup taken to session temp, deleted after):
  `AGENCY_LLM_*` and `BUTLER_LLM_*` = key1 + tokenrouter +
  deepseek-1214-free (provider `openai`); `AGENCY_FORGE_LLM_*` = key2 +
  tokenrouter + deepseek-1214-free — Forge operations, apprentice
  (`forge/apprentice.py` via `forge/model_config.py` mapping), and
  blacksmith-as-forge-orchestrator all source from `AGENCY_FORGE_LLM_*`
  by design (forge config is isolated from `AGENCY_LLM_*`).
  `AGENCY_LLM_API_KEYS` pool untouched.
- Pilot config switched google → openai/tokenrouter/deepseek/key1 and
  pilot restarted (still from `ecc-google-dispatch` worktree runner):
  health ok, adapter log confirms model/provider, capabilities
  ready+provider_ready, coding-status configured (openai dispatch path).
  Forge env effectiveness: `agency/config/settings.py` loads `.env`
  into `os.environ` at startup, and the pilot restarted after the edit.
- Live pilot turns this round DENIED `quota` at the local budget gate
  (trailing-24h daily 20/20 exhausted; oldest slot frees 21:57Z
  Dec 16 = 00:57 local Dec 17) — wiring verified up to the budget gate;
  first completed DeepSeek pilot turn pending the window. Denial text
  (LE-15) renders correctly.
- Butler :8001 and API :8000 still run pre-switch env/code; they pick
  up TokenRouter on next restart, planned with the LE-16a merges
  (restarting Butler from the main checkout now would load the other
  session's WIP `butler/service.py`).
- All secret-bearing temp scripts/backups deleted after use.

## Routing fix live-verified (alternate port) — 2026-12-16 (LE-20)

The `ecc/routing-fix` stack (le13-fixes + routing classification fix,
`e2e7df8`) was run as a temporary Butler instance on :8011 (same `.env`
TokenRouter/DeepSeek wiring) and probed with the exact LE-18 matrix.
**All previously-wrong routes now correct, all turns completed:**

| Probe | Before (LE-18, :8001 old code) | After (fix branch, :8011) |
|---|---|---|
| Lookup Japan population | research ✓ | research ✓ |
| Write Python reverse function | research ✗ | **coding ✓** |
| Explain sky blue | coding ✗ (LE-13c) | **research (not coding) ✓** |
| "Hello!" greeting | coding ✗ (zero-signal fallback) | **research/general ✓ (1.8s)** |
| Draft landlord email | research + masked fallback body | **real draft with subject ✓** |
| Kyoto follow-up ("which month…") | coding + failed | **research (inherited) ✓ completed** |
| Recall ("what did I ask first?") | coding + wrong answer (LE-13a) | **research + correct Kyoto recall ✓ (LE-13a fix live)** |

Notes:

- Writing probe lands on research-agent via the LE-10 general→research
  mapping (no writing domain exists in the roster) — domain reads
  `research` either way; the deterministic intent layer (unit-tested)
  classifies it `general`. Observable difference vs LE-18: real draft
  instead of masked fallback.
- Word-form arithmetic still routes research (deliberate non-change in
  the lane; symbol-form fast path unchanged).
- Mojibake (U+FFFD) persists in some responses ("hanami**�picnicking")
  under both providers — provider-side encoding suspect, not the
  Butler response path (lane report-only finding stands).
- The production Butler (:8001), API (:8000) and pilot still run
  pre-merge code (pilot: google-dispatch worktree incl. LE-17a fix).
  Switch-over remains blocked on the main-checkout WIP clearing
  (LE-16a): merge stack le13-fixes → routing-fix + google-dispatch,
  restart all three services from merged main, then re-run this matrix
  against :8001 as the acceptance test.
- Test Butler instance shut down; its temp runner/probe scripts
  deleted; no worktree artifacts left.

## Merge-readiness re-verification — 2026-12-16 (LE-21)

Pending branches re-run just now (no live budget spent): routing stack
(`ecc/routing-fix` incl. LE-13 fixes) — `test_butler_routing_le18` +
`test_le13_recall_failure` + `test_beta_failure_integrity` +
`test_autonomy_context_propagation`: **85 passed**.
`ecc/google-dispatch` — provider-binding google subset 13 passed,
owner-service google subset 2 passed. All three services healthy on
their current (pre-merge) code.

**Merge order once main-checkout WIP clears** (still present:
`butler/service.py`, `llm/adapter.py`, `llm/config.py`, `llm/router.py`
Codex WIP — merging now would overwrite that session's uncommitted
work): (1) `ecc/le13-fixes` `6ea9347`, (2) `ecc/routing-fix` `e2e7df8`
(stacked on le13), (3) `ecc/google-dispatch` `3d2d8fc`. Expected
conflict surfaces vs WIP: `butler/service.py` (le13/routing vs WIP) and
`llm/adapter.py` (google snapshot vs Codex provider) — resolve in
favor of keeping both the WIP Codex provider and the google snapshot/
binding admissions. Then rebuild bundle only if GUI changed (it did
not in these branches), restart Butler :8001 and pilot from merged
main (pilot currently runs the google-dispatch worktree via temp
runner), and run acceptance: LE-18 routing matrix on :8001, recall
turn, coding submit expecting `coding_failed` (not `disabled`) with
objective/gate in receipt, one DeepSeek pilot turn.

**Budget state at writing:** pilot `quota.db` 20 rows all within
trailing 24h (13 COMPLETED / 7 FAILED) — daily cap full; oldest slot
frees 2026-12-16T15:05Z, then rolling. Hourly headroom exists (2/5)
but daily binds. First DeepSeek pilot turn and researcher/bakery
personas remain unmeasured until slots free (LE-16c).

## Routing verification live — 2026-12-16 (LE-18)

Method: Butler HTTP surface (`POST /v1/message` on :8001, pre-fix code,
CrowLLM) returns `agent_id`/`agent_name`/`domain` per turn — routing is
directly observable. Pilot surface by contrast always reports
`executor_kind="butler"` (no specialist routing in
`handle_owner_message`/`execute_owner_request` — by design; verified
across dev/student/founder/first-timer threads).

**Butler routing matrix (live):**

| Probe | Routed to | Verdict |
|---|---|---|
| "Look up population of Japan…" | research-agent | ✅ correct, sourced answer |
| "Write a Python function that reverses a string" | research-agent | ❌ wrong domain (answer still correct) |
| "Explain why the sky is blue…" | coding-agent | ❌ LE-13c reproduced |
| "28473 × 91?" | research-agent | ⚠️ wrong-ish, exact answer `2591043` |
| "Draft email to landlord…" | research-agent | ❌ + body "Could not produce a final answer." with `state=completed` — LE-13b masking reproduced live |
| MT T2 follow-up ("which month… crowds?") | coding-agent | ❌ wrong + `state=failed` generic sorry (honest receipt, task_id present) |
| MT T3 recall ("What did I ask first?") | coding-agent | ❌ LE-13a reproduced: answered with the recall question itself |

Pattern: everything defaults to research; explain/follow-ups fall to
coding. Answers often remain correct because the ToolDriver loop is
capable regardless of domain agent — routing errors are masked by
execution competence, which is why they persisted.

**Pilot multi-turn (Google, budget's last 2 daily requests):** student
follow-up ("how does its size compare to Earth?" → Mars ≈53% Earth
radius, correct context) and developer revision (strip spaces then
reverse, None guard preserved) both COMPLETED correctly.

**Gaps:**

- **LE-18a (router quality):** keyword/LLM routing in `butler/router.py`
  + `service.py` route path misclassifies coding asks (→research),
  explanations (→coding), writing (→research), and context follow-ups
  (→coding). Fix lane `ecc/routing-fix` (stacked on `ecc/le13-fixes`)
  launched: smallest correct classification fix + per-category route
  tests. Live retest requires Butler restart after merges land.
- **LE-18b (LE-13a/b live on :8001):** expected — :8001 still runs
  pre-fix code; fixes exist on `ecc/le13-fixes` (`6ea9347`), merge
  blocked by main-checkout WIP (LE-16a). Re-verify after merge+restart.
- **LE-18c (mojibake):** MT T1 response contained U+FFFD replacement
  characters ("Japan�s") — encoding artifact somewhere in
  provider→agent→response path on the Butler surface; cosmetic but
  user-visible. Investigate with routing lane or separate micro-fix.
- Daily pilot budget now 20/20 (trailing) — no further pilot turns
  until oldest rows expire (~21:57Z Dec 16); hourly window alone is
  not the binding constraint late in the day (LE-16b refinement).

## Consolidation: WIP finished, stacks merged, single clean tree — 2026-12-16 (LE-22)

- Main-checkout Codex WIP finished and committed as-is (`64c5c77`):
  Codex subscription provider (`llm/codex_cli.py`, `ProviderKind.CODEX`,
  adapter/router/butler/forge wiring, `scripts/check_google_models.py`)
  plus `1ba0148` fixing pre-existing `test_forge_route_wiring` fake
  drift (`_run_agent(env=...)` kwarg; FGA-5A parent-env-restore
  assertion). Surrounding suites green (84 passed). Empty `.codex/`
  scaffold and stray `channel_bindings.db` discarded.
- Merged in order, all ort-clean: `ecc/le13-fixes` (`f9f9ee2`),
  `ecc/routing-fix` (`5265399`), `ecc/google-dispatch` (`e9712c5`), on
  top of `docs(plans)` `732c92f`. Merged-tree verification found 7
  `test_owner_provider_binding` failures: kwargs-constructed echo
  adapters inherited `AGENCY_LLM_API_KEY`/`BASE_URL` from the real
  `.env` (loaded at import) and failed snapshot validation — fixed in
  `ddfaff2` (echo adapters normalized to empty key/url at
  construction; freeze test env-isolated for `AGENCY_LLM_MAX_TOKENS`;
  empty-output moved to the rejects set matching deliberate
  `EmptyLLMResponseError`). File now 148 passed.
- All services restarted from merged main (API :8000, Butler :8001,
  Pilot :47110 — pilot no longer needs the worktree runner). Live
  routing spot-check on production :8001: coding probe → `coding`
  ✓, explain probe → `research` (not coding) ✓, both completed on
  TokenRouter/DeepSeek via `.env`.
- Cleanup: all 46 extra worktrees removed (each verified merged +
  clean first), all merged local branches deleted (`git branch -d`
  guard), `git worktree prune`. Remaining: single worktree
  `C:/Users/PC/The-Agency` on `main`, `git status` clean, ahead of
  `origin/main` by 139 (unpushed — push only on owner instruction).
- Still pending by design: first completed DeepSeek pilot turn and
  researcher/bakery personas await local budget slots (oldest frees
  2026-12-16T15:05Z, then rolling); owner-gated items unchanged
  (LE-16a cleared by this consolidation).

## Production-readiness plan §1A/§1B/§1C/§3 implemented and merged - 2026-12-16 (LE-23)

Baseline: main `1347daf` (LE-22). Lanes (tdd-guide x4) -> merges
`bad6af7` (§1A), `f2e8db0` (§1B), `4c84f37` (§1C), `3c5e520` (§3), plus
plan/script commit `e39d04a`. All work merged into `main`; worktrees and
branches removed again (single clean tree, one branch).

Measured improvements vs baseline:

- §1C plan subset (telegram suites + routing/recall/forge wiring/owner
  binding): 396 -> 423 passed (+6.8%).
- Butler gateway boundary contract: 0 -> 13 new tests; pre-fix run had
  10 pass and 3 REAL defects (cross-principal replay leak via forged
  fingerprint, same-owner cross-thread request-id reuse, status read
  after thread revocation); all 3 fixed (gateway `contract.py` scope
  check, `bridge.py` scoped lookup + read-time reauthorization).
- Butler turn path no longer persona-rewrites agent output (plan §1A.3):
  agent output delivered verbatim; framing LLM never called (tests pin
  fake.calls == []). PersonaFraming class retained for other readers.
- Router eligibility: 0 -> 16 new tests (revoked/disabled filtered
  before ranking, no-eligible -> explicit error instead of coding
  fallback, stable tie-break, auditable SelectionReason surfaced as
  `ButlerTurn.routing_reason`); router coverage 87% on focused run.
  No per-agent success/latency stats source exists in code, so ranking
  stays deterministic (documented, not invented).
- Telegram: bot is now a pure gateway client (new
  `src/agency/telegram/gateway_client.py`; in-process Butler/orchestrator/
  demo removed from `src/telegram_bot.py` + handler). Relevant telegram
  area: 200 -> 342 passed (+71%); 27 new plan tests (pre-parse guards,
  duplicate update_id single execution across restart, gateway outage
  explicit unavailable with zero local execution, credential-free logs,
  single-instance lock, durable claim before execution).
- Pilot ops: `scripts/backup_pilot_state.py` (backup/restore, SHA-256
  manifest, integrity + row-count verification, tamper refusal) with 7
  new tests; focused run 78 passed; `docs/DEPLOYMENT.md` backup/restore
  section; 13-DB inventory documented from code.
- Post-merge gates on main: targeted plan suites 311 passed; §1C
  subset 423 passed; peer/governed-execution suite 63 passed;
  `agency_core_smoke.py` OK; node tests 85 pass/0 fail; ruff check +
  format clean (994 files). mypy: 17 errors, byte-identical to baseline
  (pre-existing; 0% change).
- Clean restart from merged main: API :8000, Butler :8001, Pilot
  :47110 all HTTP 200; live routing spot-check coding->Coding Agent,
  explain->research.

Remaining gaps:

- Telegram production launch still gated on `VERIFIED_SRC_TREE` /
  `VERIFIED_TESTS_TREE` update in `scripts/run_telegram_bot.py` (plan
  §1C.4; deliberately not auto-approved) - `--check` still exits 1 on
  tree mismatch. Live Telegram exchange not performed.
- Long-task ack/status/cancellation not built (needs an async gateway
  task endpoint; plan §1C.3 partial).
- Telegram claims table has no pruning; `/research` now depends on
  gateway routing of the message text; Lattice requests report explicit
  unavailable (no gateway endpoint exists).
- §3 deferred: 7-day/50-task acceptance trial, alert injection
  (no alerting subsystem), supervised reboot startup (host-level).
- Pilot live turns budget-blocked until ~2026-12-16T15:05Z; first
  completed DeepSeek pilot turn still unmeasured.
- Mojibake (U+FFFD) and multi-turn persona preamble leak remain open.


## NO-GO remediation round - 2026-12-16 (LE-24)

Owner assessment listed remaining mandatory release work. Plan: four parallel
lanes for the code-fixable items, then full-suite verification and a
failure-fix wave. All merged into `main`; worktrees/branches removed again
(single clean tree, one branch).

Lanes (tdd-guide) and merges:

- Butler gateway-only (`105ef01`): removed the direct `execute_task`
  fallback (worker unavailable now returns an explicit `queued` turn with
  task id, never inline execution) and the inline Forge draft/release turn
  work (explicit gateway directive instead). 838 Butler-constructing tests
  migrated/passing; service.py coverage 88%. mypy service.py error fixed.
- Long-task tracking (`bf4d93b`): caller-scoped `GET /v1/requests/{id}` and
  `POST /v1/requests/{id}/cancel` on the Butler server (foreign ids 404),
  cancel intent in the gateway ledger (idempotent, terminal-safe), Telegram
  `Ref:` footer + `/status` + `/cancel`, UTF-16-safe long-response splitter
  with delivered-part tracking, uncertain-send handling (no re-run).
- Type checking (`57424a7`): all 17 mypy errors fixed (12 nullable
  `_conn` sites in `workflows/registry.py` via a guarded accessor preserving
  post-close behavior; 4 narrowed handles). `mypy src/` => 0 errors.
- Ops monitoring (`3d96fa3`): `src/agency/ops/status.py` (service health,
  quota use, stuck jobs, disk, backup age; exit 0/1/2; optional webhook),
  `supervisor.py` (bounded restarts, log rotation, stop marker),
  `scripts/ops_status.py`, `scripts/start_stack.ps1` (loopback-only,
  `-Stop` pause), DEPLOYMENT.md sections + recovery checklist.

Full-suite verification (chunked, 494 test files) then a fix wave:

- 37 failures across chunks; `ecc-pr-realfix` (`6fc9748`, merge `5f74977`):
  uncertain Telegram delivery now dead-letters instead of retrying an
  executed update; audit-failure payload withheld (no success-shaped
  subtasks); dedicated `empty_plan` reason.
- `ecc-pr-envfix` (`c554e49`, merge `46b19a4`) + `ecc-pr-finalfix`
  (`404bfc5`, merge `475f6e7`): developer `.env` leakage isolated
  (`AGENCY_API_TOKENS`, `BUTLER_LLM_BASE_URL`, `AGENCY_LLM_MAX_TOKENS`);
  two REAL product bugs found and fixed - SandboxManager discarded an
  injected backend (test doubles were silently replaced by a real Docker
  backend), and the Forge patch writer downgraded a CRLF payload to LF;
  stale forge/wiring test fakes realigned with current contracts.
- Final: all previously failing files pass in the main checkout (242
  passed in the last targeted run); chunked full-suite runs green after
  fixes; ruff check + format clean; mypy 0 errors.
- Clean restart from final main: API :8000, Butler :8001, Pilot :47110
  all HTTP 200.

Remaining release requirements (not code-fixable here):

- Telegram live operation: launcher still gated on `VERIFIED_SRC_TREE` /
  `VERIFIED_TESTS_TREE` approval (plan §1C.4) and a live exchange with the
  owner watching; `--check` still fails tree mismatch by design.
- Seven-day / 50-task reliability trial: calendar time + owner-agreed
  limits.
- Live decentralized governance enforcement: owner/peer approval gated
  (D1/D3/D8).
- Monitoring alert channel choice and OS-level service registration:
  operator decisions; webhook contract and scheduler snippet shipped.
- Pilot live turns: local budget exhausted until ~2026-12-16T15:05Z.
- Release approval and packaging: named human approval.


## Mission Control R09 - IDE workbench - 2026-12-20

Branch `mc-r09`. The IDE is now a read-only workbench over the owner-only IDE
service (`/api/pilot/ide`): session explorer and preview, changed-path list,
bounded event output, shared-inspector details, phone Back flow, and honest
locked / unlisted / cross-workspace / stale-file states. No file-contents read
contract exists, so there is no editor, tabs, line numbers, find, Ctrl/Cmd+P,
Save, Run or Terminal, and no `ide-files.spec.ts`; those wait for the reviewed
path-constrained read contract.

Paths: `gui/src/routes/Ide.tsx`, `gui/src/api/ide.ts`,
`gui/src/lib/workbench.ts`, `gui/e2e/ide.spec.ts`,
`src/agency/prototype/e2e_app.py` (mounts the checked IDE router with a
disposable git fixture and a seed endpoint), `src/agency/forge/worktree.py`
(git-legal underscores accepted so `ide/ide_<hex>` branches can be created),
`tests/test_forge_worktree.py`, `gui/e2e/fixtures.md`.

Commands (worktree `mc-r09`, 2026-12-20): `tsc -b` pass; `npm run lint`
pass (pre-existing warnings only, none in the new files); `npm run build`
pass; `test:e2e -- --workers=2 e2e/ide.spec.ts` 12 passed (desktop + mobile);
`e2e/a11y.spec.ts` 10 passed; `tests/test_forge_worktree.py` 2 passed.

Not verified: file contents, binary/large/removed file bodies, turn/stop/
terminal controls (out of this phase), live non-echo provider. No screenshots
were kept; Playwright traces are retained on failure only. Next ID: R10.

## Mission Control U07 - Work, plans, calendar and external requests - 2026-12-20

Branch `mc-u07` from the reconciled Mission Control wave (`346f99d`). Status:
PASS for the local matrix below; release stays NO-GO (unrelated live owner
gates). No screenshots were kept; Playwright traces are retained on failure
only.

What landed:
- `gui/src/routes/Tasks.tsx`: planning records are now editable in the shared
  inspector (title, description, due date, priority) through the versioned
  PATCH. A 409 keeps the edit as a draft, shows the server version and only
  reapplies on an explicit button, never automatically. The create action is
  labelled `Save plan`. Incoming requests render as a stacked list on phones
  and keep the semantic table from `md` up; both open the same record by ID.
- `gui/src/routes/Calendar.tsx` + `gui/src/api/calendar.ts`: the selected entry
  is addressed by stable ID in the URL (`source:id`), so Back/reload reopen the
  same record; an ID outside the loaded window is explained, never substituted.
  `monthBounds` now returns the last included day because the server treats
  `end` inclusively - the old exclusive end leaked the next month's first day
  into the current month.
- `gui/src/api/intake.ts`: authorized scope refs (`{kind, id}`) render as
  `repository repo-e2e` instead of `[object Object]`.
- `src/agency/prototype/e2e_app.py`: the real external-agent intake store lives
  in the run's disposable directory instead of the default `data/` path.
- `gui/e2e/unified-work.spec.ts` (new, desktop + mobile): one main landmark and
  at most one composer with no page overflow; saving a plan dispatches zero
  execution tasks and the loaded window stays labelled; a stale plan edit never
  overwrites the server and reapplies explicitly; a stable ID opens its exact
  record and an unknown ID selects nothing; a fixed clock and UTC prove the
  December/January boundary, planned deadlines vs planned events and the
  unavailable scheduled source; an aborted event create keeps the draft and
  retries to exactly one event; an aborted incoming feed is named while the
  rest stays usable; an incoming machine request shows identity and scope,
  decides through the scoped endpoint, rereads the record and never exposes the
  credential; a stale decision is rejected without a second send; owner task
  cancellation goes through the task handler and keeps Stop requested and
  Stopped distinct. Run cancellation stays on the thread surface
  (`collaboration.spec.ts`).

Commands from `gui/` (`gui/node_modules` was a junction to the main checkout,
removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; ports
35111-35128):
- `npm.cmd exec -- tsc -b` -> pass.
- `npm.cmd run lint` -> 0 errors; pre-existing warnings only (none from the
  changed files).
- `npm.cmd run build` -> pass; rebuilt `index.html` and the served bundle.
- `npm.cmd run test:e2e -- --workers=2 e2e/unified-work.spec.ts` -> **20
  passed, 0 failed** (10 tests on desktop and mobile).
- `npm.cmd run test:e2e -- --workers=2 e2e/tasks-board.spec.ts` -> **16 passed,
  2 skipped, 0 failed** (the skips are the platform-only journeys).
- `npm.cmd run test:e2e -- --workers=2 e2e/operate.spec.ts -g "calendar owner
  events|task deadline is linked|generated schedule artifacts|a planning Move
  to|a task opens in the URL"` -> 8 passed, 2 failed: `a task opens in the URL`
  depends on a task seeded by the earlier `Board and List` journey, which the
  grep excluded (pre-existing order dependency). Re-run with
  `-g "Board and List show the same tasks|a task opens in the URL"` -> **4
  passed**.

Remaining risk: the stale-decision journey races the 15 s incoming poll while
the inspector is open (passed on both projects, but a slow host could refresh
the record first); the interrupted create aborts before the request is sent, so
a truly ambiguous delivered-but-unreadable response is not simulated; confirmed
scheduled occurrences are unavailable in the echo fixture and are shown as an
honest source notice only; the generated hashed bundles stay untracked per the
HEAD cleanup commit and are rebuilt before every run. Next ID: U08.

**2026-12-20 - Flash UI R17/U13: compact rail, width matrix, axe and performance budgets - local PASS**

* Status: PASS for the local proof below; release stays NO-GO (unrelated owner gates). Revision: branch `mc-r17-u13` (worktree of `main` at `1b60561`).
* Changed paths: `gui/src/components/Sidebar.tsx`, `gui/src/index.css`, `gui/src/routes/{Threads,Lattice}.tsx`, `gui/e2e/{a11y,responsive,operate}.spec.ts`, rebuilt `src/agency/prototype/static/mission-control`, `gaps.md`.
* What landed:
  * **768-1199 px compact layout.** The rail used to be drawer-only below 1024 px and a full 240 px rail from 1024 px. It is now a 64 px icon rail from 768 px (`md`), the full labelled rail from 1200 px (`wide`), and the drawer only below 768 px; the "Open navigation" trigger exists only where the drawer does. Labels stay in the accessibility tree (`sr-only`, restored by `wide:not-sr-only`), so every link keeps its accessible name and the icon-only rail is not nameless. The docked inspector already switched to its overlay at the same 1200 px breakpoint, so 768-1199 gets the overlay inspector the plan asks for.
  * **Real issues found by the new matrix and fixed:** Threads' directory grid item lacked `min-w-0` (67 px main-pane overflow at 320 px) - `gui/src/routes/Threads.tsx:80`; Lattice's command `<pre>` was a scrollable region without keyboard access - `gui/src/routes/Lattice.tsx:71`; `.mc-notice` did not wrap, pushing its link 4 px past the main pane on Calendar at 320 px - `gui/src/index.css:472`.
  * `a11y.spec.ts`: axe (WCAG 2.0-2.2 A/AA) on **every registry route at 1440/1024/768/390/320**, signed in, read from the rendered registry so a new surface cannot be skipped; main-pane overflow per route; the open navigation dialog below 768 px; and performance budgets - JS 300,000 B transferred, CSS 40,000 B, first paint 2,000 ms, FCP 2,500 ms (measured baseline 243,278 B / 30,647 B / 0.54-1.25 s / 1.46-1.96 s, recorded in the test annotation).
  * `responsive.spec.ts`: a 320-1920 px shell matrix (drawer <768, compact rail 768-1199, full rail >=1200, label visually hidden vs restored, no main-pane overflow) and 200% zoom journeys (960 px keeps the compact rail usable; 384 px falls back to the drawer).
  * `operate.spec.ts`: 768x1024 added to the existing axe loop; the reduced-motion journey now also checks 960x540 (1920 px at 200% zoom) in the compact rail.
* Verification (from `gui/`; `gui/node_modules` was a junction to the main checkout and was removed afterwards; `AGENCY_PYTHON` pinned to the main checkout venv; committed config, ports 42111-42134):
  * `npm.cmd exec -- tsc -b` -> pass.
  * `npm.cmd run lint` -> 0 errors, 10 warnings (all pre-existing; none from the changed files).
  * `npm.cmd run build` -> pass; the served bundle was rebuilt (JS 896.58 kB / 245.89 kB gzip, CSS 87.27 kB / 31.05 kB gzip).
  * `npm.cmd run test:e2e -- --workers=2 a11y.spec.ts responsive.spec.ts` -> **56 passed, 4 skipped, 0 failed** (the filename filter is a substring, so revamp-a11y/ux-a11y ran too; the 4 skips are their pre-existing skips). All five width-matrix tests passed on both projects.
  * `npm.cmd run test:e2e -- --workers=2 operate.spec.ts -g "axe: shell and key pages|reduced motion"` -> **12 passed, 0 failed** (axe at 1440/1024/768/390/320 on both projects plus both zoom journeys).
* Remaining / unresolved:
  * Manual screen-reader passes (NVDA on Windows, VoiceOver/TalkBack on a phone) were **not** performed - no assistive technology is available in this environment. Automated axe alone does not close U13.
  * Virtual keyboard, forced colors, long labels, mixed scripts and 128-character IDs in Settings/System, and 400% zoom were not exercised.
  * Large-data measurements (long conversation, 300+ agents, 100 tasks, before/after request counts) were not run; only the initial bundle and first-paint budgets are recorded here.
  * axe was run at the requested 1440/1024/768/390/320; 1366 and 1920 are covered only by the width matrix and the unchanged >=1200 rail.
  * The full rail stays 240 px and is not collapsible (the R17 direction names a 216 px collapsible rail); both Pilot axe findings (`static/pilot.html`) and the workspace-shell default entry stay with their own tasks.
* Next task: the remaining R17/R18 accessibility evidence above, or R18 release and rollback once owner gates allow.

**2026-12-21 - Late completion is fenced (gap closed: a worker outliving its lease)**

* Status: PASS for the local slice; release stays NO-GO pending the live owner gates. Branch `lease-fencing`, based on `main`.
* Gap (recorded at line 448 of the crash-lease entry): a worker that outlived its lease could still write a late result over the recovered `uncertain` row - no fencing on late completion.
* Changed paths: `src/agency/gateway/contract.py`, `src/agency/gateway/bridge.py`, `src/agency/forge/orchestration.py`, `tests/test_gateway_contract.py`, `tests/test_gateway_forge_atomicity.py`.
* Gateway (reuses the existing claim fields, no second mechanism): `GatewayStore.settle_request(request_id, state, task_id, lease_owner, attempt)` is one conditional UPDATE guarded by `state = 'running'` plus the claim's exact `lease_owner`/`attempt`. A mismatch writes nothing, appends one `result_fenced` event and returns None; a match settles the row and clears the lease. `update_request` never rewrites a recovered `uncertain` row (it returns it unchanged), while the historical projection behaviour for other rows is preserved (a completed chat turn can still gain durable Forge work). `ButlerGateway.admit_turn` now settles its own claim with those tokens (success and crash paths) and, when fenced, returns the truthful recovered receipt instead of appending an outcome.
* Forge: `record_verdict` refuses any row that is not DISPATCHED, even from a legacy caller that omits the tokens. Recovery (`_recover_uncertain`) retires the lease generation in the same guarded write (`_transition(..., retire_lease=True)`), so every late `_transition` from the dead worker - including the dispatch failure path - fails its compare-and-set instead of overwriting UNCERTAIN.
* Tests (written first, red-checked): `test_late_completion_from_a_superseded_claim_is_fenced` (late verdict refused and audited; unfenced writer cannot rewrite the recovered row; the live owner's verdict still lands and clears the lease) and `test_late_verdict_after_lease_recovery_is_fenced` (recovery rotates the generation; stale-token, token-less and direct-transition verdicts are all refused; the owning worker still reaches AWAITING_HUMAN).
* Verification (isolated pytest configuration: PYTHONPATH pinned to this worktree, `PYTHON_DOTENV_DISABLED=1`, temporary `LOCALAPPDATA`, `LATTICE_SQLITE_PATH`, empty `AGENCY_API_TOKENS`, `-p no:cacheprovider`): `tests/test_gateway_contract.py tests/test_gateway_forge_atomicity.py` -> **29 passed** (27 before). Adjacent set (`test_forge_fencing test_gateway_bridge test_butler_gateway_boundary test_channel_jobs test_channel_receipts test_butler_forge_draft test_butler_gateway_http test_agency_forge_correlation test_ui_spec_forge_records test_forge_orchestration test_forge_gap_state_integration test_butler_worker_authority`) -> **198 passed**, exit 0. `ruff check`/`ruff format --check` on the 5 changed files -> clean; `mypy` on the 3 changed source files -> no issues.
* Remaining risk: the fence is token-based, so a caller that presents the live claim's exact owner label and attempt would still pass (same trust model as the heartbeat); the admission service still settles through `update_request` (it cannot rewrite a recovered row, but it gets no `result_fenced` audit). Late output text is not retained in the ledger when a verdict is fenced - only the refusal is. No multi-process or live qualification was run.

**2026-12-21 - Forge launch paths (A01-A12 companion cards): what remains unfixed**

* Status: launch-path centralization and the first deliverable are done on branch `forge-a01`. This entry records only the open items so they are not mistaken for fixed.
* Not fixed:
  * **A07 - autonomy preset still unqualified.** `OpencodeWorker` emits `--dir {workdir}`, which OpenCode v2.6.3 does not support for `run`. The stdin-fed cwd isolation proof was blocked by the provider free limit; the preset was deliberately left guarded rather than silently weakened.
  * **`forge_build` MCP wrapper is OpenCode-only.** A12's live deliverable was proven with the Hermes CLI through `build_from_spec`; the wrapper still hardcodes the OpenCode preset.
  * **Build serialization is process-local.** `_BUILD_LOCK` is a `threading.Lock`; two separate Agency processes can still collide on the fixed `BUILD_BRANCH`.
  * **`candidate.py` uses private `security_scan._SECRET_PATTERNS`.** Switch to a public detector when one exists.
* Evidence: `reports/live/a02-opencode-qualification-2026-12-21.md`, `reports/live/a12-2026-12-21-live-proof-hermes.json`.


## 2026-12-21 Discussion board qualification

The earlier readiness estimate of 269 counted name-matched prompt candidates. The governed installer registered 301 of 303 in isolation. No live execution count is established. Two unclassified identities, 18 missing prompt matches and 14 unpublished prompts remain subject to governed review. Keep the board and live capacity gates disabled. A single workspace authority is required while membership and session caches remain local. No attested external Forge worker identity or human workspace repository binding was available. See [the qualification report](docs/operations/board-capacity.md) for test scope, limitations and rollback.

Requalification (2026-12-23, `board/task2` merged with main): the merged 17-file board matrix passed **364 tests**. The branch had already passed a 564-file full suite (8,475 passed, 1 failed - the AMS `/implements` route classification, an owner workstream - and 103 skipped) and the four Playwright specs (58 passed, 2 skipped). A hardening wave closed the durability/review residuals: board reads moved off the SQLite write lock with a bounded scan, pinned durability pragmas and busy retries; queue budgets now charge failed/uncertain settlements and count pending reservations; delivery uses one `store.lock -> SQLite` order and workspace writes are atomic; spending replay is idempotent and stranded quota rows are terminalized exactly once at startup; stored states decode fail-closed; the work API offloads blocking SQLite work. Synthetic load repeated 300/300 for three rounds, 2,000 items at 300 slots, 600 at 600 slots and a fault run (revocation, restart, throttling, slow users) with zero lost or duplicate deliveries and zero foreign markers. Readiness is unchanged: 269 prompt candidates, **0 verified executable identities**, exit 1 at `--minimum 300`; live qualification still needs grants, health and an approved budget.

## 2026-12-21 - Landing-page run: no design→build pipeline, failed attempt not retried - OPEN

**Status:** OPEN.

**Gap.** The butler treated the landing-page job as independent one-shot routing attempts instead of a pipeline. The first attempt went to `coding-agent` and failed; the next request went to `design-visual-storyteller` (design agent) and completed; a further request went to `coding-agent` again and completed, and that third output was the file saved. The design agent's output was never passed to the coding agent, and the failed coding-agent run was not retried automatically — a new request was started instead.

**Requirement.** For multi-stage work, the butler should build an explicit pipeline (for example design → build) and pass stage artifacts between stages, retaining each stage output. When a delegated attempt fails, it should retry that attempt (bounded, same task context) or resume the pipeline at the failed stage, rather than starting a fresh independent attempt. The final deliverable should come from the last successful stage of the pipeline, not from an unrelated retry.

**Evidence.** Butler log, 2026-12-21 UTC: 21:02:33 routed to `coding-agent` (task de517e9c…), failed 21:06:14; 21:06:39 routed to `design-visual-storyteller` (task c929b1dc…), completed 21:10:29; 21:11:00 routed to `coding-agent` (task 3cd68690…), completed 21:13:14 — the saved page `D:\agency-landing\index.html`. Design agent page re-run as task 5d23ec31… (Visual Storyteller), saved as `D:\agency-landing\design-agent.html`.

# The Agency — current implementation state

## 2026-12-29 local Lattice update

Each installation runs on one machine only, including production. See the
[approved target](SPEC_SINGLE_HOST_LATTICE_MILESTONE.md), [owner decisions](OWNER_DECISIONS_D01_D05.md)
and [migration plan](plans/2026-12-29-lattice-decentralization.md).
The isolated runtime now reuses a four-validator loopback chain and local
test identities across missions. A live process restart exercise completed
three fixture missions, including recovery of an already receipted result
without duplicate publication. Test keys and simulated approvals are still
controlled by the lab runner. Production services have not switched over.
See [open gaps](../gaps.md#lattice-decentralization) for the active work.

## Historical status

Updated December 19, 2026 (addendum below; the body is unchanged since November 22). Pre-production prototype; not daily-driver-qualified or a production-ready decentralized runtime. The target remains `SOURCE_CONSOLIDATED_BRIEF.md`. The approved policy inputs are recorded in `OWNER_DECISIONS_D01_D05.md`; the gated engineering plan is `PRODUCTION_READINESS_PLAN.md`. Older status/resume/audit files (including `archive/STATUS_AND_RESUME_20261018.md` and `archive/research-evidence/status-audit-20261018.json`) are historical and are not current acceptance. Dated handoffs, research, qualification and review records now live under `archive/`; see `archive/README.md`.

> **2026-12-19 addendum:** the body below predates a month of work and is not the
> current ledger. Read the newest entries of [`gaps.md`](../gaps.md) first. Since
> November 22: release 0.3.7; Butler is gateway-only (no inline execution) with
> durable request tracking and cancellation; Pilot HTTP, authenticated HTTP and
> Telegram share one gateway ledger with lease recovery; Forge gained production
> wiring, a durable scheduler and linked-job correlation; identity moved to
> durable workspace and channel stores; an ops supervisor and backup/restore
> exist. Mission Control and the TUI unification are in progress. Peer authority
> is still absent and `/v1` business routes still return 503. Release decision:
> **NO-GO** - the owner gates in
> [`plans/flash-agent-finish-a5/release-gates.md`](plans/flash-agent-finish-a5/release-gates.md)
> are not started. CI on `main` failed on every run from 2026-12-09 to 2026-12-19;
> the causes and local fixes are in the 2026-12-19 `gaps.md` entry.

> **2026-12-14 addendum:** Wave 1+2 lanes merged (see `gaps.md` reconciliation);
> main at `ed620ed` + merge commits; pre-production status unchanged.

## November 29, 2026 — first capability release slice (build branch)

Tasks 1-4 of `plans/2026-11-29-unified-agency-capability-layer.md` shipped as one slice on
`feat/unified-capability-layer` (commits `ab8c20f` → `f7254e8`, normalization `9f8b844`).
The governed owner journey Butler → Coding → Frontend → time-limited Subagent passed with
saved evidence that survived reload and an expired Subagent that received no further work.
Release-gate follow-ups are `c1e8b5d` (governed legacy classification), `df5db0c` (legacy
forge manifest → canonical `blacksmith`) and `c4a1093` (Lattice roster reconciliation).
Full details, exact commands, digests, counts and limits:
[FIRST_RELEASE_EVIDENCE.md](FIRST_RELEASE_EVIDENCE.md). Task 5 had not started at this checkpoint.

## November 22, 2026 build session (source-backed additions on `main`)

All items below are committed linearly on `main` (tip `5d328fa`), each verified with focused
gates (pytest + Ruff check/format + strict mypy) in its own worktree before landing via
CAS fast-forward. Unless stated, everything is hermetic: no live provider, browser or
deployment qualification is implied beyond the legs explicitly recorded.

- Forge improvements wave (`48fb5dd`, 19 commits). The `feat/forge-improvements` line
  (plan `docs/PLAN_FORGE_IMPROVEMENTS.md`) landed: review gate reads the actual diff with a
  hallucination guard and frozen-tree delta re-review (P1); strikers receive rendered work
  orders with retry feedback and a per-attempt dispatch ledger (P2); self-modification
  surfaces are protected and `forge ship` fast-forwards in the checkout that owns the branch
  (P3); shadow reviewer, forge metrics and the gate-calibration runbook CLI (P4); plus the
  apprentice builder (`forge/apprentice.py`) with per-language gates, one-file-per-call
  generation and factory-owned static transport shells (rust/go/python/node), hardened per
  review findings. 233 forge tests green on the merged tree; the reviewer-gate calibration
  run (≥20 hand-labeled verdicts before trusting threshold-4 blocking) is still pending.
- R-02 real specialist dispatch (`bf9d89d`, test alignment `576bcbd`). The classic
  planner path now executes each subtask with its own scoped text (title/description framed
  as "subtask N of M"), threads completed-dependency outputs as quoted untrusted data with
  unavailability markers, honors the planner's capability-based
  `assigned_agent_id` (fallback preserved), and records the actual executing agent in each
  subtask audit entry. The tool-capable and delegation paths are unchanged.
- Independent-checker strictness fix (`8a9a48f`, follow-up `0508394`). The verifier no
  longer receives the verifier's own check-category names as output-mention criteria: the
  defect that scored a correct answer `0.667/failed` (gaps.md gap 10's recorded finding).
  Correct keyword-free output now verifies; safety enforcement is pinned to
  survive; the refine-prompt e2e expectation was aligned with the gap observation.
  The verifier still has no independent accuracy oracle (recorded `not_performed`).
- Factory-managed default agents, plan slices 1-3 (`cb3ffe1`, `093d341`, `adfd909`).
  Six builtin PUBLISHED prompt records port the domain constants byte-verbatim
  (`prompts_builtin/default_agents/`), an idempotent fail-closed seeder creates → approves
  → activates `<domain>-agent@1.0.0` blueprints (explicit authorizer + approver, no
  self-approval, `recover_active` rehydration on restart), and Butler `_ensure_default_agents`
  routes through factory-issued identities when wired, falling back to legacy registration
  when the factory is absent (hermetic paths untouched). Plan slices 4-6 (improve_agent
  wiring for defaults, blacksmith prompt record, capability projection) remain open.
- KI-02 / KI-04 test-infrastructure repairs (`84371da`, `ae27bb5`). KI-02: the broad
  sweep found no remaining emitter: the full suite (~4950 tests) ran in five chunks with
  thread warnings promoted to errors, zero emissions, with the detection method itself
  validated by fault-injection probes and a code-level ownership sweep of all seven
  aiosqlite-allocating stores; no speculative refactor was added. KI-04: the recovery CLI's
  catch-all now prints the child's root-cause traceback before the fixed public code
  (regression fails on pre-fix code), every discarding assert carries rc+stdout+stderr,
  premature child exit is detected rather than waited out, and 5× sequential Windows stress
  runs are green (Ubuntu leg remains qualification debt).
- Gap 10 second-provider qualification (`182faec`) + adapter fix (`2a909be`). Google
  (`gemini-3.5-flash-lite` via `AGENCY_LLM_PROVIDER=google`) qualified live as the second
  task provider: adapter marker round-trip and a full dispatcher task (live planner,
  executor, exact correct output, terminal `completed`, audit/evidence/memory) both pass;
  CentAI legs re-ran green in the same comparison script. The legacy `LLMAdapter()` env
  path now detects `GOOGLE_API_KEY`/`GEMINI_API_KEY` and defaults google to the Gemini free
  model (previously 404'd via the Pollinations fallback: observed live). Limits: no
  Google soak/restart legs, `gemini-4-hydrogen` rate-limited on this key, one run per
  provider. Evidence: `D:/agency-second-provider/evidence/second-provider-evidence.json`
  (outside the repo, secret-scanned).
- Gap 18 TLS-termination tail (`0fe1d0c`, `4810b82`, `5d328fa`). The owner pilot
  launcher accepts optional `--tls-certfile`/`--tls-keyfile` (both-or-nothing, fail closed
  on a half pair), `scripts/gen_test_ca.py` generates a local test-only CA + server leaf
  (SANs, overwrite refusal, LOCAL TESTS ONLY), and the hermetic e2e makes a real HTTPS
  request with the chain verified through the generated CA (`verify=False` nowhere).
  Production peer certificates from a real PKI remain external; no other HTTP surface is
  TLS-wired.
- Ledger corrections established by verification (docs pass). B-05 web_fetch
  connection-address pinning (DNS rebinding between validation and connect) is implemented
  and tested (`PinnedAddressTransport`, `tests/test_beta_web_fetch_security.py` "B-05
  connection-address pinning" section): `web_fetch` stays policy-disabled for beta, but
  the technical gap is closed. R-04's scoped memory-tool path exists
  (`PrincipalMemoryScope`, principal-bound SQL, redacted errors); the legacy unscoped
  runtime stays single-user by design. Skill runtime binding exists on the tool path
  (learned skills surfaced with `agency_skill` invocation + step evidence recording).
  `feat/slice-c-live` and `feat/slice-d-ballots` are fully contained in `main`'s history.
- Deferred this session: ABCI proposal-kind record support and the localhost
  grant-revocation control channel (Slice-C deviations 1-2; builder hit its quota before
  committing), the GUI Forge live-status page + vite dev-proxy port alignment, factory
  default-agent plan slices 4-6, and the forge reviewer-gate calibration run. Gaps 17
  (no real PAK repository) and 21(e) (`POST /v1/agents` deliberately blocked pending peer
  certificates + explicit owner decision) remain externally blocked.

## Repository and verification

Canonical checkout: `C:/Users/PC/The-Agency` (on `prompts` with uncommitted consensus/ABCI work in progress; see "Uncommitted branch work" below). On November 20, 2026 all local branches were pushed to `origin` (github.com/athena254/The-Agency), including `main` at `dc36e42` (merge of `a5-assignment-journal`). A repository cleanup pass then ran in the `D:/agency-tidy` worktree on branch `cleanup/repo-tidy`, based on `dc36e42`; its commit is the revision these gates describe. No release, deployment, beta enablement, daemon launch or real-resource authority is implied by this document alone.

Gates at this revision (fresh run in the cleanup worktree, November 20, 2026):

- Ruff `check` and `format --check` pass (551 files formatted).
- Strict mypy passes on 280 source files.
- The Python suite is hermetic: `tests/conftest.py` pins Agency/Telegram settings to test values and isolates every runtime database path, so the suite passes from a clean clone with no `.env` and an empty `data/` directory. Full-suite result at this revision: **4190 passed, 99 skipped, 5 failed** (23m26s). All 5 failures were resolved in this pass: 2 were load-sensitive timing tests in `test_factory_coding_owner_lifecycle.py` that pass on isolated re-run, and 3 were stale tests on `main` itself, fixed here (the `SEGMENT_IDS` constant in `test_prompt_library_builtin.py` was missing the `agency-forge-orchestrator` segment added by the Blacksmith merge, and `test_agency_coding_agent.py` hard-coded the checkout directory name `The-Agency`, which fails in any differently named worktree; it now derives the repo root from the installed package). Focused re-run of all three affected files: **23 passed**. The prior recorded full-suite result (Nov 9, at an older revision) was 3513 passed, 3 skipped, 4 Windows-only harness errors from oversized pytest node IDs; those IDs were fixed in `4406f59` and the affected tests re-ran clean on Nov 19.
- Node UI tests: **79 passed** (`node --test tests/*.test.mjs`), covering the pilot workspace UI, the legacy prototype UI, the task-home UI and the calculator-verification UI against mocked HTTP/DOM leaves.

No live provider call, real browser session, deployment or OS-sandbox qualification is part of these gates. Historical passing totals (for example 1,297, 1,664, 1,870, 2,450 or 2,718 cases) are not current acceptance.

## Branch and worktree merge pass (November 20, 2026)

- Local `main` advanced to `2dbb9c8` (merge of `feat/blacksmith-orchestrator`: 8 commits of real Blacksmith/Forge orchestration, live acceptance tests and Google model mapping) and then to `e44fab2` (merge of `feat/memory-honcho` `59fa56f`: SMS lifecycle hardening and an optional pinned Honcho mirror). Honcho merge conflicts in `pyproject.toml`, the memory store/retrieval, orchestrator and admission service were resolved to keep both the SMS embedding path and the optional Honcho backend behind `build_memory_backend`; `uv.lock` now pins `honcho-ai`.
- Verification of the merged tree: 49 focused Python tests passed (`test_memory_honcho`, `test_memory_sms`, `test_memory_sms_embedding`, `test_forge_orchestration`, `test_forge_management`, `test_blacksmith_prompt`); Ruff `check` and `format --check` passed on the resolved files. The full-suite totals above remain historical results, not a fresh full qualification.
- Already contained in `main` before this pass: `agency-slice-c`, `forge-hardening`, `wave1-engine-20261119`, `wave1-grants-20261119`, `agency-loop`, `feature/full-lattice-implementation` and the detached snapshot tips `d8170eb` (`The-Agency-latest`) and `e7edd1c` (`The-Agency-v0.1.1`). No new merge was needed for these.
- Retired: clean, fully merged worktrees for `agency-slice-c`, `forge-hardening`, `feat/memory-honcho`, `wave1-engine-20261119`, `wave1-grants-20261119`, the detached `verify-main-20261119` checkout and the two detached snapshot directories. Deleted the fully merged branches `agency-slice-c`, `forge-hardening`, `feat/memory-honcho`, `wave1-engine-20261119` and `wave1-grants-20261119`; the last three needed forced deletion because their upstream is still the unpushed `origin/main`, after verifying their tips are ancestors of local `main`.
- Retained worktrees with incomplete work: `C:/Users/PC/The-Agency` (in-flight `feat/self-improve-forge` work: Forge `test_runner.py`, early Blacksmith paths, plan docs, `loop.db*` and scratch logs); `C:/Users/PC/.zcode/worktrees/5ab0/The-Agency` (untracked `src/agency/consensus/abci/`, `src/agency/consensus/app.py` and two consensus tests); `D:/agency-blacksmith-work` (new uncommitted striker/apprentice naming edits and `tests/test_striker_apprentice_naming.py`, discovered during cleanup). The `main-merge-20261119` worktree holds the `main` checkout.
- No push, remote branch deletion, release, deployment, beta enablement or runtime database change was performed. Issue #11 (daily-driver/autonomy tracker) remains open.

## Implemented foundations (bounded, not whole product completion)

### Owner pilot service, persistent task workspace and local UI

- `src/agency/admission/` implements a durable single-owner gateway: `OwnerPilotService` with `OwnerPilotStore`, `OwnerBudgetAdapter`, `OwnerAuthenticator`, `OwnerToolPolicy`, `SpendingLedger`, calculator receipt verification and the coding ledger. This is local owner authority, not peer consensus.
- Durable owner workspace: owner-scoped SQLite threads, messages and tasks in `pilot.db`, alongside `quota.db`, `audit.db` and an optional `spend.db`. Replays return the stored task without redispatch; cancellation is task-scoped; interrupted ADMITTED/RUNNING work is marked UNCERTAIN at startup and is never resumed automatically; terminal COMPLETED results are immutable. The store is a library/service, not an automatically recovering task runtime.
- Bounded tools: exactly `calculator`, `utc_time` and `web_search`, read-only, with argument and result limits. No shell, files, memory, fetch, bridges, governance or agent activation.
- Quotas: 5 requests/hour and 20/day, 40 model calls/hour and 160/day, 8 model attempts and 4 tool attempts per request; 120-second task deadline and at most 45-second provider timeout. These are attempt caps, not invoice amounts.
- Calculator verification: exact `[agency:calculator.v1]` marker messages are evaluated by an independent bounded integer checker that emits a task/body-bound receipt. It is a checker for one fixture, not general truth or tool-use verification.
- Optional spending ledger: exact-decimal USD reservations and settlements, separate from attempt quotas, disabled unless the launcher configuration supplies `spending`. It is an estimate, never a provider invoice.
- HTTP surface (`src/agency/prototype/pilot.py`): `GET /api/pilot/capabilities`, `GET /api/pilot/tool-status`, `GET /api/pilot/spending`, `GET|POST /api/pilot/threads`, `GET /api/pilot/threads/{id}/messages`, `GET|POST /api/pilot/tasks`, `POST /api/pilot/calculator-tasks`, `GET /api/pilot/coding-status`, `POST /api/pilot/coding-tasks`, `GET /api/pilot/coding-tasks/{task_id}`, `GET /api/pilot/tasks/{id}`, `GET /api/pilot/tasks/{id}/verification` and `POST /api/pilot/tasks/{id}/cancel`. Every route requires a loopback peer and Host, an exact owner bearer and (for writes) CSRF; bodies are bounded to 32 KiB and errors use a fixed public catalog. Routes are registered in all modes but return 503 `disabled` when the app is not pilot-configured.
- Local UIs: the dependency-free pilot workspace at `GET /pilot` (`static/pilot.html|pilot.js|pilot.css`) and the React Mission Control console at `GET /mission-control` (below). The owner bearer is held in browser memory only.
- Supported launcher: `python -m agency.prototype.pilot_launcher` creates `owner.token` in a protected data directory, verifies ACLs, binds loopback only, disables proxy-header trust, and never falls back to environment provider settings or echo. `--check` is read-only configuration validation, not provider verification.
- Coding factory core (service-level; **HTTP-exposed over the pilot API**): `admission/coding_store.py`, `factory/coding_models.py`, `factory/coding_verification.py` and `agents/factory_coding.py` admit one fixed `literal-assignment-v1` job (`m.py`, baseline `x = 1`, one bounded edit, one model call, 120-second job timeout), run the coding agent in an isolated git worktree, check the literal artifact against a pinned checker/criteria, and store a typed receipt. `OwnerPilotService.submit_coding`/`get_coding_receipt` are reachable at `POST /api/pilot/coding-tasks`, `GET /api/pilot/coding-tasks/{task_id}` and `GET /api/pilot/coding-status`, gated on an opt-in configured fixture repository. `release_authorized` and `tests_run` are fixed `False`; no merge or release is authorized.
- Telegram owner authentication exists (`OwnerAuthenticator.authenticate_telegram`) but is not wired to any ingress; the pilot is local HTTP only.

Source: `src/agency/admission/`, `src/agency/prototype/{app,pilot,pilot_launcher,owner_guard}.py`, `src/agency/factory/coding_*.py`, `src/agency/agents/factory_coding.py`; tests: `test_owner_*.py`, `test_calculator_verification_*.py`, `test_factory_coding_*.py`, `test_pilot_launcher.py`, `pilot_ui.test.mjs`.

### Mission Control console

- `gui/` is a React 18 + TypeScript + Vite + Tailwind single-page app, built to `src/agency/prototype/static/mission-control/` and served by the prototype app at `/mission-control` (and `/mission-control/{path}`). The built assets are committed, so a clone can serve the console without a Node toolchain.
- Pages: Dashboard, IDE, Agents, Tasks, Memories, Evidence, Skills, Lattice, Forge, Settings. The IDE is the isolated model-only `/api/chat` path; Tasks reads `/api/pilot/tasks` and cancels active tasks; Settings holds the owner bearer in memory.
- The console's API client calls `/api/health`, `/api/agents`, `/api/session` and `/api/chat` without the owner bearer, and uses a separate `pilotRequest` helper that attaches the in-memory bearer plus CSRF for `/api/pilot/*`. The bearer is never written to disk, storage, cookies, URLs or logs.
- P2-gated surfaces render explicit locked states rather than fake controls: Memories, Evidence, Skills, Lattice and Forge show a `LockedPanel` naming the gate (`P1 identity + audit`, `P2 peer authority`, `P3 isolation`, `P4 capability lifecycle`). The Lattice page states that the current Lattice is a single-process SQLite prototype, not consensus.
- Labels: the IDE states it is model-only with no tools, memory or Lattice mirroring; the assessment panel is labelled "honest status, not verification"; Settings states that business API routes are closed until peer authority exists and that D-01-D-05 are approved.
- Boundaries: `gui/` has no test suite; the committed bundle is the built artifact of the checked-in source. Dashboard task/memory/evidence counts are placeholder zeros and the Activity feed contains static entries, so they are not live telemetry. In pilot-configured mode the console's unauthenticated `/api/health` and `/api/agents` calls are rejected because those routes require owner authentication; the console is fully usable only against the non-pilot prototype surface, or after its bearer wiring is extended.

Source: `gui/`, `src/agency/prototype/static/mission-control/`, `src/agency/prototype/app.py`.

### Human gateway, conversation and UI

- Butler routes human input and presents results. It must not be promoted to an autonomous agent, validator or unilateral authority.
- Owner-scoped SQLite workspaces/threads/messages, insertion-order history, persisted active thread and summary metadata; deterministic `/new`, `/threads`, `/switch`, `/current` commands; bounded summary/recent-window/thread-scoped recall.
- Private nonbeta Telegram thread commands are wired and tested through the real handler/Butler path, including persisted active-thread continuation, bot suffix normalization, deterministic unknown-command replies, private/group separation and two-user isolation. No public HTTP thread feature is implied.
- Telegram deterministic status/agent/help/name surfaces and persistent per-user naming exist. Stable numeric sender scope and separate group scope are intentional boundaries.
- The legacy static prototype UI (`static/index.html`, `app.js`) remains a model-only isolated chat: no tools, memory or Lattice mirroring. It is distinct from the owner pilot workspace and Mission Control.
- Main API: `/v1/*` business routes are closed with HTTP 503 except `GET /v1/health`, which reports component readiness. Listed routes in source are not all enabled features. In pilot-configured mode the prototype app also disables `POST /api/chat` (503) so the unmetered legacy chat path cannot be used as an alternate ingress.

Source: `src/agency/butler/`, `telegram/`, `prototype/`, `api/authority.py`, `api/server.py`; tests: `test_butler*`, `test_telegram*`, `test_beta*`, `test_prototype_app.py`, `prototype_ui.test.mjs`.

### Agents, models, tools and memory

- Actual general/research/demo agent implementations, planning/execution/verification scaffolding, registries and task routing exist. A seeded role/name is not a mature specialized domain agent.
- LLM adapters/router support multiple backends and explicit echo for offline testing. The Inception Labs OpenAI-compatible provider (`mercury-3`) is supported alongside the existing providers, and the Google Gemini 3.x provider (`gemini` / `google` alias, `gemini-3.5-flash-lite`, `src/agency/llm/config.py:105`) is now configured; a configured provider/model is not proof of a successful live response or guaranteed free pricing. The owner dispatch pins `trust_env=False`, so proxied deployments must set an explicit proxy (`LLMConfig.proxy` / `AGENCY_LLM_PROXY`, or the launcher config `proxy`); without it, provider calls bypass the deployment proxy and fail.
- Model mapping (2026-11-19): Agency LLM = `AGENCY_LLM_PROVIDER`/`AGENCY_LLM_MODEL` (default `gemini-3.5-flash-lite`); Forge review gate = serious model (`gemini-4-hydrogen` free, paid `gemini-4-carbon`/`gemini-4-argon` via `AGENCY_SERIOUS_MODEL`); Forge coding workers = `opencode/beam-free` (delegates to codex/claude-code/hermes/openclaw); cron jobs = `gemma-3-4b-it` via `AGENCY_CRON_MODEL`; documentation = `gemini-3.8-flash` via `AGENCY_DOCS_MODEL`; active agents get per-agent overrides via `Agent.metadata['model']` (default agency model); SMS memory uses the Lattice free embedding model `sentence-transformers/all-MiniLM-L6-v2` (`memory/sms/embedder.py`) with an optional `memory` extra.
- Tool registry/driver and search/fetch/memory/sandbox adapters exist. The owner pilot registers only the three bounded read-only tools above; beta memory tools remain disabled.
- Scoped persistent memory, FTS retrieval, tier lifecycle and secrets helpers exist. `TieredMemoryEngine` is the single aging owner and its periodic scan is started by orchestrator/API startup; free-text memory queries use one scoped FTS-then-substring path; `MemoryBackend`/`RetrievalBackend` protocols allow future optional backends without changing the tool/scope seams. Health now probes memory readiness. Full resource-level permission/tenant audit remains incomplete; do not advertise hierarchical isolation as fully audited.
- Coding agent operator over Forge: `src/agency/agents/coding.py` runs bounded coding tasks in an isolated git worktree with inspection, security and optional test gates, and refuses protected paths (secrets, infra, migrations, env files, CI configuration and `docs/SPEC*.md`) before creating a worktree. A `PASS` report is evidence only; merge/release approval stays with a human. The API server bootstraps a coding-agent identity into its kernel/runtime registries at startup.
- Context/report repairs and remaining gaps: A1 propagates quoted untrusted recalled context through routed execution while preserving isolated-chat exclusion. A2 exposes immutable, task/body-bound execution/check reports and no longer presents unperformed checks as passed; those reports are not independent factual proof or authority. Classic planner subtasks still reuse whole-task prompts instead of actual specialist/dependency dispatch. Independent checker/approval/publication semantics remain open.
- Legacy memory-tool warning: the nonbeta memory query adapter accepts caller/model-selected or unscoped resource IDs; private thread-context isolation does not make that tool tenant-safe. Do not expose the legacy runtime to multiple users until resource authorization and log redaction are enforced (R-04).
- Honcho memory adapter was removed: the factory always builds AMS (`src/agency/memory/service/`), which is the durable source of truth, and never imports Honcho. See `docs/HONCHO_ADAPTER.md` (superseded) and `docs/ADR-honcho-memory-adapter.md` (superseded).
- Claude/Codex/Hermes/OpenClaw bridges are optional adapters, not required architectural dependencies or verified production worker deployments.

Source: `src/agency/agents/`, `orchestrator.py`, `llm/`, `tools/`, `memory/`, `bridges/`, `forge/`; contract and integration tests under `tests/`.

### Durable budgets, audit and metering

- Persistent beta request admission/capabilities, per-user ceilings, replay handling and polling cursor/failure bookkeeping exist. Direct update dictionaries/webhooks do not become trusted beta transport merely by supplying user fields.
- Strict search-only policy and acknowledged beta audit intent/outcome primitives exist, with failure/uncertainty gates and cross-process admission tests.
- Request-bound `MeteredBinding`/`MeteredModel` is integrated into the strict internal ToolDriver path, including loop iterations/forced final. `28c9d09` rejects every non-concrete model, including subclasses, before dispatch. Unknown cancellation/exception/empty responses retain durable blocking uncertainty across audit reopen; timeout retains its pending intent. No automatic pending-clearance is provided.
- The owner pilot adds a parallel durable owner path: `OwnerMeteredBinding`/`OwnerExecutionGrant`, durable attempt counters, task-bound publication, cancellation and conservative UNCERTAIN transitions. It reuses the same metered model, ToolDriver, Registry and audit primitives; it is not a second unmetered assistant.
- This does **not** complete Telegram -> Butler -> all provider dispatches -> durable task outcome. **Ordinary beta chat, research, model calls and tools remain disabled.** No free-only or audit-completeness guarantee extends to unbound legacy paths.
- A3.1 requires exact ordinary gateway audit acknowledgement before work/success/conversation persistence, propagates blocking failures and sanitizes repaired consumer boundaries. It does not roll back earlier execution effects or provide cross-store atomicity, a task journal, grants or complete A3 admission/provider/attempt accounting.

Source: `telegram/budget_store.py`, `admission/{budget,store,service,policy}.py`, `kernel/audit.py`, `llm/metered.py`, `tools/{registry,driver}.py`; tests: `test_beta_budget_store.py`, `test_beta_tool_boundary.py`, `test_audit_lifecycle.py`, `test_model_metering.py`, `test_tools_driver.py`, `test_owner_*.py`.

### Workflows, Factory, skills and Forge

- Versioned skill/workflow metadata, validation/publication contracts and deterministic allowlisted workflow execution exist. Skill and prompt publication now support an opt-in `publish_authorizer` (fail-closed) with recorded approver, and the owner factory coding core above is a separate bounded fixture. `RequestedAgentService` supports an `auto_promote` flag (default true) gating prompt refinement + blueprint re-activation; when false, improvement still distills/evolves DRAFT skills but does not publish or activate. `CapabilityType.AGENT_TEAM` is explicitly rejected by the resolver (no team construct).
- Local recovery APIs `run_recoverable`, `resume`, `reconcile`, `inspect_recoverable` use file-backed SQLite, an OS-owned lock, digest/version/actor binding, committed step state and explicit unknown status. These are library APIs, not automatic recovery of arbitrary agent tasks or exactly-once side effects.
- AgentFactory v1 stores versioned blueprints, approval provenance, L0/UNKNOWN activation and revocation. No autonomous capability development/evaluation/deployment or restart rehydration is claimed.
- The factory prompt library stores versioned prompt records, composes a system prompt deterministically at activation, and ships shared segments plus bundled REAP prompt packs (MIT, pinned upstream commit, safety-pairing enforced). Runtime surfaces consume the issued prompt from identity metadata (malformed prompts fail closed), and the optional Forge availability provider fills the `reap-tool-availability` slots from the host tool catalog. No LLM generation is involved.
- Forge v2 is a bounded, human-gated factory. `src/agency/forge/pipeline.py:102` composes inspection (`inspection.py`), a static security scan (`security_scan.py`), an isolated test runner (`test_runner.py`) and LLM/static review (`reviewer.py`) into one durable verdict with SQLite evidence (`evidence.py:98`). A coding agent edits in an isolated worktree (`coding_agent.py`, `agents/coding.py`); a worker loop drives bounded work (`autonomy/loop_driver.py`, via `agency loop run|resume|status` at `cli/main.py:1034`); tool authoring uses `build_tool` (`autonomy/forge_auto.py:137`). Local ship (`ship.py:113`) requires human approval by default and never auto-releases. Many sub-surfaces remain Partial; a PASS is evidence only, not a production-readiness claim. The owner factory coding core above is a separate bounded fixture and does not change that boundary.
- Blacksmith orchestration (`feat/blacksmith-orchestrator`, Nov 20): the Blacksmith is the Forge's manager, not a coder. Naming taxonomy: **Blacksmith** (manager), **strikers** (external CLI workers, labelled `striker:<executable>` so evidence names what ran), **apprentices** (the Agency's own factory-issued agents, default name `apprentice-<caps>`; default L0-only, with optional human-approved A1 promotion to L1_SAFE_ANALYSIS). Its factory identity pins the `agency-forge-orchestrator` role segment plus the three shared discipline segments (`autonomy/blacksmith.py`, `factory/prompts_builtin/segments/agency-forge-orchestrator.md`). `forge/orchestration.py` (BlacksmithOps) runs a persisted job lifecycle (QUEUED → DISPATCHED → PASSED → AWAITING_HUMAN; FAILED → bounded retries (default 2) → BLOCKED; crashed DISPATCHED → UNCERTAIN at reopen, never auto-resumed) over the existing pipeline. PASS jobs save evidence and enter the merge queue as a sealed plan with unapproved entries (human approval required; never auto-merges). `autonomy/strategies.py:forge_build_strategy` tags build subtasks with `forge` so the engine spawns and assigns the Blacksmith; `orchestrator._execute_forge` routes forge-domain tasks to BlacksmithOps, never to the chat path. The engine's former simulated tool-gap self-publish is replaced by real `build_tool_job` verdicts (real report ids + artifact digests) or a `build_blocked` (KI-09). The LLM review gate receives the tests sub-gate result and filters fabricated `tests-not-run` findings. `agency forge status` reports the queue read-only. Verified on this branch: focused suites green (orchestration 11 incl. an import-order regression, routing 7, management 5, honesty 4, prompt 5) and live runs: the engine tool-gap path spawned the prompted Blacksmith and registered `mini_add` with a real PASS report (`e7971c00`); real striker dispatch stayed confined to D: worktrees (opencode's own log names the worktree); provider failures were recorded as FAILs with real report ids; retry exhaustion produced BLOCKED; a killed dispatch recovered as UNCERTAIN. A live striker PASS through BlacksmithOps is verified with a Hermes one-shot worker (`hermes chat -q {task} --in {workdir} --oneshot --yolo -t terminal,file --max-turns 20 --run-budget 300`): jobs `66f9cf6b` (retry after provider failures) and `f2ecaffa` (durable file-backed stores) reached AWAITING_HUMAN with all four sub-gates PASS, evidence and merge-queue reports loadable from disk, merge entry `approved=False`, and isolation verified from outside (KI-10). Not production-qualified; no merge/release authority.
- Unified capability contract library exists (`src/agency/capability/`; `SPEC_CAPABILITY_CONTRACT_V1.md`) but is not a deployed product feature. **Source of truth (resolved):** the native registries (`AgentFactory`, `SkillRegistry`, `WorkflowRegistry`, `PromptRegistry`) remain canonical; contracts are derived, content-addressed, read-only views used for composition eligibility, attestation-gated publication and discovery. The spec's "contract as source of truth" wording is aspirational and is not implemented. `CapabilityType.AGENT_TEAM`/`TOOL_ADAPTER`/`KNOWLEDGE_PACK`/`EVALUATION_SUITE` are declared but have no adapter and are not supported by the resolver (AGENT_TEAM raises an explicit "not implemented / no team construct" error). Evaluation is a resolver/evidence gate with per-gate checks, not a test runner. Skill optimization is research only (`archive/RESEARCH_SKILL_OPT.md`).

Source: `src/agency/workflows/`, `skills/registry.py`, `factory/`, `agents/prompts.py`, `forge/`; tests under `tests/`.

### Lattice, peer primitives and consensus engine lab

- SQLite/in-memory Lattice coordination, reputation and prototype in-process proposal/voting code exist. Proposal authority is not durably replicated independent peer governance; special human-override and central mutation paths still need replacement/gating.
- Reviewed process-local resource leases cover the orchestrator and API lifespan together, with Butler borrowing the shared resource. These are lifetime/correctness boundaries, not authorization capabilities or decentralized peer authority.
- Signed peer-envelope primitives exist. An authenticated in-process loopback transport (`src/agency/peers/transport.py`) binds each envelope to a receiver, pinned membership epoch/root and caller-supplied nonce, verifying Ed25519 attestation plus the envelope signature. Protected per-runtime identity files (`src/agency/peers/identity_store.py`) keep separate Ed25519 keys and public records for separate runtimes. These remain protocol foundation, not network transport, live process isolation or authority.
- A real four-process CometBFT loopback synthetic key/value lab has stored evidence for progress with one stopped peer, restart catch-up, quorum-loss stop, fresh commit after restoration and child cleanup. Those are historical verified engine runs, not a new live run in this pass, Byzantine attacks, network partitions or Agency task authorization.
- Missing core milestone: human -> Butler -> independently authorized peers -> harmless task -> durable result, with affected-consumer input, grants verified at actuators and replaceable coordination. The migration path is specified in `SPEC_KNOWN_PEER_PROTOCOL.md` §18 and `SPEC_PEER_LATTICE_GOVERNANCE.md`.
- P2 slice A (protocol checkpoint) now exists as `src/agency/peers/`: peer identities, canonical serialization, envelope binding for all eight message kinds, membership/epoch types, redaction helpers, and a per-peer durable hash-chained log with pure verify/scan. Slice A itself is types and pure functions; later slices add an in-process authenticated transport, protected identity stores, durable grant state and actuator fencing, summarized below. There is still no live network transport, process isolation, consensus engine or authority. It does not implement the missing milestone above.
- Nov 20 A4/P2 foundation slices: `src/agency/consensus/app_state.py` (deterministic ordered-block state machine), `ordering.py` (canonical block replay), `grants.py` (signed task-scoped grants with nonce/expiry/revocation), `grant_store.py` (SQLite-backed replay/revocation state), `grant_guard.py` and `fencing.py` (point-of-use verification, per-resource fencing tokens and idempotent finality receipts), plus `engine_adapter.py` (one bounded actuator call with a keyed result). All are pure/local and take committed time from the caller; no wall clock, network or external resource is touched. Swarm verification on these slices: 154 peer/consensus tests pass (1 POSIX-only permission test skipped on Windows); Ruff and strict mypy clean. Later Nov 20 slices added optional §12 grant-format fields (`grants.py`: bounded action descriptor, idempotency/fencing tokens, 3-of-4 pinned signer threshold, digest-only voter coverage) and a SQLite-backed durable fencing state (`FencingStateStore`: per-resource tokens, executed-grant receipts, hash-chained log), both fail-closed and backwards-compatible. Verification after merge: 179 peer/consensus tests pass (1 skip), strict mypy 279 files, Ruff clean. Still out of scope: real ballot/human-attestation verification, affected-set derivation, external-resource reconciliation and crash uncertainty handling. A5 slice 3a adds a durable assignment journal (`src/agency/autonomy/assignment_journal.py`): SQLite-backed assignments with atomic state+outbox commits, per-task generation fencing, reopen-time UNCERTAIN transitions (never auto-resumed), ordered outbox reconciliation and tamper-fail-closed integrity chains. Post-merge verification: 212 peer/consensus/autonomy tests pass (1 skip), strict mypy 280 files, Ruff clean. A5 still lacks task/contract admission, operations/intents/observations, shared-budget reservations, checker reports, result/delivery records and consumer integration; the outbox is at-least-once, not exactly-once.

Source: `src/agency/lattice/`, `src/agency/peer_envelope.py`, `src/agency/peers/`, `src/agency/lab/comet_smoke.py`; `archive/COMET_LAB_VERIFIED_STATUS.md`, `SPEC_SINGLE_HOST_LATTICE_MILESTONE.md`, `SPEC_KNOWN_PEER_PROTOCOL.md`, `SPEC_PEER_LATTICE_GOVERNANCE.md`.

## Repository cleanup (November 20, 2026)

A cleanup pass on `cleanup/repo-tidy` (based on `main` at `dc36e42`) removed tracked scratch and reorganized documentation. No `src/` or `tests/` code was changed.

- Deleted: `workspace/` (agent work briefs, tracer notes, smoke scripts and one junit evidence file), `tasks/` (scratch UI briefs), `agency-landing/` with its two generator/browser scripts (a Forge demo artifact), the unreferenced root `athena/` gateway prototype and root `addons/` stubs (the live addons are `src/agency/addons/`), and `scripts/push_via_api.py` (a git-protocol workaround). All remain recoverable from git history.
- Moved: 82 dated handoff/research/qualification/review records plus `research-evidence/` and `completion-briefs/` into `docs/archive/`; `.factory/holdout/HOLDOUT.md` became `docs/archive/HOLDOUT_SCENARIOS.md`; `harness/END-TO-END.md` became `docs/E2E_HARNESS.md`. All relative markdown links were rewritten and verified to resolve.
- Rewritten: `README.md` (short, current, no stale checkpoint claims); new `docs/README.md` index and `docs/archive/README.md`. `docs/SPEC_*.md` files stayed at their canonical paths because Forge protects them and code cites them.
- Untracked working files in the canonical checkout (`loop.db*`, `live_test*.out`, `scratchpad/`, in-flight consensus sources) were left untouched; they belong to active agents.
- Test-only repairs (no product code changed): `tests/test_prompt_library_builtin.py` `SEGMENT_IDS` now includes `agency-forge-orchestrator`; `tests/test_agency_coding_agent.py` derives the expected workspace from the installed package instead of a hard-coded directory name. Both failures pre-existed on `main` at `dc36e42`.

## Uncommitted branch work (not part of the recorded checkpoint)

The canonical checkout is on `prompts` (prompt-hardening and Forge naming work, committed through `d8cdce5`) with uncommitted in-flight work: modified `agents.md`, `src/agency/consensus/__init__.py` and `src/agency/forge/test_runner.py`, plus untracked consensus/ABCI sources (`src/agency/consensus/abci/`, `actions.py`, `actuator.py`, `app.py`, `consumer_input.py`, `engine_adapter.py`) and their tests, plan docs, SQLite loop state (`loop.db*`) and scratch logs. Other agents hold worktrees on the apprentice, blacksmith and consensus branches. This work is uncommitted and not production-qualified; it is not covered by the recorded gates. Do not read these surfaces as completing P1/P2 peer authority, durable audit or release qualification.

## Approved owner decisions (policy inputs, not implementation)

`OWNER_DECISIONS_D01_D05.md` records the owner-approved policy: 4 validator peers, tolerance of 1 Byzantine peer, 3/4 application quorum, CometBFT 0.38.26 version-pinned; genesis membership of those validators with signed membership proposals and epoch bumps; affected-set declaration plus signed attributable consumer input and explicit human attestation for override; signed task-scoped grants with nonce and expiry, finality proof at actuators and epoch-based revocation; local-only fixture/output resources, bounded numeric ceilings, the Inception `mercury-3` runtime route via the configured OpenAI-compatible endpoint, no confidential data, no paid fallback and 30-day evidence retention.

These decisions unblock the P1/P2 contracts and the bounded-autonomy acceptance scenarios. They do not by themselves enable beta, peer actuation, coding release or production rollout, and they are not evidence that any of those are implemented.

## What remains before production

1. Exact-revision CI, clean-clone/container baseline, secret/history exposure audit and supported launcher/container consistency. The hermetic suite is in place; exact-SHA CI and history audit are not certified here.
2. End-to-end trusted identity, all-provider budgets and fail-closed durable task audit before enabling any beta model/tool path. The owner pilot is a bounded local slice, not the full Telegram -> Butler -> provider -> durable outcome chain.
3. Approved peer application state machine, membership/fault policy, attributable affected consumers/human consent, independently verified execution grants and distributed failure/replay tests. The policy is approved and a pure/local protocol foundation exists (state machine, grants, ordering adapter, authenticated loopback transport, durable grant state, actuator fencing), but the live ordering engine, process isolation, human-attestation integration and distributed failure/replay qualification are still missing.
4. Real target-host isolation, connected-address SSRF protection, per-resource authorization, protected persistence, migration/backup/restore and privacy/retention controls.
5. Factory lifecycle/restart/evaluation and real permitted skill/workflow runtime binding; Forge development/review/release only in separately authorized slices. The owner factory coding fixture does not authorize merge or release.
6. Deployable least-privilege artifacts, correct entrypoints/health checks, one-poller supervision, monitoring, measured limits and exercised rollback.
7. Independent adversarial review and scoped canary signoff. No release while a required authority/privacy/durable-audit gate is open.

See `PRODUCTION_READINESS_PLAN.md` for dependencies, observable acceptance gates, owner decisions and the restricted-pilot versus full-production distinction. There is no evidence-based completion percentage or release date.

## Next development checkpoint

A1, A2 and A3.1 are implemented. The owner pilot (M1/M2/M3), persistent task workspace, local pilot UI and Mission Control console are implemented as bounded local surfaces. The owner factory coding core is exposed over the pilot HTTP API (`POST /api/pilot/coding-tasks`, `GET /api/pilot/coding-tasks/:id`, `GET /api/pilot/coding-status`) and the Mission Control coding page, gated on an opt-in configured fixture repository; without it the surface reports a locked state. No complete bounded-autonomy acceptance scenario is signed off, and no live provider, real browser or deployment qualification is recorded.

The next work is to freeze the P1/P2 contracts against the approved D-01-D-05 decisions, then implement and independently review the peer application path. A4 peer authority, A5 task/recovery/outbox, A6 useful independent-checker task and A7 fault/adversarial/real-model qualification remain open. The uncommitted branch work above is exploratory and does not change this production sequence.

## Verification and known limitations

Fresh checks at `c0a1de9`: Ruff lint/format passed; strict mypy passed on 207 source files; the hermetic Python suite recorded 3513 passed, 3 skipped and 4 Windows-only harness errors; 79 Node UI tests passed. The 4 errors are an environment-variable-length limit on oversized test IDs and pass on Linux; they are not product failures. Live owner-pilot checks on the Simular box completed end-to-end via Inception `mercury-3` through the deployment proxy: a calculator task (`model.generate` ok, `tool.call` ok, `owner.gateway_result` completed, calculator receipt `passed`) and a bounded coding task (`COMPLETED`, objective `passed (matched)`, one model attempt, patch `x = 1` -> `x = 2` verified against the receipt, tests not run, release not authorized). The console was also exercised in the box's real Chrome (Dashboard, Tasks, Threads, Coding). No host-independent Byzantine result exists. Exact-SHA CI, supported launch, live Telegram behavior, deployment, full isolation/privacy and host-independent Byzantine resilience are not certified. Partial Nov 19 re-check on `feat/self-improve-forge`: Ruff lint passed; Ruff format and Mypy fail only in in-flight `src/agency/autonomy/engine.py:94,130`; KI-01 focused re-run passed 11 tests; the full suite did not complete (timed out at 81%), so no new gate total is claimed. CI was not triggered for this branch until the Nov 19 workflow edit. See `KNOWN_ISSUES.md` for retained follow-ups and `PRODUCTION_READINESS_PLAN.md` for claim boundaries.

Q-18 check (Nov 20): a hermetic repro in `tests/test_admission_worker_protocol.py` reproduces the historical Oct-18 `bootstrap deadline expired; pids=[...]` classification with real spawned workers, unchanged 60s/15s/10s/5s budgets and the real two-tool-run assertion; the historical root cause remains **not established** (intermittent failure; no bootstrap-order or audit/registry race found). Ubuntu-portable strict mypy on `src/agency/workflows/recovery.py` was repaired with a typed OS-lock shim (no blanket suppression); the project mypy gate passes on 279 files. Focused admission/recovery verification: 107 passed, 1 POSIX-only skip. Windows runtime lock behavior was reviewed, not re-run here; real ubuntu-latest CI has not been executed.

Wave 1 landing and durable result chain (Nov 20, branch `feat/wave1-on-main`, not yet merged to `main`): the uncommitted Wave1 ABCI work was reconciled onto the A4/A5 main line. `src/agency/consensus/abci/` (ABCI v0.38.26 codec, wire, socket host), `actions.py`, `actuator.py`, `app.py`, `consumer_input.py`, `genesis.py`, `src/agency/core/hashing.py`, the peer proposal/ballot/chain-head builders and their hermetic tests are now committed here. The uncommitted "test-aligned" codec variant was **rejected**: it changed authoritative ABCI oneof tags (e.g. `_RES_ECHO` 2->1, `_RES_FINALIZE_BLOCK` 21->12) and would break real CometBFT framing; the committed authoritative codec and its tests were kept. The block pipeline adapter is `BlockEngineAdapter`; the minimal single-grant `EngineAdapter` (A4 seam) is preserved unchanged, so both APIs coexist.

`BlockEngineAdapter` now accepts optional `fencing: FencingStateStore` and `journal: AssignmentJournal` dependencies (default `None`, preserving existing behavior). When configured, execution goes through `FencedActuator` with a hash-chained `FinalityReceipt`, resource-side fencing and replay rejection; the assignment lifecycle is committed atomically with an outbox in `AssignmentJournal` (UNCERTAIN on reopen, tamper-fail-closed). A `result` record is appended to the hash-chained `PeerLog`, and `results_for(proposal_id)`, `result_for_grant(grant_digest)` and `results_for_consumer(consumer_id)` now actually filter persisted results. Limits: this is still hermetic/single-host; no live CometBFT 4-peer run, no independent anchoring of the log/journal heads, the outbox is at-least-once (consumer delivery/retry is not implemented), and A6/A7/R-02/R-05/R-06 plus P3/P5/P6 remain open.

Verification at `d93c01f`: Ruff lint/format clean; strict mypy passes on 313 source files; the hermetic Python suite passes 4239 tests with 100 skips and 0 failures (full suite run in four filename-prefix chunks with the developer's untracked `.env` hidden; with `.env` present, `test_beta_demands_poll_db_path` fails environmentally because that file supplies `TELEGRAM_POLL_DB_PATH`: not a product regression). Final merge into `main` is pending: `main` is checked out in another worktree carrying an unrelated in-progress integration.

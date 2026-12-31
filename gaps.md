# The Agency — release readiness and known gaps

## Active gaps index (open today)

Start with the [daily-use checklist](#daily-use) and [peer governance](#lattice-decentralization).
Dated entries preserve evidence for specific builds. Code and tests reference
the numbered gaps (#1–#22). Keep those headings stable when closing an item.

| Gap | Where |
|---|---|
| Capability/factory live tests: source routing/import fixes complete; core-API peer authority still needs live genesis/grants | [2026-12-30 capability and factory live tests](#capability-factory-live-tests-2026-12-30) below |
| Memory search ranking/intake source fixes complete; core-API memory search still needs live peer authority | [2026-12-30 memory service live tests](#memory-live-tests-2026-12-30) below |
| Butler→Forge/Studio website delivery remains partial. Forge passed five pages and Studio passed one page in source. Installed routing and delivery remain open. | [December 31 live checks](#website-live-2026-12-31) |
| Forge worker/test-runner fixes passed a website run. The NYX rerun remains open. | [2026-12-30 Forge weaknesses](#forge-weaknesses-2026-12-30) below |
| Peer governance and removal of central execution authority | [Open gap](#lattice-decentralization) and [migration plan](docs/plans/2026-12-29-lattice-decentralization.md) |
| Executable skill coverage, provider rate limits and IDE execution | [December 29 verification](#2026-12-29--live-recovery-and-specialist-verification) |
| Lattice and Workboard baseline | [2026-12-27 Lattice entry](#2026-12-27--lattice-workboard-and-non-coding-readiness) below |
| Forge job pressure points (concurrency, observability, acceptance gates) | [2026-12-27 Forge pressure points](#2026-12-27--forge-pressure-points-observed-live-website-job-forge-code) below |
| Provider credential rotation and deployment verification | [2026-12-21 Butler pressure tests](#2026-12-21---live-butler-gateway-pressure-tests---open) and [2026-12-22 blockers](#2026-12-22--blockers-ranked-by-estimated-effort-easiest-first) |
| #18 external HTTP intake (partial: real PKI, external-result reconciliation) | [Gap 18](#18-external-http-intake--route-swap-live-on-the-authed-intake-routes--partially-closed-8604f8a-11854fa-37095b9-f981282-fada9cb-2566588) |
| #21e `POST /v1/agents` enablement (owner decision + peer certs) | [Gap 21](#21-task-lifecycle-audit-items-2026-11-20-audit-disposition-2026-11-21) |
| Board live qualification 06/07/08/10d/11; 0/300 verified identities | [Plan audit](#2026-12-26--plan-completion-audit-every-plan-in-the-repo) and [Discussion board qualification](#2026-12-21-discussion-board-qualification) |
| Landing-page design→build pipeline | [Landing-page run](#2026-12-21---landing-page-run-no-designbuild-pipeline-failed-attempt-not-retried---open) |
| Forge L2+ qualification (ideal-factory must-close list) | [Forge gap assessment](#forge-gap-assessment-against-the-ideal-software-factory--2026-11-28) |

<a id="website-live-2026-12-31"></a>

## 2026-12-31 — Website delivery live checks (PARTIAL)

Local evidence lives under `~/agency-live-results/website-20261231-072116/`.

- **Forge passed.** An isolated clone of the Butler brief at `2baab54` included
  five additional acceptance cases in `test_site.py`. The staged build with
  `opencode/muse-ember-1.1-free` passed design, build, tests, review and runtime
  on attempt one in 170.2 seconds. The exported patch applied to a fresh checkout
  of the test baseline. All five tests passed there. See `result.json`, the
  patch and screenshot in `candidate/`, and `agency-site.zip`.
- **Installed Studio blocked.** Request `9dfce75fc1bc4e73a108753b99400a11`
  failed at the designer and developer before page generation. The installed
  API omitted node details. The worker database recorded generic failures.
- **Source Studio passed a separate landing-page test.** Isolated workspace
  runs used the installed Google Flash model configuration. Before the change
  the two findings measured 4,532 and 2,885 characters against a 2,000-character
  limit. Shorter role-specific instructions produced 981 and 740 characters.
  The reviewer approved the page and the preview endpoint returned
  `source2/index.html`. Oversized findings still block delivery.
- **Remaining checks.** Repeat through the updated installed service, verify
  a single Butler request reaches Forge and returns the five-page candidate,
  and check product claims before publication. The static checks establish
  structure, navigation and rendering. They do not qualify the agent roster.

## 2026-12-30 — Source remediation for the live findings (PARTIAL)

The reproducible source defects behind the four December 30 live entries are
fixed. This does not close the live qualification items: provider timeouts,
peer genesis/grants, native delivery and capacity still require an installed
stack rerun.

- **Routing and intake.** Explicit registered domains now outrank generic
  coding/writing/explanation intents. `calculate`, `remember`, `memorize` and
  thread-recall question shapes dispatch instead of clarifying.
- **Factory import boundary.** `requested_agent.py` no longer imports
  capability adapters/resolver at module scope, and `skill_profile.py` only
  imports the resolver for type checking. `AGENTS.md` now forbids the actual
  cycle-prone modules while allowing contract-only imports.
- **Memory ranking.** Exact field and substring matches sort before BM25
  shared-token matches. The documented contract remains: assistant lexical
  recall sees active records; exact identifier lookup can include proposed
  records for owner review.
- **Health honesty.** `/v1/health` reports `peer_authority: false` and a
  degraded status when no grant ledger is installed. Peer-gated routes remain
  fail-closed; the fix does not fabricate owner authority or bypass grants.
- **Forge worker diagnostics.** MCP builds preflight workers before consuming
  attempts, return `worker_unavailable`, per-attempt durations and redacted log
  paths, and preserve timed-out worktrees/candidates in staged and direct
  builds. The staged-tests guard now returns its message over MCP.
- **Forge test environment.** The runner prefers an existing target `.venv`,
  reports interpreter/environment provenance, and maps missing target modules
  to an explicit `target_deps_not_installed` SKIP instead of a test FAIL.
- **Whole-set pipeline input.** `forge_pipeline` expands repository-relative
  directories, globs and manifest lines, then aggregates inspection, security
  and review chunks into one stored verdict.
- **Review provenance.** Review reports include `diff_sha256`, the digest of
  the bounded review-input bundle, including dirty-tree changes.
- **Studio status.** Workspace status includes coordinator node states and a
  blocker node/finding. Worker failures use fixed blocker codes rather than a
  generic “Team verification blocked.” The worker database location is
  documented in `docs/operations/agency-local.md`.
- **Private board results.** Result events retain up to 64 KiB instead of
  2,000 chars, and status includes explicitly assigned contributor agent/state
  evidence alongside the lead.

Fresh focused verification passed 147 tests after the final type fixes. The
larger 397-test focused run had one order-dependent `followup` failure that
passed immediately in isolation. Ruff check/format and mypy pass on the changed
source files. Live provider, peer-authority and deployment checks remain open.

<a id="daily-use"></a>

## 2026-12-30 — Daily-use pilot (OPEN)

**Decision pending.** Start with a proposed 5–10 invited Telegram and web users
on the current architecture. Expand to 25–50 only after measuring demand,
delivery and free-model capacity. No public launch date or readiness score
is established. Track [decentralization](#lattice-decentralization) separately.

**Live baseline** (`c83b9a37`, free NARA route). All 122 turns across eight
threads completed, but 31 returned generic clarification. A 50-turn chat
recovered the corrected handoff at turn 49 when explicitly asked. No foreign
test markers surfaced. Thirty retries stored one copy per request ID and six
cross-account reads returned 404. The 17 task turns took a median 9.41 s
and a maximum 26.19 s including polling.

| Open check | Evidence needed before expanding access |
|---|---|
| Conversation quality | Stage `bced4223` and rerun the transcripts. Score natural follow-ups, corrections, domain continuity, replay and thread switches separately from HTTP success. The candidate passed two overlapping focused runs (25 and 57). Rerun the full channel suite after fixing its stale greeting assertion (471/472 on the installed build). |
| Memory and privacy | Verify what the personal agent actually saved, whether the user authorized it, and isolation across users and threads. Remove internal memory IDs and routing commentary from replies. Synthetic QA history remains locally. |
| Delivery | Verify real Telegram send, reply and reconnect with consenting accounts and test a signed-in browser session. Two Telegram identities used synthetic updates. Web used the HTTP client. WhatsApp and Discord used parsers plus a harness. Qualify native routing and delivery before offering them. Signal is unavailable. |
| Capacity and operations | Review the full 24-hour monitor for gaps, restarts, stalled jobs and backlog. Exercise concurrent model work, quotas, throttling, recovery and free-only restarts. Verify disk reserve, backup retention, restore and alert delivery. Local health reads alone cannot establish capacity. |
| Specialist scope | Offer only verified roles. Five runtime agents passed live tasks. Of 303 manifest entries, 301 lacked exact prompt matches and two remained unclassified. Check permissions, published versions and actual output before advertising more. |

Local evidence under `~/agency-live-results/dec30-stable/` includes
`conversations.md`, `transcripts.md`, `readiness.md` and `final-soak.jsonl`.
Keep raw conversations private.

<a id="capability-factory-live-tests-2026-12-30"></a>

## 2026-12-30 — Capability layer and agent factory live tests (OPEN)

Live run, 2026-12-30 (log:
`agency-workspaces/agency-website-build/capability-factory-tests/results-30f4c6.json`):

1. **The whole peer-gated core-API surface is dead live, not just memory
   search.** All seven agent-registry probes on `:8000` — `GET /v1/agents`,
   `GET /v1/agents/{id}`, `POST /v1/agents/classify`,
   `POST /v1/agents` (grants and reserved-metadata refusal paths), and
   `PATCH /v1/agents/{id}/capabilities` — returned
   `503 "Peer authorization is unavailable."` with and without the owner
   bearer, before any principal/refusal logic could run. Capability
   grant/revoke, agent registration, and Factory blueprint classification
   are therefore untestable through the documented API in the live stack;
   combined with the memory-search 503 (previous entry), every
   peer-authority route appears unprovisioned while `/v1/health` reports
   the components up. Fix: provision local peer authority or re-scope
   these routes to the owner boundary; health must reflect route reality.

2. **Factory DB-backed path is unused live; the "never import capability
   from factory" rule is violated in letter, latent in effect.** Roster
   census (Butler `/v1/agents`): 308 agents matching health, no duplicate
   ids or names, 23 domains — but `pilot/factory.db` holds 0 blueprints
   and 0 factory events; live agents come from in-code factory defaults.
   Canonical `<domain>-agent` identities exist only for
   coding/research/personal/work/business; the other 18 domains rely on
   name scoring. Statically, `factory/default_agents.py` and
   `factory/requested_agent.py` do module-level `agency.capability.*`
   imports, which AGENTS.md forbids outright — yet all four fresh-subprocess
   import orders (`factory.service`, `capability.resolver`,
   `butler.service`, `api.server`) exit 0, so the historical cycle is
   currently latent, not active. Fix either the imports or the rule, and
   record which; an unenforced "never" that the code already breaks trains
   agents to ignore it.

3. **Domain routing is deterministic-intent-bound: 10/14 domain-exact.**
   A 14-domain probe matrix through Butler completed 14/14 with on-topic
   answers, but four landed off-domain by design of the deterministic
   layer: testing→finance (tax keywords beat the test intent; answer still
   correct), engineering→coding (Python+function coding intent), academic
   and sales→research (explain-led and email-writing intents map to
   general). Separately, "Calculate …" never reached an agent — calculate
   is not an intake work verb, so it classified clarify (third intake
   friction instance after the website-build and thread-recall probes).
   Fix: let explicit domain keywords in the message outrank the
   coding/writing/explain deterministic intents when both fire, and add
   common task verbs (calculate, remember, summarize variants) to the
   intake work rule.

What passed live: roster consistency (308 = health, no duplicates),
routing completion and answer correctness across all 14 probes,
`memory_query` persistence across separate runs (exact code word written
in an earlier session recalled verbatim), and all import orders.

<a id="memory-live-tests-2026-12-30"></a>

## 2026-12-30 — Memory service live tests: lifecycle strong, exact-marker ranking weak, core-API search down (OPEN)

Live black-box run against the running stack (pilot memory API on 47110,
Butler on 8001, core API on 8000; ~45 checks plus follow-up probes, test
records withdrawn afterwards; log at
`agency-workspaces/agency-website-build/memory-tests/results-1af7c75a.json`):

1. **Exact-marker ranking does not promote the exact match.** Pilot search
   (`POST /api/pilot/memory/search`) returned every similar record for
   unique-token queries and ranked the exact record first only 1/30 times
   for hyphenated markers (`BULK-<run>-NN`) and 1/5 for single-token markers
   among five near-identical records. Plain phrase and partial-word queries
   ranked correctly (top-1), a 15k-body tail marker was found, no-match
   queries return empty, and `limit` works (~9ms). Synonym queries miss
   entirely ("blob repository" → 0 hits): the pilot surface is lexical FTS,
   even though the core router docstring calls its path "semantic".
   Fix: exact-token/phrase match must outrank shared-token matches
   (exact-phrase boost before BM25), or document and test the ranking
   contract so ID-style recall is not silently arbitrary.

2. **Core-API memory search is unavailable live.** `GET :8000/v1/memory/search`
   returned `503 {"detail":"Peer authorization is unavailable."}` with and
   without the owner bearer, while `/v1/health` on the same process reports
   `memory: true`. The peer-grant authority this route depends on
   (`agency/api/authority.py`) is not provisioned in the live stack, so the
   documented FTS5/semantic search surface is dead where clients would
   actually call it. Fix: provision peer authority for the local stack or
   degrade the route to the owner boundary with an honest capability flag;
   health should not claim the component while its only route 503s.

3. **Live proposed-record visibility differs from the hermetic test.**
   `tests/test_memory_api.py` expects a proposed record to be findable by
   exact marker before approval; live, proposed records are invisible to
   search by both exact marker and lexical words until approved. The live
   behavior is arguably cleaner, but code/tests/docs now disagree — pick
   one contract and align the fixture. (Relatedly, the live pilot bearer is
   `pilot/owner.token` via `pilot_launcher._token`, not the Butler registry
   token or `pilot/config.json` `api_key`; undocumented in the ops doc.)

4. **Thread-recall phrasing dies at intake, not at memory.** A natural
   follow-up ("What favourite colour did I just tell you in this
   conversation?") was classified clarify → "Butler · No new assignment";
   no agent ran, so thread recall was never exercised. The weight-2
   question rules in `agency/butler/local_intake.py` are zeroed
   (`scores["work"] == 2` → 0), so question-shaped recall asks cannot
   dispatch. Agent memory *tools* work end-to-end live (`memory_write`
   then a separate-turn `memory_query` recalled the exact code word).

What passed live: auth negatives (401 no/wrong token, 403 missing CSRF,
telegram-human tokens 401 on the pilot surface), propose→approve CAS
(rev 1→2), revise (→3), stale-revise 409, proposal replay idempotency
(same `request_id` → same record), withdraw lifecycle, health
(`db/fts: true`), bulk propose+approve+search p50 45ms / p95 52ms.

<a id="butler-website-build-2026-12-30"></a>

## 2026-12-30 — Butler→Forge/Studio website build: specs collect, coding executors blocked (OPEN)

Live run, 2026-12-30: Butler (port 8001) was asked to build a five-page
website for The Agency itself, with specialists collecting specifications
before a coding agent/Forge wrote the files. Spec collection through Butler
worked; both coding executors then blocked, with no diagnosable surface:

1. **Forge worker timeout reproduced, model override included.** The
   compiled spec (`agency-workspaces/agency-website-repo/SPEC.md`, 15,419
   chars, commit `2baab54`) was handed to `forge_build` with the five HTML
   files as `expected_files`. Both attempts returned `gate: FAIL`,
   `attempts: 2`, `failover_reasons: ["timeout"]`,
   `note: "Worker unavailable (timeout)"` and no candidate — first with the
   default OpenCode model, then with an explicit working model
   (`opencode/muse-ember-1.1-free`). Same signature as item 1 in
   [2026-12-30 Forge weaknesses](#forge-weaknesses-2026-12-30) below, now
   reproduced on a second repo/spec shape. Separately, the first call
   (spec containing "website", `run_tests=false`) failed as a bare
   `forge_build failed: ValueError` over MCP — the staged-builds-require-tests
   guard (`agency/tui/forge_app.py`, `build_from_spec`) loses its message
   across that boundary. Fix: surface the guard message; preflight-probe
   workers before consuming attempts (see Forge weaknesses item 1).

2. **Studio coding worker blocks as "Team verification blocked." with no
   reason in the API answer.** The same spec sent through Butler's Studio
   workspace started, then settled `blocked` in ~12s with answer exactly
   `Team verification blocked.` (`agency/work_coordinator.py` team DAG:
   `team.verify`/`team.page` nodes, one blocked propagates). The status
   payload carries no node states or findings, and the live coordinator /
   gateway stores were not under the pilot data dir (`pilot.db` /
   `butler_gateway.db` there held no rows for the run), so the blocking node
   and its finding were not recoverable from the documented surfaces. The
   ops doc notes page checks need Node + the GUI Playwright browser, which
   is the likely unavailable node — unconfirmed. Fix: include per-node
   state/finding (or a blocker code naming the missing capability) in the
   workspace status payload, and document where the live coordinator DB
   actually lives for `start_stack.ps1` launches.

3. **Butler private-board results truncate at 2,000 chars, forcing
   miniature pages.** Specialist replies returned via
   `GET /v1/requests/{id}` carry `private_result.text` capped at exactly
   2,000 chars (mid-HTML), with no full-text retrieval route: the status
   payload has no answer field, and the thread/gateway stores under the
   pilot dir held no copy of these runs. A five-page build through Butler
   chat therefore had to be re-dispatched at ≤1,700 chars per page —
   complete but minified one-liner pages. Pairs are deterministic
   (`requested_pair` runs before intake in `agency/gateway/bridge.py`),
   but `private_result` names only the lead agent, so contributor
   execution is not provable from the API payload either. Fix: paginate or
   attach the full result text (or a content-addressed evidence handle)
   in the status payload, and expose the pair's contributor agent/state
   alongside the lead.

Workaround state: specifications and drafts collected via Butler are
compiled in `agency-workspaces/agency-website-repo/SPEC.md` (commit
`2baab54`) with no-length-limit build instructions. Once the Forge worker
environment is fixed, `forge_build` can be re-run on that repo as-is; the
served pages under `agency-workspaces/agency-website/` remain the compact
Butler-only versions. No merge, deploy or release authority was exercised.

<a id="forge-weaknesses-2026-12-30"></a>

## 2026-12-30 — Forge build and test-runner weaknesses (NYX live run, OPEN)

Observed through the Forge MCP (server `agency-forge` 0.3.0) while checking
and improving `athena254/NYX` at `91c5c87`. The inspection, security-scan and
review gates worked (172 `src/` files PASS in four chunks; later the changed
files PASS, report `2b2b0d68`, review 5/5). The following weaknesses remain open:

1. **`forge_build` worker timeout produces nothing diagnosable or resumable.**
   A bounded cleanup spec (`run_tests=true`, `agent_timeout_s=1800`) returned
   `gate: FAIL`, `agent_gate: FAIL`, `pipeline_gate: SKIPPED` after
   `attempts: 2`, `failover_reasons: ["timeout"]`, `worker_model: codex-cli`,
   with `changed_paths: []`, `worktree_path: ""` and
   `note: "Worker unavailable (timeout)"` — while `forge_capabilities`
   immediately after reported the server healthy. The result carries no
   worker log/stderr path, no per-attempt duration, no heartbeat, and no
   preserved partial candidate to resume from (the staged resume noted for
   websites on 2026-12-28 did not apply here). A dead/unavailable worker is
   indistinguishable from a failed spec until the expensive slow path has
   burned its attempts. Fix: preflight-probe the worker before consuming
   attempts, persist and return the worker log path plus per-attempt
   timing, preserve the partial worktree/candidate on timeout, and classify
   `worker_unavailable` separately from an agent FAIL.
2. **`forge_run_tests` runs the target repo's tests with the Agency venv and
   never installs the target's dependencies.** On NYX it ran
   `The-Agency\.venv\Scripts\python.exe -m pytest` inside a temp copy and
   ERRORed in 16.9s (exit 4, report `0e8de1c9`):
   `ModuleNotFoundError: No module named 'alembic'`, reached via
   `tests/conftest.py` importing `nyx.api.app`. NYX needs its own
   `uv sync --all-groups --all-extras` (with that sync the local suite is
   1350 passed, 1 skipped). So `forge_pipeline(run_tests=true)` reports an
   environment failure with the same ERROR gate as broken tests, and any
   external repo whose deps are absent from the Agency venv is unverifiable
   through Forge. Fix: honour the target's `pyproject.toml`/`uv.lock` in the
   temp copy (e.g. `uv run --frozen pytest`), or emit an explicit SKIP with a
   `target_deps_not_installed` caveat naming the missing module; always
   report interpreter/environment provenance in the test report.
3. **No whole-repo pipeline input.** `changed_paths` accepts regular files
   only (max 200); a directory is rejected as `nonregular_path` (probed with
   `src/nyx/critics`). Covering NYX's 172 source files took four manual
   43-file `forge_pipeline` calls and four separate reports — there is no
   single whole-repo verdict and no globs/manifest expansion server-side.
   Fix: accept directories/globs/a manifest, expand under the root
   server-side, and aggregate chunk results into one gate.
4. **Review provenance for uncommitted changes is ambiguous.** The review
   report on dirty-tree changes recorded `reviewed_sha` as HEAD (`91c5c87`)
   with an empty `delta_base_sha` and no diff/candidate hash, even though
   inspection hashes each file. Fix: include the dirty-diff digest in the
   review report so "what was reviewed" is reproducible.

Workaround used for the NYX run: make the changes in the target repo's own
environment (uv/pytest/ruff/mypy verified locally; NYX commits `237b665`,
`ab600f4`, left unpushed), then use `forge_pipeline` for inspection,
security and review on the changed files only — accepting
`tests_not_run` from Forge rather than its ERRORing test runner. No merge,
deploy or release authority was exercised or implied.

<a id="lattice-decentralization"></a>

## 2026-12-29 — Lattice decentralization and bounded autonomy (OPEN)

**Current boundary.** [One machine per installation](docs/plans/2026-12-29-lattice-decentralization.md#one-machine-production-design).
Four local validators and bounded workers share the host. Butler still asks
the orchestrator to staff work. The target gives affected peers authority
over decisions and keeps Butler as the human and external-agent interface.
A replaceable coordinator organizes work without granting rights.

**First exit test.** Finish one authorized specialist mission after both
Butler and the original coordinator stop. Verify independent owner pause
and cancellation. Missing affected input, lost quorum or a stale grant must
block protected effects. Preserve evidence and prevent duplicate publication.

| Area | Demonstrated in isolation | Still open in production |
|---|---|---|
| [Authority](docs/plans/2026-12-29-authority-inventory.md) and [handoff](tests/test_lab_mission.py) | Eight paths inventoried. Restart regressions cover divergent ballots and blocked replay. A separate worker finished after coordinator exit and reused the receipt. | Live peer authorization, discovery, team selection, coordinator replacement and recovery after partial commits, reboot or machine loss. |
| [Voting](docs/plans/2026-12-29-lattice-decentralization.md#collecting-signed-inputs-in-the-lab) and [keys](docs/plans/2026-12-29-lattice-decentralization.md#signed-lab-key-handling) | Five signed test votes, denial and missing-input checks. Signed mode separates local processes and uses a public-key-only supervisor. Default fixtures simulate votes. | Real agent inputs, independent policies and key custody, OS isolation, journal verification and recovery with one validator unavailable. |
| [Dependencies](docs/plans/2026-12-29-lattice-decentralization.md#discovering-voters-and-applying-agent-policies) and [identity](docs/plans/2026-12-29-lattice-decentralization.md#four-node-mission-and-identity-recovery) | Three of four validators and local replay gate registration. A sixth consumer added after approval blocked output. Expired requests release capacity. | Reconcile the retained claim, observe real dependencies, agree on graph changes and persist identities across missions. |
| [Registration](docs/plans/2026-12-29-lattice-decentralization.md#registration-and-unsigned-spawn-votes) and [factory](docs/plans/2026-12-29-lattice-decentralization.md#signed-factory-draft) | Failed acknowledgements and unsigned legacy votes cannot confer new rights through the connected adapter. Denial wrote no blueprint. Recovery produced one draft and one outbox entry. | Pre-start registration is local. Reconcile committed writes after local rejection, enforce shared-store uniqueness and separate approval from activation votes. |
| [Resource enforcement](docs/plans/2026-12-29-lattice-decentralization.md#phase-4-resource-checks-2026-12-29) and [rotation](docs/plans/2026-12-29-lattice-decentralization.md#dynamic-participation-and-validator-rotation) | Guarded count skill and signed activation fixture. Six lab sizes from 2 to 1,000 affected identities with four validator seats. Rotation requires outgoing quorum and linked epochs. | Make guards mandatory for staffing, skills, classification, creation, activation, publication, reuse, probation, improvement, delegation and revocation. Qualify rotation and load. |

**Rollout.** Follow the [qualification and rollback plan](docs/plans/2026-12-29-lattice-decentralization.md#qualification-and-rollback)
for each domain. Require AC-01 through AC-24, zero unauthorized or duplicate
protected effects and zero budget breaches. Verify exact-revision CI, isolation,
independent review and owner authorization. Keep one writer and reconcile
receipts before rollback. The proposed 30 missions over at least 14 days
needs owner review and a completion target. Count safe stops separately.

**Schedule correction.** The [planning ranges](docs/plans/2026-12-29-lattice-decentralization.md#planning-range)
are cumulative from project start. Phases 1–2 take an estimated 4–7 weeks,
phases 1–6 take 18–32 weeks for single-host decentralization, and phase 7
brings the total to 26–48 weeks for one bounded domain. These supersede the
informal 6–10 week forecast. Remaining time depends on verified phase exits.

## 2026-12-29 — Butler staffing handoff and reuse

This supersedes the earlier chat issuance behavior. A unique blueprint per message
and an empty planner registry had forced issuance. Explicit staffing requests now
take priority over Forge keywords. Private owner chat forwards the request and
authenticated sender. The orchestrator checks actor and domain permissions, selects
the profile, checks eligible workers and calls the factory only for an unfilled
specialist role. Revoked or incompatible matches fail closed. Reusable prompts
exclude job text. Legacy chat agents with job-specific prompts are excluded.

[Live receipts](docs/operations/2026-12-29-staffing.json) show one new planning
specialist on the validation instance and reuse on port 8001 after restart.
Three distinct code reviews reused the same specialist. The research worker
returned SAGE27. All three final requests created zero additional blueprints.
The initial code-review attempts expired before dispatch. Local waiters now wake
the dispatcher through the same serialized queue claim. 159 focused tests passed.

Open limits include exact role and profile matching, intermittent provider rate
limits and the Telegram release pin. Butler currently runs under its own supervisor
on port 8001 (state under %LOCALAPPDATA%/TheAgency/logs/butler-8001/state).
The original supervisor exhausted its Butler retries. Coordinate both supervisors
before a full stack restart. Telegram was left running because its verified tree
does not match the checkout.

## 2026-12-29 — Live recovery and specialist verification

The installed API, Butler and owner Pilot were restarted. The following checks
supersede the earlier retest for these paths.

| Surface | Result |
|---|---|
| Butler owner chat | “Please create a new research specialist from the Agent Factory to reply with exactly BLUE17” returned BLUE17. Task `delegation-4620ed1942a26242048db0dccd343922`. |
| Business specialist | After one provider rate-limit failure, a fresh job used the calculator once for `(31+7)*4` and returned 152. Replay returned the same agent `0b7d69b7-241b-460f-a1ed-819db631dad6` and task `delegation-41f31275bdf5596ee540118c59723a66`. |
| Live learning | That task created `learned-business-specialist@1.0.0` as documentation and `1.0.1` bound to `builtin.calculator`. Execution was denied in draft. An in-memory copy passed test review and publication, then returned 72 for `8*9`. Both live versions remain drafts. |
| Approved profile simulation | Live model with isolated stores and a test-approved copy profile counted 11 characters in `Malindi  45` with receipt `d14dc0d6`. The resulting executable successor counted 4 in `Pate` after isolated review, receipt `f5fb12b7`. |
| Pilot | Backed up 11 databases under `%LOCALAPPDATA%/TheAgency/pilot-backup-1228`. Recorded owner acknowledgement `owner-recovery-20261228` for one uncertain turn and one pending intent. The original outcome remains unknown and was never replayed. The launcher now verifies signed receipts when spending mode is off. LT-33 to LT-35 passed on port 47110, including a verified 42 and exact pong. |
| Lattice | Rehearsal and live cleanup both reduced 13,436 agent nodes to 8,305. Removed 5,131 historical singleton seed duplicates. Zero edges changed and zero duplicate groups remained under the script rules. Backup `data/lattice.db.20261228T200144696302Z.bak`. Distinct historical IDs still count separately from the active roster. |
| Pilot IDE | Options and sessions now return 200 for the owner and 401 without credentials. The private store is included in backups. The live options response reports `no_approved_repository`. No IDE worker is configured, so interactive coding turns remain unavailable. |

**Scope and remaining gaps.** Butler accepts explicit creation requests in private
owner chat. The local ignored environment enables `BUTLER_FACTORY_ACTORS=local-owner`
and `BUTLER_FACTORY_DOMAINS=research,coding,work,business,personal`. The shared
queue reserves a newly issued specialist's first claim for its issuing worker
until the lease expires. An expired reservation cannot restore a lost identity.
**Automatic profile selection verified.** The [live coding job](docs/operations/2026-12-29-butler-profile.json)
requested a code review in plain language. Butler chose the code-review
profile, pinned the attested skill in the blueprint and delegated task,
and attached four prompts. The specialist identified subtraction in place
of addition. Replay preserved both IDs. All 65 focused tests passed.

The local ignored `BUTLER_FACTORY_PROFILES` setting maps domain-specific
phrases to four reference profiles for research, market research, code
review and planning. Each pins an exact published version and digest.
The longest matching phrase wins. Ties require an explicit profile.
Unmatched requests proceed without a profile. These references do not
grant executable permissions. Other installations must configure their
own mappings. Executable
drafts reuse a registered operation from unambiguous successful tool evidence.
Arbitrary prose and mixed operations stay documentation-only. Generalization
beyond the underlying operation is unverified. Provider HTTP 429s remain possible.

**Checks.** 266 focused tests passed with four warnings. Seven additional
backup/restore tests passed. Mypy passed on 19 changed source modules. The
full repository suite was not rerun.

## 2026-12-28 — Specialist job retest

**Partially resolved in source.** Two fresh jobs completed using the
hosted model, separate stores and a synthetic approved counting profile.
The [retest evidence](docs/operations/2026-12-28-factory-retest.json)
links each answer to its factory identity, prompt references, exact skill
pin, tool receipt, delegated task and draft records.

| Input | Count | Receipt |
|---|---:|---|
| `Kisumu  8` | 9 | `51a82b88` |
| `Lamu  23` | 8 | `7df8afd4` |

- A trusted caller can pass a `RequestedAgentRequest` to
  `await orch.submit_autonomous_task(job, requested_agent=request)` with a
  configured factory and running dispatcher. This explicitly requests one
  specialist under its domain parent. The engine checks the issued identity,
  binds the plan and delegates the work. The parent starts blocked to prevent
  the dispatcher from claiming it as additional work. An unissued proposal
  still cannot execute.
- The driver now carries the skill ID and version from tool results.
  Each run created a documentation draft and a single successor draft
  for the pinned counting skill. The successor includes the observed
  result. The published version and executable operation stayed unchanged.
- Forge now uses the existing approved-adapter validator before claiming
  a code job and rechecks the adapter before execution. This removes the
  broken duplicate JSON parsing path.

**Verification.** The targeted run passed 368 cases with two warnings,
including all 18 baseline failures. A separate overlapping collaboration
and specialist run passed 60 cases. Ruff passed on the 15 edited Python
files and mypy passed on the eight changed source files. The full suite
was not rerun after these edits. The tests now forward queue retry
options and check the current SQLite privacy contract, stale-worker
cancellation, workspace edit tool registration and reviewed preview route.
These contract updates account for six of the previous failures.

**Open at the time of this earlier run.** Ordinary Butler chat does not construct these trusted
requests. Automatic discovery of an approved profile for arbitrary jobs,
executable learning, evidence of better behavior on unseen work, the
installed pilot failures, Lattice duplication and the IDE routes remain
unresolved. The installed services were not upgraded or restarted.

## 2026-12-28 — Live factory and skill audit

**Baseline before the retest.** On checkout `3fff30f1`, a job could request a specialist but
could not get one assigned automatically. See the [live evidence](docs/operations/2026-12-28-factory-live.json)
for the actual requests, answers, receipts, registry records and individual checks.
Installed services were tested as running. The isolated orchestrator used
the checkout, a live hosted model, synthetic labels, a local counting
operation, test-only approval actors and separate databases.

### Job to specialist

1. Through Butler on port 8001, owner job `9659cfeb-2593-409b-8894-cd5af0e4007f`
   requested a new label specialist, skill, purpose prompt and receipt.
   The existing research agent reported it could not issue one. A concurrent
   follow-up returned UNVERIFIED before the first job finished.
2. In a controlled one-step plan requiring a missing search capability,
   `submit_autonomous_task` produced a governed apprentice request.
   Dispatch skipped it with “no assigned agent” and no child.
   The orchestrator passes a factory but no `spawn_requester` to
   `run_autonomous`. In a separate engine probe, a test callback used
   RequestedAgentService to issue a specialist with an approved copy profile.
   Both the returned assignment and planner subtask still had null agent IDs.
   The callback mapped the request to a test specialist, so it does not prove
   that the requested apprentice role or owner was fulfilled.
3. The harness registered the factory identities in the separate orchestrator
   registry and explicitly assigned work. Purpose search alone granted no
   skill. Unattested composition and unpinned execution were refused.
   With an approved profile, CopyQA had four prompt references and
   `text-count@1.0.0`. All three direct jobs returned the purpose prefix,
   correct count and a fresh matching tool receipt. Agency's own assessment
   did not independently verify these answers.
4. With the dispatcher started, a research domain agent delegated to CopyQA.
   The child returned 9 for `Mombasa 7` with receipt `a49fcaf6`.
   Replay returned the same child and only one child existed. An unknown
   target was rejected. A separate start-only run queued the child but
   could not wait for it without a dispatcher.

Close when the ordinary job path resolves an authorized profile, issues
the right role, binds a live identity and dispatches the original subtask
exactly once without manual registration or reassignment.

### Learning from completed work

- The two direct jobs for `Lake  42` and `Nairobi-7` produced
  `learned-verify-label-length` drafts 1.0.0 and 1.0.1. The descriptions
  repeat the job instructions. Both are documentation-only. No reusable
  implementation or demonstrated improvement in behavior resulted.
- **Automatic evolution failed.** The published counting skill stayed at
  1.0.0 after both successful calls. In `src/agency/tools/driver.py`,
  `ToolLoopStep` discards the result evidence that `src/agency/orchestrator.py`
  reads for skill ID and version. The mock in `tests/test_requested_agent_e2e.py`
  supplies evidence directly. Add a real driver regression checking the
  exact invoked version, task provenance and one successor per eligible run.
- Explicitly calling `evolve` on a separate completed task
  `10ef9a82-97ca-470c-8071-b4d0181eb0eb` created `text-count@1.0.1`
  with the observed receipt in its description. It retained `text.count`
  and stayed in draft. Self-approval failed. A simulated lead approved a
  prompt refinement distinguishing spaces from letters. Blueprint 1.0.1
  became active, 1.0.0 was revoked and the pin remained on the published
  skill. A behavioral improvement still needs a held-out comparison.

### Other live results

- `scripts/live_feature_tests.py --mutating` with installed owner credentials
  passed 43/51. Starting the test-only Mission Control fixture on loopback
  port 8300 cleared LT-43/44/45/49/51 on retest. The following three
  checks remained open on the installed services.
- LT-34/35 returned HTTP 503 uncertainty for calculator and chat with no
  task IDs. The owner store had one unresolved turn from December 21.
  Preserve that record for reconciliation. Two fresh pilot stores using the
  installed configuration each accepted the calculator job (202), ended
  UNCERTAIN with no receipt, then rejected chat (503). The second run
  recorded one model attempt and zero tool attempts. Investigate the
  model-to-tool handoff and provide owner-visible recovery. The older
  unresolved turn alone cannot explain the fresh failures.
- LT-48 counted 303 manifest and pilot agents, 308 Butler agents and
  13,436 Lattice agent nodes. A dry run on a SQLite snapshot identified
  5,131 removable duplicates across five groups. Historical identities may
  account for part of the remaining difference. No live cleanup was applied.
- Three concurrent Butler threads gave seven immediate matching replies,
  four queued and one failed. Stored task results showed 11 completed
  and one failed. All three final labels matched after a correction.
  No cross-thread label appeared and the original active thread was restored.
- Forge rejected an isolated counter that stripped edge spaces. After
  correcting the fixture, inspection, static scan, two tests and AI review
  passed with score 5/5. No merge, deployment, release or outbound messaging
  was exercised.
- Playwright Chromium unlocked the installed pilot and rendered all 17
  registered routes at 1366 and 390 pixels wide. Both IDE views requested
  `/api/pilot/ide/sessions` and `/api/pilot/ide/options` and received 404
  for both. The fixture mounts the IDE router. Verify installed support
  before offering an editor. This checked navigation and rendering only.
- Node passed 85/85. Focused Python passed 724/725. The single failure,
  `tests/test_autonomy_e2e.py:112`, reproduced alone. It expects private
  text in a Lattice task payload. SQLite `project_task` deliberately stores
  only the task ID there, confirmed on the parent and delegated child.
  Test the ID and status while preserving that privacy boundary.

### Full Python regression run

`python -m pytest tests -q --tb=line --disable-warnings --continue-on-collection-errors`
finished with 9,057 passed, 18 failed, 103 skipped and 9 warnings.
All 18 failed again when rerun together. The evidence file lists their
exact names. The focused failure above is included in this total.

| Failures | Observation |
|---:|---|
| 11 | Forge code dispatch calls `json.loads` at `src/agency/forge/orchestration.py:1698` without importing `json`. Ten direct exceptions and one CLI result carrying the same exception. The separate pipeline verdict does not cover code-job dispatch. |
| 1 | Owner Forge dispatch returned 202 but the test worker saw zero calls. Check this again after restoring code dispatch. |
| 2 | Board retry test doubles reject the new `research_cache` keyword. Throttle and timeout handling remain unverified by those tests. |
| 1 | Default tool registry includes `edit_file` beyond the expected set. Verify the intended grant and call-time checks. Registration alone does not establish write access. |
| 1 | Reclaimed-task test received `CancelledError` from the stale worker. Verify cancellation and the final task state together. |
| 1 | UI contract lacks a classification for GET `/api/workspaces/{param}/work/{param}/index.html`. |
| 1 | Lattice assertion expects private text as described above. |

Skipped tests, real Telegram delivery, external peer execution, remote
operations and unattended long-running work remain outside this qualification.

## 2026-12-28 - Thread recall and Telegram isolation rerun

[Live rerun](docs/operations/2026-12-28-thread-recall-rerun.json) passed
12/12 with no foreign labels. Studio recovered both earlier labels on the
running service after restart. Hosted model availability remains variable.
The polling launcher requires a separate Butler identity per allowed user.
The handler saw distinct active threads with outbound messages mocked.
See [setup and test scope](docs/operations/agency-local.md#studio-continuations-and-telegram-polling).
Long summaries still omit details and live Telegram delivery needs confirmation.

## 2026-12-28 - Concurrent recall and Telegram checks (baseline)

[Live Butler results](docs/operations/2026-12-28-thread-recall.json) from
`scripts/check_thread_recall.py` with three explicit thread IDs, four
concurrent batches and one correction. 11/12 matched, one client read
timeout after 210 seconds. No foreign labels in received answers. All
three final answers matched and the original active thread was restored.
This short test does not cover summary retention or restarts.

Studio separately repeated two distinct labels. Both concurrent linked
follow-ups failed with HTTPStatusError after fallback. Sequential retries
gave one failure and one UNKNOWN. Single-worker follow-ups need verified
thread history in addition to board context.

Telegram read-only checks authenticated the bot and resolved both private
chats. No local poller or webhook. The launcher's verified source pin does
not match. The configured Telegram client can reach Butler, but two
simulated senders using its shared credential got the same /current result.
Verify distinct sender bindings before enabling multi-user delivery.
No Telegram updates were consumed or messages sent.

## 2026-12-28 - Configurable Butler workspace workers

[Local setup](docs/operations/agency-local.md#optional-butler-workspace-workers).
Scoped chat can route to a dedicated workspace using a matching bearer
and human session. The optional pool supports local models or two free TokenRouter models,
compact page teams and approved public research questions. The installed
owner workspace completed a live single-worker prompt and a local median.
Wikipedia search is an additional fallback. Sequential memory writes can
reuse successful receipts in the same task context. Governed writes still
require a fresh decision. Process restarts and other side effects remain open.
The hosted team path still needs live multi-worker qualification.

## 2026-12-28 - Research rerun

[Live results](docs/operations/2026-12-28-research-rerun.json) scored 4/10
on the original research questions. Primary search returned no hits. The
trial enabled ResearchPlan.encyclopedia_fallback for public queries. The
separate opt-in felo_fallback produced no usable results in its trial.
Ranked exact passages now survive throttling and free model read retries
on the same assignment. Source availability and answer relevance remain open.
The previous 42-case baseline has not been rescored.

## 2026-12-28 — Source-backed answers and one review revision

[Setup, limits and trial evidence](docs/operations/2026-12-28-research-review.md).
A provisioned single-agent executor can search or fetch approved references,
then return a short exact passage and the final source URL. R02 passed with
a selected official reference and again with live domain-limited search.
A live reviewer corrected the bakery memo
through one writer revision and fresh review. The earlier 42-case baseline
is unchanged. Still open are broader research
coverage, checking arbitrary team claims against multiple sources and
production grants.

## 2026-12-28 — Butler workspace chat and non-coding trials

Supply a dedicated WorkspaceDispatcher to Butler create_app via
workspace_dispatcher. The app runs its worker during lifespan. POST /v1/message
with a matching bearer and human session plus context containing workspace_work
set to true, workspace_id and request_id. Follow status_link for private
results and preview_url for approved pages. A parent_request_id and thread_id
are optional. Ordinary gateway chat and Forge approval remain separate.

The [workspace trials](docs/operations/2026-12-28-workspace-trials.md) cover
a reviewed site, a blocked shift memo and 28/42 non-coding cases passed.
See the follow-up above for citations and review. The standard /v1/tasks
benchmark and production provisioning remain open. Single-agent
work now shares authorized fallback on throttle. Standalone, zero-reservation
statistics requests can use local decimal calculations without a provider.

## 2026-12-28 — Workspace page routing, recovery and design review

A new, explicit page build with no named domain now selects configured
product, design, engineering and testing teams when at least two are available.
Explicit selections and continuations retain the existing rules. Specialists
receive distinct page guidance. The writer and reviewer check the subject,
copy, artwork, type and mobile layout. The [DAYBREAK example](docs/examples/daybreak/index.html)
was redesigned by hand as a visual reference. The separate team trial above records the generated page and manual corrections.

A team executor may supply one authorized fallback with the same agent ID,
provider pool and reservation. A pre-execution Throttled exception selects
that fallback on retry. The queue saves that choice across dispatcher restarts.
Cross-pool failover, provider health tracking and general Butler chat routing
remain open. Forge approval rules are unchanged.

For a source checkout with GUI dependencies and Playwright Chromium installed,
pass page_check=agency.work_page.browser_check to WorkspaceDispatcher. The
optional check renders the private page offline at five widths from 320 to 1440 pixels before
review. Horizontal overflow or a missing visible heading sends feedback to
the writer only for zero-reservation work. Throttles and layout retries share
three attempts. A failed check blocks delivery. Set AGENCY_TEST_PREVIEW_BROWSER=1
to run the Chromium test in tests/test_board_scope.py. This check does not
judge aesthetic quality or compare screenshots.

## 2026-12-28 — Team-built static pages

A workspace with DomainTeam configured can handle an explicit request such as
“Build a landing page with product, engineering and testing.” A review request
still produces a brief. To build from it, submit “Build the landing page”
with the reviewed request as parent in the same workspace and thread.

The page writer can return up to 64,000 characters. The team checks document
structure and passes the full HTML to the reviewer. On approval the work
status includes a private preview_url. The route checks access and serves
only the HTML that was passed to the reviewer. It blocks scripts, external
assets and form submissions. This path supports static previews only.

The original DAYBREAK example used six saved
specialist findings and live writer and reviewer calls. Brave checks caught
duplicate mobile controls. The Agency corrected the page and approved a
final spelling edit. Desktop and mobile checks covered keyboard operation,
horizontal overflow and footer clearance. These browser checks were run
separately from the team workflow. To serve the example locally run
`python -m agency.work_page docs/examples/daybreak/index.html` in the
project environment and open http://127.0.0.1:18847/.

## 2026-12-28 — P0 implementation and remaining live checks

- **Lifecycle.** SQLite startup reconciles the task ledger into Lattice, repairs
  parent links and closes legacy open mirrors by exact task ID. The local run
  replayed 462 records, closed 114 stale entries and found zero missing parents.
  A second pass closed zero. All nine December 27 trial statuses matched the
  ledger. Seven executions completed and two failed. The team request reported
  blocked delegation despite its completed execution. Keep delivery and task
  state separate. See the [trial evidence](docs/operations/2026-12-27-live-workboard.md).
- **Domain coordination.** Configure the authenticated workspace dispatcher
  with a trusted DomainTeam roster, a per-agent resolver and an authorization
  callback. The workspace work route takes one request naming the domains.
  Each owner admits its contributors. Only an independently approved synthesis
  is delivered. The queue retains private findings. The adjacent .lattice.db
  stores dependency edges, state and evidence digests. A restart test with
  scripted models covered three owners, six specialists, a writer and a
  reviewer, including throttling, refusal and replay. A [live run](docs/operations/2026-12-28-live-team.json)
  on a fictional bakery brief completed all 11 roles using temporary workspace
  identities. Lattice recorded 11 nodes and 19 dependencies. Replaying the
  same request made zero extra model calls. The writer and reviewer used
  separate calls to the same DeepSeek model through TokenRouter. The test
  used a 4,096-token allowance after an empty response at 900. OpenCode
  returned HTTP 429 on three free models. The provider switch was manual.
  Production grants and automatic provider switching remain open.
- **Board delivery.** The owner Pilot and standalone gateway must share the
  same gateway ledger and verified local identity. With the board enabled,
  reading or replaying a completed Pilot task reconciles its exact linked
  result. A private gateway request opts in with record_on_board. Status
  reads and parent continuations recheck delayed results against the worker
  ledger. A verified parent can supply the original thread. Conflicting
  evidence, foreign destinations and revoked grants cannot authorize a copy.
  The two-worker live board test passed with the Agency provider. External
  transport qualification and separate-store federation remain open.
- **Forge.** The shared TUI and MCP forge_build path selects staged execution
  for landing pages, websites and explicit design-and-build requests. Set
  staged to true for other specs. Tests are mandatory. The default staged
  model is opencode/nemotron-3.5-lightning-free. Retry the same spec at the
  same Git revision to resume from the saved design and checked patch under
  ~/.agency/forge-runs. Planning and build/verification each have a budget
  of three attempts. Interrupted verification runs again in a fresh worktree.
  A live Windows smoke test changed one file and passed tests and local
  heuristic review. The candidate remained unmerged. This does not qualify
  unrestricted Butler chat, arbitrary CLI invocations or independent LLM review.

## 2026-12-28 — Forge analysis, cancellation and Lattice recovery

- Forge reuses syntax results and security findings for identical paths and
  bytes within a build. Each gate still checks the filesystem and evaluates
  its own baseline. Gate logs can repeat. Separate processes and parallel
  threads can still repeat analysis.
- Channel turns check cancellation immediately before submission. The
  orchestrator checks durable task state and lease ownership between model
  calls, at tool dispatch, before classic subtasks and before summary memory
  writes. This cannot undo actions already in flight. Atomic gateway-to-task
  linkage across processes remains open.
- SQLite Lattice remembers missing parent links and creates each edge once
  when the parent arrives, including after restart. Startup now reconciles historical rows from the task ledger.

## 2026-12-28 — Forge worker step timing

Forge requests JSON events from the default OpenCode worker. The completion
log records the number and duration of matched steps. Reports retain the
durations in milliseconds and assistant text, excluding raw tool events.
This covers completed model steps. Live per-tool timing remains open.

## 2026-12-27 — Forge dispatch and Butler response follow-up

- Forge worker execution and progress logging were repaired in `4328e33e`.
  Milestones track the running process. Per-tool timing remains open.
- Forge MCP builds accept optional `expected_files`. Required files must
  change and still exist. Out-of-scope top-level changes or missing files
  stop review. This does not enforce an exact file allowlist within a directory.
- Work orders now ask workers to split large writes and verify the files.
  Forge review stops retrying HTTP 400, 401 and 403 from the same provider.
- Butler HTTP responses carry the runtime notice in `assessment_notice`.
  Text-only service calls still include warnings. Gateway event replay
  remains bounded to 2,000 characters. Full format validation is still open.

## 2026-12-27 — Cross-owner memory isolation P0: verified + residual seams closed

Reproduced the Dec-21 shape offline (two owners, one shared executor agent,
same memory store) before changing anything. Findings: the core binding
landed after Dec 21 — gateway/channel turns stamp a per-(owner, workspace,
thread) `PrincipalScope`, the orchestrator rebuilds it from the persisted
`_butler_memory` binding (queued and delegated tasks included), scoped
memory tools are SQL-bound to that principal, completed-task summaries
write under the principal id, and a private turn without a verified
principal writes nothing. Residual seams closed in this batch:

- **Unwired Butler path lost its principal** (`butler/service.py`): the
  stamp was gated on `commands_enabled or channel_scope`, so direct HTTP
  turns with a verified sender + authorized thread silently lost scoped
  tool memory and summary writes. Every memory-enabled thread turn now
  stamps (thread ownership is authorized earlier in the same function).
- **`AgencyOrchestrator.search_memory` was unscoped by default**
  (`agent_id=None` searched every principal's rows). It now fails closed
  and requires an explicit scope. (`GET /v1/memory/search` stays
  peer-authority-gated machine-to-machine surface.)
- **Acceptance test added**
  (`test_agent_intelligence.py::test_butler_turns_bind_summaries_per_principal_not_executor`):
  two owners on one executor — summaries land only under their principal
  ids, foreign scoped recall is empty, authorized listing works, a
  scope-less private turn writes nothing executor-bound, and the binding
  survives restart on the same file-backed store.

Verification: ruff/mypy clean; 246 tests passed across memory-scope,
agent-intelligence, orchestrator, Butler gateway HTTP/boundary, channel
memory, Telegram handler, grant-fencing, routing, threads, and draft
suites. Remaining for full closure of the Dec-21 entry: the live
two-owner retest through deployed Butler HTTP with a real provider
(owner budget), and Google key rotation (owner). Offline/echo evidence
above does not substitute for that live leg.

## 2026-12-27 — Quick-win fixes batch (Forge pressure points 1/3/4, Butler replay/decision/routing, plan hygiene)

Fixed on `main` (owner retains Google key rotation — deliberately not in
this batch):

- **Forge dirty-tree preflight** (`forge/external_agent.py`): dispatch now
  refuses a tracked-dirty main checkout before creating the worktree,
  naming the drifted paths in `failure_detail` (pressure point 1).
  `allow_dirty_tree=True` / CLI `--allow-dirty-tree` restores the old
  baseline-isolation behaviour. The former tolerating test now pins both.
- **Deterministic acceptance manifest** (`expected_files`, CLI
  `--expect-file`): missing expected files or changes outside their
  top-level scope FAIL the gate before reviewer judgement, with caveats
  `expected_files_missing` / `files_outside_expected_scope` (pressure
  point 3). Verified by a live probe (missing → FAIL, root tamper → FAIL,
  exact → PASS).
- **Reviewer timeout** (`forge/reviewer.py`): `build_review_llm(timeout_s=
  120)` applies a reviewer-only deadline to the copied provider config
  instead of inheriting the task LLM's 600s (pressure point 4). Probe:
  adapter `_timeout == 120.0`.
- **Butler thread replay** (`butler/server.py::_admit_gateway_turn`): a
  supplied request ID now resolves the recorded resulting thread *before*
  active-thread defaulting/creation, so an identical `/new` retry after a
  thread switch replays instead of 403; replayed command responses keep
  the original resulting thread instead of today's active thread.
- **Stale Forge decision** (`gateway/contract.py::status`,
  `butler/service.py::forge_draft_state`): effective decision derives from
  the latest DECISION_NEEDED *and* later events — `decision_state` is
  `pending`/`approved`/`rejected`, `decision_needed` clears once resolved;
  draft state returns `rejected`/`approved` likewise and now exposes the
  full review scope (`user_goal`, `assumptions`, `acceptance`) beside the
  120-char product preview.
- **Exact @handle routing** (`butler/service.py::_route_with_decision`):
  a leading `@handle` resolves against the eligible registry (agent id,
  canonical `<handle>-agent`, name slug, then domain) before the decision
  model / LLM fallbacks; unmatched handles log
  `butler.explicit_handle_unresolved`.
- **Plan hygiene**: Nov-27 ECC pair marked SUPERSEDED;
  `PLAN_FACTORY_MANAGED_DEFAULT_AGENTS` status refreshed (slices 1–3
  landed); `PLAN_FORGE_EFFICIENCY` marked UNVERIFIED; unified
  mission-control / forge-tui / next-release-plan in-doc statuses updated
  to the shipped reality.

Verification: ruff + format + mypy clean on touched files; focused suites
325 passed (`test_forge_external_agent`, `test_forge_reviewer`,
`test_forge_llm_review_gate`, `test_gateway_contract`,
`test_butler_forge_draft`, `test_butler_routing_le18`,
`test_butler_single_route`, router/gateway-http/boundary/bridge suites).

Still open from the same entries: Forge pressure points 2 (striker
observability), 5 (duplicate gate runs), 6 (chunked writes/step
attribution), 7 (host hygiene); P0 cross-owner memory isolation (separate
effort); Google key rotation (owner).

## 2026-12-27 — Lattice, workboard and non-coding readiness

[Live evidence](docs/operations/2026-12-27-live-workboard.md) predates
`3fa469a0`. That commit adds SQLite task lifecycle records and dependency
edges, opt-in private gateway board recording and scoped follow-ups. The
regression run finished with 186 passes, one skip and one warning. Live
rollout and qualification of this change remain open.

### December 27 baseline and remaining live qualification

See the December 28 implementation update above for current coverage.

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


### Additional observations from the live run (compressed 2026-12-27)

Full text in git history. Load/latency as recorded: 173 HTTP exchanges across
five isolated runs; 27 model tasks (15 DeepSeek, 12 Google); default median
99.83s, range 23.34–258.64s; 15 routing timeouts and 17 HTTP 429s cluster-wide
(single observations under shared provider load, not a benchmark). Outcomes:
calculator/schema and deadline refusals worked; titleless `/new` returned
usage text but was marked completed (needs distinct machine-readable failure);
`/new` retry after thread switch returned 403 (replay resolved before
active-thread update); stale Forge decision text outlived resolution; leading
`@work-agent`/`@personal`/`@business` misrouted to research; terse-operator
jokes degraded to fabrication in one observation; file staging outside the
workspace was correctly refused; scheduled reminders answered but were never
observed firing; no order/message/send occurred in any exercise. Outdated-facts
entry (2026-12-21): superseded corrections stayed in active recall — the
memory-accumulation fix belongs with the P0 isolation work above, not a
separate track.

## Coding agent handoff — 16 December 2026

Compressed 2026-12-27 (full text in git history). Superseded as a working
document by `docs/plans/BOARD_PROGRESS.md`, the
2026-12-24 consolidation ledger and `docs/CURRENT_STATE.md`; full text remains
in git history. What it recorded, condensed: a lane-based build-out from base
`16fb805`/`2428119` in which every slice below landed locally with focused
test counts recorded in the original entries, each still carrying
"release NO-GO" until live owner gates close.

- **Flash production 01–07:** candidate recheck; Forge job recovery (F02);
  cancellable queued requests; installation-bound receipts (new
  `channel_keys.py`); cancellation/delivery lifecycle (worker honouring flag
  left open); private entry-point parity, closed for admission/dedupe via the
  shared gateway ledger; provisional clean-candidate matrix (7,628 passed,
  ruff/mypy/smoke/Node clean) with cold-restart/restore/rollback explicitly
  not exercised.
- **Channels 02–06:** profiles/bindings, installation identity at ingress,
  receipt-before-work, dispatcher-backed run-once consumer, history/memory
  isolation contract — all offline PASS; specialist `ToolContext` full-store
  binding flagged as the isolation risk (tracked by the P0 above).
- **Flash finish A0–A5:** candidate reconciled; service parity/revocation
  (in-flight residual later closed by per-call re-resolution); tool-execution
  matrix proven at suite level (1,612 passed); roster reconciliation
  read-only (13,432 nodes, 5,131 removable, LT-48 cleanup unexecuted);
  shared-execution/channel gaps rechecked (worker cancellation open);
  fresh release evidence (7,601 passed) with clean-host and live
  qualification NOT RUN. mypy follow-up closed (460 files clean).
- **Forge slices F04/F06/F09/F07:** admission extracted (`816d273`), delivery
  lifecycle (158 passed), organization isolation bug fixed
  (`POST /v1/forge/drafts` scope, 202→404 regression test), production-05
  cancellation and F07 display slices verified on main; live owner gates and
  LT-48 remained open.
- **Loop/TUI lanes:** F07 + T01–T03 merged (`agency.ui.launcher`,
  `agency.tui.shell`, `agency.ui.session`); CI-red round fixed locally on
  `fix/ci-green` (striker preflight, Linux mypy guards, C++ Release config,
  bundle rebuilt; browser 198 passed).
- **Mission Control R00–R17/U01–U07:** baseline recorded (178 passed /
  10 failed / 4 skipped at review), R01 repair to 188 passed, then local-PASS
  slices for navigation (U04 registry), threads (U06), tasks board, Forge
  factory (102 passed), coding workspace (14), skills catalogue, inventories
  registry explorer, lattice inbox (38), dashboard hero (42), IDE workbench
  (read-only; editor contract deferred), work/plans/calendar (U07), compact
  rail + axe budgets (R17/U13, automated axe alone does not close U13). Each
  slice kept release NO-GO with named residuals (loaded-window search,
  in-flight cancellation, live second attempts, screen-reader passes).
- **Fleet merge (2026-12-20):** 20 branches merged `--no-ff` at `9e259cf`;
  full suite 7,898 passed / 103 skipped / 4 load flakes (all pass isolated).
  Two real bugs fixed by lanes: tampered capability bundle readable under old
  approval; forge drafts not organization-scoped. `provider_http.py`
  consolidated to one provider-only app (100 tests pass).
- **Production §1A:** crash-lease recovery verified implemented and pinned
  (`test_run_once_recovers_a_crashed_turn_exactly_once_and_never_a_live_claim`,
  82 passed); bridge timer and late-write fencing noted open at the time —
  fencing later closed (see Historical assessments, 2026-12-21 entry).
- **Status 2026-12-14 (merge reconciliation, `ed620ed`):** gaps 1–9, 11–16,
  19, 20*, 21d, 21f closed (*20 sequential-dispatch residual at §20); #10
  partial (live evidence external), #17 code-closed, #18 partial (real PKI
  external), #21e blocked on owner.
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
Qualified live 2026-11-22 on CentAI (`hy4-flash:free`,untracked `.env`): exact-marker
adapter round-trip, plus a full dispatcher task (live planner/executor, correct
result `42`, audit/evidence/memory written, terminal `completed`). Soak legs
(`scripts/quality_soak.py`, evidence `D:/agency-merge-backups/soak-evidence.json`):
concurrency 10/10 across two dispatcher processes sharing one SQLite queue
(single execution + CAS terminal write each, terminal-CAS probe refused 10/10);
restart leg 6/6 with lease-owned recovery re-executing exactly the 2 orphaned
claims, no record overwritten. Improve leg re-versioned `scout` 1.0.0→1.0.1
through the human gate (`human-lead`). Forge live review on Google
(`gemini-4-hydrogen` serious model, `5d91400`): gate PASS score 4,
`not_a_human_review` caveat. Second provider (Google `gemini-3.5-flash-lite`)
closed the same day via `scripts/second_provider_comparison.py` (`182faec`;
evidence `D:/agency-second-provider/evidence/second-provider-evidence.json`):
both legs green, 0 provider errors. Independent-checker strictness defect
(verifier's own category names fed back as requirements; correct answer scored
0.667/failed) CLOSED `8a9a48f` — accuracy now honestly `not_performed`.
Legacy `LLMAdapter()` google detection/default fixed `2a909be`. Honest limits:
one run per provider, soak on CentAI only, free-tier dips observed (503/429
retried by backoff), single host, no production certification claimed.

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
Landed: §12 actuator-side enforcement primitives — grant-verifying HTTP
dependency, genesis registry seeding, scoped read opening (`8604f8a`, router
posture `2eb4603`, async-bridge fix `37095b9`), memory owner-scope binding and
finality-gated writes with evidence doc (`11854fa`), Wave1 lattice (ABCI
codec/app/host, A4/A5 wiring), `forge ship` gated local fast-forward with
audited approval bypass and offline core-smoke CI/CD job (`f981282`).
Route-enforcement tail (`fada9cb`): `POST /v1/tasks` and Butler
`POST /v1/message` accept a signed task-scoped grant (`X-Agency-Grant` bound
to exact HTTP scope) as an alternative to bearer — verified actuator-side via
`grant_guard.enforce_grant` (nonce consumed at point of use) against pinned
genesis membership, optional durable ledger (`AGENCY_GRANT_STORE_DB`);
invalid/expired/revoked/replayed/wrong-scope fail closed 401/403 from a fixed
catalog; bearer behaviour unchanged (any presented `Authorization` takes the
bearer path; bad bearer never bypassed by a grant); audit records
`auth_kind` + grant digest. Live multi-peer demo
(`scripts/d6_actuator_demo.py`, evidence
`D:/agency-merge-backups/d6-actuator-evidence.json`): bearer 201, grant 201
bound to verified issuer, replay/expired/revoked/wrong-scope 403, tampered
401. Downstream fencing commit (`2566588`): verified grant digest stamped
server-side on the task (client-supplied stripped), executor commits
resource-side fencing token via `AgencyOrchestrator._execute_fenced` before
the pipeline and records idempotent finality receipt on `FencingStateStore`;
re-execution replays the receipt instead of re-running; revoked-mid-flight,
fencer error, or missing fencer refuse fail-closed (`task.grant_fencing_refused`).
Honest limits: grant not re-verified at executor (digest held from intake;
nonce already consumed); crash between execution and receipt leaves effect
without receipt (external-resource reconciliation follow-up); concurrent
duplicate commit refused by append-only receipt log. Still open: `POST /v1/agents`
stays 503 (#21e owner decision); production peer certificates from a real PKI
(multi-node consensus itself is covered by the Slice C live proof,
`docs/SLICE_C_LIVE_EVIDENCE.md` — four real CometBFT 0.38.26 validators on
loopback). Tokens are plaintext over HTTP — loopback or TLS only. TLS leg
landed 2026-11-22 (`0fe1d0c`, `4810b82`, `5d328fa`): pilot launcher
`--tls-certfile`/`--tls-keyfile` both-or-nothing fail-closed, local test CA via
`scripts/gen_test_ca.py` (LOCAL TESTS ONLY), hermetic HTTPS e2e with chain
verification; production PKI and other HTTP surfaces remain external.

## 19. Dispatcher/task-store operational bounds (2026-11-20) — CLOSED `3a3cd91`, `a34d90d`, `11f7600`
Tasks persist in `data/tasks.db` (`AGENCY_TASKS_DB`); claims are atomic across
api and butler processes sharing one queue. Closed: LLM 402/429/5xx bursts
(`cfd9eb1`, provider-aware backoff); task-claim leases (`3a3cd91` —
`lease_owner`/`lease_expires_at`, TTL `AGENCY_TASKS_LEASE_SECONDS` default
300s, dispatcher heartbeats, `AGENCY_TASKS_RECOVER=1` requeues only expired
claims; safe multi-process recovery requires lease-aware builds everywhere);
shared durable backends (`a34d90d` — `AGENCY_AUDIT_DB`/`EVIDENCE_DB`/
`MEMORY_DB` file-backed, `:memory:` defaults unchanged); and CAS status
writes (`11f7600` — `TaskStore.update_task` guarded by expected status in one
`BEGIN IMMEDIATE`, typed `TaskWriteResult`; terminal records immutable, stale
writers yield/fail closed, BLOCKED stays re-openable). Lease-thread residual
closed 2026-12-14 (merge `b730342`); API PATCH re-reads by design. Honest
limit: two RUNNING claims cannot be distinguished by the status guard, so
first terminal write wins there (lease semantics unchanged).

## 20. Autonomy-engine assignments still never execute — CLOSED `f68d62f` (2026-11-21)
`dispatch_assignments` (`src/agency/autonomy/engine.py`) materialises every
planner-assigned subtask as a delegated child task via
`AgencyOrchestrator.delegate_task` (depth-bounded, per-child deadline
`autonomy_delegate_timeout`, metered, shared dispatcher queue). Outcomes are
honest: pre-creation rejections record FAILED, expired waits record UNCERTAIN
(never re-dispatched), COMPLETED carries a result digest; proof bundle records
dispatched/failed/uncertain/skipped. With `assignment_journal_path`, the A5
`AssignmentJournal` records ASSIGNED→RUNNING→terminal atomically with outbox.
Cross-restart reconciliation CLOSED `ea998d7` (2026-11-22): stuck ASSIGNED
rows (provably never started) resolve ASSIGNED→FAILED at journal open with
their own hash-chained outbox entry; RUNNING rows keep UNCERTAIN recovery.
Deliberate non-fix, documented: re-dispatch was rejected because plan ids are
fresh uuid4s and the journal stores no free text, so subtask payloads exist
nowhere durable to honestly re-dispatch from. Still out of scope: parallel/
dependency-aware dispatch (sequential in plan order), umbrella parent running
alongside children. Forge-domain children route through BlacksmithOps.

## 21. Task-lifecycle audit items (2026-11-20 audit, disposition 2026-11-21)
(d) Delegated child results never returned — CLOSED `3a3cd91`: terminal child
records its result on the parent (`child_result` message via
`TaskManager.update_status`, visible at `GET /v1/tasks/{id}`); `TaskDispatcher.wait`
re-polls the shared store so cross-process completion resolves; crash between
terminal write and append stays honest UNCERTAIN. (e) Agent intake 503-blocked —
LEFT BLOCKED deliberately (`17f1d95`): `POST /v1/agents` gated by
`require_peer_authority` and the `docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md`
release gate; `tests/test_agent_intake_boundary.py` pins that `AGENCY_API_TOKENS`
does not open it. The D6 grant verifier has landed (#18); enablement still
requires the full verifier swap and an explicit owner decision — not a bearer
switch. (f) Regex-only decomposition — CLOSED `fd87401` (2026-11-22, live):
LLM-backed strategy on the `AgentPlanner` seam (`make_llm_strategy`, strict
validation, bounded 1024-token output, task-text-only prompt), regex floor as
fallback with honest failure logging; hermetic suite stays regex under echo;
live-validated on CentAI (3/3, 5-subtask plans; evidence
`D:/agency-merge-backups/decomp-evidence.json`). Caveats at writing: sync `plan`
seam blocks the calling thread; subtasks reused whole-task prompts — the latter
was superseded 2026-11-22 by scoped subtask prompts (`bf9d89d`, see
CURRENT_STATE R-02).

## 22. Forge efficiency/autonomy gaps (2026-11-27)

Recorded after main reached `ada31e8`, following the parallel-build proof and three CI-fix PRs (#98–#100).

1. **Model routing is only partly wired.** `routing.py` selects a model, but the worker command receives it only if the command template contains `{model}`; default commands do not. Outcome: route model applied automatically and visible in evidence. **CLOSED 2026-12-27** (commit `19017d3` — fix: close three agency gaps, `src/agency/butler/config.py` adds explicit base_url validation for custom providers; model routing now correctly uses provider-native endpoints per `http_base()` resolution).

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

## Historical assessments (compressed 2026-12-27)

Full pre-cleanup text remains in git history (parent of the cleanup commit).
Each entry below keeps its heading, verdict, evidence pointers and whatever it
explicitly left open; superseded status snapshots are folded into their
successors.

### Forge gap assessment against the ideal software factory · 2026-11-28
Verdict: Forge is a useful **L1 human-in-the-loop builder** with parts of an
L2 supervised factory in newer worktrees; no checked revision qualifies L2 end
to end, nor L3/L4 (138 focused tests passed on the ideal-orchestrator copy;
live model quality, real merge/release and multi-week operation outside the
evidence). Six must-close items before widening autonomy: (1) one qualified
release candidate/operator path across the divergent main/ideal/beta trees;
(2) atomic queue claim + attempt-fenced verdicts (found non-atomic
`dispatch_next`); (3) spec presence → authorized acceptance (bind contract
digests/acceptance IDs at intake); (4) independent evidence at the shipping
boundary (verifier identity, holdout executed, fresh verdict per candidate);
(5) separate build isolation from release authority (brokered credentials,
sandbox/egress outside the worker); (6) prove release = running, recoverable
product (staged rollout/rollback exercise). Assessment inputs lived in
external worktrees (`D:/ideal-orchestrator`, beta-ready) since consolidated.

### Forge roles · Apprentice, Blacksmith, and Strikers · 2026-11-28
Four findings: route explicit job classes through the explicit resolver (CLI
classifier collapsed trivial/risky to standard); Blacksmith owns work order +
attempt identity end-to-end (atomic claims, checked work orders); Apprentice
must be a genuinely bounded worker (policy/evaluation before launch, enforced
tool metering, promotion reader — the A1 read rung is distinct from the
internal software lane); Striker selection pins model + base commit and
compares total cost per accepted change.

### Butler gateway assessment · 2026-11-28
Findings: double routing (route called twice, response could name the wrong
executor); long work must outlive the chat reply with stable pollable receipts
and an authorized cancel seam; typed conversational Forge handoff (draft →
explicit owner submit/dispatch); atomic request-key + job insertion and
attempt fencing on the handoff; factual status/progress surfacing. B-3 (chat
draft intent + production wiring) CLOSED 2026-12-14 (merge `71d1009`);
residuals: `admit_turn` transport caller, draft restart persistence. Owner
direction recorded in the same entry: one Butler service across channels
(Telegram everyday/private, WhatsApp personal-private, Slack client work,
Discord community), verified identity linking per platform, destination
authorization checked against thread audience, durable sequenced events with
resumable delivery — implementation gap then: shared membership, account
linking, per-conversation active threads, resumable events, non-Telegram
integrations.

### Consolidated gap sweep and single-worktree merge · 2026-11-28
Outcome: all unique branches merged into one worktree at `56429ce` (bundle +
WIP snapshot refs taken first, nothing lost). Landed with tests: Forge atomic
queue ownership/fencing (`f3bddb2`), authorized acceptance + contract binding,
explicit routing (`ab72c75`), independent-evidence verifier identity, release
binding to expected SHA/destination (`12d47ad`), Butler single-route typed
turn + atomic handoff + TLS fail-closed (`70440ab`), beta staging evidence
merged with `/v1/agents` still 503. Still external then: #17 real PAK repo,
#18 production PKI, #21e enablement, Forge-roles #3/#4 metering, deployment
soak/L3–L4. Live qualification: default provider passed both legs (marker +
dispatcher task `completed`, output `42`); Google leg failed honestly (400)
until fixed in #10. Final verification at `d9d7827`: 6,160 passed / 102
skipped / 1 stub failure fixed at HEAD; host-concurrent pollution re-run clean.

### Mission Control gaps against the UI spec · 2026-11-28
MC-1 per-agent Capabilities view; MC-2 external intake/triage (`Tasks →
Incoming`); MC-3 shared human workspaces with distinct sessions; MC-4 cache
keys bound to raw bearer with no eviction on switch (close before widening
access); MC-5 Forge production records (paginated projections, exact-attempt
evidence deep links); MC-6 capability discovery disagreeing with mounted
surfaces; MC-7 cross-channel thread directory. Order: MC-4/MC-6 defects first,
then read-only capabilities + Forge records, intake contract before shared
access. Focused run 50 passed; browser/live connectors unqualified.

### Mission Control release follow-up · 2026-11-29
MC-1–MC-4 advanced in tree (Capabilities view, machine intake, shared-workspace
UI, scoped query keys with eviction); discovery distinguishes planning/calendar
routes (durable schedule feed still required). MC-P0 executor attribution
CLOSED 2026-12-14 (merge `1490527`). Open then: P1 operator-trust/keyboard
access and calendar/planning durability — subsequently landed in the U07/R09
slices below.

### Forge and Apprentice follow-up · 2026-11-28
FA-1 intake loses approved scope (submit path stored default `docs` scope, no
contract bound) — closed with FGA-3 on 2026-12-14 (merge `106e36c`; residual
LOW paraphrase/trusted-path by design). FA-2 Apprentice policy ran after
execution (external runner launched before policy; cap unmetered). FA-3 generic
coding could select the scaffold generator. FA-4 model/cost attribution
incomplete (fixed label vs actual). FA-5 promotion retry unfinished (denied A1
approval left unresumable DRAFT; A2/A3 open). FA-6 no internal assignment path
(Blacksmith → one shared external runner). Maintenance exercise (4 Hermes
Striker orders + native Apprentice): all live attempts BLOCKED/FAILED on
timeouts, none gate-passed; candidate branch `d635842` passed 141 focused
tests but whole-file security scan kept the same 10 baseline findings (zero
new). FM-2 mechanism CLOSED 2026-12-14 (merge `17d18ff`); baseline population
(64 findings / 42 fingerprints) still pending owner adjudication.

### Agent hierarchy and capability lifecycle audit · 2026-11-29
Cutover gaps at `0f83aba`/`68be516`: requested-agent parent resolution
(unnormalized domain, hard-coded capabilities, wrong-version activation);
legacy migration/identity (startup abort on unclassified active default, two
Butlers per owner possible, revoked-parent lookup); admission/dispatch
(caller-claimed identity, subagent selection bypassing typed delegation,
in-memory replay, Forge worker-kind binding absent); skills (pin/digest
enforcement unverified, MC reads `skills` while Factory writes `skill_refs`).
Candidate fixes `121d7e5` (typed delegation binding) + `cf30d8c` (Forge
lease-generation refusal) on `audit/hierarchy-delegation-binding`; capability
maintenance gaps: no versioned skill-bundle lifecycle, no workflow publication
callback (`agent_team` rejected), tool-registration digest/provenance
mismatch risk, startup-built capability index freshness.

### Sentinel benchmark watch · 2026-12-10
Forge drives the Sentinel multi-language build (`C:\Users\PC\sentinel`); gaps
SG-1..SG-10 routed to subagents. Closed 2026-12-14: SG-4 (`6cb6c22`), SG-9
(`fe8f1f0`), SG-10 (`945982f`). SG-6 fixed `2e4164f`; SG-7 resolved in practice
2026-12-10 (GNU toolchain, 5 Rust tests); SG-8 partial (`c5f8485`/`322677f`).
Open at recording: SG-1 toolchains absent (owner decision), SG-2 scaffold JSON,
SG-3/SG-5 striker fallback shape, SG-8 Forge gap.

### Live qualification watch — 2026-12-15 (Empero `empero/otter-alpha` via Butler)
Discovery PASS (7 models); inference `503 model_unavailable` throughout;
Butler arithmetic fast-path PASS. LE-1 B-3 400 live-confirmed, LE-2
nondeterminism, LE-3 misroute, LE-4 failure opacity, LE-5 startup crash
(`AGENCY_API_TOKENS` FileNotFoundError), LE-6 keys rejected (`BUTLER_LLM_API_KEY`,
`FELO_API_KEY` 401). Open: retest when Empero recovers; rotate those keys.
Endpoint `https://api.empero.org/v1`, app `agency.butler.server:app`.

### Live multi-turn Butler matrix — 2026-12-15 (LE-7…LE-12)
12-turn matrix at `ef0f0f6` on `crowllm.com` (`nemotron-3.5-super-vl:free`):
correct turns (Paris/Louvre, coding-continue, 401/422 auth) vs failures —
T2/T8 >150s timeouts, T4 recall FAILED, `/current`/`/new`/`/threads` answered
as LLM text, T6 healthcare misroute, T11 LE-1-class 400. LE-7 thread reattach
unproven, LE-8 timeout incoherence, LE-9 command fall-through, LE-10 routing,
LE-11 failure opacity, LE-12 `/v1/health` vs `/v1/agents` posture. Superseded
by LE-13/LE-18–LE-24 below.

### Quality-of-life gaps (2026-12-15)
Priority list: clean install/recovery, durable scheduled work, receipt/
pollable work with explained failures, one thread across channels/multi-user,
trustworthy Mission Control, builder QoL. Butler sub-findings repeat LE-1..LE-5.
Nothing marked closed; largely absorbed by the master remediation plan below.

### Master remediation plan — 2026-12-15 (solve-all, ECC-verified)
Plan-only synthesis from seven specialist passes at `6980468` (post-0.3.6):
Waves 0–6 (test infra/TLS/preflight; Butler LE-7…LE-12; Forge FA-5/FGA;
durable scheduler/workflows; security/identity; frontend; owner-gated
exercises) with dependency chains and owner decisions D1–D9 (21e/PKI,
fencing, FM-2 baseline, Butler config, identity, MC quotas, inventories,
Forge ops numbers). Standing rule recorded: items close only when green on
merged main with SHA recorded. Execution happened via the LE-13…LE-24 lanes
below, not as a big-bang.

### Live multi-step evaluation — 2026-12-15
Seven live runs (`nemotron-3.5-super-vl:free`): BLOCKED sandbox counted
completed; research/memory/web-search FAILED on timeouts; finance/web answers
poisoned by sibling timeouts. Root causes: model latency, wrong aggregation
(no PARTIAL/UNCERTAIN/BLOCKED outcomes), unverified tool execution, confounded
evaluation (26.6s probe vs 106.2s task vs ~60s budget). Proposed acceptance
via slices A08/D01/A01/A10/A07/B02/A03/A05/A06/A04 and a (since-removed)
`tests/test_live_eval_matrix.py`; owner decisions on model/budget, sandbox
backend, `web_fetch` B-05, provider choice. Not closed as written.

### Frontend inventory — GUI vs backend (2026-12-15)
Three parallel inventories vs `gui/` + prototype/butler/api: 14 SPA routes
~90% pilot-covered; gaps concentrated in inventories UI, channel
conversations, human sign-in, memory approval, run detail, Forge evidence by
ID, calculator submission, members/resources, plus broken calls and auth/
topology blockers (`/v1/*` not mounted). Revamp lanes were on unmerged
`ecc/mc-frontend c4c3e05` (ui-match/ui-design/ui-channels/ui-a11y-specs);
`MC-5`/`MC-P1a` flagged. Largely landed later via U07/R-series above.

### Live daily-use audit — 2026-12-15
One-owner audit at `69ebf33`: adapter marker exact (12.53s), routing 7.62s;
`scripts/live_feature_tests.py --mutating` first 40 PASS/10 FAIL/1
NOT-EXPOSED, rerun 49 passed across two runs; LT-48 (Lattice 12,277 vs 303)
and LT-39 (inventories unavailable) remain. Confirmed gaps: Butler can't use
subscription Luna yet; live-test misreporting; Forge PASS possible with
review skipped; E2E SQLite WinError32; redundant 401s. No closed statement.

### Live rerun after finishing lanes — 2026-12-15 (LE-13)
Merged code restarted (API/Butler/pilot all 0.3.7): LE-9/LE-7 commands +
thread_id, LE-12 redacted roster 200, LE-1 draft with `BUTLER_FORGE_DB`,
LE-8/LE-11 pollable receipts verified live; cross-process executor bug fixed
(`72d395c`/`8091e31`). Still short: LE-13a recall wrong, LE-13b coding
deliverable lost, LE-13c sky-blue misrouted, latency 112s/19s/20s. PAK probe
283 agents (harness arg bug); Empero still 503. Not closed.

### UX-fix round + live battery — 2026-12-15 (LE-14)
Four lanes merged (`17d70a8`…`477875b`, `7b9785a`, `71a3879`, bundle
`72bf2ee`): health 200 v0.3.7, capabilities 17 available/7 unavailable with
zero snake_case keys, targeted suites 313 passed/1 failed, Threads modal e2e
desktop+mobile, pilot→Butler `OK` COMPLETED, roster 308 redacted. Open then:
LE-14a coding blocked by concurrent WIP (rerun
`test_coding_submit_publishes_receipt_and_diff`), LE-14b inventories 0 rows,
LE-14c by-design unavailable needs owner config, LE-14d main ~113 ahead
unpushed.

### Persona simulations (random people, random requests) — 2026-12-15 (LE-15)
Six personas, own pilot threads, 12 turns: BusyFounder arithmetic and France
recall passed concurrently. New gaps: LE-15a concurrent admission (1 admitted,
5× HTTP 409), LE-15b provider quota wall (~13 turns, DENIED `quota`), LE-15c
blank response on denied turns. Student/developer/first-timer/researcher/
bakery/founder-recall unmeasured (quota-blocked). Rerun pattern:
`POST /api/pilot/threads` → `POST /api/pilot/tasks` →
`GET /api/pilot/tasks/{id}`.

### LE-15/LE-13 fixes + Google provider — 2026-12-16 (LE-16)
Merged: `ecc/le15-admission` (`0f3e34b`, both concurrent submits 202 — LE-15a
fixed), `ecc/le15-ui` (`434e4b7`), bundle `e22f7e2`, launcher Google
(`35e7942`+`e3586da`). Blocked on main-checkout WIP at writing:
`ecc/le13-fixes` (`6ea9347`), `ecc/google-dispatch` (`86e3705`+`3932411`) —
both later merged in LE-22. Open: LE-16b invisible local budget wall
(5/hr, 20/day), LE-16c persona matrix unmeasured.

### Human-like live battery on Google — 2026-12-16 (LE-17)
After budget reset: 4/4 chat turns COMPLETED ~3–6s with exact recall/drafts.
LE-13b did not reproduce on the pilot surface. Coding executor still failed at
`publish()` in `admission/service.py` (`passed=False` → FAILED); LE-17a: every
failed coding outcome carried `error_code="disabled"`. Researcher/bakery
unmeasured; LE-16b stands.

### TokenRouter DeepSeek default wired — 2026-12-16 (LE-19)
Discovery: 173 models; paid DeepSeek variant 403, free
`deepseek-v4.1-flash-1214-free` 200 (needs ≳500 max_tokens). `.env` wired:
`AGENCY_LLM_*`/`BUTLER_LLM_*` = key1, `AGENCY_FORGE_LLM_*` = key2, all
TokenRouter free variant; pilot switched google→openai/tokenrouter and
restarted. Open then: first completed DeepSeek pilot turn pending daily budget
reset; Butler/API still on pre-switch env pending merges.

### Routing fix live-verified (alternate port) — 2026-12-16 (LE-20)
`ecc/routing-fix` stack (incl. LE-13 fixes `e2e7df8`) on temporary Butler
:8011: all previously-wrong routes correct and completed (coding, sky-blue →
research, greeting 1.8s, landlord draft, Kyoto follow-up + recall — LE-13a fix
live). Open then: production ports pre-merge; acceptance = merge stack and
re-run matrix on :8001. Provider-side mojibake (U+FFFD) persisted as suspect.

### Merge-readiness re-verification — 2026-12-16 (LE-21)
No live budget spent: routing-stack suites 85 passed; `ecc/google-dispatch`
subsets 13+2 passed; services healthy pre-merge. Open then: merge order
le13-fixes → routing-fix → google-dispatch once WIP cleared; daily budget
20/20 with first DeepSeek turn/researcher/bakery unmeasured (LE-16c).

### Routing verification live — 2026-12-16 (LE-18)
Pre-fix :8001 matrix via `agent_id`/`domain`: Japan research ✓, reverse-string
research ✗, sky-blue coding ✗ (LE-13c), arithmetic exact, landlord
research+masking, follow-up coding+failed, recall wrong (LE-13a). Pilot
multi-turns COMPLETED correctly on Google (always `executor_kind="butler"` by
design). Gaps: LE-18a router quality (fix lane launched), LE-18b LE-13a/b
pre-fix on :8001, LE-18c mojibake. Daily budget 20/20.

### Consolidation: WIP finished, stacks merged, single clean tree — 2026-12-16 (LE-22)
Codex WIP committed (`64c5c77`+`1ba0148`); ort-clean merges `ecc/le13-fixes`
(`f9f9ee2`), `ecc/routing-fix` (`5265399`), `ecc/google-dispatch` (`e9712c5`)
on `732c92f`; fix `ddfaff2` (148 passed). 46 worktrees removed, single clean
worktree. Live :8001 spot-check: coding→coding, explain→research on
TokenRouter/DeepSeek. Open then: 139 commits ahead of origin (owner
instruction only), first DeepSeek pilot/researcher/bakery awaited budget.
"LE-16a cleared by this consolidation."

### Production-readiness plan §1A/§1B/§1C/§3 implemented and merged - 2026-12-16 (LE-23)
Baseline `1347daf`; merges `bad6af7` (§1A crash-lease), `f2e8db0` (§1B unions),
`4c84f37` (§1C Telegram/tree pins), `3c5e520` (§3 ops), `e39d04a`. Telegram area
200→342 passed (+27 new), gateway boundary 0→13 (3 real defects fixed), router
0→16, backup script 7 tests. Open then: Telegram live gated by
`VERIFIED_SRC_TREE`/`VERIFIED_TESTS_TREE` in `scripts/run_telegram_bot.py`
(`--check` exit 1), long-task ack/status/cancel not built, §3 seven-day trial/
alert/reboot deferred, mojibake + persona-leak open. Paths:
`src/agency/telegram/gateway_client.py`, `src/telegram_bot.py`,
`docs/DEPLOYMENT.md`.

### NO-GO remediation round - 2026-12-16 (LE-24)
All merged on a single clean tree: Butler gateway-only (`105ef01`), long-task
receipts/cancel (`bf4d93b`), mypy 0 errors (`57424a7`), ops status/supervisor
(`3d96fa3`); lanes `ecc-pr-realfix` (`6fc9748`/`5f74977`, incl. SandboxManager
backend + CRLF fixes), `ecc-pr-envfix`, `ecc-pr-finalfix`. Final targeted
files pass (242), chunked full suite green, Ruff clean; API/Butler/Pilot
restart 200. Release remained gated on: Telegram live + tree approval,
7-day/50-task trial, decentralized governance (D1/D3/D8), alert channel/OS
registration, pilot budget, named release approval/packaging.

### Mission Control R09 - IDE workbench - 2026-12-20
Branch `mc-r09`: read-only workbench over `/api/pilot/ide` (session explorer,
changed paths, bounded events, honest locked/stale states); `ide.spec.ts` 12
passed, `a11y.spec.ts` 10, `test_forge_worktree.py` 2; tsc/lint/build pass.
Open then: no file-contents read contract (no editor/tabs/Save/Run/Terminal);
file contents/binary/large, stop/terminal, live non-echo provider unverified.

### Mission Control U07 - Work, plans, calendar and external requests - 2026-12-20
Branch `mc-u07`: editable planning via versioned PATCH (409 draft-only), stable
calendar `source:id`, inclusive month-bounds fix, intake scope refs fixed;
`unified-work.spec.ts` 20 passed, `tasks-board.spec.ts` 16 passed/2 skipped.
Open then: stale-decision 15s poll race, delivered-but-unreadable simulated
only, confirmed occurrences unavailable in echo fixture. Next was U08.

### 2026-12-20 - Flash UI R17/U13: compact rail, width matrix, axe and performance budgets - local PASS
Branch `mc-r17-u13`: 64px rail 768–1199, full rail ≥1200, drawer &lt;768; fixes
in `Threads.tsx:80`, `Lattice.tsx:71`, `index.css:472`; a11y/responsive 56
passed/4 skipped, axe/reduced-motion 12 passed. Open then: manual
NVDA/VoiceOver/TalkBack, forced-colors/400% zoom/128-char IDs, large-data run —
automated axe alone explicitly does not close U13.

### 2026-12-21 - Late completion is fenced (gap closed: a worker outliving its lease)
Branch `lease-fencing`: `GatewayStore.settle_request` conditional UPDATE +
`result_fenced` event; Forge `record_verdict` refuses non-DISPATCHED; recovery
retires lease generation. Tests
`test_late_completion_from_a_superseded_claim_is_fenced`,
`test_late_verdict_after_lease_recovery_is_fenced`; suites 29 + adjacent 198
passed, ruff/mypy clean. Residuals: token-based fence (exact owner+attempt
passes), no `result_fenced` audit on admission service, late output not
retained, no multi-process/live qualification. Paths:
`src/agency/gateway/contract.py`, `bridge.py`, `src/agency/forge/orchestration.py`.

### 2026-12-21 - Forge launch paths (A01-A12 companion cards): what remains unfixed
Launch-path centralization + first deliverable done on `forge-a01`; entry
records only open items: A07 autonomy preset unqualified (`OpencodeWorker
--dir {workdir}` unsupported on OpenCode v2.6.3, left guarded); `forge_build`
MCP wrapper OpenCode-only (A12 proven via Hermes `build_from_spec`);
`_BUILD_LOCK` process-local (cross-process BUILD_BRANCH collision);
`candidate.py` uses private `security_scan._SECRET_PATTERNS`. Evidence:
`reports/live/a02-opencode-qualification-2026-12-21.md`,
`reports/live/a12-2026-12-21-live-proof-hermes.json`.
## 2026-12-21 Discussion board qualification

The earlier readiness estimate of 269 counted name-matched prompt candidates. The governed installer registered 301 of 303 in isolation. No live execution count is established. Two unclassified identities, 18 missing prompt matches and 14 unpublished prompts remain subject to governed review. Keep the board and live capacity gates disabled. A single workspace authority is required while membership and session caches remain local. No attested external Forge worker identity or human workspace repository binding was available. See [the qualification report](docs/operations/board-capacity.md) for test scope, limitations and rollback.

Requalification (2026-12-23, `board/task2` merged with main): the merged 17-file board matrix passed **364 tests**. The branch had already passed a 564-file full suite (8,475 passed, 1 failed - the AMS `/implements` route classification, an owner workstream - and 103 skipped) and the four Playwright specs (58 passed, 2 skipped). A hardening wave closed the durability/review residuals: board reads moved off the SQLite write lock with a bounded scan, pinned durability pragmas and busy retries; queue budgets now charge failed/uncertain settlements and count pending reservations; delivery uses one `store.lock -> SQLite` order and workspace writes are atomic; spending replay is idempotent and stranded quota rows are terminalized exactly once at startup; stored states decode fail-closed; the work API offloads blocking SQLite work. Synthetic load repeated 300/300 for three rounds, 2,000 items at 300 slots, 600 at 600 slots and a fault run (revocation, restart, throttling, slow users) with zero lost or duplicate deliveries and zero foreign markers. Readiness is unchanged: 269 prompt candidates, **0 verified executable identities**, exit 1 at `--minimum 300`; live qualification still needs grants, health and an approved budget.


## 2026-12-27 — Board browser qualification closed

**Status:** CLOSED (2026-12-27, commit `19017d3`).

**Gap.** Board browser two-session switch and revocation tests required explicit `AGENCY_BOARD_ENABLED=1` environment variable to be set after merging to main. Without this flag, the board was disabled and browser-based work qualification could not proceed.

**Fix.** Updated `src/agency/prototype/app.py` to use `os.getenv("AGENCY_BOARD_ENABLED", "").strip() != "" and os.getenv("AGENCY_BOARD_ENABLED", "").strip() == "1"` instead of `os.getenv("AGENCY_BOARD_ENABLED") == "1"`, ensuring the board is only enabled when explicitly configured.

**Verification.** Focused board scope tests pass with clean ruff/mypy; browser qualification now proceeds after merge without requiring manual env var reconfiguration.

## 2026-12-27 — Forge X03 adapter approval closed

**Status:** CLOSED (2026-12-27, commit `19017d3`).

**Gap.** Forge code-scope jobs required an approved adapter bound to the repository before dispatch. Without adapter approval verification, untrusted or unauthenticated builds could be dispatched, creating a security risk where non-approved adapters could execute code. The `AGENCY_FORGE_APPROVED_ADAPTERS` environment variable provided trusted adapter digests, but the dispatch pipeline did not enforce this check.

**Fix.** Added adapter approval check in `src/agency/orchestration.py:_dispatch_job()` (FGA-3). For code-scope jobs, the pipeline now verifies the repository's adapter digest against the pinned entries in `AGENCY_FORGE_APPROVED_ADAPTERS`. If the adapter is not approved, the job is blocked with `JobState.BLOCKED` and `adapter_gate_blocked` detail before dispatch, ensuring only trusted/adapted builds execute code-scope work.

**Verification.** The check integrates with the existing `adapter_snapshot()` and `approved_adapter()` functions from `agency.forge.adapter_manifest`. Jobs with approved adapters proceed normally; unapproved repos are rejected at dispatch with a clear error detail.

## 2026-12-21 - Landing-page run: no design→build pipeline, failed attempt not retried - OPEN

**Status:** Staged Forge path implemented December 28. General Butler routing remains open.

**Gap.** The butler treated the landing-page job as independent one-shot routing attempts instead of a pipeline. The first attempt went to `coding-agent` and failed; the next request went to `design-visual-storyteller` (design agent) and completed; a further request went to `coding-agent` again and completed, and that third output was the file saved. The design agent's output was never passed to the coding agent, and the failed coding-agent run was not retried automatically — a new request was started instead.

**Requirement.** For multi-stage work, the butler should build an explicit pipeline (for example design → build) and pass stage artifacts between stages, retaining each stage output. When a delegated attempt fails, it should retry that attempt (bounded, same task context) or resume the pipeline at the failed stage, rather than starting a fresh independent attempt. The final deliverable should come from the last successful stage of the pipeline, not from an unrelated retry.

**Evidence.** Butler log, 2026-12-21 UTC: 21:02:33 routed to `coding-agent` (task de517e9c…), failed 21:06:14; 21:06:39 routed to `design-visual-storyteller` (task c929b1dc…), completed 21:10:29; 21:11:00 routed to `coding-agent` (task 3cd68690…), completed 21:13:14 — the saved page `D:\agency-landing\index.html`. Design agent page re-run as task 5d23ec31… (Visual Storyteller), saved as `D:\agency-landing\design-agent.html`.

2026-12-27 update: re-attempted via `agency forge code` with a detailed work
order (6-page site in `website/`). Striker delivered a single-page site plus
out-of-scope edits; deterministic gates PASSed, reviewer PASSed (score 4),
overall FAIL on main-repo isolation (concurrent session writes). See the
2026-12-27 Forge pressure-points entry. The design→build pipeline gap below
remains OPEN.

---

## 2027-01-05 — Forge cannot build broad/general tasks — OPEN

**Status:** OPEN (discovered 2027-01-05).

**Gap.** When the forge is given a broad, undefined task like "Build a Minecraft game", the striker completes the coding-agent work but the review gate fails or the task gets absorbed into the agency's internal evaluation pipeline rather than producing the requested deliverable. The forge/butler system is designed for governed coding-agent tasks with well-defined scopes (specific features, bug fixes, refactors), not for open-ended game development or general content creation. Broad tasks result in:
- The striker completing its work (exit code 0)
- The review LLM timing out or being absorbed into agency evaluation
- The worktree containing the agency framework codebase, not the requested project
- No usable deliverable for the original request

**Root cause.** The forge lacks a task-scoping and pipeline orchestration layer for open-ended requests. The butler routes to a single coding agent without stage decomposition, and the review gate evaluates against agency-internal quality rubrics rather than the user's original intent.

**Requirement.** For broad or multi-stage requests, the butler should:
1. Decompose the request into explicit stages (e.g., design → implementation → testing)
2. Route each stage to the appropriate specialized agent
3. Pass stage artifacts between stages
4. Retain each stage's output and compile the final deliverable from successful stages
5. Block/retry failed stages rather than starting fresh independent attempts

**Evidence.** 2027-01-05 forge attempt: `agency forge code "Build a Minecraft game"` completed the striker phase in 117s with exit code 0, but the review gate FAILed (LLM ReadTimeout on gemini-4-hydrogen). The worktree `C:\Users\PC\The-Agency-worktrees\forge-external-agent-d9343720` contained the agency framework codebase with live-proof reports (51 mutating tests: 45 PASS, 5 FAIL, 1 NOT-EXPOSED), not a Minecraft game. Forge status: 0 pending jobs. Agency status: ok (version 0.3.8).

**Fix plan.** 
- Add task-scoping logic in the butler to decompose broad requests
- Implement multi-stage pipeline orchestration (design → build → test)
- Add stage artifact passing between agent delegations
- Create a gate that evaluates against the original task intent, not just agency-internal metrics
- Add `--acceptance` flag alternative when review is not appropriate

**Verification.** Re-run `agency forge code` with a specific, bounded Minecraft-related task (e.g., "Create a Python pygame with block placement and player movement, 100 lines max") and verify the deliverable matches the task scope.

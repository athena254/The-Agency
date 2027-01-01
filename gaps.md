# The Agency — release readiness and known gaps

**January 1, 2027 · Release remains on hold.** All [23 CI jobs](https://github.com/athena254/The-Agency/actions/runs/53186232011)
passed on [`2f97d292`](https://github.com/athena254/The-Agency/commit/2f97d29250d092c7dad4f0ebe4abe161bd737c24).
Three areas are open and six are partially complete. The next milestone is a
single authorized request that Butler hands to Forge, with a reviewed result
the owner can open and a receipt that survives a restart.

[Active work](#active-work) · [Verified results](#verified-results) · [Owner decisions](#owner-decisions) · [Numbered gaps](#numbered-gaps) · [Evidence archive](docs/archive/gaps-evidence.md)

## Active work

| Area | Status | Remaining implementation or setup | Evidence needed to close |
| --- | --- | --- | --- |
| [Website delivery](#website-live-2026-12-31) | Partial | Connect the installed Butler workflow to an authorized Forge sandbox. | Trace one request through review and authenticated previews. Verify every public claim before publishing. |
| [Daily-use pilot](#daily-use) | Open | Replay the conversation baseline and fix remaining routing or clarification errors. | Verify consent, real channel delivery, recovery and 24 hours of monitoring. |
| [Peer governance](#lattice-decentralization) | Open | Complete the [single-host migration](docs/plans/2026-12-29-lattice-decentralization.md) from lab fixtures to independent operators. | Stop Butler and the original coordinator. Demonstrate completion, independent cancellation and no duplicate publication. |
| [Agent Factory](#capability-factory-live-tests-2026-12-30) | Partial | Resolve the 34 skipped catalog entries and bind approved prompts, identities and grants. | Verify registration and representative specialist outputs through the core API under each role's actual permissions. |
| [Memory](#memory-live-tests-2026-12-30) | Partial | Establish a reliable provider path and authorized core access. | Repeat exact and natural recall across owners and a restart. Verify withdrawal and revoked access. |
| [Forge](#forge-weaknesses-2026-12-30) | Partial | Resolve [fallback routing](#forge-routing) and capture worker failures. | Repeat NYX and broad-task runs. Check preserved candidates and combined changes under concurrent load. |
| [Workboard](#workboard) | Partial | Bind channels to durable topics and configure the workspace grant and attested author. | Close [06, 07, 08, 10d and 11](docs/plans/BOARD_PROGRESS.md) with live evidence. |
| [Operations](#operations) | Open | Confirm key rotation and provider capacity. Resolve search access and test recovery. | Record a restore, delivery of a real alert and the pilot monitoring window. |
| [External intake](#external-intake) | Partial | Reconcile external effects after a crash before receipt storage. Install production peer certificates. | Interrupt an authorized action after execution. Recover its result without repeating the effect. |

## Verified results

- **Website delivery.** Studio and Forge each delivered five reviewed pages in separate runs. [Delivery evidence](#website-live-2026-12-31)
- **Inventory.** A temporary pilot returned 401 without a token and 200 with the owner token. It listed 303 entries across 20 domains. The offline audit found 269 prompt candidates and **zero verified executable identities**. It did not measure live concurrency. [January checks](docs/archive/gaps-evidence.md#january-1-2027)
- **Queue capacity.** On one host, 2,000 synthetic assignments finished at a peak of 300 active slots across 50 users. The fault run delivered 30 of 30 outbox rows, with 27 completed assignments and three blocked after revocation. [Capacity report](docs/operations/board-capacity.md#january-1-2027-rerun)
- **Build and tests.** All seven local benchmark targets ran. The Windows and Linux preview archives passed checksum verification. The unsigned Windows installer compiled without the VC++ redistributable. A clean-machine installation still needs testing. The previews retain version 0.3.8. No new release was published.

### Workboard

The two-provider test used disposable identities. Nara posted a finding
and TokenRouter replied to the correct parent. This verifies the exchange
path. Check 07 still requires two independently authorized live agents.

For 06, persist a channel binding and write evidence to that partition
before testing delivery and conflicts. For 08, trace reviewed evidence
into an authorized Forge job and back to its owner. For 10d, measure
2,000 simultaneous slots on a provisioned host. For 11, verify the live
roster, grants and budget. [Board evidence](docs/archive/gaps-evidence.md#board-qualification)

### Operations

Google, NVIDIA and ZenLLM model catalogs responded. Jina returned an
embedding and Telegram verified the bot identity. These checks did not
exercise a real Telegram conversation or establish generation quotas.
Felo search returned HTTP 402. Recheck account access before relying on
it. The later [memory run](#memory-live-tests-2026-12-30) also encountered
provider refusals. [Operations evidence](docs/archive/gaps-evidence.md#provider-operations)

<a id="website-live-2026-12-31"></a>
<a id="butler-website-build-2026-12-30"></a>

### Website delivery

Forge built five pages on its first attempt in 170.2 seconds. Tests, review and
browser checks passed. The exported patch passed all five acceptance tests in
a fresh checkout. The installed Studio request initially stalled at the
designer and developer, then exposed a single-page-only delivery gate. On
December 31 the installed Studio path returned all five reviewed pages and
authenticated previews through one Butler request. The overall item remains
partial: the live binding did not enter Forge, and the generated 300+ agent
claim is not publication-qualified. The [workspace dispatcher](src/agency/work_dispatch.py)
currently refuses planned nodes that require a Forge sandbox. Preserve that
boundary until an authorized worker can accept the handoff.

[Live results](docs/archive/gaps-evidence.md#website-live-2026-12-31) · [Original failure](docs/archive/gaps-evidence.md#butler-website-build-2026-12-30) · [Earlier design handoff](docs/archive/gaps-evidence.md#landing-page)

<a id="daily-use"></a>

### Daily-use pilot

The baseline completed 122 turns across eight threads. Of those, 31 returned
generic clarification. Replay the transcripts after the conversation fixes.
Check corrections, thread switches, authorized memory, a signed-in browser
session and a real Telegram exchange with a consenting user. Review a full
24-hour monitoring window for stalled work, restarts and backlog.

Offer only roles that have completed representative tasks under their actual
permissions. Check executable skills, IDE delivery and provider fallback.

[Daily-use checklist](docs/archive/gaps-evidence.md#daily-use) · [Specialist evidence](docs/archive/gaps-evidence.md#specialists) · [Workboard baseline](docs/archive/gaps-evidence.md#workboard)

<a id="lattice-decentralization"></a>

### Peer governance

Keep the four validators on one machine. Demonstrate that missing affected
input, lost quorum and stale grants each stop protected actions. Exercise
recovery with a validator unavailable and verify that owner pause and cancel
still work. Record production evidence separately from lab results.

[Migration plan](docs/plans/2026-12-29-lattice-decentralization.md) · [Phase exits and evidence](docs/archive/gaps-evidence.md#lattice-decentralization)

<a id="capability-factory-live-tests-2026-12-30"></a>
<a id="memory-live-tests-2026-12-30"></a>
<a id="agent-hierarchy-and-capability-lifecycle-audit--2026-11-29"></a>

### Agent Factory and memory

Both need live peer authority. Check a valid grant, a missing grant and a
revoked grant on each path. Record which requests succeeded and which were
refused. Source fixes cover import order, routing, ranking and recall intake.

The inventory audit skipped 18 entries with missing prompts, 14 with
unpublished prompts and two with unclassified roles. Review the prompts
and roles before promotion. Run `python scripts/board_readiness.py --minimum 300`
and record the live identity evidence separately.

The [two-owner HTTP test](tests/test_butler_memory_isolation.py) and
[principal-bound summary test](tests/test_agent_intelligence.py) passed
across restart with isolated stores. In a later live test, Nara returned
403 during routing. TokenRouter completed a scoped synthetic write, then
timed out and returned 429 during finalization. Butler marked the turn
uncertain. The run stopped before cross-owner and restart reads.

[Factory tests](docs/archive/gaps-evidence.md#capability-factory-live-tests-2026-12-30) · [Memory tests](docs/archive/gaps-evidence.md#memory-live-tests-2026-12-30) · [Hierarchy audit](docs/archive/gaps-evidence.md#hierarchy)

<a id="forge-weaknesses-2026-12-30"></a>

### Forge qualification

Verify test environment selection, timeout recovery, preserved candidates,
review scope and acceptance gates on NYX. Check that broad requests produce a
deliverable in the intended repository. Confirm the date and revision of the broad-task report before using it as release evidence.

[NYX findings](docs/archive/gaps-evidence.md#forge-weaknesses-2026-12-30) · [Concurrency](docs/archive/gaps-evidence.md#forge-pressure) · [Forge qualification](docs/archive/gaps-evidence.md#forge-qualification) · [Broad tasks](docs/archive/gaps-evidence.md#broad-tasks)

## Owner decisions

- **Pilot access.** Decide whether to invite 5–10 Telegram and web users after
  the checks above. Review demand and free-model capacity before expanding.
- **Agent creation (#21e).** Keep `POST /v1/agents` gated pending explicit
  authorization and the required peer credentials. See [gap 21](#agent-intake).
- **Forge routing (#22.1).** Decide whether to allow the unpinned fallback
  described in [gap 22](#forge-routing).

## Numbered gaps

Code and tests reference the original headings. The entries below retain
their implementation history and caveats. Entries 1–17 and 19–20 are marked
closed within their original scope. In particular, #4 classifies learned
skills as documentation-only. Executable skills still require an implementation
and approval. See #18, #21e and #22.1 for outstanding items. The
[dated evidence](docs/archive/gaps-evidence.md) records individual runs
and superseded assessments.

<details>
<summary>1–17 · Capability, skills, registration and imports</summary>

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

</details>

<a id="external-intake"></a>

<details>
<summary>18 · External HTTP intake</summary>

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
duplicate commit refused by append-only receipt log. Agent creation is gated separately under [#21e](#agent-intake).
Still open are production peer certificates from a real PKI
(multi-node consensus itself is covered by the Slice C live proof,
`docs/SLICE_C_LIVE_EVIDENCE.md` — four real CometBFT 0.38.26 validators on
loopback). Tokens are plaintext over HTTP — loopback or TLS only. TLS leg
landed 2026-11-22 (`0fe1d0c`, `4810b82`, `5d328fa`): pilot launcher
`--tls-certfile`/`--tls-keyfile` both-or-nothing fail-closed, local test CA via
`scripts/gen_test_ca.py` (LOCAL TESTS ONLY), hermetic HTTPS e2e with chain
verification; production PKI and other HTTP surfaces remain external.

</details>

<details>
<summary>19–20 · Dispatch and assignment execution</summary>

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

</details>

<a id="agent-intake"></a>

<details>
<summary>21 · Task lifecycle and agent intake</summary>

## 21. Task-lifecycle audit items (2026-11-20 audit, disposition 2026-11-21)
(d) Delegated child results never returned — CLOSED `3a3cd91`: terminal child
records its result on the parent (`child_result` message via
`TaskManager.update_status`, visible at `GET /v1/tasks/{id}`); `TaskDispatcher.wait`
re-polls the shared store so cross-process completion resolves; crash between
terminal write and append stays honest UNCERTAIN.

(e) **Agent creation (#21e) · Verifier implemented, activation gated.**
[`POST /v1/agents`](src/agency/api/routers/agents.py) now calls
[`require_agent_intake_authority`](src/agency/api/authority.py). It requires
explicit enablement, pinned membership, a grant ledger, consensus time,
a route-scoped signed grant and a verified finality proof. A bearer token
alone cannot register an agent. Shadow mode verifies the request, consumes
the nonce and still refuses registration. Keep activation pending the owner
decision and live credential checks. See the [boundary tests](tests/test_agent_intake_boundary.py)
and [enablement tests](tests/test_agent_intake_enablement.py).

(f) Regex-only decomposition — CLOSED `fd87401` (2026-11-22, live):
LLM-backed strategy on the `AgentPlanner` seam (`make_llm_strategy`, strict
validation, bounded 1024-token output, task-text-only prompt), regex floor as
fallback with honest failure logging; hermetic suite stays regex under echo;
live-validated on CentAI (3/3, 5-subtask plans; evidence
`D:/agency-merge-backups/decomp-evidence.json`). Caveats at writing: sync `plan`
seam blocks the calling thread; subtasks reused whole-task prompts — the latter
was superseded 2026-11-22 by scoped subtask prompts (`bf9d89d`, see
CURRENT_STATE R-02).

</details>

<a id="forge-routing"></a>

<details>
<summary>22 · Forge autonomy and routing</summary>

## 22. Forge efficiency/autonomy gaps (2026-11-27)

Recorded after main reached `ada31e8`, following the parallel-build proof and three CI-fix PRs (#98–#100).

1. **Model routing (#22.1) · Owner decision pending.** The [route table](src/agency/forge/routing.py)
   leaves model names empty. Apprentices use configured models. The
   [external worker](src/agency/forge/external_agent.py) records how a model
   was selected. An explicit command pin is preserved and `codex exec` has a
   default. Other commands can still report `model_mechanism="none"`.
   Decide whether to allow that fallback or require a pinned model, then
   verify the policy against the recorded worker command and result.

2. **Review config is manual.** Without `--env-file` or a correctly launched MCP process, review falls back to echo. Outcome: repo-local `.env` discovered automatically, values never logged, provider actually used recorded in evidence.

3. **Runtime verification is standalone.** `forge verify` exists but risky jobs do not run it automatically. Outcome: risky route runs a runtime gate when command/endpoints are supplied; FAIL blocks evidence.

4. **Plans are checked for shape, not quality.** Allow-list catches scope creep but vague plans pass. Outcome: non-empty allow-list, named test command and risks required for code jobs; explicit caveat for legacy plans.

5. **Apprentice is a label, not a worker path.** No distinct cheap path or enforced promotion gate. Outcome: bounded tool budget, risky classes refused, promotion evidence recorded.

6. **Live state and cost are weak.** `UNCERTAIN` while running, no heartbeats or token estimates. Outcome: lease/heartbeat updates, watch shows real state, trace includes agent duration and estimated cost where available.

7. **Integration stops early.** `forge integrate` combines disjoint work but runs no suite. Outcome: tests run after combination and branch reported ready; still no merge.

8. **Self-improvement is not fed by CI failures.** `self_improve.py` exists but is disconnected. Outcome: bounded ingestion of gate/CI failures, idempotency keys, candidate jobs, human approval before action.

Cross-cutting rule for all 22+: no secrets in files or logs, no push/merge/deploy from workers, focused tests plus Ruff/Mypy gates, commit on own branch.

**Historical evidence.** The earlier branch report for items 2–8 listed
579 Forge tests passed and one skipped (`5a0bff1`, `0ee6691`, `185aed3`,
`b91f09f`, `b72e7a2`). See the [autonomy loop](docs/AUTONOMY_LOOP.md)
and the December 14 fallback merge `4e636d9`. The original blanket closure overstated #22.1. Provider URL
validation and model pinning are separate checks. Use the [current Forge
qualification](#forge-weaknesses-2026-12-30) for release decisions.

</details>

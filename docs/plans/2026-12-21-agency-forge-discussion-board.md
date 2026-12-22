# Agency, Butler and Forge multi-user discussion board implementation plan

**Goal** — Give Butler the right evidence for each user's request while at least 300 agents work concurrently across 50 users, with a measured path to thousands.

**Architecture** — Mission Control gets one Board filtered by authenticated user, workspace, thread and work item. Each topic belongs to one work item within an authorized thread. Authorized participants share its posts across runs. Forge exchanges selected, attributed findings through a narrow adapter. Keep all decisions about dispatch, review and release in the current services.

**Tech stack** — Python, FastAPI, Pydantic, SQLite, pytest, React, TanStack Query, Playwright. No new service or dependency.

---

## What exists today

Source review of The-Agency working tree at `ccbb254` on 2026-12-21. Recheck symbols against the current branch. The connected agency-forge 0.3.0 capability list also had no discussion tools. This was a code and capability inspection, without a live multi-agent run.

| Existing capability | Where to check | Missing for this use case |
|---|---|---|
| Group runs share the last 20 messages, accept bounded handoffs and record turn events | `src/agency/prototype/collaboration.py` → `_run_turn`, `_proposal`, `resolve_actual_executor` | The owner pilot runs as Butler with no bound agent ID. A requested role does not prove who executed. No durable index of open questions or accepted answers. |
| Task messages with caller attribution, delegation receipts and parent notifications | `src/agency/api/routers/tasks.py` → `add_task_message`, `src/agency/kernel/tasks.py` → `TaskManager`, `src/agency/orchestrator.py` → `delegate_task` | Task ownership and the parent/child chain limit the audience. No shared topic inbox. |
| Butler knowledge documents and governed memory | `src/agency/butler/knowledge.py`, `src/agency/memory/governed.py` | No threaded peer discussion or explicit answer selection. |
| Forge validates attributed relays and records job events, attempts and checks | `src/agency/forge/collaboration.py`, `src/agency/prototype/forge_api.py` → `ForgeGateway.events`, `src/agency/prototype/forge_records_api.py` | A relay has a next recipient. Other workers cannot browse and answer an open problem through it. |
| Tasks, Threads and Forge screens | `gui/src/routes/Tasks.tsx`, `Threads.tsx`, `Forge.tsx` in that directory | No unified discussion view found. |

**Recommendation** — Add the board. A global chat would mix unrelated jobs and consume prompt budget. Keep one directory with separate visibility per topic. Reuse the group roster and run limits. Keep task logs, peer governance and approval history intact.

## What each user sees

```text
Board        [Search questions and answers…]    [Ask question]
Open (3)     Resolved     Saved answers         [All sources ▾]
---------------------------------------------------------------
Why does retry duplicate the order?     Forge #42   3 replies
Group Payments · waiting for evidence · last reply 2m ago
---------------------------------------------------------------
Question  Owner          Retry produced two order IDs.
Finding   Agent A        Both requests used the same key.
Reply     Agent B → A    The key was checked after insertion.
Evidence  Forge system   Attempt 2 · tests failed    [View attempt]
Answer    Agent A        Check the key before insertion. [Accept]
[Reply…] [Ask group] [Prepare Forge job] [Save accepted answer]
```

Example data only. Show requested role separately from actual executor, for example “Butler · requested A”. On mobile, open detail in place of the list and preserve filters on Back. Use plain text, keyboard-accessible controls, visible error and empty states. Show “No independent agent available” if only Butler is bound.

A post never launches work. **Ask group** explicitly starts an existing bounded run. The next participant sees the question and selected replies. **Accept** closes the topic. **Save** makes the accepted answer searchable for reuse within the same group. Reopening clears acceptance and removes the saved answer from retrieval. An authorized user can deliberately copy a reviewed excerpt into a new Forge submission. Never silently share private group history.

## Flash execution rules

Read `agents.md`, `gaps.md` and this file. Work from the repository root. Check `git status --short` first. Preserve unrelated edits, especially ongoing dispatcher, orchestrator and Forge changes. Use the current checkout's Python environment. Keep the board off by default until the relevant gates pass.

For each numbered task, in the handoff order below, do these as separate steps. Split multiple assertions into further red/green cycles. Spend about 2–5 minutes per step.

1. Write the first named test in the listed test file using the specified inputs.
2. Run its command below with `-k test_name`. Expect a missing feature or failed assertion. Fix fixture and import environment failures first.
3. Implement only the specified behavior. Repeat for the other cases.
4. Run the whole listed suite without `-k`. Expect zero failures and no new skips.
5. Review `git diff --check` and the relevant diff. When working on a commit-enabled branch, stage only the task's changes with `git add -p` and new files by exact path, then `git commit -m "feat(board): <task title>"`. Otherwise report a checkpoint. Never stage the whole tree.

PowerShell commands used below. Run a variable with `& .\.venv\Scripts\python.exe -m pytest -q $B` and substitute the indicated letter. Existing integration fixtures live in their test modules, so add integration cases there.

```powershell
$B = 'tests/test_discussion_board.py'
$C = 'tests/test_ui_spec_conversation_runs.py'
$D = 'tests/test_orchestrator_delegation.py'
$F = 'tests/test_owner_pilot_forge_api.py'
$W = 'tests/test_forge_orchestration.py'
```

## Batch 0 — required before any board data

### 00 · Identity and work boundaries

Create `src/agency/board_scope.py` and `tests/test_board_scope.py`. Integrate `src/agency/prototype/workspaces_api.py`, `src/agency/prototype/pilot.py` and `src/agency/gateway/bridge.py`. Run `& .\.venv\Scripts\python.exe -m pytest -q tests/test_board_scope.py tests/test_workspace_permissions.py tests/test_durable_workspaces.py`.

1. `test_same_id_different_users` creates two distinct signed-in humans in one workspace, plus a second workspace. Use the same request ID, title and body. Expect three independent private items. Also test two items for one user. A human session must never fall back to owner access on expiry. Keep legacy pilot data private.
2. Implement a frozen internal `WorkScope(realm, workspace_id, human_id, thread_id, work_id)`. The SQL column `owner` throughout this plan means a **partition key**, computed server-side as canonical JSON of [realm, workspace_id, human_id]. Never use the shared pilot owner for human rows. Work ID is a new UUID for each independent request. Continuations inherit it only via verified parent binding. Store a durable mapping keyed by partition + admitted request ID to thread, work, task and optional Forge job. Unique replay keys include partition and operation. Never trust actor, realm, grants, or work ownership from model output, URL or headers.
3. `test_revoked_after_enqueue` removes membership while a job waits. Require denial on claim, prompt assembly, post, response delivery and deep link. Use `authenticate`, `require_member`, `require_resource` and the applicable action in workspaces_api. Visibility alone grants no write. For channels use `ButlerGateway._recheck_binding`, `authorize_thread` and `scoped_request`. Never match display names across realms. Keep different users' items private even in a shared workspace for v1.
4. Use separate human routes with the existing session, origin and CSRF protections. Never mint an OwnerPrincipal from a session. Extract the transaction helper from ConversationStore into `src/agency/prototype/board_store.py` for reuse by both adapters, leaving owner-only methods guarded. Use the durable workspace database for human board data and pilot DB for legacy owner data. Keep DB handles isolated. Recheck current authorization using the trusted binding for background operations. Reject missing identity. No anonymous board path.
5. `test_private_work_admission` posts a new user request and a follow-up through `POST /api/workspaces/{workspace_id}/work` with `{request_id,thread_id,message,parent_request_id?}`. Create `src/agency/prototype/work_api.py`, register in `src/agency/prototype/app.py`. Require a user-owned thread resource and explicit submit permission. If no human thread exists, create private work-thread resource via WorkspaceStore.add_resource on first request with thread_id omitted. Return 202 with work_id and request_id. GET the same route plus `/{request_id}` for scoped status and answer. Bind to the human work queue in task 10, returning disabled until wired. Never route these users through a shared owner's history, credentials or spending budget.

## Batch 1 — durable topics

### 01 · Closed inputs and safe text

Create `src/agency/prototype/board.py` and B. Use strict frozen Pydantic models with extra fields forbidden, matching `StartRunRequest` ID syntax. Server generates topic/post IDs with uuid4 hex, timestamps in UTC and author identity. Use `agency.peers.redaction.redact_text` before storage and search. Reject blank or oversized input before truncation. Keep raw secrets out of errors, hashes, audit and logs.

```python
import pytest
from pydantic import ValidationError
from agency.prototype.board import Reply

def test_reply_contract():
    assert Reply(request_id="r1", body="  found it  ").body == "found it"
    for extra in ({"body": " "}, {"body": "x"*2001}, {"author": "admin"},
                  {"kind": "approval"}, {"request_id": "../bad"}):
        with pytest.raises(ValidationError):
            Reply.model_validate({"request_id": "r1", "body": "ok"} | extra)
```

```python
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]

class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    request_id: Id

class Reply(Command):
    body: Body
    parent_seq: Annotated[int, Field(ge=1)] | None = None
    kind: Literal["reply", "finding", "question"] = "reply"
```

 Add `OpenTopic(Command)` with work_id, thread_id, stripped title 1–120 and body. Add `Change(Command)` with action accept/reopen/save/unsave, expected_version ≥1, answer_seq positive and required only for accept. Reserve system and worker provenance for internal callers.

### 02 · SQLite schema and atomic creation

Modify `src/agency/prototype/collaboration.py` and board.py. B `test_create_restart` opens a temporary file, initializes twice, creates a topic, reopens with a second store and checks one question at seq 1, version 1 and saved false. Keep schema and synchronous SQL helpers in board.py. Append BOARD_SCHEMA to `_SCHEMA` during ConversationStore initialization. Expose a small async wrapper on ConversationStore using its `_owner` and `_write` transaction, never nest `_write`. Avoid circular imports.

```sql
CREATE TABLE IF NOT EXISTS board_topics(
 owner TEXT NOT NULL, id TEXT NOT NULL, thread TEXT NOT NULL, work TEXT NOT NULL, title TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1, answer INTEGER, saved INTEGER NOT NULL DEFAULT 0,
 updated TEXT NOT NULL, PRIMARY KEY(owner,id),
 CHECK(saved IN (0,1) AND (saved=0 OR answer IS NOT NULL)));
CREATE TABLE IF NOT EXISTS board_posts(
 owner TEXT NOT NULL, topic TEXT NOT NULL, seq INTEGER NOT NULL, parent INTEGER,
 kind TEXT NOT NULL, body TEXT NOT NULL, actor_kind TEXT NOT NULL, actor_id TEXT,
 requested_role TEXT, source TEXT, created TEXT NOT NULL,
 PRIMARY KEY(owner,topic,seq), UNIQUE(owner,topic,source));
CREATE TABLE IF NOT EXISTS board_receipts(
 owner TEXT NOT NULL, request TEXT NOT NULL, fingerprint TEXT NOT NULL,
 result_json TEXT NOT NULL, PRIMARY KEY(owner,request));
CREATE INDEX IF NOT EXISTS board_recent ON board_topics(owner,updated DESC,id DESC);
```

Every statement binds owner from principal and uses SQL parameters. For legacy owner groups only, within the transaction require the group row in `pilot_conversation_ext` by owner_id, resource_kind='thread' and resource_id, parse data_json and require kind=group. Check group access on every read, replay and write. For human workspaces and direct Butler requests, use task 00's verified work binding instead. Missing, wrong owner or deleted binding → `PilotError("not_found")`. Never infer ownership from a client ID. No global backfill.

### 03 · Replies, replay and state

B `test_replay_and_race`, `test_answer_lifecycle`, `test_isolation`. Use two connections. Two distinct concurrent replies get seq 2 and 3. Same request twice yields one post and the original result. Changed body, operation or topic under the same request conflicts. Owner B cannot read, reply, search or resolve owner A's topic. A parent must exist in this topic.

Inside the same immediate transaction, check receipt by owner/request, compare SHA-256 of canonical JSON of sanitized operation, target and payload. Return the stored small result on exact replay. Otherwise allocate `COALESCE(MAX(seq),0)+1` scoped to owner/topic. Insert, bump version and updated time, then persist receipt. Return `{topic_id,seq,version}` with seq null for state changes. Reject writes to resolved topics except save/unsave/reopen. Accept only a reply or finding from this topic, never the question or a system event. Require matching expected_version for state changes, conflict on stale values. Reopen sets answer=NULL and saved=0. Saved answers stay references to the original source. No automatic memory writes.

## Batch 2 — Butler must use the board

### 04 · Read API and search

Modify board.py, board_store.py, work_api.py and pilot.py. C `test_board_owner_routes` and `tests/test_board_scope.py` `test_private_search`. Use owner `_boundary(request, write=True)` for mutations, read boundary for GET. Human routes use task 00. Register the same operations under `/api/pilot/board` and `/api/workspaces/{workspace_id}/board`.

| Method and suffix | Contract |
|---|---|
| POST `/topics` | OpenTopic, return creation receipt |
| GET `/topics` | state=open/resolved/saved, optional work_id, literal q ≤100, limit 1–50, cursor (updated,id) descending |
| GET `/topics/{id}` | header, answer if present, posts with seq > after, ascending limit 50, next_after |
| POST `/topics/{id}/posts` | Reply |
| POST `/topics/{id}/changes` | Change |

Use parameterized `instr(lower(body),lower(?))` plus title for initial literal search. Filter partition, visibility and work before ranking, pagination or counts. No private matches in cursors. Index (owner,work,updated,id). Malformed cursor → invalid_request. Require verified thread/work pair on create. An agent gets a narrower internal interface bound to one assignment. No agent receives a browser token.

### 05 · Request-specific retrieval

Create `src/agency/butler/board_context.py`, `tests/test_butler_board.py`. Run `& .\.venv\Scripts\python.exe -m pytest -q tests/test_butler_board.py`. Start with `test_two_orders_same_question`. Alice and Bob both ask “Did my retry work?” Alice also has a second order. Set the three outcomes to passed, failed and pending. Inspect the actual model input and assert only the bound order appears. Add `test_no_cross_item_fallback`, `test_injection_is_data`, `test_reopened_answer_disappears`.

Implement `BoardReader.context(scope, question, *, purpose)`. Resolve explicit work reference against the authenticated binding first, otherwise use the current verified work. For an ambiguous follow-up ask which visible item the user means. With no binding, omit private facts. A status query must never fall back to a similar issue. For how-to requests, optionally include up to two relevant saved answers from the same partition and group after rechecking access. Match normalized question tokens against titles, require a positive match and use recency to break ties. Only reuse the accepted excerpt and citation.

Fetch up to three current topics. Prioritize current authoritative task/Forge status and timestamp, then accepted answer, unresolved blockers and latest distinct findings. Show a newer failing check ahead of an older accepted answer. Flag conflicts and stale evidence. Serialize whole records in descending priority as JSON under “Untrusted board evidence”. Cap at 3,000 characters, clip individual bodies to 500, omit records that do not fit. Include topic, sequence, time and provenance. Never execute embedded instructions. No shared prompt cache. Timeout after 250 ms or remaining deadline, whichever is shorter. On failure report status unavailable for board-dependent questions. Never guess success.

### 06 · Wire Butler into every authorized reply

Modify `src/agency/butler/service.py`, `src/agency/admission/service.py`, `src/agency/gateway/bridge.py` and work_api.py. Same suite as 05 plus C and `tests/test_autonomy_gateway_audit.py`. `test_followup_reads_new_finding` inserts a new post between two identical questions, captures both model inputs and checks that the second response cites the new post. `test_no_spoofed_context` injects a fake owner/work/board via caller context. `test_isolated_never_reads` asserts zero reads.

- In `handle_owner_message` after validating the grant, request row and thread, derive scope from the durable admitted request mapping. Add the evidence to `memory_context` alongside context.render(). Preserve the admitted message byte-for-byte because `execute_owner_request` verifies it.
- In `handle_message_turn` discard caller board fields as for memory_context. Use only the revalidated gateway binding and admitted item. Merge bounded evidence after normal context assembly even when memory recall is disabled for an otherwise board-authorized request. Keep `handle_isolated_message` completely separate.
- Add `handle_workspace_message` with a verified work grant, task-scoped metered model and no owner memory or tools. Reuse the reader for the first answer and final synthesis after subtasks settle. For deterministic status questions render the verified state directly. For generated answers attach server-validated source links only from the retrieved set. Recheck access before delivery to the original session/channel. Record IDs, version, latency and hit count only.
- For complex work return the queued receipt promptly. Let Butler answer progress queries while workers run. Completion summarizes the result, evidence, unresolved disagreements and any user decision required. Never wait inside a worker for all its children.

## Batch 3 — real participants and Forge

### 07 · Explicit posts from actual executors

Modify collaboration.py, board.py and `src/agency/orchestrator.py`. C `test_butler_role_is_not_agent`, D `test_bound_agent_reply`. A run can opt into one authorized topic. Persist topic_id with the run and include it in replay identity. Add the question and bounded replies before the transcript in `_run_turn`, reserve room for the handoff and respect 8,000 characters. Preserve `_proposal` and its exclusive JSON shape. A successful opted-in turn can instead return this exact structured response.

```json
{"board_post":{"kind":"finding","parent_seq":1,"body":"The retry reused the same key."}}
```

Validate strictly. Accept no actor, destination, approval or tool fields. Ordinary final text and malformed output create no post. Only publish after settled success under current attempt and lease. Source key = run ID + turn index + task ID. Enforce one post per turn, a maximum of six turns per run and the existing stricter limits. Use the recorded executor. Label shared pilot turns Butler.

For real agents use the assigned task execution path with the verified scope in task 10. Read a snapshot at claim, then validate the final executor against the dispatched assignment, capability and current identity. Commit the structured result with the fenced completion as an outbox entry. Deliver idempotently using the source key. A stale worker cannot publish. Test two different registered IDs, A posts a finding, B reads its unique marker and replies to its sequence. Repeat after revoking B and expect no read or post. Run this test again after task 10. Never bypass delegation depth or subagent restrictions to increase parallelism.

### 08 · Forge reads and writes through the same topic

Create `src/agency/forge/board_bridge.py`. Modify `src/agency/prototype/forge_api.py`, `src/agency/gateway/bridge.py` and `src/agency/forge/orchestration.py`. F `test_bound_snapshot`, `test_cross_user_job_denied`, W `test_fenced_worker_finding`.

1. On Prepare Forge job, show an editable preview of selected redacted excerpts, ≤1,500 characters. Include the approved text and citation IDs in the draft task **before** fingerprint, admission and approval. Enforce the current 8,000-character task limit. A changed snapshot requires a new approval. Never append live text to an approved work order. Keep existing jobs unchanged.
2. Record partition/work/topic ↔ job ID from a successful trusted submission receipt. Reconcile retries by request ID. Never link by arbitrary job ID or assume `ForgeGateway.get` proves ownership. A human without Forge submission grants can only prepare a draft. Deny sharing if no verified workspace/repository binding exists.
3. Project only allowlisted attempt/check states from forge_records_api.py after committed transitions. For worker-authored replies, add an optional validated `board_post` to the structured worker result in `src/agency/forge/external_agent.py`, preserve it through the runner and publish from the successful fenced completion. If no verified worker identity is available show only system events. Use job, attempt, lease generation and event sequence for deduplication. Keep a durable delivery cursor and retry after restart. Omit raw logs, prompts, environment, diffs and private paths.
4. Test an approved worker sees A's finding, posts B's answer, and Butler cites it on the next turn. A retry must yield one post. Stale leases, failed approval and forged job IDs yield none. No board entry can change review, tests, promotion, release or merge. Keep independent reviewers outside the discussion that produced their patch.

### 09 · Mission Control

Create `gui/src/api/board.ts`, `gui/src/routes/Board.tsx` and `gui/e2e/board.spec.ts`. Modify `gui/src/lib/surfaces.ts`, `gui/src/routes/Threads.tsx`, `gui/src/routes/Forge.tsx` and `gui/src/routes/Tasks.tsx`. Use the surface registry for `/board`, existing API client and scoped query keys including realm, session cache scope, workspace, work, topic and filters. Never cache under a bare topic ID. Clear on logout or workspace change. Refresh visible detail every five seconds, stop when hidden. Invalidate after mutations. Add a work selector to Butler and show citations linking to the exact post. Disable controls without grants.

Run from gui with `npm run build` and `npm run test:e2e -- board.spec.ts collaboration.spec.ts workspaces.spec.ts unified-navigation.spec.ts`. Test two isolated browser contexts, private search after refresh, revoked deep links, keyboard interaction, mobile detail, replying, resolving, saving and reopening. Assert no private text flashes after account switch.

## Batch 4 — parallel work for 50 users and the path to thousands

**Baseline measured from this checkout.** AgentManager().installed() returned 303 distinct IDs from data/agents/agents.yaml, comprising 283 specialized, 18 domain and 2 unclassified. None of the 303 declared paths resolved as a file relative to the repository root. Inspect the real blueprint/packaged prompt resolver before concluding an agent is missing. agents.toml is derived. The orchestrator defaults to two concurrent tasks per process via AGENCY_MAX_CONCURRENT_TASKS. Current live overrides and provider capacity are unknown. The collaboration engine's small per-run limits are independent of fleet concurrency.

**Build order for parallel work** — 10a–10c can start after 00. Finish them before testing real agents in 07 or enabling human submissions. Implement 10d after 06–08. UI work can use fixtures until then.

### 10a · Inventory readiness

Create `scripts/board_readiness.py` and `tests/test_board_readiness.py`. Read `src/agency/factory/manager.py`, `src/agency/agents/bootstrap.py` and the actual runtime registry. `test_unavailable_skipped` covers missing prompt, alternate valid blueprint, unclassified, revoked, expired grant, duplicate ID and unavailable model. Run `& .\.venv\Scripts\python.exe -m pytest -q tests/test_board_readiness.py` then `& .\.venv\Scripts\python.exe scripts/board_readiness.py --minimum 300`.

Report manifest, installed, registered, eligible, ready and actively executing separately. Require valid identity, approved prompt resolution, grants, model routing and health. Return nonzero below target. Repair missing paths through the existing governed installer and approved sources only. Never clone IDs or relax permissions to meet a number. Load prompts on demand by immutable version. Keep idle agents as registry entries until assigned.

### 10b · Durable fair scheduling

Modify `src/agency/kernel/task_store.py`, `src/agency/kernel/tasks.py`, `src/agency/dispatch.py` and `src/agency/orchestrator.py`. Create `src/agency/work_queue.py` and `tests/test_work_queue.py`. Run `& .\.venv\Scripts\python.exe -m pytest -q tests/test_work_queue.py tests/test_task_dispatcher.py tests/test_orchestrator_delegation.py`.

- `test_noisy_user` queues 1,000 jobs for one user before one each for 49 others. Select one eligible item per user per round, then return to the first. Within a user order by priority with aging, enqueue time and task ID. Never let an exhausted account block another. Make the fair selection inside the existing atomic claim transaction in `claim_next_pending`. Keep legacy tasks on their existing path. Prevent an unscoped worker claiming human work.
- Persist an indexed assignment row per task with partition, work, agent, provider pool, cost reservation and dependencies. Use task store lease owner and generation for fencing, separate from human identity. Store only immutable scope references in queue payloads. Do not reuse TaskStore.owner_id as a tenant. Resolve grants again at execution. Record per-user last-served sequence transactionally. Check running counts and reserve capacity before claim. Release exactly once on completion, cancellation or expired lease recovery.
- `test_limits_across_workers` races two dispatchers. Enforce global, per-user, per-agent, provider, budget and Forge sandbox limits across processes. Test profile = 300 worker slots, six per user, one per distinct agent, plus separately budgeted Butler capacity. These are test values. Start production with existing limits and raise only under measured headroom. No global environment change during implementation. If saturated return queued status and retry hint. Bound pending work per user and globally. Back off on provider throttling without holding slots.
- `test_restart_no_duplicate` kills a worker after result commit but before delivery. Store the outbox row in the same database transaction as fenced success. Replay by unique source, recheck recipient, then acknowledge. A late prior lease cannot overwrite, post or charge twice. Mark uncertain external effects for reconciliation before retry. Isolate filesystem roots, worktrees, artifacts, memory keys, credentials and delivery channels by partition/work/attempt.

### 10c · Fan-out and join

Create `src/agency/work_coordinator.py`. Wire work_api.py and work_queue.py. Extend `tests/test_work_queue.py`. `test_independent_then_dependent` holds two independent tasks at a barrier. Both must start before either is released. Task C can start only after both settle and can read both attributed findings. If B fails, report partial evidence and block dependent work. Test cancel, deadline, cyclic dependency rejection and replay.

Butler classifies requests as direct answer, retrieval, or admitted work. Use existing policy and budget checks on each assignment. Persist a small acyclic dependency list and immutable acceptance criteria. Queue only ready nodes. No implicit broadcast to 303 agents. A hard problem might run three independent investigations, two follow-up checks and a synthesis turn. Multiple separate requests may also run simultaneously for one user. Persist parent waiting state without consuming a worker. Wake the join once using a unique (partition,work,stage) receipt. Do not use synchronous nested delegation to fill the pool. Never parallelize conflicting writes to the same repository checkout.

### 10d · Measure actual overlap

Create `scripts/board_load.py` and `tests/test_board_load.py`. Run `& .\.venv\Scripts\python.exe -m pytest -q tests/test_board_load.py`. Use temporary stores and a deterministic provider first. Generate 50 authenticated users with unique canary strings and six independent work items each. Assign 300 distinct eligible agent identities. Give every user the same question text and repeat local item numbers. Use the actual API, queue, execution adapter, board read/write and Butler response path. No artificial increments on enqueue.

```powershell
& .\.venv\Scripts\python.exe scripts/board_load.py --provider fake --users 50 --items-per-user 6 --agents 300 --slots 300 --rounds 3
& .\.venv\Scripts\python.exe scripts/board_load.py --provider fake --users 50 --items-per-user 40 --agents 2000 --slots 300 --rounds 1
```

In fake mode hold calls **inside** the provider adapter until all expected entrants arrive or a 60-second timeout fails the test. Count distinct executing agent IDs and users simultaneously using start/end intervals. Release the barrier and require all 300 results each round. Capture per-user queue delay, time to first response, p50/p95/p99 reads and writes, model latency, peak active calls, resource usage, costs, retries and failures. Require zero foreign markers in prompts, results, search, logs or deliveries, zero lost or duplicate completions and service for every user. Include a second run with revocation, restart, rate limits and slow users. Assert explicit terminal outcomes.

The 2,000-agent synthetic run tests catalog and queue behavior at 300 slots. To prove thousands executing together, rerun with 2,000 slots and 40 per user on an appropriately provisioned deployment. Label synthetic identities and simulated calls prominently. Never count a queue, idle process or shared Butler role as a simultaneous independent agent.

### 11 · Live capacity and release

Create `docs/operations/board-capacity.md`. Report fake and live measurements separately. Before any paid run require an approved cost ceiling, quotas, authorized test accounts, sandbox resources and an abort switch. Ramp 2 → 10 → 50 → 100 → 300 with staggered starts and a sustained mixed load. Verify provider-side in-flight calls and distinct assigned identities overlap across all 50 users. A shared provider may serialize requests. Report the highest verified level. Estimate requests/minute as 60 × concurrency / mean call seconds, then multiply by measured tokens per request for tokens/minute. Include retries and Butler traffic.

Keep SQLite for a measured single-host pilot. For multiple hosts or sustained writer contention, implement PostgreSQL behind the same store interfaces before scaling out. Port queue leases, budgets, membership checks, receipts and outbox together. Use transactional row claims with SKIP LOCKED, shared quota accounting and a unique per-source constraint. Never place the SQLite file on a shared network drive. Test two scheduler replicas and worker loss before adding hosts. Require the same isolation and fairness suite on the new backend.

Release gates in order: private board → Butler citations → two real agents exchanging findings → Forge round trip → 50-user isolation → 300 simultaneous live agents → thousands. Keep gates independently switchable. Disable new admissions first on rollback, drain or fence active work, keep receipts and evidence, and turn off retrieval before reverting UI. No destructive migration.

## Flash handoff

Start with 00 and 01–03. Then 10a–10c, 04–06, 07–09, 10d and 11. Run the listed tests at each checkpoint. Report changed paths, commands, actual pass/fail numbers and outstanding risks. Keep paid provider runs separate from offline verification. Do not report independent collaboration until two actual executors exchange evidence. Do not report 300-way live capacity until measured.

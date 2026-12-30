# Lattice decentralization and bounded autonomy

Proposed 2026-12-29 against the working tree at `a17657a1` plus local edits.
Tracks the [open gap](../../gaps.md#lattice-decentralization). No runtime
change or rollout authorization follows from this plan.

## Outcome and boundaries

An owner defines the outcome, limits and stop conditions. Butler authenticates
and translates human and external requests, relays consent and reports evidence.
Peers choose collaborators, form teams, verify work and propose rules. A lead
can coordinate a mission temporarily. Losing that lead or Butler must leave
authorized work recoverable. Preserve owner pause and cancellation through an
independent authenticated control path.

Keep the [mission](../../MISSION.md) and approved role limits. Move its Butler
routing and orchestrator tracking responsibilities to peer discovery and
replaceable workers as each path qualifies. Update the mission wording and
operating guides at cutover. Production runs on one machine per installation.
See the [single-host target](../SPEC_SINGLE_HOST_LATTICE_MILESTONE.md).

## One-machine production design

Keep the Lattice, agent state, validator services and execution resources
on the same computer. Humans and external agents may connect through Butler.
Internal consensus and application ports stay on loopback. External clients
do not need a local validator or an Agency installation of their own.

- Run four persistent local validators with separate keys, stores and
  process permissions. Reuse them across missions. Only the disposable lab
  creates a new chain per test. A supervisor can restart services without
  voting, holding every signing key or authorizing work.
- Represent agents as durable identities with scoped state and permissions.
  Schedule active work through a bounded pool of local workers. A worker
  may use only the assigned identity and task scope. Idle identities require
  no dedicated process. Queue pressure must never reduce the affected set.
- Keep D-03 input separate from D-01 consensus. A thousand affected agents
  still require a thousand signed inputs. Three validators cannot replace
  a missing consumer. An unavailable participant blocks the affected task.
- Treat machine failure and administrator compromise as shared risks. A
  shutdown interrupts all work. On restart verify the committed history,
  reconcile unfinished effects and reject stale claims before resuming.
  Test restore from backup with signing state and replay protections intact.

Production qualification must measure sustained local throughput, queue
delay, peak memory, CPU and disk use under a fixed worker limit. Exercise
one validator offline, loss of quorum, Butler restart and full machine
restart during a protected effect. Verify no duplicate effects or lost
acknowledged requests. Multi-machine deployment is outside product scope.

## Persistent local runtime

This is the current implementation track under the [single-host boundary](../SPEC_SINGLE_HOST_LATTICE_MILESTONE.md)
and [D-01 through D-05](../OWNER_DECISIONS_D01_D05.md). The historical
one-directory labs below remain regression fixtures. Use this track for
new work. Keep production activation behind the existing owner gates.

| Step | Evidence required | State |
| --- | --- | --- |
| Reuse one installation | Four validator homes, one genesis and increasing block heights across missions and restart | Exercised in the local lab |
| Bound work and preserve identities | Reopen the same agent keys, limit workers and queued requests, reject duplicate or conflicting submissions | Exercised with synthetic agents |
| Recover safely | Recheck proofs and receipts before retry. Preserve one publication after a lost completion update | Lost completion and fully committed height recovered in the lab. Abrupt host failure remains open |
| Separate authority | Isolate signing keys and process permissions. Replace generated votes with independently submitted signed inputs from local agents. Verify actual scoped dependencies | Signed input path in lab. Validator custody and real agent policies remain open |
| Qualify local operation | Repeat with real local agents, measured load, validator outage, rotating keys, restore, crash injection and Butler disconnected | Open |
| Migrate protected paths | Complete remaining phase 4 checks and phases 5–7 under the same one-machine boundary | Open |

### Running the isolated fixture

Use a fresh local directory outside the checkout. The runtime creates test
keys on disk. Never give it real credentials or an existing deployment.
From the repo root with the pinned CometBFT binary installed, run these
PowerShell commands. The first run creates the installation and shuts down
after draining the empty queue.

```powershell
$lab = Join-Path $env:TEMP ("agency-lattice-" + [guid]::NewGuid())
$binary = "$HOME/go/bin/cometbft.exe"
$python = ".venv/Scripts/python.exe"
& $python -m agency.lab.local_runtime --root $lab run --binary $binary --create
& $python -m agency.lab.local_runtime --root $lab submit first --participants 5
& $python -m agency.lab.local_runtime --root $lab submit second --participants 10
& $python -m agency.lab.local_runtime --root $lab run --binary $binary --workers 2
& $python -m agency.lab.local_runtime --root $lab status
```

Expect one result of 13 for each request with increasing execution heights.
Use the same directory without `--create` on later runs. Add `--watch` to
keep services running between submissions. For a cooperative stop, create
`stop.requested` in that directory and allow active work to finish. Clear
the marker before restarting. Watch mode accepts work through the local
journal only. The fixture exposes no general tool or remote execution API.

One supervisor holds a recoverable OS lock. The journal limits waiting
requests to 200. Each dispatch reserves three successive ballot sequences. Signed requests
receive them when ready so a late voter cannot force an old sequence. Registration, approval and the proof marker are ordered on the
shared chain. A pool of 1–8 worker threads (default 2) handles the fixed
count or draft task after commitment. Each mission retains its own queue, graph,
execution fence, durable receipt and outbox. Duplicate request IDs with the
same affected set are idempotent. A changed set requires a new ID.

A restart rechecks membership. If a commit height was lost, the runner
looks up the exact signed registration and execution transactions and verifies
the four local headers and application replay before resuming. It never resends
those transactions. Interrupted preparation, partial commits and missing proof
stay blocked. Do not issue a new request to bypass an uncertain effect.
The lab needs all four RPCs and the pinned default GoLevelDB layout.
A process restart does not establish power-loss safety.

### Collecting signed inputs in the lab

For a separate fresh installation, add `--roster public.json` to the
`run --create` command above. The file is a JSON array of 2-1000 distinct
public fingerprints, specialist first and consumers after it. This fixes
the roster at creation. Omit `--participants` when submitting. The default
installation without a roster still generates test keys and approvals.

```powershell
& $python -m agency.lab.local_runtime --root $lab submit example
& $python -m agency.lab.local_runtime --root $lab proposal example
& $python -m agency.lab.local_runtime --root $lab vote example ballot.json
```

Each local agent checks the request, membership, role list, selected fixture,
policy and deadline, recomputes the proposal evidence and signs its own
decision. See [the signing example](../../tests/test_lab_signed_runtime.py)
for the JSON ballot fields. Send one ballot file per agent. Keep private
keys outside the runtime. Identical retries are safe. Conflicting, forged,
expired and cross-request ballots are rejected. Missing input waits up to
15 minutes. The next dispatch or submission marks overdue requests blocked.
Run the supervisor again or use watch mode to process complete votes.

D-01 and D-04 still require validator quorum and verified grants.
In signed mode, four [local reviewer processes](../../src/agency/lab/local_validator.py)
each read the active dispatch, reconstruct its proposal and sequence,
verify every required signature, evaluate the community vote and check their
own key against genesis. Each successful reviewer signs both registration
and execution. The supervisor takes the first three successful pairs in
validator order. The mission replays both records and commits registration
before execution. Fewer than three responses block the request. Invalid
selected records also block it. No simulated votes fill the gap.
[Tests](../../tests/test_lab_signed_runtime.py) exercise one and two wrong
reviewer keys separately from outages of consensus nodes. Proof verification
still needs all four local RPC endpoints.

### Discovering voters and applying agent policies

D-03 requires signed input from every affected consumer. For a fresh signed
lab, add both `--roster public.json` and `--dependencies graph.db` to
`run --create`. The first fingerprint identifies the specialist. The
remaining keys form the directory of possible consumers. Without the graph
option every listed agent still participates.

Use an existing local **lab** SQLiteLattice. The [fixture builder](../../tests/test_lab_signed_runtime.py)
shows the schema. Scope TASK nodes to `mission=<request>` and
`resource=resource_character_count`. Set the producer task_id to the request
and dependent task IDs to `<request>:<peer_id>`. Each task has an agent_id.
Edges point from consuming tasks to their providers. Submission follows
incoming DEPENDS_ON edges transitively in one read-only snapshot. It pins
the specialist and reachable agents in directory order. Unrelated agents
cannot vote. Missing producers, cycles, unknown consumers and ambiguous
assignments stop discovery. Keep the same source path available on restart.

Each agent can independently sign the proposal with the
[local policy command](../../src/agency/lab/local_agent.py). Supply a separate
raw 32-byte Ed25519 test key and a JSON policy containing `voter_id`,
`request`, `membership` (validator root), `fingerprints` (ordered affected
keys), `skill_execution` (approved count digest) and `decision` (approve,
deny or abstain). Configure those values independently of the offered
proposal. Keep test keys outside the lab root. For PowerShell use UTF-8
files for the CLI exchange.

```powershell
& $python -m agency.lab.local_runtime --root $lab proposal example | Set-Content -Encoding utf8 proposal.json
& $python -m agency.lab.local_agent --key agent.key --policy policy.json proposal.json | Set-Content -Encoding utf8 ballot.json
& $python -m agency.lab.local_runtime --root $lab vote example ballot.json
```

Reviewers, the grant issuer and the worker before skill execution check the
current affected set against the frozen list. A changed set needs a fresh
request and votes. An expired waiting or pending request releases its queue
slot before new dispatch. Recovery records survive expiry. The graph is a
trusted local input. Its updates are neither consensus-ordered nor atomic
with skill execution. The policy is a per-request decision supplied by
each agent's operator. Production still needs observed dependency evidence,
governed graph updates and independent policy management.

The 2026-12-30 [live signed test](../../tests/test_lab_signed_runtime.py)
used six public identities, five affected agents and four local validators.
The approved count returned 13. Denial blocked execution and a missing vote
waited until supplied across a restart. A separate test request gained a
sixth consumer after grant issuance. The worker left a claim and wrote no
count. This is a safe stop requiring reconciliation, not a successful job.
[Expiry tests](../../tests/test_lab_runtime_expiry.py) also cover a deadline
crossed between queue scan and claim, and a retry of an accepted ballot.

### Signed lab key handling

D-01 requires three of four approvals. D-04 requires a verified grant
and finality before the effect. In signed mode, one local child per home
creates or checks its key. Only public fingerprints return to the supervisor.
The first selected reviewer signs an abstention to advance the chain. The
supervisor checks the marker against that reviewer, sequence and mission
before submitting any votes.

A [local issuer](../../src/agency/lab/local_issuer.py) rotates among the
three selected reviewers by dispatch order. It accepts only a ready mission
directory. It checks the journal against the signed proposal, looks up the
committed votes, verifies all four loopback headers and replays the decision
before loading its own key. The worker receives a signed grant. The
[actuator](../../src/agency/lattice/actuator_bridge.py) verifies the expected
decision, consumers, issuer, nonce, time and signature before fencing.
The grant has one issuer. The two committed decisions each require quorum.

Exit checks cover a supervisor with no validator identities on creation
and reopen, changed keys, forged markers, wrong grant terms, rotation and
refusal to issue again after completion. All processes still share OS
permissions, trust the journal and use a fixed public directory. This leaves key
files accessible to processes under the same account. Next, enforce
per-peer file permissions and connect production policies and observed
dependencies. Butler has no vote in this path.

Verification on 2026-12-30 in the local working tree used the pinned
CometBFT binary. All 84 combined checks passed in 326.90 seconds, including
signed restart, two distinct issuers, denial, late input and simulated
recovery. Three additional issuer endpoint checks passed separately.
These are functional tests. They do not measure production throughput or
prove isolation against a process with the same OS permissions.

Run [documentation checks](../../tests/test_single_host_docs.py),
[shared chain tests](../../tests/test_lab_chain_reuse.py),
[network checks](../../tests/test_lab_local_network.py) and
[runtime checks](../../tests/test_lab_local_runtime.py). Use the existing
live flags below to include the real process tests. Record outcomes and
remaining gaps here before changing the next implementation target.

## Who decides

Follow the [peer contract](../SPEC_PEER_LATTICE_GOVERNANCE.md),
[ADR-005](../ADR-005-lattice-governance-and-governed-memory.md) and
[D-01 through D-05](../OWNER_DECISIONS_D01_D05.md). Keep three questions separate.

1. **Who is affected?** Derive and freeze the set from committed, scoped
   relationships. Record creator, delegate, provider, consumer, resource owner
   and reviewer with provenance, validity and a reason for inclusion. Include
   every affected consumer. Validate declared dependencies against actual use.
   Reject omissions and stale snapshots. Reopen with a new version on change.
   Creation alone confers neither control over a child nor extra votes.
2. **Do peers approve?** Collect signed independent input from every affected
   member. Retain dissent and evidence. Require a strict majority and the pinned
   approval threshold (default 0.66) over the entire set. Missing input blocks
   and expires closed. Preserve memory owner and consumer vetoes. Apply D-03
   to any human exception. Butler cannot cast votes or supply human consent.
3. **May this effect occur now?** Enforce D-01's 3-of-4 validator approval and
   verify consensus finality independently of the community tally. Keep model
   and tool calls outside deterministic transitions. At the resource, verify
   the exact action, actor, task, resource, limits, expiry, nonce, current epoch
   and fence. Persist intent before acting and a receipt afterward. Reconcile
   uncertainty before retrying. No fallback to local approval.

| Operation | Authority to implement |
|---|---|
| Reasoning and offers | Agents may plan and negotiate within existing data and budget limits. Offers confer no access. |
| Collaboration and delegated work | Participants agree on inputs, acceptance tests and limits. Honor all required task approvals and refuse escalation. |
| Create a worker | Check reuse first. Peers approve purpose, scope, costs, lifetime and retirement. Factory validates and instantiates. Validator admission remains separate under D-02. |
| Publish or execute a skill | Review a pinned version independently. Publication grants no execution rights. Enforce tool permissions at every use. |
| Change a rule | Record the observed problem, test a candidate on isolated cases, compare outcomes, collect affected ballots and version the result with expiry and rollback. |
| External commitments and releases | Preserve explicit owner gates. No peer vote may expand the approved operating envelope. |

Repeated work may use existing task grants only within their exact scope.
Replacing required per-task input with standing consent, changing voting rights
or expanding D-05 requires a separate approved amendment. Reputation informs
review only. Test creator conflicts, coordinated voting and correlated model
errors with independent evidence before expanding governance.

## Migration and exit tests

Estimates are incremental engineering weeks for one experienced full-time
maintainer with AI assistance. They include integration and focused tests.
They exclude waiting for decisions, independent review and external outages.

| Phase | Weeks | Work and proof required before advancing |
|---|---:|---|
| 1. Inventory and replay | 1–2 | Map Butler, Pilot, HTTP, CLI, Forge, factory, skills and background mutations to the actual resource writes. Record current allow and deny outcomes. Replay a fixture on four peers and compare committed state after restart. |
| 2. One complete mission | 3–5 | Use a synthetic local request for an existing specialist to count characters in public fixture text. Derive affected consumers, collect ballots, finalize a bounded grant, claim work, verify the count and persist a receipt. Stop Butler and the lead after acceptance. A replacement must finish once. |
| 3. Identity and relationships | 3–5 | Make registries rebuildable from committed records. Reconcile historical identities without enrolling them automatically. Prove failed registration gives no rights, omitted consumers block approval and spawning children adds no votes. |
| 4. Factory and skill enforcement | 4–7 | Gate creation, activation, improvement, delegation, skill publication and execution at the resource. Test reuse, probation, expiry, revocation, incompatible versions and direct calls without grants. Use isolated fixtures within D-05. |
| 5. Work and interfaces | 4–7 | Move bids, claims, dependency joins, budget reservations and recovery into peer workflows. Restrict Butler to the bridge role. Exercise every entry point from phase 1, including Forge and privileged shortcuts. Prove a losing claimant cannot publish and parallel workers cannot overspend. |
| 6. Remove central authority | 3–6 | Disable local authority paths, rebuild projections and run without a privileged orchestrator. Test one validator down, a 2–2 split, restart, stale epochs, lost receipts, duplicate delivery and cancellation. Require convergence and no conflicting effects. |
| 7. Qualify bounded autonomy | 8–16 | Exercise repeated missions in one approved domain, including failed verification, missing skills, provider outages, policy experiments, rollback and stop conditions. Run the acceptance suite and independent review below. |

**First implementation target.** Trace `butler/service.py` and
`orchestrator.py` through `lattice/governance.py`, `lattice/backends/sqlite.py`,
`consensus/` and `lattice/actuator_bridge.py` into a fixture executor.
Compare legacy and proposed decisions without double execution. Reuse existing
stores and protocols where they meet the tests. Do not introduce another
central service. Re-estimate after phase 2 using measured throughput, blocked
decisions, recovery time and the remaining count of unguarded writes.

## Phase 1 progress on 2026-12-29

The [authority inventory](2026-12-29-authority-inventory.md) traces eight
paths. Live allow and deny baselines remain open. The isolated fixture in
`tests/test_lattice_replication.py` reopens four separate SQLite stores in
one process. Three approvals and one denial pass. Two approvals and two
denials fail. Three approvals with one missing input stay open until expiry.
These are affected-member ballots, separate from validator consensus.

Replay now compares persisted records as well as outcomes. Conflicting
ballots roll back their event insertion so a valid continuation can proceed.
`verify_history` and `replicate` require a ballot verifier. Low-level
`replay` expects previously verified input. Before live use, authenticate the
opening snapshot against committed policy and relationships and prove finality.
No real peer processes, staffing request, tool execution or failover are
covered by this fixture. The live authority paths remain unchanged.

The broader Lattice suite passed 236 tests before the final independent
evaluation adjustment and extra wrong-decision case. The final focused run
passed 41 tests across replication, actuator bridge and governance rules.

## Phase 2 lab handoff on 2026-12-29

The [mission fixture](../../src/agency/lab/mission.py) queues a public
character count. The coordinator exits before a separate worker starts.
The caller retains the decision ID and validator membership root outside
the queue. The worker rechecks four stores, affected ballots and separate
3-of-4 validator authorization. It claims the assignment, executes through
the actuator bridge, checks the fencing receipt and peer log, then publishes
under the queue lease. The verified count for `Lattice peers` is 13.

The [mission cases](../../tests/test_lab_mission.py) cover process handoff,
retry, missing input, lost quorum, incorrect membership, tampering, incomplete
effects and lease loss between receipt and publication. Run
`.venv/Scripts/python.exe -m pytest -q tests/test_lab_mission.py -o addopts=""`.
The combined mission, replication, actuator bridge and governance rules run
passed 47 tests.

This is an isolated simulation. One fixture generates the voters, relationships
and validator ballots. The bridge uses separate disposable issuer membership
and synthetic time. A local claim file guards retries. The next integration
must bind the issuer to committed validator membership and verify finality
at execution, derive consumers from real relationships, then repeat with
independent peers and live Butler intake under the approved lab constraints.
No live services or owner permissions changed.

## Phase 3 start and comparison baseline (2026-12-29)

The disposable mission now records one specialist as the fixture result owner
and three consumers. It reconstructs the Lattice relationship graph from public
identities and roles on restart. Ballots bind the resource, owner and consumer
set. A replacement checks the assigned specialist against that evidence.
Previous lab directories lack these pins and must be replaced with fresh fixtures.
The fixture still defines the roster. Rebuilding it from consensus records,
reconciling historical identities without granting rights and testing failed
live registration remain open. Phase 2 integration gates still apply.

Run `.venv/Scripts/python.exe scripts/lab_mission_baseline.py` from the repo
root. Each sample uses five new local directories in one process, includes
SQLite I/O and excludes process startup. Timings are medians in milliseconds.

| Working tree | Prepare | Resume | Retry | Correct result and one publication after retry | Required stops |
|---|---:|---:|---:|---:|---:|
| Phase 2 before role changes | 446.61 | 207.36 | 102.12 | 5/5 | 2/2 |
| Phase 3 explicit roles | 450.83 | 197.07 | 87.28 | 5/5 | 2/2 |
| Phase 3 registration replay | 478.70 | 234.56 | 114.89 | 5/5 | 2/2 |

The stops cover missing consumer input and insufficient validator approvals.
Compare these outcomes first. Five trials cannot establish a speed improvement.
These samples have no live service, legacy orchestrator or network comparison.
Both used local edits on the same machine. Archive a revision and environment
with each future benchmark before setting performance thresholds.

The focused suite grew from 47 to 53 passing cases. New tests exercise an
owner swap, omitted and duplicate consumers, a substituted child identity,
an extra key and successful recovery when ordering changes. Run the same
cases on future revisions to detect regressions.

### Mission roster registration

The lab now requires 3 of 4 validators to approve the mission roster before
community ballots are created. The registration proposal binds the exact
decision ID, which covers keys, roles, resource, policy and deadline. The lab
runs the existing consensus application locally and pins the resulting app
hash in the handoff. The worker replays the block before claiming work.
Execution approval remains a separate vote. Use a fresh mission directory.

The focused suite now passes 59 cases. Six added cases cover insufficient
registration approvals, missing evidence, duplicate votes, changed block time,
substituted execution ballots and a wrong handoff hash. The benchmark row
uses the separate run. A run overlapping pytest measured 608.38, 246.32 and
124.17 ms respectively. Both runs were slower than the explicit roles sample.

This verifies local replay only. One coordinator still generates all keys.
Independent validator finality, a durable registry across missions, historical
identity reconciliation and live enforcement remain open.

### Four-node mission and identity recovery

The [network test](../../tests/test_lab_mission_comet.py) exercises a fresh
single-host chain with four CometBFT 0.38.26 nodes and four local Agency
application processes. The fixture signs the requirement for a network commit into the
decision. It submits roster and execution ballots in separate blocks.
Before claim and again at execution, the worker compares all four application
hashes in the next headers and replays the chain. It requires the registration
to have passed before execution approval. The grant uses the network issuer,
membership and block time. A pre-approval height cannot produce an effect.
The offline fixture retains disposable issuer keys and synthetic time.

Run from the repository root in PowerShell with the pinned binary installed.

```powershell
$env:AGENCY_LIVE_SLICE_C = '1'
$env:AGENCY_LIVE_COMETBFT = "$HOME/go/bin/cometbft.exe"
.venv/Scripts/python.exe -m pytest -q tests/test_lab_mission_comet.py -o addopts="" --tb=short
```

[Recovery](../../src/agency/lab/mission_decision.py) checks the specialist
and downstream task assignments across all four SQLite graphs against the
signed roster. A missing edge after claim stops the effect. Recovery replaces
the per-mission public-key registry from verified records. Optional historical
IDs in `mission-history.json` remain audit-only unless independently present
in the approved roster. Deleting the registry does not lose the mission.

The offline suite passes 69 focused cases. The four-node test runs separately.
The counts and timings above are historical baselines. No performance tuning
was attempted in this pass.

The simulated runner controls all application keys. Both modes need four reachable RPCs.
It does not independently verify a light-client proof. Graph assignments are
seeded for this fixture and registration is staged locally before submission.
Production still needs discovery from actual use, a cross-mission registry,
independent key custody, validator outage recovery and Butler handoff.
Live authorization and rollout gates remain unchanged.

## Phase 4 resource checks (2026-12-29)

The first slice uses Ponytail to reuse the existing decision bridge, signed
grant ledger, fencing and receipt log. The count mission now includes the
canonical digest of the skill specification, action and inputs in the signed
snapshot. All four stores must reproduce that snapshot. Older disposable
missions without the pin must be prepared again. A fixed local operation runs
through SkillExecutor. The four-node fixture checks the latest runner header
time at use. Offline tests use synthetic time.

GuardedEffect allows one matching call inside the fenced callback. It checks
expiry and local revocation at use and refuses a success receipt if the callback
skips the check. As with other failed effects, an intent without a receipt
requires reconciliation. The trusted adapter must derive the approved digest
from verified evidence. A caller-supplied digest alone proves nothing.

| Optional resource check | Bound data |
| --- | --- |
| factory.create and factory.activate | Separate actions over the normalized blueprint without timestamps |
| factory.approve | Draft with effective capability manifest, approver and approval evidence |
| factory.classify | Resulting typed blueprint, actor and separate classification evidence |
| factory.reversion | Replacement blueprint, previous version and runtime ID, evidence |
| factory.recover | Active blueprint, actor and evidence |
| skill.approve | Testing skill, evidence and approver |
| skill.publish | Approved skill, evidence and approver |
| skill.execute | Published skill including version, implementation name and permissions, plus input snapshot |

The activation fixture exercises a real signed grant with a synthetic decision.
The count skill and fixed factory draft now run through the four-node vote.
The local operation registry remains trusted. The spec pins a name, not the
implementation bytes. Publication and other factory actions still need independent
proposal recovery, membership and dependency checks. Next cover reuse,
probation, improvement and delegation, distribution of revocations and
mandatory wiring at every entry point. Keep production defaults unchanged
until the protected paths pass their exit tests.

### Signed factory draft

D-01, D-03 and D-04 apply to this isolated test. The same four local
validators review the signed proposal, with three approvals required for
registration and execution. Each affected agent supplies its own ballot.
The proposal covers the exact normalized blueprint, action digest, deadline,
membership, request and affected set. The issuer replays committed evidence.
The worker checks the current affected set and consumes one fenced grant
when calling the [factory adapter](../../src/agency/lab/mission_factory.py).

Use a lab created with `--roster`. If dependency discovery is enabled, scope
the graph for this request to `resource_factory_create`. A character-count
edge alone cannot enroll a draft voter. Submit and inspect the proposal.

```powershell
& $python -m agency.lab.local_runtime --root $lab submit draft-1 --action factory.create
& $python -m agency.lab.local_runtime --root $lab proposal draft-1 | Set-Content -Encoding utf8 proposal.json
```

Use the signed voting procedure above with the request `draft-1`. In each
agent policy set `action` to `factory.create` and replace `skill_execution`
with `factory_creation`. Independently review `draft_payload()` and pin
`draft_digest()` from the trusted adapter. An omitted action still means
`skill.execute`. Existing count votes retain their evidence. Re-export
old proposal files for the current signer. The first successful submission
upgrades older journals in the same transaction.

The [live test](../../tests/test_lab_signed_factory.py) used three affected
identities. Denial left no factory database. Approval wrote one draft of
`lab-researcher` version `1.0.0` with no capabilities in that mission's
`factory.db`. Status result 1 means one draft. After losing the completion
update, the restarted worker checked the receipt and creation event and
retained one outbox entry. [Recovery tests](../../tests/test_lab_mission_factory.py)
reject changed blueprint fields, missing or extra events and duplicate writes.
This test uses a separate database per mission. It grants no permission to
approve or activate a worker, enroll voters or write to a shared factory.
Shared blueprint uniqueness, cross-mission recovery, independent lifecycle
votes and production enforcement remain open.

### Registration and unsigned spawn votes

D-03 requires signed affected input. D-04 requires a scoped grant and
verified finality. The legacy orchestrator accepted a voter name and a
decision and could create an agent from a passed tally. That adapter now
refuses spawn votes even if a lower-level tally already passed. It also
rejects Butler and generic user votes. Other legacy votes remain advisory.
This removes an automatic creation route. Restoring it requires the full
factory proof above. Ordinary staffing selection still runs locally.

A connected orchestrator serializes registrations, checks typed admission
and waits for a Lattice node ID before updating its local registries and
issuing permissions. A failed update, disconnect or cancellation leaves
no new local rights. A failed runtime mirror keeps the original worker
record for retry. Pre-start standalone registration still works. A node
write can survive a later local rejection or crash. Reconcile those records
before using the Lattice directory alone to infer eligibility.

[SQLite tests](../../tests/test_governance_spawn.py) cover a passed legacy
tally, duplicate IDs, cancellation, failed updates and removal during
mirroring. [Factory checks](../../tests/test_factory_resource_guard.py)
and [skill checks](../../tests/test_skill_resource_guard.py) exercise
separate approval guards. A supplied publication authorizer cannot replace
the registry's denial. Emergency revocation remains available without an
approval grant. The guards are optional and the tests use isolated stores.

## Dynamic participation and validator rotation

A mission has one specialist and 1 to 999 downstream consumers. The 1,000
participant ceiling bounds this fixture and local grant coverage. D-01 still
requires three of four validators. Having a dependency or creating an agent
does not grant a validator seat. A newly affected identity requires a fresh
registered snapshot and ballots. Acyclic rewiring with the same affected
identities stays valid. Cycles, lost dependents and additions stop execution.

The lab coordinator generates distinct disposable identities and signed
ballots. Supply participant_count and optionally one vote per participant
to prepare. None models an unavailable participant. Missing input blocks
even with every other approval. In this general policy, 33 approvals among
50 with 17 denials pass and 32 approvals with 18 abstentions fail. Memory
vetoes remain separate. Only passed votes advance to validator signing and
the submitter rechecks the community decision before broadcast.

### Four-node scale check

| Affected identities | Full test seconds |
| ---: | ---: |
| 4 | 29.67 |
| 5 | 28.53 |
| 10 | 27.12 |
| 50 | 30.00 |
| 100 | 31.45 |
| 1,000 | 103.06 |

One run per size of tests/test_lab_mission_comet.py with the existing live
lab flags and pytest --durations=6. These include fresh local network startup,
signed input replication, consensus, rejection at the wrong height, execution,
receipt verification and shutdown. Keep these separate from the offline
phase 3 medians. Only the registration and execution proposals go through
CometBFT. The ballots of the affected agents live in the four local stores.
These results demonstrate signed participation by disposable identities.
They do not establish simultaneous agent execution capacity or sustained
throughput. Verify local message limits on each production path before
cutover.

### Membership and Butler

The local membership handler now rechecks signed ballots from the outgoing
roster for the proposed root and reason. It requires a linked next epoch,
four seats, consistent removals and current quorum. It records the roster
and ballots before replacing local eligibility and discarding stale tallies.
Callers use apply_membership_update in place of the old public setter.
An unchanged roster can still be logged as reconciliation. Live validator
set updates, crash recovery across epochs and independent key custody remain open.

Butler may authenticate callers, enforce channel access and rate limits,
forward signed requests or cancellations, request clarification and return
authorized results. It can refuse an invalid message. It cannot determine
the affected set, vote, sign grants, approve staffing, choose validators,
override a stop or substitute for human consent. External agents retain
their own identities. If an external agent qualifies to vote, its own signed
ballot counts once. Butler receives no proxy vote. The existing staffing
handoff to the orchestrator still needs phase 5 migration.

## Qualification and rollback

Keep the primary path unchanged during isolated comparison. For each approved
cutover, enable only one writer. On divergence, stop new affected claims,
reconcile intents, preserve receipts and restore the last qualified policy.
Never revert to a weaker authorization path. Continue independent permitted work.

Run [bounded autonomy AC-01 through AC-24](../SPEC_BOUNDED_AUTONOMY_V1.md)
and record the exact revision, peer histories, ballots, grants, costs, outputs
and recovery evidence. Require zero unauthorized effects, duplicate protected
effects or budget breaches. Proposed additional pilot target for owner review
is 30 consecutive scheduled missions across at least 14 days, with verified
outcomes or correct safe stops. Report completion and safe stops separately.
An always-blocked system cannot qualify. Set a domain-specific completion
target before running the pilot. Require exact-revision CI, isolation evidence,
independent review and explicit rollout authorization. Repeat qualification
for each expanded domain or resource class.

## Planning range

Phases 1–2 total 4–7 weeks. Phases 1–6 total 18–32 weeks for single-host
decentralization. Through phase 7 the cumulative range is 26–48 weeks for one
bounded domain. These are planning estimates from source review, not measured
delivery rates. Rework of consensus integration or external-effect recovery
could extend them. No estimate covers unrestricted or general-purpose autonomy.

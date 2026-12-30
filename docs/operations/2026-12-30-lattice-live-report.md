# Agency live restart and Lattice results

30 December 2026, Nairobi time. The private one-machine stack was upgraded from
`7409e85a` to `55bd0652`. The working services came back. Three existing
requests still need their outcomes confirmed. There is no measured speed gain.

## What changed

- `9df54885` on main contains the Lattice implementation, tests and design notes.
- `00d48d94` joins that work with the seven commits already in the daily installation.
  This preserved private routing, the watchdog and the installed operator interface.
- `55bd0652` updates Telegram's verified source and test identifiers after the checks.
  The live checkout uses `daily-55bd0652`. Its source tree is
  `f34df2873295eb7761f747a3314d3932241435ba` and its test tree is
  `161d421886adcf5ecbf5c5c1a793c9ffea95215d`.
- These are local commits. Existing unrelated checkout edits, private settings,
  database files and test logs were kept out of the Lattice commit.

Connected registration now waits for the Lattice before granting local rights.
The older orchestrator vote route refuses unsigned agent creation and votes
from Butler or a generic user. A caller cannot replace a registry refusal when
publishing a skill. Factory and skill approval checks still need mandatory
wiring. Butler still forwards staffing to local selection.

## Running installation

The previous stack had no active jobs in the checked queues. Shutdown began
at 08:56:43. The new supervisor used the same live directory, owner configuration,
data, Telegram poll storage and loopback ports. The first watchdog reading
during startup saw connection errors. All six checks were green by 08:57:45.
This bounds the observed restart window at about a minute. Exact user-visible
downtime was not measured. The API, Butler and Pilot listened on 127.0.0.1.
The Telegram launcher confirmed the revision and logged polling startup.
No messages were sent to test external delivery. No paid provider call was
requested for these checks.

The API returned 12 tasks and Butler returned 308 agent records both times.
These records do not count active voters. Pilot reported the provider ready,
no admission block, and zero board topics for the tested identity.
The operations check found no outstanding work. Its settlement warning came
from three requests whose final outcome is unknown. Both stores contain the
same three request IDs and task IDs. Their update times and states were
unchanged across the stop and restart. No uncertain action was retried.

The [normal launch procedure](agency-local.md) was used. SQLite backups of
29 databases passed quick checks before shutdown, while stopped and after
restart. The stopped copies are under
`%LOCALAPPDATA%/TheAgency/releases/lattice-20261230/stopped` on this machine.
Keep them private. This checks database structure, not the ability to restore
an entire machine. The operations CLI skipped its separate manifest and log
freshness checks. The watchdog and startup logs were checked directly.

## Before and after on the live stack

Each row used one warm-up and five timed local GET requests with the same
client settings before and after the restart. Times are medians in milliseconds.
All 12 responses matched on status and the selected health fields and counts.
A negative change means a faster response.

| Port and path | Signed in | HTTP both times | Before | After | Change |
| --- | --- | ---: | ---: | ---: | ---: |
| 8000 /v1/health | No | 200 | 4.70 | 4.30 | -0.40 |
| 8001 /v1/health | No | 200 | 5.92 | 5.33 | -0.59 |
| 47110 /readyz | No | 200 | 9.76 | 10.03 | +0.27 |
| 47110 /mission-control/ | No | 200 | 4.48 | 5.03 | +0.55 |
| 8000 /v1/tasks | Yes | 200 | 5.65 | 7.11 | +1.46 |
| 8001 /v1/agents | Yes | 200 | 13.82 | 14.28 | +0.46 |
| 47110 /api/health | Yes | 200 | 6.08 | 7.60 | +1.52 |
| 47110 /api/pilot/capabilities | Yes | 200 | 46.58 | 43.36 | -3.22 |
| 47110 /api/pilot/board/topics | Yes | 200 | 6.87 | 4.86 | -2.01 |
| 8000 /v1/tasks | No | 401 | 2.64 | 2.87 | +0.23 |
| 8001 /v1/agents | No | 503 | 2.14 | 1.98 | -0.16 |
| 47110 /api/pilot/board/topics | No | 401 | 4.03 | 2.66 | -1.37 |

The three protected reads without credentials returned no private data.
Butler's 503 is its existing default when no acceptable authorization is present.
The authenticated roster request worked. Short samples show mixed timing
changes and cannot predict load capacity.

## Comparison with the saved Lattice baseline

The [previous measurements](../plans/2026-12-29-lattice-decentralization.md#phase-3-start-and-comparison-baseline-2026-12-29)
used a disposable count mission, including SQLite work and excluding process
startup. We repeated the same five-round script on the release using the last
saved registration-replay sample as the comparison. Times are milliseconds.

| Step | Previous | Latest | Extra time | Change |
| --- | ---: | ---: | ---: | ---: |
| Prepare | 478.70 | 608.60 | +129.90 | +27.1% |
| Resume | 234.56 | 362.57 | +128.01 | +54.6% |
| Retry | 114.89 | 136.66 | +21.77 | +18.9% |

Both runs returned the correct count of 13 and one publication after retry in
five out of five rounds. Both blocked the missing vote and insufficient quorum
before claiming an effect. Resume had the largest slowdown. The historical
sample predates several added checks and does not identify an exact clean
revision. These timings cannot establish which change caused the slowdown.
This benchmark does not measure live chat or four-validator latency.

## Release checks

The combined source and test trees passed 408 targeted tests in 277.19 seconds.
Two opt-in tests were skipped in this run. Two dependency deprecation warnings
concerned the AnyIO portal alias and Starlette's HTTP 422 constant.
This was a targeted suite, not the full repository suite.

The separate live-enabled suite passed 18 tests in 383.19 seconds. It
included both skipped cases. The suites overlap, so their counts should
not be added. A final repeat of all 12 live probes matched the original
status codes and selected response fields. The five supervisor children
started on their first attempt.

The following tests used real CometBFT processes on this computer with
temporary databases and synthetic identities. They did not create a live
agent or enable voting on production requests.

| Scenario | Result |
| --- | --- |
| Signed factory request with three affected agents | Denial made no draft. Approval made one draft. Restart after loss of the completion update left one draft and one outbox entry. |
| Five voters from a directory of six | The unrelated agent had no vote. Missing input waited. The late vote allowed completion after restart. Denial blocked execution. |
| A sixth consumer added after the grant | The worker stopped before output. The retained claim needs reconciliation. |
| Simulated groups of 5, 10 and 5 | Lost commit height and completion state were recovered. All three requests returned 13 with one publication each. |

## Recommended order for the next work

1. **Resolve the three historical unknown outcomes.** Trace the receipts and
   downstream records once per task. Record a confirmed result or keep it
   blocked. Never repeat an external effect solely because its status is unclear.
2. **Make draft creation safe across requests.** Use a shared test factory,
   race two requests for the same blueprint and interrupt the worker after
   each durable write. Require one draft, one event and no duplicate publication.
3. **Separate approval from activation.** Require fresh signed decisions and
   grants at each step. Prove that a creation grant cannot activate an agent
   and that a new agent acquires no automatic vote or permissions.
4. **Move staffing decisions to peers.** Demonstrate that Butler can stop
   after forwarding a request and a replacement worker can finish it once.
   Isolate signing keys, govern dependency changes and test revocation before
   making these checks mandatory in production.
5. **Measure again before optimizing.** Run at least 30 matched trials on a
   quiet machine, keeping the same revision, data size, voter count and disk.
   Record typical and slow-case timings separately. Profile resume first.
   Keep authorization, recovery and duplicate-prevention tests as release gates.

For rollback, retain `daily-7409e85a` and the verified stopped copies. Pause the
supervisor before changing the live checkout. Check data compatibility and new
writes first. Restoring an old database over new work could lose results.
The [migration plan](../plans/2026-12-29-lattice-decentralization.md) and
[open gaps](../../gaps.md#lattice-decentralization) describe the remaining
one-machine rollout requirements.

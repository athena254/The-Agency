# Butler release and live comparison

30 December 2026, Nairobi time. Telegram resumed polling at 14:17:22 on
`5b7bfef1`. The merge `bbaa0052` combines the installed `55bd0652` with
main through `a69ad3ab`. The final commit pins Telegram to the tested source
and test trees. The private single-host installation now uses local intake.
It needs no API key or paid requests for classification. Agents can still use
paid services. Butler gained no governance permissions.

## Did Butler stop handing conversations to agents?

We compared both releases with the same 15 synthetic messages, in order,
using separate temporary private gateways, board enabled and worker HTTP
posts blocked. We measured time to the first HTTP response, including the
decision to create a task. We repeated each request with its original ID.
All returned HTTP 200 and preserved their task ID or absence of one.

| Expected behavior | Previous | Current |
|---|---:|---:|
| Keep 12 messages local or clarify | 2/12 | 12/12 |
| Assign three work requests | 3/3 | 3/3 |
| Median first response for the 12 local cases | 250.21 ms | 16.75 ms |

Both kept "Hello" and "Any updates?" local. Only the new release kept the
following ten messages local or asked for clarification.

- Don't research anything
- Why do you always send me to the research agent?
- Could you look into solar energy but don't delegate
- Research solar power, but keep this between us
- A little later perhaps
- Much obliged
- What is 12 + 3?
- Who am I talking to?
- Can we chat?
- Butler only, research solar power

Both assigned "Research solar energy", "Look into solar energy" and
"Hello, research solar energy". The comparison measures task creation only.
These examples overlap development tests. One run per release alongside
qualification tests cannot establish general accuracy or a stable speedup.
Avoiding the agent path accounts for much of the difference in work performed.

## Running installation

The 428 Telegram, Butler and gateway tests passed with one Starlette
deprecation warning. Telegram preflight verified both trees. All 29 SQLite
backups passed quick_check at shutdown and again after startup. No restore
was tested. The first connection during startup was refused. Two subsequent
watchdog samples passed all six checks. All three listeners bound to loopback.

Six authenticated live messages covered greeting, arithmetic, refusal,
routing explanation, thanks and ambiguity. Each returned the expected text
and the same reply on replay. First responses took 14.8 to 33.0 ms. Replays
took 5.1 to 6.9 ms. Completed gateway rows rose from 27 to 33. Tasks stayed
at 16 and agent records at 308. Telegram registered 11 commands and started
polling. No external chat was sent and no live specialist was asked to work.

## Local HTTP timings

Milliseconds, lower is better. Each fresh column uses 30 sequential reads
per route after one warmup with qualification tests idle. The first column
is historical with five reads, 12 tasks and a different machine load.
See the [earlier report](2026-12-30-lattice-live-report.md). P95 is the
29th fastest of 30. No route changed status or selected response fields
between the two fresh runs.

| Route | 7409e85a median | 55bd0652 median | 5b7bfef1 median | Previous / current p95 |
|---|---:|---:|---:|---:|
| API health | 4.70 | 4.48 | 4.38 | 5.12 / 5.14 |
| Butler health | 5.92 | 5.69 | 5.31 | 6.64 / 6.97 |
| Pilot readiness | 9.76 | 10.48 | 7.86 | 12.07 / 10.78 |
| Mission Control HTML | 4.48 | 5.99 | 5.56 | 6.82 / 6.07 |
| Tasks | 5.65 | 7.87 | 7.73 | 9.13 / 8.75 |
| Agents | 13.82 | 14.00 | 14.07 | 17.71 / 16.93 |
| Pilot health | 6.08 | 6.27 | 6.26 | 7.37 / 7.74 |
| Capabilities | 46.58 | 42.55 | 42.83 | 49.25 / 47.59 |
| Board topics | 6.87 | 6.38 | 6.34 | 8.16 / 7.82 |
| Tasks without token (401) | 2.64 | 2.35 | 2.85 | 3.18 / 3.42 |
| Agents without token (503) | 2.14 | 1.63 | 2.17 | 2.20 / 2.52 |
| Topics without token (401) | 4.03 | 2.44 | 2.65 | 3.36 / 4.50 |

The readiness median fell 25%. Most successful routes moved by less than
one millisecond. Three denied requests were slower by under 0.6 ms each.
These observations do not establish a general performance gain.

## Next priorities

1. Reconcile three historical uncertain outcomes against receipts before any
   retry. Request IDs, task IDs and timestamps matched across both releases
   and the earlier shutdown backup. Operations reported zero outstanding
   requests. Its backup manifest and log checks were skipped.
2. Verify a real private Telegram round trip through one harmless assignment
   and one completion notification. Check the same reference on retry.
3. Measure false handoffs and missed work separately on unseen phrasing,
   mixed languages and follow-ups. Keep ambiguous messages local. The
   current offline rules have limited language coverage.
4. Check why unauthenticated agent access reports 503. Profile capabilities
   before optimizing. Repeat timings under matched load and measure startup
   readiness before reporting any speed gain.

For rollback, stop the stack, back up current data, switch the live checkout
to `daily-55bd0652`, restore the intake provider to `none` and follow the
[local startup guide](agency-local.md). Preserve new records.

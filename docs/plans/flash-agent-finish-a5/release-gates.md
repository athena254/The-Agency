# Release gates - A5

17 December 2026. The release stays **NO-GO** until every gate below is recorded as live evidence.
Source: [finish plan](../2026-12-17-flash-agent-finish.md) A5 and the A1-A5 entries at the top of `gaps.md`.

## Outstanding live gates

| Gate | What it proves | Performed by | Evidence required | Recorded in | Status |
|---|---|---|---|---|---|
| Supervised owner trial | The candidate works in real use under owner supervision | Owner (human) | Exact candidate revision, date, commands, exit codes, observed results | `gaps.md`, new dated entry | NOT STARTED |
| Release approval | The owner explicitly authorizes the release | Owner (human) | Written owner approval bound to the candidate revision | `gaps.md`, new dated entry | NOT STARTED |
| Seven-day reliability evidence | The candidate stays stable over seven days of operation | Owner (human) | Seven days of runtime records on one pinned revision with no unexplained failures | `gaps.md`, new dated entry | NOT STARTED |
| Live governance | Governance (grants, approvals, audit) works against the live system | Owner (human) | Live governance exercise results, including LT-13 redaction recheck with approved read-only access | `gaps.md`, new dated entry | NOT STARTED |
| Telegram qualification | The Telegram transport is qualified live | Owner (human) | Live Telegram run results; both Telegram tree pins differ and must be resolved | `gaps.md`, new dated entry | NOT STARTED |
| Clean-host verification | The exact candidate runs on a clean host, not only this machine | Owner (human) with a clean host | Full check output and exit codes from a clean host | `gaps.md`, new dated entry | PENDING - blocked, single machine with an uncommitted worktree |

## Open technical items

* **LT-48 (live roster count discrepancy)** - OPEN, needs accounting. `agents.toml` = 303 while the lattice copy holds 13,432 agent nodes; `0 < lattice <= 2 * butler_agents` cannot hold until cleanup is applied and reviewed. Discrepancies stay open until accounted for.
* **A3 cleanup proposal** - prepared (`docs/plans/flash-agent-finish-a3/roster-reconciliation.md`), owner review required, nothing applied. No historical deletion is authorized; never rewrite the audit chain.
* **mypy fixes** - DONE (2026-12-17 follow-up): all 6 errors fixed across 4 files (`channel_ingress.py` x3, `bridge.py` x1, `butler/service.py` x1, `admission/service.py` x1); `mypy src/` is clean (460 files). See the follow-up entry in `gaps.md`.
* **Mid-task revocation re-resolution** - CLOSED (2026-12-17 follow-up): the tool path re-resolves the allowlist before every call (`driver.py` intersects resolved ∩ snapshot), so revocation mid-task denies subsequent calls; the pinned test now proves denial and audit rows. See `gaps.md`.

## How to record

Append evidence to `gaps.md` as a new dated entry per the handoff format in the finish plan ("Handoff record"): revision and local diff, failure reproduced, changed paths, commands and exit codes, test counts, remaining risk, external dependencies and next A ID. Mark live trials and approvals separately from local tests.

Never report a skipped, simulated or pending check as live proof. A gate is passed only when its evidence entry exists.

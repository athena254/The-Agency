# Live roster reconciliation - A3

17 December 2026. Read-only review of `data/lattice.db`; every write-capable command ran on a disposable copy only.

## Method

* Consistent copy via the SQLite backup API from a `mode=ro` source connection (the live DB has a WAL file, so a plain file copy would be inconsistent). Copy: `%TEMP%\opencode\a3-lattice-copy.db`.
* `scripts/dedupe_lattice_agents.py --db <copy>` (dry-run is the default) - never `--apply` on the live DB.
* Census queries against the copy only.

## Recomputed figures (fresh, 17 December 2026)

| Figure | Value |
|---|---|
| AGENT nodes total | 13,432 (TASK nodes: 4,565) |
| Duplicate groups | 5 - all `seed:<domain>`, zero `agent_id` groups |
| Duplicates removable | 5,131 |
| Remaining after removal | 8,301 |
| Edges referencing duplicates | 0 |
| Events referencing duplicates | 13,083 (report-only - the event log is an append-only hash chain) |
| Ungroupable nodes | 0 |

These reproduce the historical figures (13,432 / 5,131 / 8,301) exactly on today's copy.

## Classification

* **Restart seeds** - 5,136 nodes carry the legacy seed signature (`agent_type` in the default domains AND `capabilities == [domain, "respond"]`): research 1,612, personal 1,059, work 1,059, business 1,059, coding 347. One canonical per domain plus 5,131 duplicates minted by the pre-fix Butler start path (fresh UUID per start).
* **Non-seed identities** - 8,296 nodes with unique `agent_id`s: general 2,218, security 1,665, memory 1,345, research 938, test 713, evidence 564, risk 564, forge 169, coding 42, work 40, alpha-domain 17, beta-domain 17, healthcare 4. Unique ids mean these are historical identities, not exact duplicates; the script deliberately does not group them. `agent_type` is a property, never used alone as identity proof.
* **Revoked history** - none: every node has `status = active`; no revoked nodes exist in this copy.
* **Unknown nodes** - none ungroupable (every node has an `agent_id` and a type).
* **Active roster ids** - cannot be determined from the copy alone; it needs the live `GET /v1/agents` view.

## Restart / repeated-test growth

Offline scenario (temp lattice, current code): three consecutive starts registering the five default domains with their canonical ids, plus three repeated registrations of one test identity. Result: 6 AGENT nodes total, 6 distinct agent_ids, zero repeats - repeat registrations are refused as "already registered". The current restart-stable seeding adds no duplicate persistent identities.

## LT-13 and LT-48

* **LT-13 (redaction)** - code-verified: a bearer receives `RedactedAgentResponse {id, name, domain}` only; `trust_level`/`capabilities` stay grant-only (`src/agency/butler/server.py`). The check itself is unit-tested (`tests/test_live_roster_checks.py`, green). Live recheck: NOT RUN (no server). 
* **LT-48 (population consistency)** - `agents.toml` = 303. With 13,432 lattice agent nodes, the criterion `0 < lattice <= 2 * butler_agents` cannot hold (it would need >= 6,716 Butler agents). LT-48 stays open until cleanup is applied and reviewed.

## Owner-reviewed cleanup / restore proposal (not executed)

1. Owner approves a maintenance window with Butler and the API stopped.
2. Re-take a consistent backup (the script does this itself before `--apply` and aborts without a verified one).
3. Run `python scripts/dedupe_lattice_agents.py --db data/lattice.db --apply`: expected 13,432 -> 8,301 agent nodes, 0 edges rewired, event log untouched (append-only; the 13,083 event references stay attached to the original ids by design).
4. Restart, re-run LT-13/LT-48, and confirm `/v1/agents` matches health.
5. The 8,296 unique-id historical identities are a separate policy decision (retention vs archive) - the script will not remove them, and nothing here authorizes deleting history.

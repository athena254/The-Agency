# E2E fixture catalogue

Living index of the disposable fixtures the Mission Control Playwright suite
owns. Source of truth is code: `src/agency/prototype/e2e_app.py` (server) and
`gui/playwright.config.ts` (isolation). Update this file whenever a seed
changes. Every run gets a fresh `AGENCY_E2E_DATA_DIR` per project, so nothing
here survives between runs.

## Named records

| Record | Kind | ID | Title / value | Owner | Workspace | Notes |
|---|---|---|---|---|---|---|
| Owner pilot principal | owner | `owner` (subject `subject`) | bearer `e2e-owner-token` | owner | n/a | Memory-only token; separate from human workspace sessions and governance grants. |
| Human administrator | human | `e2e-admin` | secret `e2e-admin-secret`, name "E2E Admin" | n/a | A (Administrator), B (Administrator) | Workspace session only; never the owner bearer. |
| Human viewer | human | `e2e-viewer` | secret `e2e-viewer-secret`, name "E2E Viewer" | n/a | A (Viewer) | Restricted case: read-only member. |
| Human operator | human | `e2e-operator` | secret `e2e-operator-secret` | n/a | none until the add-member journey | Not a member at start. |
| Workspace A | workspace | `e2e-workspace-a` | "E2E Workspace A" | `e2e-admin` | n/a | Carries the seeded resources and share. |
| Workspace B | workspace | `e2e-workspace-b` | "E2E Workspace B" | `e2e-admin` | n/a | Second workspace so the selector renders. |
| Seeded task | `task` resource | server-minted | "E2E seeded task" | `e2e-admin` | A | Workspace visibility, `pilot_id` `e2e-seeded-task`. |
| Seeded forge job | `forge_job` resource | server-minted | "E2E seeded forge job" | `e2e-admin` | A | Private visibility, `pilot_id` `e2e-seeded-job`. |
| Twin forge job | `forge_job` resource | server-minted | "E2E seeded forge job (retry)" | `e2e-viewer` | A | Deliberately similar title; different ID and owner. Disambiguate by ID, never by title prefix. |
| Seeded share | share | server-minted | reason "E2E seeded share" | shared by `e2e-admin` | A | Points at the seeded task. |

Resource IDs are server-minted UUIDs; tests read them from the API response and
must match on the exact ID. Only workspace and human IDs are stable literals.

The external-agent intake store is pinned to `AGENCY_E2E_DATA_DIR`
(`agent-intake.db`) by `e2e_app.py`, so connections minted through Settings are
disposable and never touch the checkout's `data/agent_intake.sqlite3`.

## Seed endpoints (owner-token authorized unless stated)

| Endpoint | Seeds | Returns |
|---|---|---|
| `POST /api/e2e/seed-workspace-channel` | Real pilot thread "E2E channel thread", verified browser channel `e2e-browser-account`, binding shared thread `e2e-shared-thread`, workspace thread resource. `?variant=<slug>` seeds a second independent binding ("E2E channel thread <slug>", shared `e2e-shared-thread-<slug>`) for cross-channel privacy journeys. | `thread_id`, `shared_thread_id`, `channel_id` |
| `POST /api/e2e/admit-owner-task` | One admitted owner task (no execution) for the pre-dispatch state. | `task_id`, `state` |
| `POST /api/e2e/seed-repository-map` | One deterministic Repository Map snapshot for a job/attempt/view. | `snapshot_id`, node/edge counts |
| `POST /api/e2e/seed-ide-session` | One real IDE session (git worktree), one changed file `app.py` and bounded output events (ANSI/OSC text, status, optional `output_events` filler). | `session_id`, `workspace_id`, `generation`, `file`, `events` |
| `POST /api/pilot/e2e/capability-journey/start` | Governed hierarchy (domain → specialized → subagent), two skill pins (one available, one retired). | agent IDs |
| `POST /api/pilot/e2e/capability-journey/evidence` | Delegated child tasks, executed skill, assignment evidence, 2 s binding deadline. | evidence record |
| `POST /api/pilot/e2e/capability-journey/expire` | Waits out the binding deadline, then proves a post-expiry submit is refused. | `refused`, `error`, task counts |

## State cases

| Case | How to produce | Used by |
|---|---|---|
| Empty | Fresh `AGENCY_E2E_DATA_DIR` (every run; `RUN_ID` in `playwright.config.ts`). | Empty-state assertions across all routes. |
| Populated | Seeds above plus records created through the real APIs inside a journey (threads, planning items, events, tasks). | `operate.spec.ts`, `unified-core.spec.ts`, `revamp-a11y.spec.ts`, `tasks-board.spec.ts` (101 planning items on its own tasks-desktop/tasks-mobile server pair), `unified-pilot.spec.ts` (real turns and calculations on its own pilot-desktop/pilot-mobile pair - five-request owner quota). |
| Restricted | `e2e-viewer` (Viewer role); no owner token; no governance grant; `e2e-operator` before membership. | `workspaces.spec.ts`, `governance.spec.ts`, locked-state checks. |
| Expired | Capability journey `/expire` (2 s binding deadline); expired grants/proposals in Lattice fixtures. | `collaboration.spec.ts` capability journey, `governance.spec.ts`. |
| Offline / unavailable | Echo provider with no network keys; sources that report unavailable (Evidence, Blueprints registry, Forge dispatch). | Honesty-state assertions across routes. |
| Slow | Held responses via `page.route` (MC-4 token switch, ux-token); `E2E_STOP_RUN_FIXTURE` adds a 5 s provider delay. | `revamp-a11y.spec.ts:441`, `ux-token.spec.ts`, `ux-executor.spec.ts`. |

## Known fixture gaps

- Forge-page job population is produced by suite order (earlier tests create
  jobs), not by a deterministic seed endpoint. The mobile `pages.spec.ts:37`
  region ambiguity only reproduces with a populated queue (R01).
- The ThreadVisibility dialog has no workspace share grant, so its trap test
  skips on both projects (documented in `revamp-a11y.spec.ts:238`).
- The Calendar month grid renders entry titles inside day buttons but exposes
  no `calendar-event` test ID there; only the event list rows carry it. A
  deadline on a day other than "today" is therefore invisible to
  `[data-testid="calendar-event"]` (R01).
- Owner-token expiry and owner sign-out are not exercised: the fixture bearer
  never expires.
- No fixture creates an Incoming (agent-intake) request: the machine API needs a
  provisioned connection identity, so the Incoming decision journey is only
  covered by its empty state and the pre-existing unit/API tests (R06).

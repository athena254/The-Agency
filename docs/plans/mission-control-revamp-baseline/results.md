# Mission Control browser audit · 16 December 2026

**Verdict** — Functional in many tested journeys, with specific accessibility and verification gaps. There is insufficient evidence to sign off every button or every data source. [Open the Flash redesign plan](../2026-12-16-mission-control-revamp.md) or [inspect the 192 test results](journeys.csv).

## Method and limits

Local checkout based on `16fb805` with uncommitted backend changes. Used the existing served static bundle and disposable local FastAPI echo fixtures with dotenv disabled. No production account, live provider, changed runtime UI, installer or public deployment. Captured the initial main area after client-side route changes at CSS widths 1440 and 390 with 900 px height. Desktop captures use 0.62 device scale. The 30 snapshots sampled different loading times and data volumes. No body was wider than its viewport in those snapshots. Nested overflow, zoom, keyboard and every populated dialog still need individual checks.

Ran the full configured Playwright suite with two workers, zero retries and eight isolated project servers. **178 passed, 10 failed, 4 skipped**. Inspected failure reports. Reran the account-switch and continuity specs on desktop and Pixel 7 emulation, one fresh echo server per case. **All four passed separately.** The full run remains red. After the tests finished, the local Windows runners stalled during server teardown. Stopping only the identified temporary fixture listeners allowed reports to finalize. Never reuse a live service for these tests.

## Failure triage for R00–R01

| Full-run failures | Evidence | Next test |
|---|---|---|
| 4 · Calendar | `operate.spec.ts:902` reported axe `label-content-name-mismatch` at 1440×900 and 1024×768 in both projects. Day buttons in `Calendar.tsx` include visible event titles while the aria-label names the date and count. | Print violating node targets, seed days with 0, 1 and 4 entries, and verify the accessible name includes visible wording. Run the entire scan again, including pages after Calendar. |
| 2 · Owner switch | `revamp-a11y.spec.ts:441` failed to find its own marker before switching. Dashboard renders only five recent threads. Both passed alone. No cross-account disclosure was demonstrated. | Give this journey a fresh owner store, assert the marker is in the returned recent window, then verify delayed responses cannot repopulate the new scope. |
| 2 · Thread continuity | `unified-core.spec.ts:78` timed out looking for the admitted message in the transcript on both devices. Both passed alone. | Record terminal task state, quota, thread ID and ordered messages in suite order. Isolate the quota-consuming scenario. Preserve the assertion on the exact message. |
| 1 · Forge mobile | `pages.spec.ts:37` matched both “Forge jobs” and “Forge jobs table” in a populated view. This is an ambiguous locator. | Use exact accessible name for the outer region and assert its nested table independently with a seeded job. |
| 1 · Dashboard mobile | `shell.spec.ts:38` timed out trying to click the Settings link. | Assert the drawer state, open it if collapsed, then verify keyboard and touch navigation to Settings and back. Determine whether the link is actually unreachable. |

The four skips are two instances of the unseeded ThreadVisibility dialog and two instances of an intentionally skipped duplicate drawer test. Seed a disposable sharing grant and exercise both allowed and denied states. Check the corresponding active drawer coverage in `ux-a11y.spec.ts`.

## Screen findings

Counts show rendered nonzero-width buttons and links inside main at the sampled moment, desktop / phone. They include disabled and repeated rows, exclude shell actions and inputs, and do not measure click success. Heights below are CSS box measurements. Check spacing exceptions before calling a target a WCAG violation.

| Screen | Count | What should change |
|---|---|---|
| [Dashboard](dashboard1440.png) | 5 / 5 | Empty cards dominate. Four destination links measure 16 px high. “0 authoritative” competes with an unavailable Evidence source. Put the next action first and name the scope of every count. |
| [Threads](threads390.png) | 8 / 7 | Repeated titles, two conversation starters and channel mapping warnings consume most of the first phone screen. Move secondary diagnostics out of the conversation path. |
| [Tasks](tasks1440.png) | 7 / 7 | Scope and presentation toggles have equal emphasis. An empty execution view gives little guidance on creating a plan. Distinguish planning from real work state. |
| [Forge](forge1440.png) | 9 / 9 | Static stage legend and intake form compete with the queue. Dispatch and submit were disabled in this empty fixture. Label why, and show a selected job’s recorded path. |
| Coding | 4 / 4 | Profile unavailable. The page describes a single edit to m.py with no tests. Config copy and navigation are available. Repository review requires more data. |
| IDE | 1 / 1 | Isolated chat disabled in owner mode. Only Open Threads was available. File access remains a separate dependency. |
| Memory | 9 / 9 | Storage and index were ready. Search and refresh were disabled in the initial empty search state. Verify when they become enabled and test revision conflicts. |
| Skills | 1 / 1 | Empty registry with Refresh. A populated row, evidence and permissions need seeded verification. |
| Inventory | 4 / 4 | Blueprints reported unavailable with a raw registry code. Test each kind independently and keep the reason readable. |
| Evidence | 2 / 2 | Source unavailable with Retry. Prove actual findings and exact Forge receipts separately. |
| Lattice | 2 / 2 | Grant entry and disabled refresh. Test authorized proposals and recorded votes using fixtures. |
| Agents | 6 / 312 | Mobile snapshot included 306 short 20 px controls. Desktop was still loading. Verify matched data before comparing layouts. Reduce long repetitive scrolling. |
| Calendar | 39 / 8 | Month and agenda have different density. Calendar label mismatch is a confirmed accessibility regression in the tested bundle. |
| Observability | 6 / 6 | Desktop sampled disabled refresh controls while fetching. Prove recovery and last successful load for each source. |
| Settings | 29 / 29 | 10 desktop and 6 phone links or controls measured under 24 px tall. Group by intent, enlarge frequent actions and separate credentials. |

The standalone [design study](../2026-12-16-mission-control-revamp.html) was checked separately. All 11 navigation destinations resolved at 320, 390, 768 and 1440 px with no document-level horizontal overflow or missing link destinations. This tests the preview only. Its example records are fictional.

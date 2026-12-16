# Mission Control and Pilot UX audit

16 December 2026 · local main `7cb971a` · [Revamp plan](../2026-12-16-unified-mission-control.md) · [97 backend operations](api.md)

## Verdict

The two frontends already share persistent owner records. Keep that data path. A person can request work in Pilot and find it in Mission Control, but must unlock again, interpret internal labels and move between several surfaces to understand what happened. Start by making one conversation, one selected piece of work and its evidence agree. Visual redesign follows those semantics.

## What was checked

The usual local port 47110 did not respond during this pass. I served the committed FastAPI prototype and built React assets on a separate loopback port using [the E2E app](../../../src/agency/prototype/e2e_app.py), an isolated data directory and echo provider. Forge uses a claims-only fixture here. No live work, external sends, releases or real credentials were needed.

* Chromium via Playwright, 1366×768, 390×844 and 320×844 CSS pixels. For each width, 15 signed-in Mission Control routes, the locked dashboard and both Pilot states. Route inventory used client-side history changes. Separate interaction checks used real form controls and sidebar links. Screenshots of the inventory were captured at 0.7 device scale. The two populated thread captures are at 1×.
* Axe automated checks on those 18 states at 1366 and 390, 36 scans in all. These covered the sampled initial states. No claim of screen-reader conformance, physical phone behavior, production provider quality or exhaustive dialog testing. Measurements include the fixture's data volume. Recheck after loading different data.
* Exercised keyboard unlock, conversation creation, calculation, explicit verification, owner unlock after crossing surfaces, reopening an existing thread, ordinary Enter submission, reload and mobile navigation Escape. Mobile navigation returned focus correctly. Reload cleared the in-memory owner token as designed.
* 102 tests passed across nine test_ui_spec Python modules. All 51 Pilot JavaScript tests passed. TypeScript build-mode check exited 0. Lint emitted warnings including effect state updates in ThreadDirectory and render-time ref access in Tasks. The full Playwright suite, fresh production bundle build, real screen reader, load and live cloud trials were outside this check.

## Reproducible defects and mismatches

### A1 · P0 · The response can precede its question

Create a thread, submit a short message and compare GET messages with the rendered transcript. In the observed turn both records had exactly `2026-12-16T09:17:56.413324+00:00`. The HTTP array contained user then assistant. The user ID started with `ffcf` and assistant with `9d8d`. The [store](../../../src/agency/admission/store.py#L977) reads insertion order, [pagination](../../../src/agency/prototype/collaboration.py#L226) takes forward slices and [Transcript](../../../gui/src/components/Butler/Transcript.tsx#L139) reorders ties by ID. The screenshot shows the answer above the question. Make the server order authoritative across pages, refreshes and retries. Avoid a role-based sort that would corrupt multi-agent turns.

[Desktop evidence](thread.png) · [Phone evidence](mobile-thread.png)

### A2 · P0 · One task has two confusing presentations

1. Unlock /pilot. Create a conversation by keyboard. POST threads returned 201.
2. Submit `(3+4)*5`. POST calculator-tasks returned 202. Refresh task and check. Execution was COMPLETED. The independent verdict was Unable to verify, expected 35. The echo provider did not produce an integer, which is a useful negative control.
3. Open /mission-control. The new document is locked. Sign in through Settings and select the same conversation. The operator sees the internal calculator prompt, including the instruction to return an integer, rather than a calculation card. The owner row also gets “Handled by: Unknown” in [Transcript](../../../gui/src/components/Butler/Transcript.tsx#L299). Tasks lists the request under Completed using an opaque request identifier.
4. Submit an ordinary message via Enter. POST tasks returned 202. The thread can continue, but the dedicated calculator entry is absent from gui/src. [Pilot JS](../../../src/agency/prototype/static/pilot.js#L24) sends calculator-tasks. [React client](../../../gui/src/api/pilot.ts#L183) can retrieve verification.

Preserve the independent verdict and original evidence. Render the expression using a typed server field. Never infer a verified calculation from arbitrary message text. The owner row needs authorship, not an executor.

### A3 · P0 · Governance readiness checks a different route

The Lattice view requested GET /v1/health and received 404 at all widths. [The client](../../../gui/src/api/governance.ts#L113) maps any unsuccessful response to false. [The same-origin application](../../../src/agency/prototype/app.py#L782) declares specific governance proxy routes. That 404 does not establish whether proposals, signed ballots or the upstream service work. Distinguish missing transport, missing grant, denied access and actual outage. Never enable a vote from a green health badge.

### A4 · P1 · The system gives conflicting impressions

* The dashboard showed Butler running. Observability showed status started and Butler started no. [Health](../../../src/agency/prototype/app.py#L686) accepts pilot_started while [runtime observation](../../../src/agency/prototype/observe.py#L751) exposes separate process flags. Explain which service hosts Butler.
* The fixture sidebar reported three agents while the directory showed 306. These are different populations. Label runtime and registered counts with scope and freshness. Do not claim 306 active workers.
* Evidence returned HTTP 200 with an unavailable source. The Dashboard could still display “0 authoritative” for its separate attention subset. [Dashboard](../../../gui/src/routes/Dashboard.tsx#L121) checks owner and task availability and query errors. A local subset is not a global count of pending decisions. State which sources and windows were checked.
* [App.tsx](../../../gui/src/App.tsx#L34) describes one route table, but [Sidebar](../../../gui/src/components/Sidebar.tsx#L39) has its own navigation list. Both can drift. The [Vite proxy](../../../gui/vite.config.ts) also assumes a different topology from the built same-origin app. Verify both paths.

### A5 · P1 · Mobile places too much work before the answer

Measured main scroll height in CSS pixels at 390×844. Mission Control has 779px available below its header. Pilot scrolls the document. Main overflow is measured separately from document width. Checking only document.scrollWidth missed real content overflow.

| Surface | Height | Main width beyond viewport | Design action |
|---|---:|---:|---|
| Agents | 19,758 | 0 | Bound the initial result list. 306 agents produced 317 visible-layout controls including navigation. Search and filter before browsing. |
| Settings | 5,005 | 299 | Split by intent inside the same inspector. Wrap labels and constrain tables. |
| Observability | 3,865 | 186 | Lead with failures. Load details on demand. |
| Pilot | 3,077 | 0 | Put the composer before capability and spending details. |
| Forge | 1,614 | 0 | Replace always-open creation form with one deliberate action. |
| Dashboard | 1,417 | 0 | Replace empty summaries with a first task and recent work. |

At 320px the Agents, Settings and Observability heights were 19,820, 5,259 and 4,040 respectively. The sampled document widths matched each viewport. Test nested scrollers, long labels and selected rows separately.

[Dashboard](1366dashboard.png) · [Pilot](1366pilot.png) · [Agents](390agents.png) · [Threads](390threads.png) · [IDE](1366ide.png) · [Forge](1366forge.png)

### A6 · P1 · Accessibility defects survive the current tests

Axe flagged the same two categories in unlocked Pilot on desktop and mobile. Five small disabled-status pills used 11px text at 4:1 (#6e7a88 on #151a20). They communicate status. Ensure meaningful text meets 4.5:1 under WCAG 1.4.3. A status role on the verdict dd in [pilot.html](../../../src/agency/prototype/static/pilot.html#L142) led to a definition-list structure violation. Keep the dd semantics and put the live region inside it (1.3.1). No violations were returned on the sampled Mission Control states under the selected WCAG A/AA rule tags. That result did not detect reversed messages or the nested scrolling problems.

## Route disposition

| Existing entry | Experience problem or risk | Proposed home |
|---|---|---|
| Pilot | Separate unlock, duplicated threads and task handling, dedicated arithmetic workflow | Workspace composer, usage and receipt |
| Dashboard | Status recap and many empty panels before any work | Start or resume, recent work, decisions |
| Threads and floating Butler | Duplicate conversation entry points, visibility and channel warnings dominate | One persistent conversation surface |
| Tasks | Runs, execution, plans and incoming requests use different authority and states | Work list with explicit type, filters and receipt |
| Calendar | A separate destination for dates attached to work | Schedule view retaining selected item |
| Agents | Unbounded roster, lifecycle and availability easily conflated | Searchable people and agents directory |
| IDE | Owner mode points users back to Threads | Convert old link to conversation, keep prototype modes separate |
| Coding | Fixture edits one file and has no release authority | Operator sandbox only when configured |
| Forge | Queue dispatch and new work order compete with review and delivery | Build inspector for the selected request and a queue view |
| Memories | Search, proposal and export workflows compete vertically | Library with selected record and explicit review |
| Skills and Inventories | Separate read-only indexes | Filtered Library views with provenance |
| Evidence | Unavailable source looks like a dead end | Per-task evidence plus independent inspection |
| Lattice | Missing probe obscures actual permission and transport states | Decisions with dedicated signed-ballot workflow |
| Observability | Raw runtime flags and large tables dominate | System diagnostics by exception |
| Settings | Owner credentials, human access, workspaces, connections and diagnostics combined | Session menu, workspace controls, integrations and usage |

These are proposed placements. Keep authorization decisions server-side. A unified screen cannot itself add missing integration, persistence or release authority.

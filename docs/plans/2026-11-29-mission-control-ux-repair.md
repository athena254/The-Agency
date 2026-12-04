# Mission Control UX repair — inclusive implementation plan

**Goal** · Complete every item in `2026-11-29-mission-control-ux.md`, wire every verified-but-unconsumed backend surface, and make Mission Control operable and honest on desktop and mobile.

**Additive contract** · No existing endpoint, client function, component, route, test, visible text, or code is deleted. New controls wrap or extend existing ones. Nothing is cut or deferred. Changes are committed one task at a time with explicit `git add <paths>`; the three untracked plan docs never enter feature commits.

**Branch** · `fix/mission-control-ux` in `C:/Users/PC/The-Agency-mc-ux`, base `69530f0`. For e2e in the worktree set `$env:AGENCY_PYTHON='C:\Users\PC\The-Agency\.venv\Scripts\python.exe'`.

**Legends** · `PYTEST(x)` = `.venv/Scripts/python.exe -m pytest -q x`; `E2E(x)` = `npm --prefix gui run test:e2e -- e2e/x`; `LINT` = `npm --prefix gui run lint`; `BUILD` = `npm --prefix gui run build`.

---

## 0. Hard dependency gates

1. Capability chain: `main 69530f0` → hierarchy `121d7e5` → unified capability `1149527` → feature branch. Verify with `git merge-base --is-ancestor`. If commits are unavailable, implement unified capability plan Tasks 0–4 in this branch with their exact suites; never fork a second binding model and never leave Agents read-only.
2. IDE: all six slices of `2026-11-29-agentic-development-environment.md` in order; record fixture vs live-provider evidence.
3. File-conflict order: `pages.spec.ts` 0.1→3.1→3.5; `operate.spec.ts` 0.2→0.3→1.3→1.4→2.3→2.5→3.1b→3.4→3.5a→3.8; `App.tsx` 0.1→2.2→3.6; `Settings.tsx` 1.3→3.5→3.8; `Tasks.tsx` 1.4→3.8; `Forge.tsx` 2.3→3.1b→3.4; `Agents.tsx` 3.9→3.10; `app.py` 3.10→3.12; `pilot.py` 1.1→3.11.

## 1. Phase 0 — Baseline

- **0.1** `gui/e2e/pages.spec.ts:31` + `gui/src/App.tsx:60`: refresh Memories copy. RED → accurate subtitle → PASS → commit.
- **0.2** `gui/e2e/operate.spec.ts:593`: click the accessible Forge job-title button, not the 12-char ID div.
- **0.3** `gui/e2e/operate.spec.ts:403-445`: pin fixture date `2026-12-02`, UTC zone, explicit Agenda view.
- **Checkpoint** · `PYTEST(tests/test_ui_spec_conversation_runs.py tests/test_ui_spec_planning_calendar.py)`, `LINT`, `BUILD`, full `E2E`. Record real counts; the 39/77 figure is unverified.

## 2. Phase 1 — Trust

- **1.1** `tests/test_ui_spec_conversation_runs.py`, `pilot.py:368-376`, `collaboration.py:974,987,1133-1147`: additive `executor_kind` / `executor_agent_id`, separate from requested target.
- **1.2** `Butler/Transcript.tsx:188`, `Composer.tsx:228`, `e2e/butler.spec.ts`: “Handled by” vs “Requested”; keep “To:”.
- **1.3** `Settings.tsx:389-433`: form + Enter submit, explicit `verifying/rejected/verified` states; no premature green badge.
- **Checkpoint** · conversation-runs pytest, pages/butler e2e, `LINT`.

## 3. Phase 2 — Accessibility and durability

- **1.4 / 2.1** `planning.ts:141,266`, `Tasks.tsx:180-212,257,723-728,1039`, `ui.tsx:186-196`: normalized capability, real executor, no terminal “Stop requested”, ConfirmDialog focuses Cancel and restores focus.
- **2.2** `Sidebar.tsx:176-184`, `App.tsx:170-176`, `ButlerHost.tsx:195-199`: drawer focus entry/trap/return; launcher bottom reserve at 412 px; desktop Butler stays nonmodal.
- **2.3** `Forge.tsx:482-489,541-554,671-684`: title focus on New work order; ArrowLeft/Right on both tablists.
- **2.4** `planning_api.py:85-111`, `calendar_api.py:18-35`, `pilot_launcher.py:758-759`, `test_ui_spec_planning_calendar.py`: bind stores in launcher for restart survival.
- **2.5** `Calendar.tsx:398-404,491-498,553-565`: scoped record picker beside typed ID; plain-language availability, raw reason in details.
- **Checkpoint** · planning/calendar pytest, `BUILD`, both e2e projects, axe on opened overlays.

## 4. Phase 3 — All unwired surfaces

- **3.1** `gui/src/api/forgeEvidence.ts`, `Evidence.tsx:23-32`, backend `forge_records_api.py:666`: `/evidence?evidence=<id>` opens Forge evidence.
- **3.1b** `Forge.tsx:172-175`: move 12-char ID into the existing job-title button; visible text unchanged.
- **3.2** `pilot.ts` near `:232`, `Transcript.tsx:48-56`, backend `pilot.py:509`: run detail dialog; raw `<a>` retained in a disclosure.
- **3.4** `Forge.tsx:519-520`, `forge_api.py:368`: replay-safe retry; refetch status before offering retry.
- **3.5** `gui/src/api/inventories.ts`, `Settings.tsx:64-84`, `test_ui_spec_inventories.py`, `inventories_api.py:18,198,204,210`: blueprints/prompts/workflows.
- **3.5a** `gui/src/api/intake.ts`, `Tasks.tsx:181,193,442`, `agent_intake_api.py:919,940,952`: machine intake submit/cancel beside the wired review path.
- **3.6** `gui/src/routes/Calculator.tsx`, `App.tsx`, `e2e/calculator.spec.ts`, existing `pilot.ts:236 submitCalculatorTask`, `pilot.py:403`: real calculator page.
- **3.7** `conversation.ts:241-252`, Butler/Threads, `channels_api.py:554`: replay-safe channel relay.
- **3.8** `gui/src/api/workspaceSessions.ts`, `Settings.tsx`, `Tasks.tsx`, `workspaces_api.py:798,829,1030,1065`: workspace sessions/resources UI, unconditional.
- **3.9** `Agents.tsx:552,563-564,662,668,708-717`, `stores/butler.ts:136-143`: translate reasons, carry setting labels; raw code in disclosure.
- **3.10** `capability_mutations_api.py`, `app.py`, `Agents.tsx`, factory `service.py:800,891,1113,1164`: owner/CSRF HTTP lifecycle + Agents controls.
- **3.11** `pilot.py`, `collaboration.py`, `Composer.tsx`, `Agents.tsx`, conversation-runs + collaboration e2e: runtime-binding gate; disabled reason while unbound.
- **3.12–3.17** IDE slices: session store/API; native coding agent; OpenCode ACP; Windows PTY; Mission Control workspace + `ide.spec.ts`; exact Forge verification.

## 5. Final release gate

All touched backend suites; `LINT`; `BUILD`; full `E2E` both projects. Acceptance: transcript and task detail agree after reload; unavailable target cannot appear to have replied; verified token only after authenticated response; date/link survives restart; no booked run from a cron artifact; every restored surface has a UI consumer; all six IDE slices land with fixture-vs-live evidence recorded.

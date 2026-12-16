# Instructions

- Following Playwright test failed.
- Explain why, be concise, respect Playwright best practices.
- Provide a snippet of code with the fix, if possible.

# Test info

- Name: pages.spec.ts >> Lattice shows real ballot governance; Forge is an owner workspace
- Location: e2e\pages.spec.ts:37:1

# Error details

```
Error: expect(locator).toBeVisible() failed

Locator: getByRole('region', { name: 'Forge jobs' })
Expected: visible
Error: strict mode violation: getByRole('region', { name: 'Forge jobs' }) resolved to 2 elements:
    1) <section aria-label="Forge jobs" data-testid="forge-queue" class="mc-panel overflow-hidden">…</section> aka getByTestId('forge-queue')
    2) <div tabindex="0" role="region" class="mc-table-wrap" aria-label="Forge jobs table">…</div> aka getByRole('region', { name: 'Forge jobs table' })

Call log:
  - Expect "toBeVisible" getByRole('region', { name: 'Forge jobs' }) with timeout 5000ms
  - waiting for getByRole('region', { name: 'Forge jobs' })

```

# Page snapshot

```yaml
- generic [ref=f1e3]:
  - link "Skip to content" [ref=f1e4] [cursor=pointer]:
    - /url: "#main-content"
  - button "Butler" [ref=f1e6] [cursor=pointer]
  - generic [ref=f1e9]:
    - banner [ref=f1e10]:
      - button "Open navigation" [ref=f1e11] [cursor=pointer]
      - generic [ref=f1e13]:
        - heading "Forge" [level=1] [ref=f1e14]
        - generic [ref=f1e15]: Governed coding agent
      - generic "Owner token · verified" [ref=f1e18]: verified
    - main [active] [ref=f1e19]:
      - generic [ref=f1e20]:
        - generic [ref=f1e21]:
          - heading "Forge" [level=2] [ref=f1e22]
          - paragraph [ref=f1e23]: Forge turns scoped work orders into tested code candidates for review.
        - generic [ref=f1e24]:
          - button "New work order" [ref=f1e25] [cursor=pointer]
          - button "Dispatch next" [disabled] [ref=f1e26]
          - generic [ref=f1e27]: The queue has no eligible queued jobs.
        - list "Forge flow" [ref=f1e28]:
          - listitem [ref=f1e29]: Work order
          - listitem [ref=f1e30]:
            - generic [aria-hidden] [ref=f1e31]: →
            - text: Blacksmith queue
          - listitem [ref=f1e32]:
            - generic [aria-hidden] [ref=f1e33]: →
            - text: Build
          - listitem [ref=f1e34]:
            - generic [aria-hidden] [ref=f1e35]: →
            - text: Verify
          - listitem [ref=f1e36]:
            - generic [aria-hidden] [ref=f1e37]: →
            - text: Human review
          - listitem [ref=f1e38]:
            - generic [aria-hidden] [ref=f1e39]: →
            - text: Ship
        - status [ref=f1e40]:
          - generic [ref=f1e41]:
            - generic [ref=f1e42]: "Dispatch receipt · Claimed job: 8fa62726-3863-49e9-81d8-feb14c57b59d"
            - generic [ref=f1e43]: "result: ok · state: DISPATCHED"
        - region "Forge jobs" [ref=f1e44]:
          - generic [ref=f1e45]:
            - group "Forge job groups" [ref=f1e46]:
              - button "Queue" [pressed] [ref=f1e47] [cursor=pointer]
              - button "Needs review" [ref=f1e48] [cursor=pointer]
              - button "Needs attention" [ref=f1e49] [cursor=pointer]
              - button "History" [ref=f1e50] [cursor=pointer]
            - generic [ref=f1e51]:
              - generic [ref=f1e52]: Inspect job by ID
              - textbox "Inspect job by ID" [ref=f1e53]:
                - /placeholder: Inspect job ID
              - button "Inspect" [ref=f1e54] [cursor=pointer]
          - region "Forge jobs table" [ref=f1e58]:
            - table "Forge jobs in Queue" [ref=f1e59]:
              - caption [ref=f1e60]: Forge jobs in Queue
              - rowgroup [ref=f1e61]:
                - row [ref=f1e62]:
                  - columnheader "Job" [ref=f1e63]
                  - columnheader "Current stage" [ref=f1e64]
                  - columnheader "Worker" [ref=f1e65]
                  - columnheader "Updated" [ref=f1e66]
                  - columnheader "State" [ref=f1e67]
              - rowgroup [ref=f1e68]:
                - row [ref=f1e69]:
                  - cell "E2E repo map seed mxqmpk1z-0s7halr2 8fa62726-386" [ref=f1e70]:
                    - button "E2E repo map seed mxqmpk1z-0s7halr2" [ref=f1e71] [cursor=pointer]
                    - generic [ref=f1e72]: 8fa62726-386
                  - cell "Stage unavailable" [ref=f1e73]
                  - cell "striker" [ref=f1e74]
                  - cell "2026-12-17 00:14" [ref=f1e75]
                  - cell "In progress" [ref=f1e76]
                - row [ref=f1e78]:
                  - cell "E2E forge mxqmlyq1-w8sk93vj 90f01b66-e18" [ref=f1e79]:
                    - button "E2E forge mxqmlyq1-w8sk93vj" [ref=f1e80] [cursor=pointer]
                    - generic [ref=f1e81]: 90f01b66-e18
                  - cell "Stage unavailable" [ref=f1e82]
                  - cell "striker" [ref=f1e83]
                  - cell "2026-12-17 00:12" [ref=f1e84]
                  - cell "In progress" [ref=f1e85]
        - region "New work order" [ref=f1e87]:
          - generic [ref=f1e88]:
            - generic [ref=f1e89]:
              - heading "New work order" [level=3] [ref=f1e90]
              - paragraph [ref=f1e91]: Clear goal and acceptance criteria. Code scope is either derived by the server or authorized with the server-derived owner contract above; this intake cannot supply arbitrary repository or command text, and submitting never ships or approves a job.
            - button "Refresh Forge status" [ref=f1e92] [cursor=pointer]
          - generic [ref=f1e98]:
            - generic [ref=f1e99]:
              - generic [ref=f1e100]: Request ID
              - textbox "Request ID" [ref=f1e101]: 30cd25dc-1dfb-429b-85e4-3deea487af53
            - generic [ref=f1e102]:
              - generic [ref=f1e103]: Title
              - textbox "Title" [ref=f1e104]
            - generic [ref=f1e105]:
              - generic [ref=f1e106]: Task
              - textbox "Task" [ref=f1e107]:
                - /placeholder: Describe the bounded change
            - generic [ref=f1e108]:
              - generic [ref=f1e109]: Acceptance criteria (one per line)
              - textbox "Acceptance criteria (one per line)" [ref=f1e110]
            - generic [ref=f1e111]:
              - generic [ref=f1e112]: Test paths (one per line)
              - textbox "Test paths (one per line)" [ref=f1e113]:
                - /placeholder: tests/test_example.py
            - generic [ref=f1e114]:
              - generic [ref=f1e115]: Scope
              - combobox "Scope" [ref=f1e116]:
                - option "Derive from task" [selected]
                - option "docs"
                - option "code"
            - generic [ref=f1e117]:
              - generic [ref=f1e118]: Language (optional)
              - textbox "Language (optional)" [ref=f1e119]:
                - /placeholder: python
            - generic [ref=f1e121]:
              - checkbox "Authorize code scope — sends the authorize_code flag only. The approving owner is derived by the server from your authenticated owner token; this never ships, merges or approves a job. Requires acceptance criteria and test paths, and cannot be combined with a docs scope." [ref=f1e122]
              - generic [ref=f1e123]: Authorize code scope — sends the authorize_code flag only. The approving owner is derived by the server from your authenticated owner token; this never ships, merges or approves a job. Requires acceptance criteria and test paths, and cannot be combined with a docs scope.
            - button "Submit work order" [disabled] [ref=f1e125]
          - group [ref=f1e126]:
            - generic "Metrics and API diagnostics" [ref=f1e127] [cursor=pointer]
```

# Test source

```ts
  1   | /*
  2   |   Page-level honesty: unlocked read-only surfaces vs. deliberately locked
  3   |   platform surfaces, and the agents directory.
  4   | */
  5   | 
  6   | import { expect, test, type Page } from '@playwright/test'
  7   | import { expectTokenAccepted, gotoMC } from './helpers.js'
  8   | 
  9   | const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
  10  | 
  11  | async function gotoForgeWithOwnerToken(page: Page): Promise<void> {
  12  |   await gotoMC(page, '/settings')
  13  |   await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  14  |   await page.getByRole('button', { name: 'Save', exact: true }).click()
  15  |   // A fresh unlock may return to the remembered route instead of painting
  16  |   // the confirmation; both outcomes prove the token was accepted.
  17  |   await expectTokenAccepted(page)
  18  |   const openNav = page.getByRole('button', { name: 'Open navigation' })
  19  |   if (await openNav.isVisible()) await openNav.click()
  20  |   await page.getByRole('link', { name: 'Forge' }).click()
  21  |   await expect(page).toHaveURL(/\/forge$/)
  22  | }
  23  | 
  24  | test('read-only registry surfaces declare their gates', async ({ page }) => {
  25  |   await gotoMC(page, '/skills')
  26  |   await expect(page.locator('#main-content').getByRole('heading', { name: 'Skills' })).toBeVisible()
  27  |   await expect(page.getByText(/Read-only registry view/)).toBeVisible()
  28  | 
  29  |   await gotoMC(page, '/evidence')
  30  |   await expect(page.getByText(/Risk scoring is the legacy heuristic engine/)).toBeVisible()
  31  | 
  32  |   await gotoMC(page, '/memories')
  33  |   await expect(page.locator('#main-content').getByRole('heading', { name: 'Memory' })).toBeVisible()
  34  |   await expect(page.getByText('Owner token required', { exact: true })).toBeVisible()
  35  | })
  36  | 
  37  | test('Lattice shows real ballot governance; Forge is an owner workspace', async ({ page }) => {
  38  |   await gotoMC(page, '/lattice')
  39  |   // Slice D replaced the locked panel with grant-gated ballot governance; the
  40  |   // honesty contract is now "real ballots only, never signs, no key material".
  41  |   await expect(
  42  |     page.getByText('Governance: open proposals, affected parties, evidence, and real human ballots.'),
  43  |   ).toBeVisible()
  44  |   await expect(page.getByText('Real ballots only.')).toBeVisible()
  45  |   await expect(page.getByText(/explicit human attestation \(decision D-06\)/)).toBeVisible()
  46  | 
  47  |   await gotoForgeWithOwnerToken(page)
  48  |   await expect(
  49  |     page.locator('#main-content').getByRole('heading', { name: 'Forge', exact: true }),
  50  |   ).toBeVisible()
  51  |   await expect(
  52  |     page.getByText('Forge turns scoped work orders into tested code candidates for review.'),
  53  |   ).toBeVisible()
  54  |   await expect(page.getByRole('list', { name: 'Forge flow' })).toContainText(/Human review/)
  55  |   await expect(page.getByRole('button', { name: 'New work order' })).toBeVisible()
  56  | 
  57  |   const jobs = page.getByRole('region', { name: 'Forge jobs' })
> 58  |   await expect(jobs).toBeVisible()
      |                      ^ Error: expect(locator).toBeVisible() failed
  59  |   await expect(jobs.getByRole('group', { name: 'Forge job groups' })).toContainText(/Queue/)
  60  | 
  61  |   const dispatchButton = page.getByRole('button', { name: 'Dispatch next' })
  62  |   await expect(dispatchButton).toBeVisible()
  63  |   if (await dispatchButton.isDisabled()) {
  64  |     await expect(
  65  |       page.getByText(/Dispatch: .+unavailable|no eligible queued jobs|already running/i).first(),
  66  |     ).toBeVisible()
  67  |   }
  68  |   if (await page.getByText('Dispatch receipt').count()) {
  69  |     await expect(page.getByText('Dispatch receipt').first()).toContainText(/Claimed job:/)
  70  |   }
  71  | 
  72  |   const intake = page.getByRole('region', { name: 'New work order' })
  73  |   await expect(intake).toBeVisible()
  74  |   await expect(intake.getByText(/Code scope is either derived by the server or authorized/)).toBeVisible()
  75  |   await expect(intake.getByText(/this intake cannot supply\s+arbitrary repository or command text/)).toBeVisible()
  76  |   await expect(intake.getByLabel('Request ID')).toHaveValue(/^[0-9a-f-]{36}$/)
  77  |   const submitButton = intake.getByRole('button', { name: 'Submit work order' })
  78  |   await expect(submitButton).toBeDisabled()
  79  |   await intake.getByLabel('Title', { exact: true }).fill('E2E bounded job')
  80  |   await intake.getByLabel('Task', { exact: true }).fill('Inspect the bounded fixture.')
  81  |   await expect(submitButton).toBeEnabled()
  82  |   await intake.getByLabel(/^Acceptance criteria \(one per line\)/).fill('one\ntwo')
  83  |   await expect(page.getByText('Native coding actions wait for P2/P3')).toHaveCount(0)
  84  |   await expect(page.getByRole('button', { name: /ship|merge|release|cancel/i })).toHaveCount(0)
  85  | })
  86  | 
  87  | test('agents directory renders the roster table', async ({ page }) => {
  88  |   await gotoMC(page, '/agents')
  89  |   await expect(page.getByRole('heading', { name: 'Registered agents' })).toBeVisible()
  90  |   await expect(page.getByText(/owner-scoped|Loading agents|No agents registered/).first()).toBeVisible()
  91  | })
  92  | 
  93  | test('settings shows the runtime section with real health rows', async ({ page }) => {
  94  |   await gotoMC(page, '/settings')
  95  |   // The runtime rows are owner-gated; unlock first so they report real
  96  |   // server state instead of the "token required" lock marker.
  97  |   await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  98  |   await page.getByRole('button', { name: 'Save', exact: true }).click()
  99  |   await expectTokenAccepted(page)
  100 |   const runtime = page
  101 |     .locator('section')
  102 |     .filter({ has: page.getByRole('heading', { name: 'Runtime', exact: true }) })
  103 |   await expect(runtime).toBeVisible()
  104 |   await expect(runtime.locator('dt')).toContainText([
  105 |     'Status',
  106 |     'Version',
  107 |     'Provider ready',
  108 |     'Pilot configured',
  109 |   ])
  110 |   // Every value is either a real server report or an explicit unavailable
  111 |   // marker — never an invented version or a displayed secret.
  112 |   await expect
  113 |     .poll(async () => (await runtime.locator('dd').allInnerTexts())[0])
  114 |     .not.toBe('token required')
  115 |   const values = await runtime.locator('dd').allInnerTexts()
  116 |   expect(values).toHaveLength(4)
  117 |   expect(values[0]).toMatch(/^(starting|ok|degraded|unavailable|—)$/)
  118 |   expect(values[1]).toMatch(/^(not reported|[0-9]+\.[0-9]+\.[0-9]+.*)$/)
  119 |   expect(values[2]).toMatch(/^(true|false|—)$/)
  120 |   expect(values[3]).toMatch(/^(true|false|—)$/)
  121 |   await expect(page.getByLabel('Owner pilot bearer token')).toBeVisible()
  122 | })
  123 | 
```
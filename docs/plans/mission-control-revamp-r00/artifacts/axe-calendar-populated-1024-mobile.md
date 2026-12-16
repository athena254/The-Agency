# Instructions

- Following Playwright test failed.
- Explain why, be concise, respect Playwright best practices.
- Provide a snippet of code with the fix, if possible.

# Test info

- Name: operate.spec.ts >> axe: shell and key pages at 1024x768
- Location: e2e\operate.spec.ts:902:3

# Error details

```
Error: /calendar: axe

expect(received).toEqual(expected) // deep equality

- Expected  - 1
+ Received  + 3

- Array []
+ Array [
+   "/calendar: label-content-name-mismatch",
+ ]
```

# Page snapshot

```yaml
- generic [ref=f13e3]:
  - link "Skip to content" [ref=f13e4] [cursor=pointer]:
    - /url: "#main-content"
  - complementary [ref=f13e5]:
    - generic [ref=f13e10]:
      - generic [ref=f13e11]: Mission Control
      - generic [ref=f13e12]: Agency Console
    - navigation "Primary" [ref=f13e13]:
      - generic [ref=f13e14]:
        - generic [ref=f13e15]: Work
        - list [ref=f13e16]:
          - listitem [ref=f13e17]:
            - link "Dashboard" [ref=f13e18] [cursor=pointer]:
              - /url: /mission-control
          - listitem [ref=f13e23]:
            - link "Threads" [ref=f13e24] [cursor=pointer]:
              - /url: /mission-control/threads
          - listitem [ref=f13e28]:
            - link "Agents" [ref=f13e29] [cursor=pointer]:
              - /url: /mission-control/agents
          - listitem [ref=f13e34]:
            - link "Tasks" [ref=f13e35] [cursor=pointer]:
              - /url: /mission-control/tasks
          - listitem [ref=f13e39]:
            - link "Calendar" [ref=f13e40] [cursor=pointer]:
              - /url: /mission-control/calendar
      - generic [ref=f13e44]:
        - generic [ref=f13e45]: Build
        - list [ref=f13e46]:
          - listitem [ref=f13e47]:
            - link "Forge" [ref=f13e48] [cursor=pointer]:
              - /url: /mission-control/forge
          - listitem [ref=f13e52]:
            - link "Coding" [ref=f13e53] [cursor=pointer]:
              - /url: /mission-control/coding
          - listitem [ref=f13e58]:
            - link "IDE" [ref=f13e59] [cursor=pointer]:
              - /url: /mission-control/ide
      - generic [ref=f13e64]:
        - generic [ref=f13e65]: System
        - list [ref=f13e66]:
          - listitem [ref=f13e67]:
            - link "Skills" [ref=f13e68] [cursor=pointer]:
              - /url: /mission-control/skills
          - listitem [ref=f13e73]:
            - link "Inventories" [ref=f13e74] [cursor=pointer]:
              - /url: /mission-control/inventories
          - listitem [ref=f13e80]:
            - link "Memories" [ref=f13e81] [cursor=pointer]:
              - /url: /mission-control/memories
          - listitem [ref=f13e91]:
            - link "Evidence" [ref=f13e92] [cursor=pointer]:
              - /url: /mission-control/evidence
          - listitem [ref=f13e97]:
            - link "Lattice" [ref=f13e98] [cursor=pointer]:
              - /url: /mission-control/lattice
          - listitem [ref=f13e104]:
            - link "Observability" [ref=f13e105] [cursor=pointer]:
              - /url: /mission-control/observability
          - listitem [ref=f13e109]:
            - link "Settings" [ref=f13e110] [cursor=pointer]:
              - /url: /mission-control/settings
    - generic [ref=f13e115]:
      - generic [ref=f13e116]: Runtime
      - generic [ref=f13e117]:
        - generic [ref=f13e119]: Runtime healthy
        - text: Local prototype
      - generic [ref=f13e120]: v0.3.7 · 3 agents
  - button "Butler" [ref=f13e122] [cursor=pointer]
  - generic [ref=f13e125]:
    - banner [ref=f13e126]:
      - generic [ref=f13e127]:
        - heading "Calendar" [level=1] [ref=f13e128]
        - generic [ref=f13e129]: Deadlines and planned work
      - generic [ref=f13e130]: Owner token · verified
    - main [active] [ref=f13e133]:
      - generic [ref=f13e134]:
        - generic [ref=f13e135]:
          - heading "Calendar" [level=2] [ref=f13e136]
          - paragraph [ref=f13e137]: Due dates, owner-created planned events, and confirmed scheduled occurrences — all from authoritative server records.
        - generic [ref=f13e138]:
          - generic [ref=f13e139]:
            - button "Today" [ref=f13e140] [cursor=pointer]
            - button "Previous month" [ref=f13e141] [cursor=pointer]
            - button "Next month" [ref=f13e144] [cursor=pointer]
            - heading "December 2026" [level=3] [ref=f13e147]
            - group "Calendar layout" [ref=f13e148]:
              - button "Month" [pressed] [ref=f13e149] [cursor=pointer]
              - button "Agenda" [ref=f13e150] [cursor=pointer]
            - button "Refresh calendar" [ref=f13e151] [cursor=pointer]
            - button "New event" [ref=f13e157] [cursor=pointer]
          - generic [ref=f13e159]:
            - generic [ref=f13e160]: Display time zone
            - combobox "Display time zone" [ref=f13e161]:
              - option "Browser · Africa/Nairobi" [selected]
              - option "UTC"
              - option "America/New_York"
              - option "Europe/London"
              - option "Asia/Dhaka"
            - textbox "Custom IANA time zone" [ref=f13e162]:
              - /placeholder: IANA zone
            - generic [ref=f13e163]: Showing 2026-12-01 → 2027-01-01 · Africa/Nairobi
        - status [ref=f13e164]:
          - generic [ref=f13e165]: Run scheduling unavailable — no_durable_confirmed_occurrence_source
          - link "Open Settings" [ref=f13e166] [cursor=pointer]:
            - /url: /mission-control/settings
        - paragraph [ref=f13e167]: All-day dates do not shift when the display zone changes. Timed events are stored as UTC instants with the entered zone and an exclusive end. Calendar entries never notify or execute work by themselves.
        - region "Month of December 2026" [ref=f13e168]:
          - grid "Calendar month December 2026" [ref=f13e169]:
            - row [ref=f13e170]:
              - columnheader "Mon" [ref=f13e171]
              - columnheader "Tue" [ref=f13e172]
              - columnheader "Wed" [ref=f13e173]
              - columnheader "Thu" [ref=f13e174]
              - columnheader "Fri" [ref=f13e175]
              - columnheader "Sat" [ref=f13e176]
              - columnheader "Sun" [ref=f13e177]
            - row [ref=f13e178]:
              - gridcell [ref=f13e179]
              - gridcell [ref=f13e180]:
                - button "1, December 2026, 0 entries" [ref=f13e181]:
                  - generic [ref=f13e182]: "1"
              - gridcell [ref=f13e183]:
                - button "2, December 2026, 0 entries" [ref=f13e184]:
                  - generic [ref=f13e185]: "2"
              - gridcell [ref=f13e186]:
                - button "3, December 2026, 0 entries" [ref=f13e187]:
                  - generic [ref=f13e188]: "3"
              - gridcell [ref=f13e189]:
                - button "4, December 2026, 0 entries" [ref=f13e190]:
                  - generic [ref=f13e191]: "4"
              - gridcell [ref=f13e192]:
                - button "5, December 2026, 0 entries" [ref=f13e193]:
                  - generic [ref=f13e194]: "5"
              - gridcell [ref=f13e195]:
                - button "6, December 2026, 0 entries" [ref=f13e196]:
                  - generic [ref=f13e197]: "6"
            - row [ref=f13e198]:
              - gridcell [ref=f13e199]:
                - button "7, December 2026, 0 entries" [ref=f13e200]:
                  - generic [ref=f13e201]: "7"
              - gridcell [ref=f13e202]:
                - button "8, December 2026, 0 entries" [ref=f13e203]:
                  - generic [ref=f13e204]: "8"
              - gridcell [ref=f13e205]:
                - button "9, December 2026, 0 entries" [ref=f13e206]:
                  - generic [ref=f13e207]: "9"
              - gridcell [ref=f13e208]:
                - button "10, December 2026, 0 entries" [ref=f13e209]:
                  - generic [ref=f13e210]: "10"
              - gridcell [ref=f13e211]:
                - button "11, December 2026, 0 entries" [ref=f13e212]:
                  - generic [ref=f13e213]: "11"
              - gridcell [ref=f13e214]:
                - button "12, December 2026, 0 entries" [ref=f13e215]:
                  - generic [ref=f13e216]: "12"
              - gridcell [ref=f13e217]:
                - button "13, December 2026, 0 entries" [ref=f13e218]:
                  - generic [ref=f13e219]: "13"
            - row [ref=f13e220]:
              - gridcell [ref=f13e221]:
                - button "14, December 2026, 0 entries" [ref=f13e222]:
                  - generic [ref=f13e223]: "14"
              - gridcell [ref=f13e224]:
                - button "15, December 2026, 0 entries" [ref=f13e225]:
                  - generic [ref=f13e226]: "15"
              - gridcell [ref=f13e227]:
                - button "16, December 2026, 2 entries" [ref=f13e228]:
                  - generic [ref=f13e229]: "16"
                  - generic [ref=f13e230]: E2E plan mxqmkqic-1kg95zfm
                  - generic [ref=f13e231]: E2E deadline mxqmlk97-v7ne8hod
              - gridcell [ref=f13e232]:
                - button "17, December 2026, 0 entries" [ref=f13e233]:
                  - generic [ref=f13e234]: "17"
              - gridcell [ref=f13e235]:
                - button "18, December 2026, 0 entries" [ref=f13e236]:
                  - generic [ref=f13e237]: "18"
              - gridcell [ref=f13e238]:
                - button "19, December 2026, 0 entries" [ref=f13e239]:
                  - generic [ref=f13e240]: "19"
              - gridcell [ref=f13e241]:
                - button "20, December 2026, 0 entries" [ref=f13e242]:
                  - generic [ref=f13e243]: "20"
            - row [ref=f13e244]:
              - gridcell [ref=f13e245]:
                - button "21, December 2026, 0 entries" [ref=f13e246]:
                  - generic [ref=f13e247]: "21"
              - gridcell [ref=f13e248]:
                - button "22, December 2026, 0 entries" [ref=f13e249]:
                  - generic [ref=f13e250]: "22"
              - gridcell [ref=f13e251]:
                - button "23, December 2026, 0 entries" [ref=f13e252]:
                  - generic [ref=f13e253]: "23"
              - gridcell [ref=f13e254]:
                - button "24, December 2026, 0 entries" [ref=f13e255]:
                  - generic [ref=f13e256]: "24"
              - gridcell [ref=f13e257]:
                - button "25, December 2026, 0 entries" [ref=f13e258]:
                  - generic [ref=f13e259]: "25"
              - gridcell [ref=f13e260]:
                - button "26, December 2026, 0 entries" [ref=f13e261]:
                  - generic [ref=f13e262]: "26"
              - gridcell [ref=f13e263]:
                - button "27, December 2026, 0 entries" [ref=f13e264]:
                  - generic [ref=f13e265]: "27"
            - row [ref=f13e266]:
              - gridcell [ref=f13e267]:
                - button "28, December 2026, 0 entries" [ref=f13e268]:
                  - generic [ref=f13e269]: "28"
              - gridcell [ref=f13e270]:
                - button "29, December 2026, 0 entries" [ref=f13e271]:
                  - generic [ref=f13e272]: "29"
              - gridcell [ref=f13e273]:
                - button "30, December 2026, 0 entries" [ref=f13e274]:
                  - generic [ref=f13e275]: "30"
              - gridcell [ref=f13e276]:
                - button "31, December 2026, 0 entries" [ref=f13e277]:
                  - generic [ref=f13e278]: "31"
              - gridcell [ref=f13e279]
              - gridcell [ref=f13e280]
              - gridcell [ref=f13e281]
          - generic [ref=f13e282]:
            - heading "Agenda for 2026-12-17" [level=4] [ref=f13e283]
            - paragraph [ref=f13e284]: No entries for this date.
        - paragraph [ref=f13e285]: Updated 2026-12-17 00:13 · Africa/Nairobi
```

# Test source

```ts
  820  | 
  821  | test('Lattice keeps governance authority distinct from the owner bearer', async ({ page }) => {
  822  |   await signIn(page, 'Lattice', /\/lattice/)
  823  |   await expect(page.getByText(/real ballots only|explicit human attestation/i).first()).toBeVisible()
  824  |   await expect(page.getByText(OWNER_TOKEN)).toHaveCount(0)
  825  | 
  826  |   // The authorized proposals read is the probe: there is no /v1/health gate,
  827  |   // so the grant form stays available even when this origin has no main API.
  828  |   // The read then reports the real state instead of hiding behind a health check.
  829  |   await expect(page.getByText('Owner read grant')).toBeVisible()
  830  |   await expect(page.getByText(/signed, task-scoped grant/i)).toBeVisible()
  831  |   const grant = page.getByLabel(/Signed X-Agency-Grant header value/i)
  832  |   await expect(grant).toBeVisible()
  833  |   await grant.fill('not-a-signed-grant-e2e')
  834  |   await page.getByRole('button', { name: 'Use grant' }).click()
  835  |   // With no upstream governance service in the e2e fixture the honest outcome
  836  |   // is a transport state; a refused grant or an upstream error is equally an
  837  |   // explicit fact. Never a fabricated vote.
  838  |   await expect(
  839  |     page.getByText(/Governance proxy unavailable|Grant refused|Governance service error/i),
  840  |   ).toBeVisible()
  841  |   await expect(page.getByRole('button', { name: /submit.*ballot/i })).toHaveCount(0)
  842  |   await expect(page.locator('#main-content')).not.toContainText(OWNER_TOKEN)
  843  | })
  844  | 
  845  | test('Inventories page renders each registry kind honestly from the API', async ({ page }) => {
  846  |   await signIn(page, 'Inventories', /\/inventories/)
  847  |   await expect(page.getByRole('heading', { name: 'Inventories', level: 2 })).toBeVisible()
  848  |   for (const [tab, kind] of [
  849  |     ['Blueprints', 'blueprints'],
  850  |     ['Prompts', 'prompts'],
  851  |     ['Workflows', 'workflows'],
  852  |   ] as const) {
  853  |     await page.getByRole('tab', { name: tab }).click()
  854  |     const response = await page.request.get(`/api/pilot/inventories/${kind}`, {
  855  |       headers: authHeaders(),
  856  |     })
  857  |     expect(response.ok(), `${kind} inventory must be served: ${response.status()}`).toBeTruthy()
  858  |     const body = (await response.json()) as {
  859  |       available: boolean
  860  |       reason: string | null
  861  |       rows: { id: string; version: string; state: string; provenance: string }[]
  862  |     }
  863  |     if (!body.available) {
  864  |       await expect(page.getByText(new RegExp(`${tab} inventory unavailable`))).toContainText(
  865  |         body.reason ?? 'not collected',
  866  |       )
  867  |     } else if (body.rows.length > 0) {
  868  |       await expect(page.getByRole('cell', { name: body.rows[0].id })).toBeVisible()
  869  |       await expect(page.getByRole('cell', { name: body.rows[0].version })).toBeVisible()
  870  |     } else {
  871  |       await expect(page.getByText(new RegExp(`No ${tab.toLowerCase()} registered`))).toBeVisible()
  872  |     }
  873  |   }
  874  | })
  875  | 
  876  | test('Settings capability table shows honest states and never displays the bearer', async ({ page }) => {
  877  |   await signIn(page, 'Settings', /\/settings/)
  878  |   const table = page.locator(T.capabilitiesTable)
  879  |   await expect(table).toBeVisible()
  880  |   const rows = table.locator('tr, [role="row"]').filter({ hasText: /\S/ })
  881  |   expect(await rows.count()).toBeGreaterThan(0)
  882  |   for (let index = 0; index < (await rows.count()); index += 1) {
  883  |     await expect(rows.nth(index)).toContainText(
  884  |       /available|read only|requires authority|cli only|unavailable/i,
  885  |     )
  886  |   }
  887  |   const text = await table.innerText()
  888  |   expect(text).not.toContain(OWNER_TOKEN)
  889  |   expect(text).not.toMatch(/bearer\s+[a-z0-9_-]{8,}/i)
  890  | })
  891  | 
  892  | const VIEWPORTS = [
  893  |   { width: 1440, height: 900 },
  894  |   { width: 1024, height: 768 },
  895  |   { width: 390, height: 844 },
  896  |   { width: 320, height: 720 },
  897  | ]
  898  | 
  899  | const A11Y_ROUTES = ['/', '/agents', '/tasks', '/forge', '/settings', '/threads', '/calendar']
  900  | 
  901  | for (const viewport of VIEWPORTS) {
  902  |   test(`axe: shell and key pages at ${viewport.width}x${viewport.height}`, async ({ page }) => {
  903  |     test.setTimeout(120_000)
  904  |     await page.setViewportSize(viewport)
  905  |     await gotoMC(page, '/settings')
  906  |     await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  907  |     await page.getByRole('button', { name: 'Save', exact: true }).click()
  908  |     await expect(page.getByText('Token set for this session')).toBeVisible()
  909  |     await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)
  910  | 
  911  |     for (const route of A11Y_ROUTES) {
  912  |       await gotoMC(page, route)
  913  |       if (route !== '/settings') await reSignInAfterReload(page, new URL(page.url()))
  914  |       const results = await new AxeBuilder({ page })
  915  |         .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
  916  |         .analyze()
  917  |       const serious = results.violations.filter(
  918  |         (violation) => violation.impact === 'critical' || violation.impact === 'serious',
  919  |       )
> 920  |       expect(serious.map((violation) => `${route}: ${violation.id}`), `${route}: axe`).toEqual([])
       |                                                                                        ^ Error: /calendar: axe
  921  |     }
  922  |   })
  923  | }
  924  | 
  925  | test('keyboard-only navigation keeps focus visible and Escape restores the trigger', async ({ page }) => {
  926  |   await page.setViewportSize({ width: 1440, height: 900 })
  927  |   await gotoMC(page)
  928  |   await page.keyboard.press('Tab')
  929  |   await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused()
  930  | 
  931  |   const trigger = page.getByRole('button', { name: 'Open navigation' })
  932  |   if (await trigger.isVisible()) {
  933  |     await trigger.focus()
  934  |     await page.keyboard.press('Enter')
  935  |     const close = page.getByRole('button', { name: /close navigation/i }).first()
  936  |     if (await close.count()) {
  937  |       await close.focus()
  938  |       await page.keyboard.press('Escape')
  939  |       await expect(trigger).toBeFocused()
  940  |     }
  941  |   }
  942  | 
  943  |   await page.locator(T.launcher).focus()
  944  |   const box = await page.locator(T.launcher).boundingBox()
  945  |   expect(box).not.toBeNull()
  946  |   expect(box!.width).toBeGreaterThanOrEqual(44)
  947  |   expect(box!.height).toBeGreaterThanOrEqual(44)
  948  | })
  949  | 
  950  | test('reduced motion removes Butler animation and 200% zoom keeps the shell usable', async ({ page }) => {
  951  |   // Open a real conversation first: the composer only renders for a selected
  952  |   // thread, and this journey checks its animation and zoom behaviour.
  953  |   const title = `E2E motion ${uniqueId()}`
  954  |   const created = await page.request.post('/api/pilot/threads', {
  955  |     headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
  956  |     data: { request_id: `e2e-motion-${uniqueId()}`, title },
  957  |   })
  958  |   expect(created.ok()).toBeTruthy()
  959  |   await page.emulateMedia({ reducedMotion: 'reduce' })
  960  |   // Select the thread in the non-modal desktop window; at compact widths the
  961  |   // sheet's overlay sits above its own controls (tracked as a product defect).
  962  |   await page.setViewportSize({ width: 1440, height: 900 })
  963  |   await signIn(page, 'Dashboard', /\/mission-control\/?$/)
  964  |   await page.locator(T.launcher).click()
  965  |   const window = page.locator('[data-testid="butler-window"]')
  966  |   await window.locator('[data-testid="butler-directory"]').getByText(title, { exact: true }).first().click()
  967  |   await expect(window.locator('[data-testid="butler-header"]')).toContainText(title)
  968  |   const durations = await window.evaluate((element) => {
  969  |     const view = (
  970  |       element as unknown as {
  971  |         ownerDocument?: {
  972  |           defaultView?: {
  973  |             getComputedStyle: (node: unknown) => { animationDuration: string; transitionDuration: string }
  974  |           }
  975  |         }
  976  |       }
  977  |     ).ownerDocument?.defaultView
  978  |     return view
  979  |       ? (() => {
  980  |           const style = view.getComputedStyle(element)
  981  |           return [style.animationDuration, style.transitionDuration]
  982  |         })()
  983  |       : undefined
  984  |   })
  985  |   expect(durations, 'computed animation styles must be readable').toBeDefined()
  986  |   // The reduced-motion stylesheet uses 0.01ms rather than 0s so that
  987  |   // animation/transition end events still fire; both mean "no visible motion".
  988  |   const seconds = (value: string) => {
  989  |     const text = value.trim()
  990  |     if (!text) return 0
  991  |     const amount = Number.parseFloat(text)
  992  |     if (!Number.isFinite(amount)) return Number.NaN
  993  |     return amount * (text.endsWith('ms') ? 0.001 : 1)
  994  |   }
  995  |   for (const duration of durations!) {
  996  |     expect(seconds(duration), `${duration} must be effectively zero`).toBeLessThanOrEqual(0.01)
  997  |   }
  998  | 
  999  |   await page.setViewportSize({ width: 720, height: 450 })
  1000 |   const overflow = await page.evaluate(() => {
  1001 |     const scope = globalThis as unknown as {
  1002 |       document: { documentElement: { scrollWidth: number }; defaultView: { innerWidth: number } }
  1003 |     }
  1004 |     return scope.document.documentElement.scrollWidth - scope.document.defaultView.innerWidth
  1005 |   })
  1006 |   expect(overflow).toBeLessThanOrEqual(2)
  1007 |   await expect(page.locator(T.launcher)).toBeVisible()
  1008 |   await expect(page.locator(T.composer)).toBeVisible()
  1009 | })
  1010 | 
  1011 | test('touch targets are at least 44px and status is carried by text, not colour alone', async ({ page }) => {
  1012 |   await page.setViewportSize({ width: 390, height: 844 })
  1013 |   await signIn(page, 'Agents', /\/agents/)
  1014 |   const targets = [T.launcher]
  1015 |   for (const selector of targets) {
  1016 |     const box = await page.locator(selector).boundingBox()
  1017 |     expect(box, `${selector}: touch target`).not.toBeNull()
  1018 |     expect(box!.width).toBeGreaterThanOrEqual(44)
  1019 |     expect(box!.height).toBeGreaterThanOrEqual(44)
  1020 |   }
```
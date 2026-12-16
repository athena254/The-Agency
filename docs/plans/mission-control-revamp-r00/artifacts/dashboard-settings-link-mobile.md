# Instructions

- Following Playwright test failed.
- Explain why, be concise, respect Playwright best practices.
- Provide a snippet of code with the fix, if possible.

# Test info

- Name: shell.spec.ts >> dashboard shows honest live data, never fabricated activity
- Location: e2e\shell.spec.ts:38:1

# Error details

```
Test timeout of 30000ms exceeded.
```

```
Error: locator.click: Test timeout of 30000ms exceeded.
Call log:
  - waiting for getByRole('link', { name: 'Settings', exact: true })

```

# Page snapshot

```yaml
- generic [ref=e3]:
  - link "Skip to content" [ref=e4] [cursor=pointer]:
    - /url: "#main-content"
  - button "Butler" [ref=e6] [cursor=pointer]
  - generic [ref=e9]:
    - banner [ref=e10]:
      - button "Open navigation" [ref=e11] [cursor=pointer]
      - generic [ref=e13]:
        - heading "Dashboard" [level=1] [ref=e14]
        - generic [ref=e15]: System overview
      - generic "No owner token" [ref=e18]: no token
    - main [ref=e19]:
      - status [ref=e21]:
        - text: Session locked — the owner token is memory-only and is dropped on reload.
        - link "Unlock in Settings" [ref=e22] [cursor=pointer]:
          - /url: /mission-control/settings
        - text: to continue. Human workspace sign-in is separate and also lives in Settings.
      - generic [ref=e23]:
        - generic [ref=e24]:
          - heading "Mission control" [level=2] [ref=e25]
          - paragraph [ref=e26]: "Owner workspace: connection, work needing a decision, and links into each surface."
        - region "Runtime status" [ref=e27]:
          - generic [ref=e28]:
            - generic [ref=e29]: Connection
            - generic [ref=e30]: Owner token required
          - generic [ref=e31]:
            - generic [ref=e32]: Owner mode
            - generic [ref=e33]: Not connected
          - generic [ref=e34]:
            - generic [ref=e35]: Butler
            - generic [ref=e36]: not reported
          - generic [ref=e37]:
            - button "Refresh dashboard" [ref=e38] [cursor=pointer]
            - link "Add owner token" [ref=e44] [cursor=pointer]:
              - /url: /mission-control/settings
        - region "Needs attention" [ref=e45]:
          - generic [ref=e46]:
            - heading "Needs attention" [level=2] [ref=e47]
            - generic [ref=e48]: Recent items
          - paragraph [ref=e50]: Sign in with an owner token to read uncertainty, blocked work and pending decisions.
          - paragraph [ref=e51]: Attention is kept separate from unseen message counts. Links use stable server IDs.
        - generic [ref=e52]:
          - generic [ref=e53]:
            - generic [ref=e54]:
              - heading "Active tasks" [level=2] [ref=e55]
              - link "view tasks" [ref=e56] [cursor=pointer]:
                - /url: /mission-control/tasks
            - paragraph [ref=e57]: Owner token required.
          - generic [ref=e58]:
            - generic [ref=e59]:
              - heading "Forge jobs" [level=2] [ref=e60]
              - link "view forge" [ref=e61] [cursor=pointer]:
                - /url: /mission-control/forge
            - paragraph [ref=e62]: Owner token required.
        - generic [ref=e63]:
          - generic [ref=e64]:
            - generic [ref=e65]:
              - heading "Recent threads" [level=2] [ref=e66]
              - link "view threads" [ref=e67] [cursor=pointer]:
                - /url: /mission-control/threads
            - paragraph [ref=e68]: Sign in to open your threads.
          - generic [ref=e69]:
            - generic [ref=e70]:
              - heading "Evidence" [level=2] [ref=e71]
              - link "view evidence" [ref=e72] [cursor=pointer]:
                - /url: /mission-control/evidence
            - paragraph [ref=e73]: Sign in to read evidence.
        - group [ref=e74]:
          - generic "Owner pilot diagnostics" [ref=e75] [cursor=pointer]
```

# Test source

```ts
  1  | /*
  2  |   Shell journeys: console hygiene, navigation, 404, and the honesty contract
  3  |   on the dashboard (no fabricated activity, real status shapes only).
  4  | */
  5  | 
  6  | import { expect, test } from '@playwright/test'
  7  | import { expectTokenAccepted, gotoMC, watchConsole } from './helpers.js'
  8  | 
  9  | const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
  10 | 
  11 | test('console stays clean apart from intentional workspace sign-in probes', async ({ page }) => {
  12 |   const console = watchConsole(page)
  13 | 
  14 |   await gotoMC(page)
  15 |   // Walk a representative subset of routes.
  16 |   for (const path of ['/observability', '/ide', '/agents', '/skills', '/settings']) {
  17 |     await gotoMC(page, path)
  18 |   }
  19 | 
  20 |   console.assertClean()
  21 | })
  22 | 
  23 | test('skip link is the first tab stop', async ({ page }) => {
  24 |   await gotoMC(page)
  25 |   await page.keyboard.press('Tab')
  26 |   await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused()
  27 | })
  28 | 
  29 | test('unknown routes render the real 404 page', async ({ page }) => {
  30 |   await gotoMC(page, '/definitely-not-a-page')
  31 |   await expect(page.getByText('404')).toBeVisible()
  32 |   await expect(page.getByRole('link', { name: 'Back to Dashboard' })).toBeVisible()
  33 |   await page.getByRole('link', { name: 'Back to Dashboard' }).click()
  34 |   await expect(page).toHaveURL(/mission-control$/)
  35 |   await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
  36 | })
  37 | 
  38 | test('dashboard shows honest live data, never fabricated activity', async ({ page }) => {
  39 |   const console = watchConsole(page)
  40 |   await gotoMC(page)
  41 |   await expect(page.getByRole('region', { name: 'Runtime status' })).toBeVisible()
  42 | 
  43 |   // The fabricated placeholders that were removed must stay gone.
  44 |   await expect(page.getByText('Inception mercury-3')).toHaveCount(0)
  45 |   await expect(page.getByText('static placeholder')).toHaveCount(0)
  46 | 
  47 |   // The redesigned dashboard keeps the audit/evidence surface honest: the
  48 |   // Evidence panel exists with a real empty, unavailable, or loaded state and
  49 |   // links to the full evidence inventory. Signed out it must gate, not invent.
  50 |   const evidence = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Evidence', exact: true }) })
  51 |   await expect(evidence).toBeVisible()
  52 |   await expect(evidence).toContainText('Sign in to read evidence.')
  53 | 
  54 |   // Unlock through the in-app Settings route (the bearer is memory-only, so
  55 |   // no full reload) and read the real evidence state.
> 56 |   await page.getByRole('link', { name: 'Settings', exact: true }).click()
     |                                                                   ^ Error: locator.click: Test timeout of 30000ms exceeded.
  57 |   await expect(page).toHaveURL(/\/settings$/)
  58 |   await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  59 |   await page.getByRole('button', { name: 'Save', exact: true }).click()
  60 |   await expectTokenAccepted(page)
  61 |   if (page.url().includes('/settings')) {
  62 |     await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
  63 |   }
  64 |   await expect(evidence).toContainText(/no findings reported|evidence (?:source )?unavailable|Finding/i)
  65 |   await expect(evidence.getByRole('link', { name: 'view evidence' })).toBeVisible()
  66 | 
  67 |   // Sidebar runtime footer reports real shapes (starting / unreachable /
  68 |   // healthy), never the old hardcoded version string.
  69 |   await expect(page.locator('aside').first()).toContainText('Local prototype')
  70 |   console.assertClean()
  71 | })
  72 | 
```
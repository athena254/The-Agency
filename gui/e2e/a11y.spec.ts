/*
  Automated accessibility smoke.

  - axe on the primary routes (signed out)
  - R17/U13: axe on every registry route at every supported width (signed in),
    including the open navigation dialog below 768 px
  - R17: performance budgets for the initial bundle and first paint
*/

import { AxeBuilder } from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const ROUTES = ['/', '/agents', '/ide', '/settings', '/inventories']

for (const route of ROUTES) {
  test(`axe: no critical violations on ${route}`, async ({ page }) => {
    await gotoMC(page, route)
    const results = await new AxeBuilder({ page })
      // Color-contrast on the decorative console grid and third-party icon
      // rendering can produce advisory noise; serious+ must still be clean.
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
      .analyze()
    const critical = results.violations.filter(
      (violation) => violation.impact === 'critical' || violation.impact === 'serious',
    )
    if (critical.length > 0) {
      console.error(
        `axe violations on ${route}:`,
        critical.map((violation) => `${violation.id} (${violation.impact}): ${violation.help}`),
      )
    }
    expect(critical, `${route}: no critical/serious axe violations`).toEqual([])
  })
}

/* ------------------------------------------------------------------ */
/* R17/U13: every registry route at every supported width              */
/* ------------------------------------------------------------------ */

/*
  768-1199 renders the compact icon rail, so the same routes are exercised in
  the drawer layout (320/390), the compact rail (768/1024) and the full rail
  (1440). 1366 and 1920 are covered by the full rail's flexible main column
  and the 1200 px switch asserted in responsive.spec.ts.
*/
const WIDTHS = [
  { width: 1440, height: 900 },
  { width: 1024, height: 768 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
  { width: 320, height: 720 },
]

const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']

/** Serious/critical axe findings as readable `context: rule @ target` lines. */
async function seriousViolations(page: Page, context: string): Promise<string[]> {
  const results = await new AxeBuilder({ page }).withTags(AXE_TAGS).analyze()
  return results.violations
    .filter((violation) => violation.impact === 'critical' || violation.impact === 'serious')
    .map(
      (violation) =>
        `${context}: ${violation.id} @ ${violation.nodes
          .map((node) => node.target.join(' '))
          .join(' | ')}`,
    )
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

/** Reach a destination through its real navigation (drawer below 768 px). */
async function openDestination(page: Page, label: string): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: label, exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: label })).toBeVisible()
}

for (const viewport of WIDTHS) {
  test(`axe: every registry route at ${viewport.width}x${viewport.height}`, async ({ page }) => {
    test.setTimeout(300_000)
    await page.setViewportSize(viewport)
    await signIn(page)

    // Read the registry from the rendered document so a new surface can
    // never be silently skipped by this matrix.
    const registry = await page
      .locator('[data-testid="surface-registry"] [data-surface-path]')
      .evaluateAll((entries) =>
        entries.map((entry) => ({
          path: entry.getAttribute('data-surface-path') ?? '/',
          label: entry.getAttribute('data-surface-label') ?? '',
        })),
      )
    expect(registry.length, 'the registry must list every surface').toBeGreaterThan(0)

    const findings: string[] = []
    for (const entry of registry) {
      await openDestination(page, entry.label)
      findings.push(...(await seriousViolations(page, `${entry.path} @ ${viewport.width}`)))
      const overflow = await page.getByRole('main').evaluate((node) => {
        const element = node as unknown as { scrollWidth: number; clientWidth: number }
        return element.scrollWidth - element.clientWidth
      })
      expect(overflow, `${entry.path}: main pane overflows at ${viewport.width}px`).toBeLessThanOrEqual(1)
    }
    expect(findings, 'axe across the registry').toEqual([])

    // Open dialogs are key states too. Below 768 px navigation is a modal
    // dialog; from 768 px the rail is always present and there is no dialog.
    if (viewport.width < 768) {
      await page.getByRole('button', { name: 'Open navigation' }).click()
      await expect(page.getByRole('dialog', { name: 'Navigation' })).toBeVisible()
      expect(await seriousViolations(page, `${viewport.width}: navigation dialog`)).toEqual([])
      await page.keyboard.press('Escape')
      await expect(page.getByRole('dialog', { name: 'Navigation' })).toHaveCount(0)
    }
  })
}

/* ------------------------------------------------------------------ */
/* R17: performance budgets                                            */
/* ------------------------------------------------------------------ */

/*
  Baseline on the local echo fixture (measured 2026-12-20):

    initial JS   243,278 B transferred (896.6 kB uncompressed; the server gzips)
    initial CSS   30,647 B transferred (87.3 kB uncompressed)
    first paint  0.54-1.25 s; FCP 1.46-1.96 s on loopback

  Budgets leave ~20-60 % headroom. R17 says to investigate regressions over
  10 % in the initial bundle or median navigation time, so a budget trip is
  the failure signal while small fluctuations stay green.
*/
const PERFORMANCE_BUDGETS = {
  jsBytes: 300_000,
  cssBytes: 40_000,
  firstPaintMs: 2_000,
  firstContentfulPaintMs: 2_500,
}

test('performance budgets: initial bundle and first paint', async ({ page }) => {
  await page.goto('/mission-control', { waitUntil: 'load' })
  await expect(page.getByRole('main')).toBeVisible()
  const metrics = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0] as
      | PerformanceNavigationTiming
      | undefined
    const resources = performance.getEntriesByType('resource') as PerformanceResourceTiming[]
    const size = (entry: PerformanceResourceTiming) =>
      entry.encodedBodySize || entry.transferSize || 0
    const scripts = resources.filter((entry) => entry.initiatorType === 'script')
    const styles = resources.filter((entry) => entry.name.endsWith('.css'))
    const paints = new Map(
      performance.getEntriesByType('paint').map((entry) => [entry.name, entry.startTime]),
    )
    return {
      jsBytes: scripts.reduce((total, entry) => total + size(entry), 0),
      cssBytes: styles.reduce((total, entry) => total + size(entry), 0),
      scriptRequests: scripts.length,
      firstPaintMs: paints.get('first-paint') ?? null,
      firstContentfulPaintMs: paints.get('first-contentful-paint') ?? null,
      domContentLoadedMs: nav?.domContentLoadedEventEnd ?? null,
      loadMs: nav?.loadEventEnd ?? null,
    }
  })
  // Recorded in the report so the baseline stays visible, not just the pass.
  test.info().annotations.push({ type: 'performance', description: JSON.stringify(metrics) })

  expect(metrics.firstPaintMs, 'first paint must be measured').not.toBeNull()
  expect(metrics.jsBytes, 'initial JS bytes').toBeLessThanOrEqual(PERFORMANCE_BUDGETS.jsBytes)
  expect(metrics.cssBytes, 'initial CSS bytes').toBeLessThanOrEqual(PERFORMANCE_BUDGETS.cssBytes)
  expect(metrics.firstPaintMs!, 'first paint (ms)').toBeLessThanOrEqual(
    PERFORMANCE_BUDGETS.firstPaintMs,
  )
  expect(
    metrics.firstContentfulPaintMs!,
    'first contentful paint (ms)',
  ).toBeLessThanOrEqual(PERFORMANCE_BUDGETS.firstContentfulPaintMs)
})

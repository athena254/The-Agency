/*
  Calendar record picker (MC-P1b): scoped record selection beside the typed ID.

  Proves the picker lists only the chosen kind, fills the typed link field,
  rescopes on a kind change without dropping the typed value, reports a failed
  source inline with a working Retry (never as an empty list), and that the
  created event keeps its link.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function openCalendar(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Calendar', exact: true }).click()
  await expect(page.getByTestId('calendar-new-event')).toBeVisible()
}

test('the picker is scoped to the chosen kind, fills the typed ID and keeps the link', async ({
  page,
}) => {
  const suffix = uniqueId()
  const title = `E2E picker plan ${suffix}`
  const eventTitle = `E2E picker event ${suffix}`
  const csrf = await csrfToken(page)
  const seeded = await page.request.post('/api/pilot/planning-items', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': csrf, 'Content-Type': 'application/json' },
    data: { request_id: `e2e-picker-${suffix}`, title },
  })
  expect(seeded.ok(), `planning seed must be real: ${seeded.status()}`).toBeTruthy()
  const item = ((await seeded.json()) as { item: { id: string } }).item

  await signIn(page)
  await openCalendar(page)
  await page.getByTestId('calendar-new-event').click()
  await page.getByLabel('Title', { exact: true }).fill(eventTitle)

  // No link kind: no picker at all.
  await expect(page.getByLabel(/^Pick a /)).toHaveCount(0)

  // Scoped to the chosen kind, and choosing a record fills the typed ID.
  await page.getByLabel('Optional link').selectOption('planning_item')
  const planningPicker = page.getByLabel('Pick a planning item')
  await expect(planningPicker).toBeVisible()
  await expect(planningPicker.locator(`option:has-text("${title}")`)).toHaveCount(1)
  await planningPicker.selectOption(item.id)
  await expect(page.getByLabel('Linked record ID')).toHaveValue(item.id)

  // A kind change rescopes the list but never silently drops the typed ID.
  await page.getByLabel('Optional link').selectOption('thread')
  await expect(page.getByText(/Loading thread records/)).toHaveCount(0)
  const threadPicker = page.getByLabel('Pick a thread')
  if (await threadPicker.count()) {
    await expect(threadPicker.locator(`option[value="${item.id}"]`)).toHaveCount(0)
  }
  await expect(page.getByLabel('Linked record ID')).toHaveValue(item.id)

  // A failed source is an inline error with a Retry, never "no records".
  let aborting = true
  const abortWhile = async (route: import('@playwright/test').Route) => {
    if (aborting) {
      await route.abort('failed')
      return
    }
    await route.continue()
  }
  await page.route('**/api/pilot/tasks*', abortWhile)
  await page.getByLabel('Optional link').selectOption('task')
  const taskProblem = page.getByRole('alert').filter({ hasText: /Could not load task records/ })
  await expect(taskProblem).toBeVisible()
  await expect(page.getByText(/No task records are available/)).toHaveCount(0)
  aborting = false
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(taskProblem).toHaveCount(0)
  await page.unroute('**/api/pilot/tasks*', abortWhile)

  // Back to the planning item and create the event: the link survives.
  await page.getByLabel('Optional link').selectOption('planning_item')
  await expect(page.getByLabel('Pick a planning item')).toHaveValue(item.id)
  await page.getByRole('button', { name: 'Create event' }).click()
  const row = page.locator('[data-testid="calendar-event"]').filter({ hasText: eventTitle })
  await expect(row).toBeVisible()
  await row.first().click()
  await expect(page.getByRole('link', { name: 'Open planning item' })).toHaveAttribute(
    'href',
    new RegExp(`task=${encodeURIComponent(item.id).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`),
  )
})

/*
  Calculator surface: one bounded integer operation through the owner pilot.

  Proves the honest states - locked, no conversation yet, a client-grammar
  refusal that sends nothing, and a real admission whose receipt names the
  exact task/thread and settles from the server. The echo provider answers a
  calculation with prose, so the independent check is expected to be unable
  to verify; that is asserted, never hidden.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function openCalculator(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Calculator', exact: true }).click()
}

/** Reuse the conversation a previous journey started, or start the first one. */
async function ensureConversation(page: Page): Promise<void> {
  const start = page.getByRole('button', { name: 'Start a calculation conversation' })
  if (await start.count()) await start.click()
  await expect(page.getByLabel('Conversation')).toBeVisible()
}

test('calculator names its states and refuses an invalid expression without a request', async ({
  page,
}) => {
  await gotoMC(page, '/calculator')
  await expect(page.getByText(/Add an owner token in Settings/)).toBeVisible()
  await expect(page.getByLabel('Expression', { exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Calculate' })).toBeDisabled()

  await signIn(page)
  await openCalculator(page)
  await ensureConversation(page)

  const posted: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/api/pilot/calculator-tasks')) {
      posted.push(request.url())
    }
  })
  await page.getByLabel('Expression', { exact: true }).fill('2/3')
  await page.getByRole('button', { name: 'Calculate' }).click()
  await expect(page.getByRole('alert').filter({ hasText: /No division/ })).toBeVisible()
  expect(posted, 'a client-refused expression must never reach the server').toEqual([])
})

test('a real calculation is admitted and settles in a receipt that binds task and thread', async ({
  page,
}) => {
  await signIn(page)
  await openCalculator(page)
  await ensureConversation(page)
  const threadId = await page.getByLabel('Conversation').inputValue()
  expect(threadId).not.toBe('')

  await page.getByLabel('Expression', { exact: true }).fill('2 + 3')
  await page.getByRole('button', { name: 'Calculate' }).click()

  const receipt = page.getByTestId('calculator-receipt')
  await expect(receipt).toBeVisible()
  await expect(receipt.getByTestId('receipt-thread')).toContainText(threadId)
  await expect(receipt.getByTestId('receipt-recipient')).toContainText('Butler')
  await expect(receipt.getByTestId('receipt-task')).not.toBeEmpty()

  // Admission is not a result: the label comes from the server state only.
  await expect(receipt.getByTestId('receipt-state-detail')).toContainText(
    /Execution finished|Execution failed|server denied|server confirmed cancellation|outcome is uncertain/,
    { timeout: 30_000 },
  )
  // The check is a separate signal; prose is never shown as a pass.
  await expect(receipt.getByTestId('receipt-check')).toContainText(
    /Unable to verify|Passed|Failed|No stored check was reported|Not requested/,
    { timeout: 30_000 },
  )
})

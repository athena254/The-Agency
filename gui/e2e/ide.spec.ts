/*
  IDE isolated-chat journey. After unlock the page must either run a real
  chat turn (with the echo provider the Butler replies deterministically) or
  honestly explain why the legacy isolated chat is off - the owner pilot
  disables it by design. A stuck spinner or a dead composer is never honest.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

async function unlock(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  if (page.url().includes('/settings')) {
    await page.getByRole('link', { name: 'IDE', exact: true }).click()
  }
}

test('chat turn produces a reply or an honest error', async ({ page }) => {
  await gotoMC(page, '/ide')
  await unlock(page)
  await expect(page.getByRole('heading', { name: 'Isolated chat' })).toBeVisible()
  // Capabilities resolve after unlock; while pending the page shows only a
  // loading block. Wait for a terminal state before branching.
  await expect(
    page.getByRole('heading', { name: /Isolated chat is off/ }).or(page.getByLabel('Message the Butler')),
  ).toBeVisible({ timeout: 20_000 })

  // The owner pilot hard-disables the legacy isolated-chat endpoint: the
  // honest state is an explainer with a real next action, not a dead composer.
  if (await page.getByRole('heading', { name: /Isolated chat is off/ }).count()) {
    await expect(page.getByRole('link', { name: 'Open Threads' })).toBeVisible()
    await expect(page.getByLabel('Message the Butler')).toHaveCount(0)
    return
  }

  const input = page.getByLabel('Message the Butler')
  await expect(input).toBeVisible()
  await input.fill('Hello from the e2e suite')
  await page.getByRole('button', { name: 'Send message' }).click()

  await expect(page.getByText('Hello from the e2e suite').first()).toBeVisible()
  // The pending indicator must resolve: either a Butler reply renders or an
  // explicit error note appears. Both are honest outcomes; a stuck spinner is
  // not. Match the error role and the transcript author label precisely so a
  // still-visible "thinking" row cannot satisfy this by accident.
  const reply = page.locator('[role="log"] li').filter({ hasText: /Butler/ })
  const honestError = page
    .getByRole('alert')
    .filter({ hasText: /Request rejected|CSRF|Request failed|could not|timed out|unavailable/i })
  await expect(reply.or(honestError).first()).toBeVisible({ timeout: 15_000 })
  await expect(page.locator('[role="log"]').getByText('thinking', { exact: true })).toHaveCount(0)
})

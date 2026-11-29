/*
  IDE isolated-chat journey. With the echo provider the Butler replies
  deterministically; the page must show the user message immediately and
  either an assistant reply or an honest error — never a stuck spinner.
*/

import { expect, test } from '@playwright/test'
import { gotoMC } from './helpers.js'

test('chat turn produces a reply or an honest error', async ({ page }) => {
  await gotoMC(page, '/ide')
  await expect(page.getByRole('heading', { name: 'Isolated chat' })).toBeVisible()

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

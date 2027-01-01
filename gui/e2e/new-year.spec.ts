import { expect, test } from '@playwright/test'
import { gotoMC } from './helpers.js'

test('the Agency mark offers five New Year surprises only during the holiday', async ({ page }) => {
  for (const day of ['2026-12-30', '2026-12-31', '2027-01-07', '2027-01-08']) {
    await page.clock.setFixedTime(new Date(day + 'T12:00:00Z'))
    await gotoMC(page)
    const menu = page.getByRole('button', { name: 'Open navigation' })
    if (await menu.isVisible()) await menu.click()
    await expect(page.locator('img[src$="/agency.svg"]:visible')).toBeVisible()
    const mark = page.getByRole('button', { name: 'New Year surprises' })
    if (day === '2026-12-30' || day === '2027-01-08') {
      await expect(mark).toHaveCount(0)
      continue
    }
    for (let i = 1; i <= 5; i++) {
      await mark.click()
      await expect(page.getByText('Happy New Year 2027!')).toBeVisible()
      await expect(page.getByText(i + '/5 ·', { exact: false })).toBeVisible()
    }
    await mark.click()
    await expect(mark).toHaveAttribute('aria-expanded', 'false')
    await mark.press('Enter')
    await mark.press('Escape')
    await expect(mark).toHaveAttribute('aria-expanded', 'false')
  }
})

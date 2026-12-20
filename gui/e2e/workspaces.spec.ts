import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const ADMIN_ID = 'e2e-admin'
const ADMIN_SECRET = 'e2e-admin-secret'

async function signInHuman(page: Page): Promise<void> {
  await page.getByLabel('Human ID').fill(ADMIN_ID)
  await page.getByLabel('Secret', { exact: true }).fill(ADMIN_SECRET)
  await page.getByRole('button', { name: 'Sign in to workspaces' }).click()
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toBeVisible()
}

test('human workspace sign-in loads directory, members and resources; sign-out gates again', async ({
  page,
}) => {
  await gotoMC(page, '/settings')

  // Gated before sign-in: the owner token is never consulted for workspaces.
  await expect(page.getByText(/Sign in with a human workspace account/).first()).toBeVisible()
  await expect(page.getByTestId('workspace-selector')).toHaveCount(0)

  await signInHuman(page)

  // Directory loads off the human session alone; two seeded workspaces make
  // the shell selector render, and the first becomes the Settings context.
  await expect(page.getByTestId('workspace-selector')).toBeVisible()
  await expect(page.locator('section[aria-label="Workspace membership and role"]')).toContainText(
    'e2e-workspace-a',
  )
  await expect(page.locator('section[aria-label="Workspace membership and role"]')).toContainText(
    'Administrator',
  )
  await expect(page.locator('section[aria-label="Workspace membership and role"]')).toContainText(
    'e2e-viewer',
  )

  // Shares + resources seeded for workspace A are listed.
  await expect(page.getByTestId('workspace-shares-table')).toContainText('E2E seeded share')
  await expect(page.getByTestId('workspace-resources-table')).toContainText('E2E seeded task')
  await expect(page.getByTestId('workspace-resources-table')).toContainText('E2E seeded forge job')

  // Members admin: e2e-admin holds members.manage, so the add form renders
  // and adding the pre-seeded operator account makes them a member.
  await page.getByLabel('New member human ID').fill('e2e-operator')
  await page.getByRole('button', { name: 'Add member' }).click()
  await expect(
    page.locator('section[aria-label="Workspace membership and role"]'),
  ).toContainText('e2e-operator')

  // Sign-out states what it clears before the action runs.
  await expect(page.getByText(/Signing out clears the workspace session/)).toBeVisible()

  // Sign-out revokes the cookie session and gates the surfaces again.
  await page.getByRole('button', { name: 'Sign out of workspaces' }).click()
  await expect(page.getByLabel('Human ID')).toBeVisible()
  await expect(page.getByTestId('workspace-selector')).toHaveCount(0)
  await expect(page.getByText(/Sign in with a human workspace account/).first()).toBeVisible()
})

test('wrong human secret is rejected without exposing a session', async ({ page }) => {
  await gotoMC(page, '/settings')
  await page.getByLabel('Human ID').fill(ADMIN_ID)
  await page.getByLabel('Secret', { exact: true }).fill('not-the-secret')
  await page.getByRole('button', { name: 'Sign in to workspaces' }).click()
  await expect(page.getByText(/Sign-in was rejected/)).toBeVisible()
  await expect(page.getByText(`Signed in as ${ADMIN_ID}`)).toHaveCount(0)
})

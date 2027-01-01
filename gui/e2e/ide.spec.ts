/*
  IDE workbench (R09) - the supported read-only mode of the owner IDE service.

  The server exposes sessions, a bounded event window and changed-file paths,
  but no file-contents read contract. The page must therefore:
  - explain the missing file read instead of rendering an empty editor with
    inert Save / Run / Terminal actions;
  - list real sessions and changed paths from the real API;
  - render output as plain text, bounded, with terminal control sequences
    removed;
  - open session details through the shared inspector, with Escape returning
    focus to the invoking control;
  - keep the phone flow (Sessions -> Work -> Back) and the desktop split.

  Runs in both the desktop and mobile Playwright projects.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const ESC = '\u001b'
const BEL = '\u0007'

interface SeededIdeSession {
  session_id: string
  workspace_id: string
  generation: number
  file: string
  events: number
}

/**
 * Unlock from the current route: the unlock panel returns to the route that
 * was active before Settings, so a deep link stays selected after reauth.
 */
async function unlockHere(page: Page): Promise<void> {
  await page.getByRole('link', { name: /Unlock.*Settings/ }).first().click()
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

/** Navigate to `route` while locked, then unlock back into it. */
async function unlock(page: Page, route = '/ide'): Promise<void> {
  await gotoMC(page, route)
  await unlockHere(page)
}

async function seedIdeSession(
  page: Page,
  workspaceId = 'default',
  outputEvents = 0,
): Promise<SeededIdeSession> {
  const response = await page.request.post('/api/e2e/seed-ide-session', {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
    data: { workspace_id: workspaceId, output_events: outputEvents },
  })
  expect(
    response.ok(),
    `the IDE seed must create a real session: ${response.status()} ${await response.text()}`,
  ).toBeTruthy()
  return (await response.json()) as SeededIdeSession
}

test('no file-read contract: the IDE explains the gap instead of faking an editor', async ({
  page,
}) => {
  await gotoMC(page, '/ide')
  await expect(page.getByTestId('ide-workbench')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Repository overview' })).toBeVisible()
  await expect(page.getByTestId('ide-overview-sources')).toContainText(
    'does not expose file contents',
  )
  await expect(page.getByTestId('ide-sessions-locked')).toContainText('owner token')
  await expect(page.getByRole('link', { name: 'Unlock sessions in Settings' })).toHaveAttribute(
    'href',
    /\/settings$/,
  )

  // Real entry points, not dead controls.
  await expect(page.getByRole('link', { name: 'Open Forge' })).toHaveAttribute('href', /\/forge$/)
  await expect(page.getByRole('link', { name: 'Open Coding' })).toHaveAttribute('href', /\/coding$/)
  await expect(page.getByRole('link', { name: 'Open Threads' })).toHaveAttribute('href', /\/threads$/)

  // No inert workbench actions and no editor surface.
  for (const name of ['Save', 'Run', 'Terminal', 'New session']) {
    await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0)
  }
  await expect(page.getByTestId('ide-workbench').getByRole('textbox')).toHaveCount(0)

  // The output pane is bounded text, and Escape closes it back to its toggle.
  const toggle = page.getByRole('button', { name: 'Checks / Output' })
  await toggle.click()
  const output = page.getByLabel('Workbench output')
  await expect(output).toContainText('No session is selected')
  await expect(page.getByTestId('ide-output-panel')).toContainText(
    'terminal control sequences are removed',
  )
  await output.focus()
  await page.keyboard.press('Escape')
  await expect(output).toHaveCount(0)
  await expect(toggle).toBeFocused()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
})

test('a real session opens changed paths, sanitized bounded output and the shared inspector', async ({
  page,
}) => {
  const seeded = await seedIdeSession(page)
  await unlock(page)

  const row = page
    .getByTestId('ide-sessions-list')
    .locator(`[data-session-id="${seeded.session_id}"]`)
  await expect(row).toBeVisible()
  await row.click()
  await expect(page).toHaveURL(new RegExp(`session=${seeded.session_id}`))

  const preview = page.getByTestId('ide-session-preview')
  await expect(preview).toContainText(seeded.session_id)
  await expect(preview).toContainText('e2e-repository')
  await expect(preview).toContainText('read-only')

  // Changed paths and their bounded diff come from the real session worktree.
  // The diff endpoint is available, while direct file reads and an editor are not.
  const fileRow = page.getByTestId('ide-changes').locator(`[data-file-path="${seeded.file}"]`)
  await expect(fileRow).toBeVisible()
  await fileRow.click()
  await expect(page).toHaveURL(/file=/)
  const filePreview = page.getByTestId('ide-file-preview')
  await expect(filePreview).toContainText(seeded.file)
  await expect(filePreview).toContainText('In change set')
  const diff = page.getByTestId('ide-file-diff')
  await expect(diff).toContainText('-value = 1')
  await expect(diff).toContainText('+value = 2')
  await expect(filePreview.getByRole('textbox')).toHaveCount(0)

  // Bounded event output: real text is shown, terminal control sequences are not.
  await page.getByRole('button', { name: 'Checks / Output' }).click()
  const output = page.getByLabel('Workbench output')
  await expect(output).toContainText('E2E red output')
  await expect(output).toContainText('plain output line')
  const rendered = (await output.textContent()) ?? ''
  expect(rendered).not.toContain(ESC)
  expect(rendered).not.toContain(BEL)
  await expect(page.getByTestId('ide-output-panel')).toContainText('3 events loaded')

  // Shared inspector: heading takes focus, Escape closes, focus returns.
  const details = page.getByRole('button', { name: 'Session details' })
  await details.click()
  const inspector = page.getByTestId('ide-session-inspector')
  await expect(inspector).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Session details' })).toBeFocused()
  // Worktree references are server paths: never rendered.
  await expect(inspector).not.toContainText('ide-worktrees')
  await page.keyboard.press('Escape')
  await expect(inspector).toHaveCount(0)
  await expect(details).toBeFocused()

  // The session and file selection survive reload plus reauthentication.
  const deepLink = page.url()
  await page.reload()
  await expect(page.getByTestId('ide-session-locked')).toBeVisible()
  await unlockHere(page)
  await expect(page).toHaveURL(deepLink)
  await expect(page.getByTestId('ide-file-preview')).toContainText(seeded.file)
})

test('a session outside the owner workspace is explained and not read further', async ({
  page,
}) => {
  const foreign = await seedIdeSession(page, 'ws-other')
  const requested: string[] = []
  page.on('request', (request) => {
    if (request.url().includes(foreign.session_id)) requested.push(new URL(request.url()).pathname)
  })

  await unlock(page, `/ide?session=${foreign.session_id}`)
  await expect(page.getByTestId('ide-session-problem')).toContainText(
    'not opened for the current owner and workspace',
  )
  // Only the scoped detail read is attempted; output and changes stay closed.
  expect(requested.filter((path) => path.endsWith('/events'))).toEqual([])
  expect(requested.filter((path) => path.endsWith('/changes'))).toEqual([])
})

test('a stale file link is reported, never rendered as an open file', async ({ page }) => {
  const seeded = await seedIdeSession(page)
  await unlock(page, `/ide?session=${seeded.session_id}&file=src%2Fmissing.py`)
  const filePreview = page.getByTestId('ide-file-preview')
  await expect(filePreview).toContainText('src/missing.py')
  await expect(filePreview).toContainText('Not in change set')
  await expect(page.getByTestId('ide-stale-file')).toContainText(
    'not in the current change set',
  )
  await expect(filePreview).not.toContainText('In change set')
})

test('the workbench follows the viewport: Back on phones, split panes on desktop', async ({
  page,
}) => {
  const seeded = await seedIdeSession(page)
  await unlock(page)
  await page
    .getByTestId('ide-sessions-list')
    .locator(`[data-session-id="${seeded.session_id}"]`)
    .click()

  const viewport = page.viewportSize()
  expect(viewport).not.toBeNull()
  const narrow = (viewport?.width ?? 0) < 1024

  // The shared inspector fills the phone and docks at >=1200 px.
  await page.getByRole('button', { name: 'Session details' }).click()
  const inspector = page.getByTestId('ide-session-inspector')
  await expect(inspector).toBeVisible()
  const position = await inspector.evaluate(
    (node) => node.ownerDocument.defaultView?.getComputedStyle(node).position,
  )
  if ((viewport?.width ?? 0) >= 1200) {
    expect(position).toBe('relative')
    const box = await inspector.boundingBox()
    expect(box?.width).toBeCloseTo(360, 0)
  } else {
    expect(position).toBe('fixed')
    const box = await inspector.boundingBox()
    expect(box?.width).toBeCloseTo(viewport?.width ?? 0, 0)
  }
  await page.keyboard.press('Escape')
  await expect(inspector).toHaveCount(0)

  // Phones show one pane with an explicit Back; desktops keep the split.
  const back = page.getByTestId('ide-back')
  if (narrow) {
    await expect(back).toBeVisible()
    await expect(page.getByTestId('ide-explorer')).toBeHidden()
    await back.click()
    await expect(page.getByTestId('ide-explorer')).toBeVisible()
    await expect(page).not.toHaveURL(/session=/)
  } else {
    await expect(back).toBeHidden()
    await expect(page.getByTestId('ide-explorer')).toBeVisible()
  }
})

test('output is bounded to the display budget, with no control sequences', async ({ page }) => {
  const seeded = await seedIdeSession(page, 'default', 60)
  await unlock(page, `/ide?session=${seeded.session_id}`)
  await page.getByRole('button', { name: 'Checks / Output' }).click()
  const output = page.getByLabel('Workbench output')
  await expect(output).toContainText('E2E red output')
  await expect(page.getByTestId('ide-output-panel')).toContainText('63 events loaded')
  await expect(page.getByTestId('ide-output-panel')).toContainText(
    'Display is bounded to 40 lines',
  )
  const text = (await output.textContent()) ?? ''
  expect(text.split('\n').length).toBeLessThanOrEqual(40)
  expect(text.length).toBeLessThanOrEqual(4000)
  expect(text).not.toContain(ESC)
  expect(text).not.toContain(BEL)
})

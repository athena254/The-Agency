/*
  U12 - workspace, integrations and channels.

  One Settings inspector with six named sections, read-only integration and
  channel state, and credentials that exist only while they are displayed.
  Every journey runs against the real prototype app on this spec's own
  workspace-desktop/workspace-mobile server pair:

  - a workspace viewer can read but never administer;
  - a foreign workspace link is denied without disclosing another workspace;
  - a removed member loses the workspace while their session stays valid;
  - a member write released after a workspace switch never paints into the
    new workspace;
  - a minted connection secret is shown once, then gone, and a revoked
    credential offers no action;
  - a verified channel thread states its audience before relay, reads only
    its own transcript (server-side channel isolation is pinned by
    tests/test_ui_spec_channels.py) and an unbound conversation never relays.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const ADMIN_ID = 'e2e-admin'
const ADMIN_SECRET = 'e2e-admin-secret'
const VIEWER_ID = 'e2e-viewer'
const VIEWER_SECRET = 'e2e-viewer-secret'
const OPERATOR_ID = 'e2e-operator'
const OPERATOR_SECRET = 'e2e-operator-secret'
const WORKSPACE_A = 'e2e-workspace-a'
const WORKSPACE_B = 'e2e-workspace-b'
const DENIED = 'This workspace is not exposed to the current session.'
const CONFLICT = 'The record changed before the update. Reload and try again.'

async function unlockOwner(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function signInHuman(page: Page, humanId: string, secret: string): Promise<void> {
  const humanInput = page.getByLabel('Human ID', { exact: true })
  const secretInput = page.getByLabel('Secret', { exact: true })
  await humanInput.fill(humanId)
  await expect(humanInput).toHaveValue(humanId)
  await secretInput.fill(secret)
  await expect(secretInput).toHaveValue(secret)
  await page.getByRole('button', { name: 'Sign in to workspaces' }).click()
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toBeVisible()
}

async function signOutHuman(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Sign out of workspaces' }).click()
  await expect(page.getByLabel('Human ID', { exact: true })).toBeVisible()
}

async function openThreads(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'Threads', exact: true }).click()
  await expect(page).toHaveURL(/\/threads/)
}

function workspaceSection(page: Page) {
  return page.locator('section[aria-label="Workspace membership and role"]')
}

function membersRegion(page: Page) {
  return page.getByRole('region', { name: 'Workspace members table' })
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function ownerHeaders(page: Page) {
  return {
    Authorization: `Bearer ${OWNER_TOKEN}`,
    'X-Prototype-CSRF': await csrfToken(page),
    'Content-Type': 'application/json',
  }
}

/** A release-gated route: requests matching `match` wait until release(). */
async function gateRoute(
  page: Page,
  match: (url: string, method: string) => boolean,
): Promise<{ release: () => void; seen: () => number; continued: () => number }> {
  let release = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  let seen = 0
  let continued = 0
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    if (!match(request.url(), request.method())) {
      await route.continue()
      return
    }
    seen += 1
    await gate
    try {
      await route.continue()
      continued += 1
    } catch {
      // The browser aborted the request: the guard working.
    }
  })
  return { release, seen: () => seen, continued: () => continued }
}

test('Settings is one inspector with six named sections and read-only channel state', async ({
  page,
}) => {
  test.setTimeout(60_000)
  await unlockOwner(page)

  const index = page.getByRole('navigation', { name: 'Settings sections' })
  await expect(index).toBeVisible()
  const sections = [
    ['Account', 'settings-account'],
    ['Workspace access', 'settings-workspace-access'],
    ['Agent connections', 'settings-agent-connections'],
    ['Channels', 'settings-channels'],
    ['Usage', 'settings-usage'],
    ['Diagnostics', 'settings-diagnostics'],
  ] as const
  await expect(index.getByRole('link')).toHaveCount(sections.length)
  for (const [label, id] of sections) {
    const link = index.getByRole('link', { name: label, exact: true })
    await expect(link).toHaveAttribute('href', `#${id}`)
    await expect(page.locator(`#${id}`)).toBeAttached()
    await expect(page.locator(`#${id}-title`)).toHaveText(label)
  }
  // The index navigates in place: no section disappears from the document.
  await index.getByRole('link', { name: 'Channels', exact: true }).click()
  await expect(page).toHaveURL(/#settings-channels$/)

  // Channel state is real server state, read-only, and no credential exists here.
  const channels = page.locator('#settings-channels')
  await expect(channels.getByTestId('channel-profiles-table')).toBeVisible()
  const browserRow = channels.getByRole('row', { name: /Browser/ })
  const telegramRow = channels.getByRole('row', { name: /Telegram/ })
  await expect(browserRow).toContainText('Unverified')
  await expect(telegramRow).toContainText('Unverified')
  await expect(browserRow).toContainText('No history · no relay')
  await expect(channels.getByText(/Not exposed here: TUI, Slack, Discord, WhatsApp/)).toBeVisible()
  await expect(channels.getByText('No verified channel threads are visible to this session.')).toBeVisible()
  // No control can bind, relay or revoke a channel from Settings.
  for (const name of [/register/i, /bind/i, /revoke channel/i, /relay/i]) {
    await expect(channels.getByRole('button', { name })).toHaveCount(0)
  }
  const text = await page.getByRole('main').innerText()
  expect(text).not.toMatch(/agi_[A-Za-z0-9_-]{8,}/)
  expect(text).not.toContain(OWNER_TOKEN)
})

test('a workspace viewer is read-only', async ({ page }) => {
  test.setTimeout(60_000)
  await gotoMC(page, '/settings')
  await signInHuman(page, VIEWER_ID, VIEWER_SECRET)
  await expect(page.getByText(/Viewer role/)).toBeVisible()
  await expect(page.getByTestId('add-member-form')).toHaveCount(0)
  await expect(page.getByText('Adding or removing members requires the members.manage action.')).toBeVisible()
  await expect(membersRegion(page)).toBeVisible()
  await expect(membersRegion(page).getByRole('button', { name: /Remove member/ })).toHaveCount(0)
  // The agent-connection panel keeps its write controls closed to the viewer.
  await expect(page.getByRole('button', { name: 'New connection' })).toHaveCount(0)
  await expect(page.getByText('Requires authority — management actions not granted')).toBeVisible()
})

test('a foreign workspace link is denied without disclosing the workspace', async ({ page }) => {
  test.setTimeout(60_000)
  // Deep link to workspace B before any workspace is selected: the URL is
  // intent, the server decides whether this human may read B.
  await gotoMC(page, `/settings?workspace=${WORKSPACE_B}`)
  await signInHuman(page, VIEWER_ID, VIEWER_SECRET)
  await expect(page.getByText(DENIED, { exact: true })).toBeVisible()
  await expect(membersRegion(page)).toHaveCount(0)
  await expect(page.getByTestId('workspace-shares-table')).toHaveCount(0)
  await expect(page.getByTestId('workspace-resources-table')).toHaveCount(0)
  await expect(workspaceSection(page)).not.toContainText('E2E Admin')

  // Switching back to the workspace the viewer does belong to works again.
  await page.getByLabel('Workspace ID').fill(WORKSPACE_A)
  await page.getByRole('button', { name: 'Use workspace' }).click()
  await expect(workspaceSection(page)).toContainText(WORKSPACE_A)
  await expect(membersRegion(page)).toBeVisible()
})

test('a removed member loses the workspace while their session stays valid', async ({ page }) => {
  test.setTimeout(120_000)
  await gotoMC(page, '/settings')
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  await expect(membersRegion(page)).toBeVisible()

  // Admin adds the operator through the authorized member form.
  await page.getByLabel('New member human ID').fill(OPERATOR_ID)
  await page.getByRole('button', { name: 'Add member' }).click()
  await expect(membersRegion(page)).toContainText(OPERATOR_ID)

  await signOutHuman(page)
  // The secret field is empty after sign-out; nothing typed survives.
  await expect(page.getByLabel('Secret', { exact: true })).toHaveValue('')

  // The operator can now read workspace A as an Operator.
  await signInHuman(page, OPERATOR_ID, OPERATOR_SECRET)
  await expect(workspaceSection(page)).toContainText(WORKSPACE_A)
  await expect(workspaceSection(page)).toContainText('Operator')
  await expect(page.getByTestId('add-member-form')).toHaveCount(0)

  await signOutHuman(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  await expect(membersRegion(page)).toContainText(OPERATOR_ID)

  // Removal is confirmed with the affected member named.
  await page.getByRole('button', { name: `Remove member ${OPERATOR_ID}` }).click()
  const confirm = page.getByRole('dialog')
  await expect(confirm).toContainText('Remove this workspace member?')
  await expect(confirm).toContainText(OPERATOR_ID)
  await confirm.getByRole('button', { name: 'Remove member' }).click()
  await expect(membersRegion(page)).not.toContainText(OPERATOR_ID)

  await signOutHuman(page)
  await signInHuman(page, OPERATOR_ID, OPERATOR_SECRET)
  // The session is still valid, but membership is gone: asking for A by ID is
  // denied by the server, never silently answered with another workspace.
  await page.getByLabel('Workspace ID').fill(WORKSPACE_A)
  await page.getByRole('button', { name: 'Use workspace' }).click()
  await expect(page.getByText(DENIED, { exact: true })).toBeVisible()
  await expect(membersRegion(page)).toHaveCount(0)
  await expect(page.getByText('E2E seeded task')).toHaveCount(0)
})

test('a member write released after a workspace switch never paints the old result', async ({
  page,
}) => {
  test.setTimeout(90_000)
  await gotoMC(page, '/settings')
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  await expect(page.getByTestId('workspace-selector')).toBeVisible()
  await expect(membersRegion(page)).toBeVisible()

  const gated = await gateRoute(
    page,
    (url, method) =>
      method === 'POST' && url.endsWith(`/api/workspaces/${WORKSPACE_A}/members`),
  )
  try {
    // Demoting the owner is refused by the server (conflict), so the late
    // response carries an error - the thing that must not follow the switch.
    await page.getByLabel('New member human ID').fill(ADMIN_ID)
    await page.getByLabel('Role', { exact: true }).selectOption('Viewer')
    await page.getByRole('button', { name: 'Add member' }).click()
    await expect.poll(gated.seen, { timeout: 10_000 }).toBeGreaterThan(0)

    await page.getByTestId('workspace-selector').selectOption(WORKSPACE_B)
    await expect(workspaceSection(page)).toContainText(WORKSPACE_B)
    await expect(membersRegion(page)).toContainText(ADMIN_ID)
    await expect(membersRegion(page)).not.toContainText(VIEWER_ID)
  } finally {
    gated.release()
  }
  await expect.poll(gated.continued, { timeout: 10_000 }).toBeGreaterThan(0)

  // The rejected write belonged to A: B shows neither its error nor its members.
  await expect(page.getByText(CONFLICT)).toHaveCount(0)
  await expect(workspaceSection(page)).toContainText(WORKSPACE_B)
  await expect(membersRegion(page)).not.toContainText(VIEWER_ID)
  await page.unroute('**/api/**')
})

test('a minted connection secret is shown once and a revoked credential is read-only', async ({
  page,
}) => {
  test.setTimeout(90_000)
  await unlockOwner(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  await expect(membersRegion(page)).toBeVisible()

  const connections = page.locator('section[aria-label="Agent connections"]')
  await connections.getByRole('button', { name: 'New connection' }).click()
  await page.getByLabel('Instance name').fill('E2E intake connector')
  await page.getByLabel('Connector type').fill('agent')
  await page.getByLabel('Allowed workspace').fill(WORKSPACE_A)
  await page.getByLabel('Allowed task classes (comma separated)').fill('research')
  await page.getByRole('button', { name: 'Create connection' }).click()

  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Save the minted credential')
  await expect(dialog).toContainText('Shown once for E2E intake connector — credential')
  const secret = await dialog.locator('code').innerText()
  expect(secret).toMatch(/^agi_[A-Za-z0-9_-]{20,}$/)

  await dialog.getByRole('button', { name: 'Done — I saved it' }).click()
  await expect(dialog).toHaveCount(0)
  // After display the credential is gone from the document and the table.
  await expect(page.getByText(secret)).toHaveCount(0)
  expect(await page.getByRole('main').innerText()).not.toContain(secret)

  const row = page.getByTestId('agent-connections-table').getByRole('row', { name: /E2E intake connector/ })
  await expect(row).toContainText('active')
  await expect(row.getByRole('button', { name: 'Revoke' })).toBeVisible()

  await row.getByRole('button', { name: 'Revoke' }).click()
  const confirm = page.getByRole('dialog')
  await expect(confirm).toContainText('Revoke this connection?')
  await expect(confirm).toContainText('E2E intake connector')
  await confirm.getByRole('button', { name: 'Revoke connection' }).click()

  const revoked = page.getByTestId('agent-connections-table').getByRole('row', { name: /E2E intake connector/ })
  await expect(revoked).toContainText('revoked')
  await expect(revoked.getByRole('button', { name: 'Rotate' })).toHaveCount(0)
  await expect(revoked.getByRole('button', { name: 'Pause' })).toHaveCount(0)
  await expect(revoked.getByRole('button', { name: 'Revoke' })).toHaveCount(0)
  await expect(revoked).toContainText('This credential is revoked and cannot be used. Provision a new connection instead.')
})

async function seedChannel(page: Page, variant?: string): Promise<{ thread_id: string; shared_thread_id: string }> {
  const response = await page.request.post(
    `/api/e2e/seed-workspace-channel${variant ? `?variant=${variant}` : ''}`,
    { headers: await ownerHeaders(page), data: {} },
  )
  expect(response.ok(), `channel seed must succeed: ${response.status()}`).toBeTruthy()
  return (await response.json()) as { thread_id: string; shared_thread_id: string }
}

async function openDirectoryThread(page: Page, title: string): Promise<void> {
  const directory = page.getByTestId('thread-directory')
  await directory.getByText(title, { exact: true }).first().click()
  await expect(page.getByTestId('thread-conversation')).toBeVisible()
}

async function backToDirectory(page: Page): Promise<void> {
  const back = page.getByRole('button', { name: 'Back to threads' })
  if (await back.isVisible()) await back.click()
}

test('a verified channel thread states its audience before relay and never crosses transcripts', async ({
  page,
}) => {
  test.setTimeout(150_000)
  const relayPosts: { path: string; body: Record<string, unknown> }[] = []
  const pilotTaskPosts: string[] = []
  const channelReads: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (request.method() === 'GET' && /^\/api\/pilot\/channels\/threads\/.+\/messages$/.test(path)) {
      channelReads.push(path)
    }
    if (request.method() === 'POST' && path.endsWith('/relay')) {
      relayPosts.push({ path, body: JSON.parse(request.postData() ?? '{}') })
    }
    if (request.method() === 'POST' && path === '/api/pilot/tasks') {
      pilotTaskPosts.push(request.postData() ?? '')
    }
  })

  // Seed before any Settings visit: the channel directory is cached for the
  // page (staleTime), and a seed after the first read would not appear until
  // it expires. Both bindings exist before the UI ever asks.
  const first = await seedChannel(page)
  const second = await seedChannel(page, 'b')

  await unlockOwner(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)

  await openThreads(page)
  await openDirectoryThread(page, 'E2E channel thread')

  const firstConversation = page.getByTestId('thread-conversation')
  await expect(firstConversation.getByTestId('channel-notice')).toContainText(
    'Source: Browser · Verified binding · history and relay permitted',
  )
  // Audience before relay: who will see the relayed message.
  await expect(firstConversation.getByTestId('composer-destination')).toContainText(
    /Relays to the verified Browser binding · audience: authorized members of E2E Workspace A/,
  )

  const markerA = `channel a ${Date.now().toString(36)}`
  await firstConversation.getByTestId('thread-composer').fill(markerA)
  await firstConversation.getByTestId('thread-composer').press('Enter')
  await expect(firstConversation.getByText(markerA, { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  })

  await backToDirectory(page)
  await openDirectoryThread(page, 'E2E channel thread b')
  const secondConversation = page.getByTestId('thread-conversation')
  // The other channel's private transcript is never shown here.
  await expect(secondConversation.getByText(markerA)).toHaveCount(0)

  const markerB = `channel b ${Date.now().toString(36)}`
  await secondConversation.getByTestId('thread-composer').fill(markerB)
  await secondConversation.getByTestId('thread-composer').press('Enter')
  await expect(secondConversation.getByText(markerB, { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  })
  await expect(secondConversation.getByText(markerA)).toHaveCount(0)

  // Each relay went to the binding of the thread that was open, with the
  // exact payload {request_id, message}; no pilot submit path was used.
  expect(relayPosts.map((post) => post.path)).toEqual([
    `/api/pilot/channels/threads/${first.shared_thread_id}/relay`,
    `/api/pilot/channels/threads/${second.shared_thread_id}/relay`,
  ])
  for (const post of relayPosts) {
    expect(Object.keys(post.body).sort()).toEqual(['message', 'request_id'])
  }
  expect(relayPosts[0].body.message).toBe(markerA)
  expect(relayPosts[1].body.message).toBe(markerB)
  expect(pilotTaskPosts).toEqual([])

  // Reads followed the opened binding only - never the other channel's.
  expect(channelReads).toContain(`/api/pilot/channels/threads/${first.shared_thread_id}/messages`)
  expect(channelReads).toContain(`/api/pilot/channels/threads/${second.shared_thread_id}/messages`)
  expect(new Set(channelReads)).toEqual(
    new Set([
      `/api/pilot/channels/threads/${first.shared_thread_id}/messages`,
      `/api/pilot/channels/threads/${second.shared_thread_id}/messages`,
    ]),
  )
})

test('an unbound conversation never offers or performs a channel relay', async ({ page }) => {
  test.setTimeout(90_000)
  const relayPosts: string[] = []
  const pilotTaskPosts: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (request.method() === 'POST' && path.endsWith('/relay')) relayPosts.push(path)
    if (request.method() === 'POST' && path === '/api/pilot/tasks') {
      pilotTaskPosts.push(request.postData() ?? '')
    }
  })

  await unlockOwner(page)
  await openThreads(page)
  await page.getByTestId('thread-new').click()
  await page.getByRole('dialog').getByRole('button', { name: 'Create conversation' }).click()
  const conversation = page.getByTestId('thread-conversation')
  await expect(conversation.getByTestId('thread-composer')).toBeVisible()
  // No verified binding: no relay line, no audience claim.
  await expect(conversation.getByTestId('composer-destination')).not.toContainText('Relays to')

  const marker = `plain thread ${Date.now().toString(36)}`
  await conversation.getByTestId('thread-composer').fill(marker)
  await conversation.getByTestId('thread-composer').press('Enter')

  await expect.poll(() => pilotTaskPosts.length, { timeout: 15_000 }).toBe(1)
  expect(pilotTaskPosts[0]).toContain(marker)
  expect(relayPosts).toEqual([])
})

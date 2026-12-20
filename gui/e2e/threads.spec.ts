/*
  R05 · Threads as the conversation home.

  Journeys run against the real prototype app (echo provider). Reads that
  must be deterministic (a 100-message thread) are answered by route mocks;
  every write still goes through the real server.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  directory: '[data-testid="thread-directory"]',
  conversation: '[data-testid="thread-conversation"]',
  transcript: '[data-testid="thread-transcript"]',
  composer: '[data-testid="thread-composer"]',
  send: '[data-testid="butler-send"]',
  filters: '[data-testid="thread-filters"]',
  actionsMenu: '[data-testid="thread-actions-menu"]',
  actionStatus: '[data-testid="thread-action-status"]',
  destination: '[data-testid="composer-destination"]',
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function createThreadViaApi(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `e2e-threads-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function openThreads(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Threads', exact: true }).click()
  await expect(page).toHaveURL(/\/threads/)
}

async function openThread(page: Page, title: string): Promise<void> {
  await page.locator(T.directory).getByText(title, { exact: true }).first().click()
  await expect(page).toHaveURL(/thread=/)
  await expect(page.locator(T.transcript)).toBeVisible()
}

test('one conversation home: searchable directory, reading measure and one composer', async ({
  page,
  isMobile,
}) => {
  const title = `E2E threads layout ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await openThreads(page)

  const directory = page.locator(T.directory)
  await expect(directory).toBeVisible()

  // Exactly one New conversation action, in every directory state.
  await expect(page.getByRole('button', { name: 'New conversation', exact: true })).toHaveCount(1)

  // Search stays visible; filters are an infrequent disclosure that names
  // itself as active when it is holding a non-default filter.
  await expect(directory.getByPlaceholder('Search threads')).toBeVisible()
  const filters = directory.locator(T.filters)
  await expect(filters).toBeVisible()
  await expect(filters.getByLabel('Visibility')).toBeHidden()
  await filters.locator('summary').click()
  await expect(filters.getByLabel('Visibility')).toBeVisible()
  await filters.getByRole('button', { name: 'Direct', exact: true }).click()
  await expect(filters.locator('summary')).toContainText('active')
  await filters.getByRole('button', { name: 'All', exact: true }).click()

  await openThread(page, title)

  // One composer: the Butler window is minimized on the Threads page, so no
  // second textarea or send handler exists.
  await expect(page.locator(`${T.composer}:visible`)).toHaveCount(1)
  await expect(page.locator('[data-testid="butler-composer"]:visible')).toHaveCount(0)

  // Recipient, privacy and destination are restated before send.
  const destination = page.locator(T.destination)
  await expect(destination).toContainText('To ')
  await expect(destination).toContainText(/thread|Privacy not reported/)

  if (isMobile) {
    // One pane at a time: the conversation takes the full width and Back
    // returns to the still-filtered directory.
    await expect(directory).toBeHidden()
    const box = await page.locator(T.conversation).boundingBox()
    const viewport = page.viewportSize()!
    expect(box).not.toBeNull()
    expect(box!.width).toBeGreaterThanOrEqual(viewport.width - 40)
    await page.getByRole('button', { name: 'Back to threads' }).first().click()
    await expect(directory).toBeVisible()
    await expect(page.locator(T.conversation)).toHaveCount(0)
  } else {
    // Directory stays within the planned 280–320 px; the conversation is a
    // centered 68–76 character measure.
    const directoryBox = await directory.boundingBox()
    expect(directoryBox).not.toBeNull()
    expect(directoryBox!.width).toBeGreaterThanOrEqual(280)
    expect(directoryBox!.width).toBeLessThanOrEqual(320)

    const measure = (await page.evaluate(`(() => {
      const element = document.querySelector('[data-testid="thread-conversation"]')
      const style = getComputedStyle(element)
      const probe = document.createElement('span')
      probe.style.position = 'absolute'
      probe.style.visibility = 'hidden'
      probe.style.fontSize = style.fontSize
      probe.style.fontFamily = style.fontFamily
      probe.textContent = '0'.repeat(100)
      document.body.appendChild(probe)
      const ch = probe.getBoundingClientRect().width / 100
      probe.remove()
      return { width: element.getBoundingClientRect().width, ch }
    })()`)) as { width: number; ch: number }
    expect(measure.ch).toBeGreaterThan(0)
    expect(measure.width / measure.ch).toBeGreaterThanOrEqual(68)
    expect(measure.width / measure.ch).toBeLessThanOrEqual(76)
  }
})

test('the thread actions menu is named for its thread and copies its link', async ({
  page,
  context,
}) => {
  const title = `E2E thread menu ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)
  await openThreads(page)
  await openThread(page, title)

  const trigger = page.getByRole('button', { name: `Thread actions for ${title}` })
  await expect(trigger).toBeVisible()
  await trigger.click()
  const menu = page.locator(T.actionsMenu)
  await expect(menu).toBeVisible()
  await expect(menu.getByRole('menuitem', { name: 'Copy link' })).toBeFocused()
  // Only supported actions are offered; destructive ones need a server
  // contract and confirmation that do not exist yet.
  await expect(menu.getByRole('menuitem')).toHaveCount(2)
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await expect(trigger).toBeFocused()

  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {
    origin: new URL(page.url()).origin,
  })
  await trigger.click()
  await menu.getByRole('menuitem', { name: 'Copy link' }).click()
  await expect(page.locator(T.actionStatus)).toContainText('Link copied')
  const clipboard = (await page.evaluate('navigator.clipboard.readText()')) as string
  expect(clipboard).toContain(`thread=${threadId}`)
})

test('a 100-message thread opens at the newest window and keeps the reading position', async ({
  page,
}) => {
  const title = `E2E threads paging ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)

  const row = (n: number) => ({
    id: `msg-${String(n).padStart(3, '0')}`,
    thread_id: threadId,
    role: 'user',
    content: `message ${String(n).padStart(3, '0')}`,
    author_kind: 'owner',
    created_at: '2026-12-15T00:00:00Z',
  })
  const rows = (from: number, to: number) =>
    Array.from({ length: to - from + 1 }, (_, index) => row(from + index))
  await page.route('**/api/pilot/threads/*/messages*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const cursor = new URL(route.request().url()).searchParams.get('older_cursor')
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify(
        cursor
          ? { messages: rows(1, 50), older_cursor: null }
          : { messages: rows(51, 100), older_cursor: 'older-1' },
      ),
    })
  })

  await openThreads(page)
  await openThread(page, title)
  const transcript = page.locator(T.transcript)
  await expect(transcript.getByText('message 100', { exact: true })).toBeVisible()
  await expect(transcript.getByText('message 001', { exact: true })).toHaveCount(0)

  // Opens on the newest message, not the top of the loaded window.
  const scroller = transcript.getByRole('log')
  await expect
    .poll(() =>
      scroller.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight),
    )
    .toBeLessThan(80)

  await scroller.evaluate((element) => {
    element.scrollTop = 120
  })
  const anchor = transcript.getByText('message 060', { exact: true })
  // Offset inside the scroll area, not the viewport: the header above the
  // scroller disappears when the last page loads and moves everything up.
  const offsetInScroller = async (): Promise<number> => {
    const [row, area] = await Promise.all([anchor.boundingBox(), scroller.boundingBox()])
    expect(row).not.toBeNull()
    expect(area).not.toBeNull()
    return row!.y - area!.y
  }
  const before = await offsetInScroller()
  await transcript.getByRole('button', { name: 'Load older messages' }).click()
  await expect(transcript.getByText('message 001', { exact: true })).toBeVisible()

  // Prepending older rows does not move the row the reader was looking at.
  const after = await offsetInScroller()
  expect(Math.abs(after - before)).toBeLessThanOrEqual(2)
  // The joined pages contain each canonical message exactly once.
  await expect(anchor).toHaveCount(1)
  await expect(transcript.getByRole('button', { name: 'Load older messages' })).toHaveCount(0)
})

test('a slow Butler reply arrives in the same conversation without a second composer', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const title = `E2E threads reply ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await openThreads(page)
  await openThread(page, title)

  const body = `delayed reply ${uniqueId()}`
  await page.locator(T.composer).fill(body)
  await page.locator(T.send).click()

  const transcript = page.locator(T.transcript)
  await expect(transcript.getByText(body, { exact: true })).toBeVisible({ timeout: 30_000 })
  // The echo provider's answer is written by the server after the turn; the
  // open conversation shows it once it lands.
  await expect(transcript.getByText(new RegExp(`E2E echo:.*${body}`)).first()).toBeVisible({
    timeout: 60_000,
  })
  await expect(page.locator(`${T.composer}:visible, [data-testid="butler-composer"]:visible`)).toHaveCount(1)
})

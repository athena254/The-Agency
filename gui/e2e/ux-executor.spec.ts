/*
  Trust: a transcript must keep the chosen recipient ("To:" on the owner
  bubble) separate from the agent that actually handled the message
  ("Handled by:" on the reply). The send uses the real echo provider; no
  executor fields are required for this assertion to hold, so it also covers
  legacy messages.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  launcher: '[data-testid="butler-launcher"]',
  window: '[data-testid="butler-window"]',
  header: '[data-testid="butler-header"]',
  directory: '[data-testid="butler-directory"]',
  transcript: '[data-testid="butler-transcript"]',
  composer: '[data-testid="butler-composer"]',
  send: '[data-testid="butler-send"]',
}

interface RosterAgent {
  id: string
  name: string
  revoked: boolean
  runtime_status: string | null
}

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

async function pickAgent(page: Page): Promise<RosterAgent> {
  const response = await page.request.get('/api/pilot/observe/agents', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { available: boolean; agents: RosterAgent[] }
  const agent = body.agents.find(
    (entry) =>
      !entry.revoked && !['offline', 'error', 'draining'].includes(entry.runtime_status ?? ''),
  )
  expect(agent, 'the server must report at least one eligible agent').toBeTruthy()
  return agent as RosterAgent
}

async function createDirectThread(page: Page, title: string, agentId: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: {
      request_id: `e2e-executor-${uniqueId()}`,
      title,
      kind: 'direct',
      participant_agent_ids: [agentId],
    },
  })
  expect(response.ok(), `direct thread creation must be real: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

test('the requested recipient and the actual executor stay distinct labels', async ({ page }) => {
  const agent = await pickAgent(page)
  const title = `E2E executor ${uniqueId()}`
  const threadId = await createDirectThread(page, title, agent.id)
  expect(threadId, 'direct thread creation must return a real server id').toMatch(/\S/)
  await signIn(page)

  await page.locator(T.launcher).click()
  const butler = page.locator(T.window)
  const directory = butler.locator(T.directory)
  if (!(await directory.isVisible())) {
    await butler.getByRole('button', { name: /^threads\b/i }).first().click()
  }
  await expect(directory).toBeVisible()
  await directory.getByText(title, { exact: true }).first().click()
  await expect(butler.locator(T.header)).toContainText(title)

  // The Direct composer's "To" select is the chosen recipient; its accessible
  // name and value must stay untouched by the executor work.
  await expect(butler.getByLabel('To', { exact: true })).toHaveValue(agent.id)

  const bodyText = `executor probe ${uniqueId()}`
  await butler.locator(T.composer).fill(bodyText)
  const receipt = page.waitForResponse(
    (response) => response.url().endsWith('/api/pilot/tasks') && response.request().method() === 'POST',
  )
  await butler.locator(T.send).click()
  const admitted = await receipt
  expect([200, 202], `task admission must succeed: ${admitted.status()}`).toContain(admitted.status())

  const transcript = butler.locator(T.transcript)
  const messageCard = transcript
    .getByRole('article', { name: 'Message from Owner' })
    .filter({ has: page.getByText(bodyText, { exact: true }) })
  await expect(messageCard).toBeVisible({ timeout: 20_000 })

  // Wave-1 U02: only the reply attributes an executor. The owner bubble names
  // the requested recipient ("To:") and never claims who handled it.
  const toLine = messageCard.locator('p').filter({ hasText: /^To:/ })
  await expect(toLine, 'the requested recipient stays a separate "To:" line').toHaveCount(1)
  await expect(
    messageCard.locator('p').filter({ hasText: /^Handled by:/ }),
    'the owner bubble must not claim an executor',
  ).toHaveCount(0)

  const requested = (await toLine.textContent()) ?? ''
  expect(requested, 'the "To:" label must still name a recipient').toMatch(/^To:\s*\S/)
  expect(
    requested.includes(agent.name) || requested.includes(agent.id),
    'direct turn: "To:" names the requested agent',
  ).toBe(true)

  // The assistant reply keeps the executor attribution: requested-vs-actual
  // stay distinct labels, even for legacy rows with no executor fields.
  const replyCard = messageCard
    .locator('xpath=../following-sibling::li[1]')
    .getByRole('article')
  await expect(replyCard, 'the assistant reply renders after the owner turn').toHaveCount(1, {
    timeout: 20_000,
  })
  const handledLine = replyCard.locator('p').filter({ hasText: /^Handled by:/ })
  await expect(handledLine, 'the actual executor gets its own line').toHaveCount(1)

  const handled = (await handledLine.textContent()) ?? ''
  expect(handled, 'the "Handled by:" label must always resolve to someone').toMatch(
    /^Handled by:\s*\S/,
  )
  // MC-P0 direct-turn honesty: the actual executor is reported separately —
  // an explicit unknown when the server sent no executor metadata, never
  // the author (Owner) or the requested recipient presented as "actual".
  expect(handled, 'direct turn: author is never claimed as executor').not.toMatch(
    /Handled by:\s*Owner\b/,
  )
  if (/Unknown/.test(handled)) {
    expect(handled, 'direct turn: unknown executor does not claim the recipient ran it').not.toContain(
      agent.name,
    )
  }
  // Distinct labels, not a renamed "To:" line — the executor must never be
  // presented as if it were the chosen recipient.
  expect(handled).not.toBe(requested)
})

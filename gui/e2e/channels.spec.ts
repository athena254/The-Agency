import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const TITLE = 'E2E channel thread'

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function signInOwner(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

test('verified channel thread appears, loads via channel messages, and relays sends', async ({
  page,
}) => {
  // Seed + sign-in + relay + readback poll on contended CI hardware.
  test.setTimeout(90_000)
  const pilotTaskPosts: string[] = []
  page.on('request', (request) => {
    if (
      request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/pilot/tasks'
    ) {
      pilotTaskPosts.push(request.postData() ?? '')
    }
  })

  // Seed a real pilot thread + verified browser binding through the
  // test-only fixture endpoint (owner bearer + CSRF, like other journeys).
  const seed = await page.request.post('/api/e2e/seed-workspace-channel', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: {},
  })
  expect(seed.ok(), `channel seed must succeed: ${seed.status()}`).toBeTruthy()
  const seeded = (await seed.json()) as { thread_id: string; shared_thread_id: string }

  await signInOwner(page)
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Threads', exact: true }).click()
  await expect(page).toHaveURL(/\/threads/)

  // Verified channel thread is grouped into the directory; channel state is
  // an infrequent diagnostic behind its own disclosure.
  const directory = page.getByTestId('thread-directory')
  await expect(directory.getByText(TITLE, { exact: true }).first()).toBeVisible()
  const diagnostics = directory.getByTestId('thread-channel-diagnostics')
  await expect(diagnostics).toBeVisible()
  await diagnostics.locator('summary').click()
  await expect(directory.getByTestId('channel-notice')).toContainText(/Browser · Verified/)
  await expect(directory.getByTestId('thread-channel').first()).toContainText('Verified binding')

  // Open it: the transcript must come from the channel messages endpoint.
  const channelMessages = page.waitForResponse(
    (response) =>
      response.url().includes(`/api/pilot/channels/threads/${seeded.shared_thread_id}/messages`) &&
      response.request().method() === 'GET',
  )
  await directory.getByText(TITLE, { exact: true }).first().click()
  await expect(page.getByTestId('thread-transcript')).toBeVisible()
  expect((await channelMessages).ok()).toBeTruthy()
  await expect(page.getByTestId('composer-destination')).toContainText(/Relays to the verified/)

  // Sending relays via the channel endpoint with the exact relay payload.
  const bodyText = `relay via channel ${Date.now().toString(36)}`
  await page.getByTestId('thread-composer').fill(bodyText)
  const relay = page.waitForResponse(
    (response) =>
      response.url().includes(`/api/pilot/channels/threads/${seeded.shared_thread_id}/relay`) &&
      response.request().method() === 'POST',
  )
  await page.getByTestId('butler-send').click()
  const relayResponse = await relay
  expect([200, 202]).toContain(relayResponse.status())
  const relayBody = JSON.parse(relayResponse.request().postData() ?? '{}') as Record<
    string,
    unknown
  >
  expect(Object.keys(relayBody).sort()).toEqual(['message', 'request_id'])
  expect(relayBody.message).toBe(bodyText)

  // The normal pilot submit path was not used from the browser, and the
  // relayed message lands in the channel transcript.
  expect(pilotTaskPosts).toEqual([])
  await expect
    .poll(async () => {
      const response = await page.request.get(
        `/api/pilot/channels/threads/${seeded.shared_thread_id}/messages`,
        { headers: { Authorization: `Bearer ${OWNER_TOKEN}` } },
      )
      if (!response.ok()) return false
      const body = (await response.json()) as {
        messages: { role: string; content: string }[]
      }
      return body.messages.some(
        (message) => message.role === 'user' && message.content === bodyText,
      )
    }, { timeout: 30_000 })
    .toBe(true)
  await expect(page.getByTestId('thread-transcript').getByText(bodyText, { exact: true }).first()).toBeVisible()
})

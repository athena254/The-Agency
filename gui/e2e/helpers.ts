/*
  Shared E2E helpers. The prototype app serves the console at
  /mission-control (the legacy chat UI owns `/`), so every journey
  navigates through this helper.
*/

import { expect, type Page } from '@playwright/test'

export const MC = '/mission-control'

export async function gotoMC(page: Page, route = '/'): Promise<void> {
  await page.goto(`${MC}${route === '/' ? '' : route}`, { waitUntil: 'domcontentloaded' })
  await expect(page.getByRole('main')).toBeVisible()
}

/**
 * Wait for an owner-token Save to be accepted.
 *
 * A fresh unlock (no token was in memory) returns to the remembered route by
 * design (Settings.tsx `takeMcRoute`), which can pre-empt the "Token set for
 * this session" confirmation. Leaving Settings therefore also proves the
 * capabilities read accepted the token; a rejection stays on Settings with
 * "Token rejected" and never satisfies this.
 */
export async function expectTokenAccepted(page: Page): Promise<void> {
  await expect
    .poll(
      async () => {
        if (page.url().includes('/settings')) {
          return (await page.getByText('Token set for this session').count()) > 0
        }
        return true
      },
      { timeout: 15_000 },
    )
    .toBe(true)
}

/**
 * Console hygiene guard for the shell journeys.
 *
 * Human workspace queries are gated on a human cookie session (see
 * src/api/conversation.ts), so a signed-out console makes no workspace
 * request at all and expects no 401. Any 401 response or console error,
 * including one from an authenticated endpoint called while signed out, is
 * reported, never filtered.
 */
const INTENTIONAL_UNAUTHENTICATED_PROBES: readonly string[] = []
const UNAUTHORIZED_CONSOLE_MESSAGE =
  'Failed to load resource: the server responded with a status of 401 (Unauthorized)'

interface ConsoleError {
  text: string
  path: string | null
}

function pathOf(url: string): string | null {
  if (!url) return null
  try {
    return new URL(url).pathname
  } catch {
    return null
  }
}

export function watchConsole(page: Page) {
  const consoleErrors: ConsoleError[] = []
  const unauthorizedPaths = new Set<string>()
  page.on('console', (message) => {
    if (message.type() === 'error') {
      consoleErrors.push({ text: message.text(), path: pathOf(message.location().url) })
    }
  })
  page.on('response', (response) => {
    if (response.status() === 401) unauthorizedPaths.add(pathOf(response.url()) ?? response.url())
  })
  return {
    assertClean(): void {
      expect(
        [...unauthorizedPaths].sort(),
        '401 responses must be only the intentional unauthenticated workspace sign-in probe',
      ).toEqual([...INTENTIONAL_UNAUTHENTICATED_PROBES].sort())
      const unexpected = consoleErrors.filter(
        (error) =>
          !(
            error.text === UNAUTHORIZED_CONSOLE_MESSAGE &&
            error.path !== null &&
            (INTENTIONAL_UNAUTHENTICATED_PROBES as readonly string[]).includes(error.path)
          ),
      )
      expect(
        unexpected.map((error) => `${error.path ?? '(no URL)'}: ${error.text}`),
        'no console error outside the intentional unauthenticated probes',
      ).toEqual([])
    },
  }
}

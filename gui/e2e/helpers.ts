/*
  Shared E2E helpers. The prototype app serves the console at
  /mission-control (the legacy chat UI owns `/`), so every journey
  navigates through this helper.
*/

import { expect, type Page } from '@playwright/test'

export const MC = '/mission-control'

export async function gotoMC(page: Page, route = '/'): Promise<void> {
  await page.goto(`${MC}${route === '/' ? '' : route}`)
  // The shell is rendered when the sidebar brand appears.
  await expect(page.locator('aside').first()).toContainText('Mission Control')
}

/**
 * Console hygiene guard for the shell journeys.
 *
 * `GET /api/workspaces` is deliberately requested without the owner bearer:
 * human workspaces use a separate cookie session, so a signed-out console is
 * expected to receive a 401 there (see src/api/conversation.ts). Chromium
 * reports that 401 as a generic console error, so every such message is
 * attributed by the exact URL in its console location — not by a global
 * allowance. Any other 401 response or console error, including one from an
 * authenticated endpoint called while signed out, is reported, never filtered.
 */
const INTENTIONAL_UNAUTHENTICATED_PROBES = ['/api/workspaces'] as const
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

/*
  Playwright configuration for Mission Control.

  The E2E suite runs against the real prototype app (loopback, echo LLM
  provider) so journeys exercise actual endpoints and honesty states —
  never mocks. The backend command mirrors the documented run recipe:

    PYTHONPATH=src <venv-python> -m uvicorn agency.prototype.e2e_app:create_e2e_app \
      --factory --host 127.0.0.1 --port 8211

  AGENCY_PYTHON overrides the interpreter (worktrees reuse the main
  checkout's .venv, where the relative default does not exist). The static
  bundle is committed, so the tests can also run against `vite dev`; here we
  serve the FastAPI app directly at /mission-control like production does.

  Each browser project gets its own port and its own AGENCY_E2E_DATA_DIR so
  durable records and the owner's five-requests-per-hour quota are isolated
  between desktop and mobile, and each fresh server starts with a clean
  fixture instead of reusing stale records from a previous run.
*/

import { defineConfig, devices } from '@playwright/test'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(HERE, '..')
const PYTHON =
  process.env.AGENCY_PYTHON ?? path.resolve(HERE, '..', '.venv', 'Scripts', 'python.exe')
const DESKTOP_PORT = Number(process.env.AGENCY_E2E_PORT ?? 8211)
const MOBILE_PORT = Number(process.env.AGENCY_E2E_MOBILE_PORT ?? DESKTOP_PORT + 1)
const GOVERNED_DESKTOP_PORT = Math.max(DESKTOP_PORT, MOBILE_PORT) + 1
const GOVERNED_MOBILE_PORT = GOVERNED_DESKTOP_PORT + 1
const governedJourney = /keeps governed evidence across reload and expiry/
const retryJourney = /retry after an ambiguous response reuses the exact request ID and body/
const isolatedJourneys = /keeps governed evidence across reload and expiry|retry after an ambiguous response reuses the exact request ID and body/
const RETRY_DESKTOP_PORT = GOVERNED_MOBILE_PORT + 1
const RETRY_MOBILE_PORT = RETRY_DESKTOP_PORT + 1
const UX_DESKTOP_PORT = RETRY_MOBILE_PORT + 1
const UX_MOBILE_PORT = UX_DESKTOP_PORT + 1
const isolatedUX = /ux-(a11y|executor)\.spec\.ts$/
const CORE_DESKTOP_PORT = UX_MOBILE_PORT + 1
const CORE_MOBILE_PORT = CORE_DESKTOP_PORT + 1
const isolatedCore = /unified-core\.spec\.ts$/
const DASHBOARD_DESKTOP_PORT = CORE_MOBILE_PORT + 1
const DASHBOARD_MOBILE_PORT = DASHBOARD_DESKTOP_PORT + 1
const isolatedDashboard = /dashboard-hero\.spec\.ts$/
// The Tasks board journey seeds 100+ planning items and asserts loaded-window
// counts, so it gets its own server pair instead of sharing another spec's data.
const TASKS_DESKTOP_PORT = DASHBOARD_MOBILE_PORT + 1
const TASKS_MOBILE_PORT = TASKS_DESKTOP_PORT + 1
const isolatedTasks = /tasks-board\.spec\.ts$/
// The factory journeys submit and claim real Forge jobs; a dedicated pair
// keeps their queue and dispatch receipt away from operate.spec.ts.
const FACTORY_DESKTOP_PORT = TASKS_MOBILE_PORT + 1
const FACTORY_MOBILE_PORT = FACTORY_DESKTOP_PORT + 1
const isolatedFactory = /factory-flow\.spec\.ts$/
// The registry catalogue seeds real skill versions and asserts a fresh empty
// registry first, so it gets its own server pair like dashboard.
const REGISTRY_DESKTOP_PORT = FACTORY_MOBILE_PORT + 1
const REGISTRY_MOBILE_PORT = REGISTRY_DESKTOP_PORT + 1
const isolatedRegistry = /registry-data\.spec\.ts$/
const AGENTS_DESKTOP_PORT = REGISTRY_MOBILE_PORT + 1
const AGENTS_MOBILE_PORT = AGENTS_DESKTOP_PORT + 1
const isolatedAgents = /unified-agents\.spec\.ts$/
const WORKSPACE_DESKTOP_PORT = AGENTS_MOBILE_PORT + 1
const WORKSPACE_MOBILE_PORT = WORKSPACE_DESKTOP_PORT + 1
const isolatedWorkspace = /unified-workspace\.spec\.ts$/
// The Pilot-parity journeys submit real owner tasks and calculations, so they
// own their server pair (and its five-request owner quota) like the others.
const PILOT_DESKTOP_PORT = WORKSPACE_MOBILE_PORT + 1
const PILOT_MOBILE_PORT = PILOT_DESKTOP_PORT + 1
const isolatedPilot = /unified-pilot\.spec\.ts$/
// The R16 inventory walks every route in locked and unlocked states and
// asserts an empty-registry baseline, so it owns its server pair (and quota).
const INVENTORY_DESKTOP_PORT = PILOT_MOBILE_PORT + 1
const INVENTORY_MOBILE_PORT = INVENTORY_DESKTOP_PORT + 1
const isolatedInventory = /control-inventory\.spec\.ts$/
// These multi-turn runs consume the remaining owner quota after Butler
// and Calculator. Give them a fresh store per device, preserving the limits.
const COLLAB_DESKTOP_PORT = INVENTORY_MOBILE_PORT + 1
const COLLAB_MOBILE_PORT = COLLAB_DESKTOP_PORT + 1
const isolatedCollaboration = /collaboration\.spec\.ts$/
const RUN_ID = `${process.pid}-${Date.now()}`
const baseURL = (port: number) => `http://127.0.0.1:${port}`

function webServer(port: number, project: string) {
  return {
    command: `"${PYTHON}" -m uvicorn agency.prototype.e2e_app:create_e2e_app --factory --host 127.0.0.1 --port ${port}`,
    url: `${baseURL(port)}/api/health`,
    reuseExistingServer: true,
    timeout: 60_000,
    cwd: ROOT,
    env: {
      PYTHONPATH: 'src',
      AGENCY_LLM_PROVIDER: 'echo',
      AGENCY_BOARD_ENABLED: '1',
      AGENCY_LLM_MODEL: 'echo',
      PYTHONIOENCODING: 'utf-8',
      AGENCY_E2E_DATA_DIR: path.join(os.tmpdir(), `agency-e2e-${project}-${RUN_ID}`),
    },
  }
}

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  fullyParallel: false,
  retries: 0,
  reporter: [['list']],
  use: {
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'desktop', grepInvert: isolatedJourneys, testIgnore: [isolatedUX, isolatedCore, isolatedDashboard, isolatedTasks, isolatedFactory, isolatedRegistry, isolatedPilot, isolatedAgents, isolatedWorkspace, isolatedInventory, isolatedCollaboration], use: { ...devices['Desktop Chrome'], baseURL: baseURL(DESKTOP_PORT) } },
    { name: 'mobile', grepInvert: isolatedJourneys, testIgnore: [isolatedUX, isolatedCore, isolatedDashboard, isolatedTasks, isolatedFactory, isolatedRegistry, isolatedPilot, isolatedAgents, isolatedWorkspace, isolatedInventory, isolatedCollaboration], use: { ...devices['Pixel 7'], baseURL: baseURL(MOBILE_PORT) } },
    { name: 'governed-desktop', grep: governedJourney, use: { ...devices['Desktop Chrome'], baseURL: baseURL(GOVERNED_DESKTOP_PORT) } },
    { name: 'governed-mobile', grep: governedJourney, use: { ...devices['Pixel 7'], baseURL: baseURL(GOVERNED_MOBILE_PORT) } },
    { name: 'retry-desktop', grep: retryJourney, use: { ...devices['Desktop Chrome'], baseURL: baseURL(RETRY_DESKTOP_PORT) } },
    { name: 'retry-mobile', grep: retryJourney, use: { ...devices['Pixel 7'], baseURL: baseURL(RETRY_MOBILE_PORT) } },
    { name: 'ux-desktop', testMatch: isolatedUX, use: { ...devices['Desktop Chrome'], baseURL: baseURL(UX_DESKTOP_PORT) } },
    { name: 'ux-mobile', testMatch: isolatedUX, use: { ...devices['Pixel 7'], baseURL: baseURL(UX_MOBILE_PORT) } },
    { name: 'core-desktop', testMatch: isolatedCore, use: { ...devices['Desktop Chrome'], baseURL: baseURL(CORE_DESKTOP_PORT) } },
    { name: 'core-mobile', testMatch: isolatedCore, use: { ...devices['Pixel 7'], baseURL: baseURL(CORE_MOBILE_PORT) } },
    // The Dashboard hero journeys seed their own records and assert the fresh
    // empty state first, so they get their own server pair like ux/core.
    { name: 'dashboard-desktop', testMatch: isolatedDashboard, use: { ...devices['Desktop Chrome'], baseURL: baseURL(DASHBOARD_DESKTOP_PORT) } },
    { name: 'dashboard-mobile', testMatch: isolatedDashboard, use: { ...devices['Pixel 7'], baseURL: baseURL(DASHBOARD_MOBILE_PORT) } },
    { name: 'tasks-desktop', testMatch: isolatedTasks, use: { ...devices['Desktop Chrome'], baseURL: baseURL(TASKS_DESKTOP_PORT) } },
    { name: 'tasks-mobile', testMatch: isolatedTasks, use: { ...devices['Pixel 7'], baseURL: baseURL(TASKS_MOBILE_PORT) } },
    // Factory journeys claim real jobs, so they own their queue and receipt.
    { name: 'factory-desktop', testMatch: isolatedFactory, use: { ...devices['Desktop Chrome'], baseURL: baseURL(FACTORY_DESKTOP_PORT) } },
    { name: 'factory-mobile', testMatch: isolatedFactory, use: { ...devices['Pixel 7'], baseURL: baseURL(FACTORY_MOBILE_PORT) } },
    // The registry catalogue seeds real skill versions and asserts the fresh
    // empty registry first.
    { name: 'registry-desktop', testMatch: isolatedRegistry, use: { ...devices['Desktop Chrome'], baseURL: baseURL(REGISTRY_DESKTOP_PORT) } },
    { name: 'registry-mobile', testMatch: isolatedRegistry, use: { ...devices['Pixel 7'], baseURL: baseURL(REGISTRY_MOBILE_PORT) } },
    { name: 'agents-desktop', testMatch: isolatedAgents, use: { ...devices['Desktop Chrome'], baseURL: baseURL(AGENTS_DESKTOP_PORT) } },
    { name: 'agents-mobile', testMatch: isolatedAgents, use: { ...devices['Pixel 7'], baseURL: baseURL(AGENTS_MOBILE_PORT) } },
    { name: 'workspace-desktop', testMatch: isolatedWorkspace, use: { ...devices['Desktop Chrome'], baseURL: baseURL(WORKSPACE_DESKTOP_PORT) } },
    { name: 'workspace-mobile', testMatch: isolatedWorkspace, use: { ...devices['Pixel 7'], baseURL: baseURL(WORKSPACE_MOBILE_PORT) } },
    { name: 'pilot-desktop', testMatch: isolatedPilot, use: { ...devices['Desktop Chrome'], baseURL: baseURL(PILOT_DESKTOP_PORT) } },
    { name: 'pilot-mobile', testMatch: isolatedPilot, use: { ...devices['Pixel 7'], baseURL: baseURL(PILOT_MOBILE_PORT) } },
    // The R16 inventory asserts the empty fixture baseline on every route.
    { name: 'inventory-desktop', testMatch: isolatedInventory, use: { ...devices['Desktop Chrome'], baseURL: baseURL(INVENTORY_DESKTOP_PORT) } },
    { name: 'inventory-mobile', testMatch: isolatedInventory, use: { ...devices['Pixel 7'], baseURL: baseURL(INVENTORY_MOBILE_PORT) } },
    { name: 'collaboration-desktop', testMatch: isolatedCollaboration, grepInvert: isolatedJourneys, use: { ...devices['Desktop Chrome'], baseURL: baseURL(COLLAB_DESKTOP_PORT) } },
    { name: 'collaboration-mobile', testMatch: isolatedCollaboration, grepInvert: isolatedJourneys, use: { ...devices['Pixel 7'], baseURL: baseURL(COLLAB_MOBILE_PORT) } },
  ],
  webServer: [
    webServer(DESKTOP_PORT, 'desktop'),
    webServer(MOBILE_PORT, 'mobile'),
    // The multi-turn journey needs a fresh owner quota on each device.
    webServer(GOVERNED_DESKTOP_PORT, 'governed-desktop'),
    webServer(GOVERNED_MOBILE_PORT, 'governed-mobile'),
    webServer(RETRY_DESKTOP_PORT, 'retry-desktop'),
    webServer(RETRY_MOBILE_PORT, 'retry-mobile'),
    // These journeys consume owner quota and seed a queued Forge job.
    webServer(UX_DESKTOP_PORT, 'ux-desktop'),
    webServer(UX_MOBILE_PORT, 'ux-mobile'),
    // The continuity journey reads back one admitted Butler turn while other
    // specs run; a dedicated server keeps its records and worker uncontended.
    webServer(CORE_DESKTOP_PORT, 'core-desktop'),
    webServer(CORE_MOBILE_PORT, 'core-mobile'),
    webServer(DASHBOARD_DESKTOP_PORT, 'dashboard-desktop'),
    webServer(DASHBOARD_MOBILE_PORT, 'dashboard-mobile'),
    webServer(TASKS_DESKTOP_PORT, 'tasks-desktop'),
    webServer(TASKS_MOBILE_PORT, 'tasks-mobile'),
    webServer(FACTORY_DESKTOP_PORT, 'factory-desktop'),
    webServer(FACTORY_MOBILE_PORT, 'factory-mobile'),
    webServer(REGISTRY_DESKTOP_PORT, 'registry-desktop'),
    webServer(REGISTRY_MOBILE_PORT, 'registry-mobile'),
    webServer(AGENTS_DESKTOP_PORT, 'agents-desktop'),
    webServer(AGENTS_MOBILE_PORT, 'agents-mobile'),
    webServer(WORKSPACE_DESKTOP_PORT, 'workspace-desktop'),
    webServer(WORKSPACE_MOBILE_PORT, 'workspace-mobile'),
    webServer(PILOT_DESKTOP_PORT, 'pilot-desktop'),
    webServer(PILOT_MOBILE_PORT, 'pilot-mobile'),
    webServer(INVENTORY_DESKTOP_PORT, 'inventory-desktop'),
    webServer(INVENTORY_MOBILE_PORT, 'inventory-mobile'),
    webServer(COLLAB_DESKTOP_PORT, 'collaboration-desktop'),
    webServer(COLLAB_MOBILE_PORT, 'collaboration-mobile'),
  ],
})

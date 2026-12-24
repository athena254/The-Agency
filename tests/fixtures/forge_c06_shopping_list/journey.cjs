#!/usr/bin/env node
/*
  C06 browser journey - test what the user sees.

  Drives the local shopping-list fixture (index.html + app.js) in real
  Chromium through the existing Node Playwright install, at a desktop and a
  mobile viewport, with keyboard-only operation:

    add "milk" -> reload persists -> mark complete -> delete

  Then deliberately breaks persistence (Storage.setItem becomes a no-op
  before the app loads) and observes that the item does NOT survive a
  reload. That expected failure is reported as evidence, never hidden.

  Screenshots and console errors are written to FORGE_C06_EVIDENCE_DIR, an
  evaluator-only temp directory outside the project tree. Missing
  browser/package is a hard failure, never a skip.

  Usage:
    node journey.cjs

  Environment:
    AGENCY_PLAYWRIGHT_MODULE  path to the existing @playwright/test package
    FORGE_C06_EVIDENCE_DIR    evidence output directory (required)
*/

'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const FIXTURE_DIR = __dirname;
const EVIDENCE_DIR = process.env.FORGE_C06_EVIDENCE_DIR;
if (!EVIDENCE_DIR) {
  console.error('FORGE_C06_EVIDENCE_DIR is required: evidence must not land in the project tree');
  process.exit(2);
}
fs.mkdirSync(EVIDENCE_DIR, { recursive: true });

function loadPlaywright() {
  const explicit = process.env.AGENCY_PLAYWRIGHT_MODULE;
  try {
    return explicit ? require(explicit) : require('@playwright/test');
  } catch (error) {
    console.error(`Playwright is not available${explicit ? ` at ${explicit}` : ''}: ${error.message}`);
    console.error('The browser journey cannot run - missing browser means missing evidence.');
    process.exit(2);
  }
}

const { chromium, devices } = loadPlaywright();

const evidence = {
  startedAt: new Date().toISOString(),
  ok: false,
  profiles: {},
  persistenceBreak: {},
  consoleErrors: {},
  screenshots: [],
};

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
};

function startFixtureServer() {
  const server = http.createServer((request, response) => {
    const url = new URL(request.url ?? '/', 'http://127.0.0.1');
    const name = decodeURIComponent(url.pathname === '/' ? 'index.html' : url.pathname.slice(1));
    const file = path.resolve(FIXTURE_DIR, name);
    if (
      !file.startsWith(FIXTURE_DIR + path.sep) ||
      !fs.existsSync(file) ||
      !fs.statSync(file).isFile()
    ) {
      response.writeHead(404).end('not found');
      return;
    }
    response.writeHead(200, {
      'content-type': CONTENT_TYPES[path.extname(file)] ?? 'application/octet-stream',
    });
    fs.createReadStream(file).pipe(response);
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      resolve({ server, origin: `http://127.0.0.1:${server.address().port}` });
    });
  });
}

function watchPage(page, sink) {
  page.on('console', (message) => {
    if (message.type() === 'error') sink.push(`console: ${message.text()}`);
  });
  page.on('pageerror', (error) => sink.push(`pageerror: ${error.message}`));
}

async function screenshot(page, name) {
  const file = path.join(EVIDENCE_DIR, name);
  await page.screenshot({ path: file, fullPage: true });
  evidence.screenshots.push(file);
}

async function safeScreenshot(page, name) {
  try {
    await screenshot(page, name);
  } catch {
    /* the page may already be unusable; the primary error is what matters */
  }
}

async function expectVisible(locator, label) {
  await locator.waitFor({ state: 'visible', timeout: 10_000 });
  assert.equal(await locator.isVisible(), true, `${label} must be visible`);
}

async function expectDetached(locator, label) {
  await locator.waitFor({ state: 'detached', timeout: 10_000 });
  assert.equal(await locator.count(), 0, `${label} must be gone`);
}

async function focusedControl(page) {
  return page.evaluate(
    () =>
      document.activeElement?.dataset?.testid ??
      document.activeElement?.id ??
      document.activeElement?.tagName,
  );
}

async function assertInsideViewport(page, profile) {
  const viewport = page.viewportSize();
  assert.ok(viewport, `${profile}: viewport size is known`);
  const horizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  assert.ok(
    horizontalOverflow <= 0,
    `${profile}: page must not scroll horizontally (overflow ${horizontalOverflow}px)`,
  );
  for (const testId of ['item-milk', 'complete-milk', 'delete-milk']) {
    const box = await page.getByTestId(testId).boundingBox();
    assert.ok(box, `${profile}: ${testId} has a layout box`);
    assert.ok(box.x >= -0.5, `${profile}: ${testId} starts inside the viewport (x=${box.x})`);
    assert.ok(
      box.x + box.width <= viewport.width + 0.5,
      `${profile}: ${testId} ends inside the viewport (right=${box.x + box.width}, width=${viewport.width})`,
    );
  }
}

async function runProfile(browser, origin, profile, contextOptions) {
  const consoleErrors = [];
  evidence.consoleErrors[profile] = consoleErrors;
  const context = await browser.newContext(contextOptions);
  const page = await context.newPage();
  watchPage(page, consoleErrors);
  try {
    await page.goto(origin, { waitUntil: 'domcontentloaded' });
    await expectVisible(page.getByRole('heading', { name: 'Shopping list' }), `${profile}: heading`);
    await expectVisible(page.getByTestId('empty-state'), `${profile}: initial empty state`);

    // Keyboard only: Tab reaches the input, the user types and submits.
    await page.keyboard.press('Tab');
    assert.equal(await focusedControl(page), 'new-item', `${profile}: Tab reaches the new-item input`);
    await page.keyboard.type('milk');
    await page.keyboard.press('Enter');
    const item = page.getByTestId('item-milk');
    await expectVisible(item, `${profile}: milk added`);
    assert.match((await item.textContent()) ?? '', /milk/i, `${profile}: added row shows milk`);
    assert.equal(
      await page.getByTestId('complete-milk').isChecked(),
      false,
      `${profile}: fresh item is not complete`,
    );
    await assertInsideViewport(page, profile);
    await screenshot(page, `${profile}-01-added.png`);

    // Reload: localStorage must bring the item back.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expectVisible(page.getByTestId('item-milk'), `${profile}: milk survives reload`);
    assert.equal(
      await page.getByTestId('empty-state').isVisible(),
      false,
      `${profile}: empty state stays hidden while an item exists`,
    );
    await screenshot(page, `${profile}-02-persisted.png`);

    // Keyboard only: Tab reaches the checkbox, Space marks it complete.
    await page.keyboard.press('Tab'); // input
    await page.keyboard.press('Tab'); // Add button
    await page.keyboard.press('Tab'); // checkbox
    assert.equal(await focusedControl(page), 'complete-milk', `${profile}: Tab reaches the checkbox`);
    await page.keyboard.press('Space');
    assert.equal(
      await page.getByTestId('complete-milk').isChecked(),
      true,
      `${profile}: Space marks the item complete`,
    );
    assert.match(
      (await item.getAttribute('class')) ?? '',
      /done/,
      `${profile}: completed row is visibly marked done`,
    );
    await screenshot(page, `${profile}-03-completed.png`);

    // Keyboard only: Tab reaches Delete, Enter removes the item.
    await page.keyboard.press('Tab');
    assert.equal(await focusedControl(page), 'delete-milk', `${profile}: Tab reaches Delete`);
    await page.keyboard.press('Enter');
    await expectDetached(page.getByTestId('item-milk'), `${profile}: milk deleted`);
    await expectVisible(page.getByTestId('empty-state'), `${profile}: empty state returns`);
    await screenshot(page, `${profile}-04-deleted.png`);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expectVisible(page.getByTestId('empty-state'), `${profile}: deletion survives reload`);

    assert.deepEqual(consoleErrors, [], `${profile}: no console errors during the journey`);
    evidence.profiles[profile] = { ok: true, viewport: page.viewportSize() };
  } catch (error) {
    evidence.profiles[profile] = { ok: false, error: error.message };
    await safeScreenshot(page, `${profile}-00-failed.png`);
    throw error;
  } finally {
    await context.close();
  }
}

async function runPersistenceBreak(browser, origin, profile, contextOptions) {
  const key = `${profile}-persistence-break`;
  const consoleErrors = [];
  evidence.consoleErrors[key] = consoleErrors;
  const context = await browser.newContext(contextOptions);
  // Deliberately break persistence before any app script runs: storage
  // writes silently do nothing, so the UI works for this page load but
  // nothing survives a reload.
  await context.addInitScript(() => {
    Storage.prototype.setItem = function setItem() {
      /* deliberately broken persistence */
    };
  });
  const page = await context.newPage();
  watchPage(page, consoleErrors);
  try {
    await page.goto(origin, { waitUntil: 'domcontentloaded' });
    await page.getByLabel('New item').fill('milk');
    await page.getByRole('button', { name: 'Add' }).click();
    await expectVisible(page.getByTestId('item-milk'), `${key}: milk shown before reload`);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expectVisible(page.getByTestId('empty-state'), `${key}: empty state after reload`);
    const itemSurvivedReload = (await page.getByTestId('item-milk').count()) > 0;
    assert.equal(
      itemSurvivedReload,
      false,
      `${key}: broken persistence must lose the item on reload but it survived`,
    );
    await screenshot(page, `${profile}-05-persistence-break.png`);
    assert.deepEqual(consoleErrors, [], `${key}: no console errors during the persistence break`);
    evidence.persistenceBreak[profile] = {
      ok: true,
      observed: true,
      itemSurvivedReload,
      note: 'Storage.setItem was a no-op; milk was visible before reload and gone after it.',
    };
  } catch (error) {
    evidence.persistenceBreak[profile] = { ok: false, error: error.message };
    await safeScreenshot(page, `${profile}-05-persistence-break-failed.png`);
    throw error;
  } finally {
    await context.close();
  }
}

async function main() {
  const { server, origin } = await startFixtureServer();
  let browser;
  try {
    try {
      browser = await chromium.launch();
    } catch (error) {
      console.error(`Chromium could not launch: ${String(error.message).split('\n')[0]}`);
      console.error(
        'Install browsers with `npx playwright install chromium` - missing browser means missing evidence.',
      );
      process.exitCode = 2;
      return;
    }
    const profiles = {
      desktop: { viewport: { width: 1280, height: 720 } },
      mobile: devices['Pixel 7'],
    };
    for (const [profile, options] of Object.entries(profiles)) {
      await runProfile(browser, origin, profile, options);
    }
    for (const [profile, options] of Object.entries(profiles)) {
      await runPersistenceBreak(browser, origin, profile, options);
    }
    evidence.ok = true;
  } finally {
    if (browser) await browser.close();
    await new Promise((resolve) => server.close(resolve));
    evidence.finishedAt = new Date().toISOString();
    fs.writeFileSync(
      path.join(EVIDENCE_DIR, 'summary.json'),
      `${JSON.stringify(evidence, null, 2)}\n`,
    );
    console.log(`C06 browser journey evidence: ${EVIDENCE_DIR}`);
    console.log(
      `screenshots: ${evidence.screenshots.length}, profiles: ${Object.keys(evidence.profiles).length}, ` +
        `persistence-break observed: ${Object.values(evidence.persistenceBreak).every((entry) => entry.observed === true)}`,
    );
  }
}

main().catch((error) => {
  console.error(`C06 browser journey FAILED: ${error.message}`);
  process.exitCode = 1;
});

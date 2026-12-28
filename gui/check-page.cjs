// Render the private preview from stdin. Never serve it or allow network requests.
const { chromium } = require('@playwright/test')
const { readFileSync } = require('node:fs')

async function check() {
  const { html, headers } = JSON.parse(readFileSync(0, 'utf8'))
  const browser = await chromium.launch({ chromiumSandbox: true })
  try {
    const context = await browser.newContext({ javaScriptEnabled: false, serviceWorkers: 'block' })
    const url = 'https://preview.invalid/'
    await context.route('**/*', route => {
      const request = route.request()
      return request.url() === url && request.isNavigationRequest()
        ? route.fulfill({ body: html, headers, contentType: 'text/html; charset=utf-8' })
        : route.abort()
    })
    for (const width of [320, 390, 768, 1280, 1440]) {
      const page = await context.newPage()
      await page.setViewportSize({ width, height: 900 })
      await page.goto(url, { timeout: 8000 })
      if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)) {
        return 'horizontal overflow'
      }
      if (!(await page.locator('h1').first().isVisible())) return 'missing visible heading'
      await page.close()
    }
    return 'ok'
  } finally {
    await browser.close()
  }
}

check().then(console.log).catch(() => { process.exitCode = 1 })

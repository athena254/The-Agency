# Instructions

- Following Playwright test failed.
- Explain why, be concise, respect Playwright best practices.
- Provide a snippet of code with the fix, if possible.

# Test info

- Name: operate.spec.ts >> a task deadline is linked from Calendar and keeps its date across a display-zone change
- Location: e2e\operate.spec.ts:439:1

# Error details

```
Error: expect(locator).toBeVisible() failed

Locator: locator('[data-testid="calendar-event"]').filter({ hasText: 'E2E deadline mxqmfzpt-b7g4nlum' })
Expected: visible
Timeout: 5000ms
Error: element(s) not found

Call log:
  - Expect "toBeVisible" locator('[data-testid="calendar-event"]').filter({ hasText: 'E2E deadline mxqmfzpt-b7g4nlum' }) with timeout 5000ms
  - waiting for locator('[data-testid="calendar-event"]').filter({ hasText: 'E2E deadline mxqmfzpt-b7g4nlum' })

```

```yaml
- link "Skip to content":
  - /url: "#main-content"
- complementary:
  - text: Mission Control Agency Console
  - navigation "Primary":
    - text: Work
    - list:
      - listitem:
        - link "Dashboard":
          - /url: /mission-control
      - listitem:
        - link "Threads":
          - /url: /mission-control/threads
      - listitem:
        - link "Agents":
          - /url: /mission-control/agents
      - listitem:
        - link "Tasks":
          - /url: /mission-control/tasks
      - listitem:
        - link "Calendar":
          - /url: /mission-control/calendar
    - text: Build
    - list:
      - listitem:
        - link "Forge":
          - /url: /mission-control/forge
      - listitem:
        - link "Coding":
          - /url: /mission-control/coding
      - listitem:
        - link "IDE":
          - /url: /mission-control/ide
    - text: System
    - list:
      - listitem:
        - link "Skills":
          - /url: /mission-control/skills
      - listitem:
        - link "Inventories":
          - /url: /mission-control/inventories
      - listitem:
        - link "Memories":
          - /url: /mission-control/memories
      - listitem:
        - link "Evidence":
          - /url: /mission-control/evidence
      - listitem:
        - link "Lattice":
          - /url: /mission-control/lattice
      - listitem:
        - link "Observability":
          - /url: /mission-control/observability
      - listitem:
        - link "Settings":
          - /url: /mission-control/settings
  - text: Runtime Runtime healthy Local prototype v0.3.7 · 3 agents
- button "Butler"
- banner:
  - heading "Calendar" [level=1]
  - text: Deadlines and planned work Owner token · verified
- main:
  - heading "Calendar" [level=2]
  - paragraph: Due dates, owner-created planned events, and confirmed scheduled occurrences — all from authoritative server records.
  - button "Today"
  - button "Previous month"
  - button "Next month"
  - heading "December 2026" [level=3]
  - group "Calendar layout":
    - button "Month" [pressed]
    - button "Agenda"
  - button "Refresh calendar"
  - button "New event"
  - text: Display time zone
  - combobox "Display time zone":
    - option "Browser · Africa/Nairobi" [selected]
    - option "UTC"
    - option "America/New_York"
    - option "Europe/London"
    - option "Asia/Dhaka"
  - textbox "Custom IANA time zone":
    - /placeholder: IANA zone
  - text: Showing 2026-12-01 → 2027-01-01 · Africa/Nairobi
  - status:
    - text: Run scheduling unavailable — no_durable_confirmed_occurrence_source
    - link "Open Settings":
      - /url: /mission-control/settings
  - paragraph: All-day dates do not shift when the display zone changes. Timed events are stored as UTC instants with the entered zone and an exclusive end. Calendar entries never notify or execute work by themselves.
  - region "Month of December 2026":
    - grid "Calendar month December 2026":
      - row "Mon Tue Wed Thu Fri Sat Sun":
        - columnheader "Mon"
        - columnheader "Tue"
        - columnheader "Wed"
        - columnheader "Thu"
        - columnheader "Fri"
        - columnheader "Sat"
        - columnheader "Sun"
      - row "1, December 2026, 0 entries 2, December 2026, 0 entries 3, December 2026, 0 entries 4, December 2026, 0 entries 5, December 2026, 0 entries 6, December 2026, 0 entries":
        - gridcell
        - gridcell "1, December 2026, 0 entries":
          - button "1, December 2026, 0 entries": "1"
        - gridcell "2, December 2026, 0 entries":
          - button "2, December 2026, 0 entries": "2"
        - gridcell "3, December 2026, 0 entries":
          - button "3, December 2026, 0 entries": "3"
        - gridcell "4, December 2026, 0 entries":
          - button "4, December 2026, 0 entries": "4"
        - gridcell "5, December 2026, 0 entries":
          - button "5, December 2026, 0 entries": "5"
        - gridcell "6, December 2026, 0 entries":
          - button "6, December 2026, 0 entries": "6"
      - row "7, December 2026, 0 entries 8, December 2026, 0 entries 9, December 2026, 0 entries 10, December 2026, 0 entries 11, December 2026, 0 entries 12, December 2026, 0 entries 13, December 2026, 0 entries":
        - gridcell "7, December 2026, 0 entries":
          - button "7, December 2026, 0 entries": "7"
        - gridcell "8, December 2026, 0 entries":
          - button "8, December 2026, 0 entries": "8"
        - gridcell "9, December 2026, 0 entries":
          - button "9, December 2026, 0 entries": "9"
        - gridcell "10, December 2026, 0 entries":
          - button "10, December 2026, 0 entries": "10"
        - gridcell "11, December 2026, 0 entries":
          - button "11, December 2026, 0 entries": "11"
        - gridcell "12, December 2026, 0 entries":
          - button "12, December 2026, 0 entries": "12"
        - gridcell "13, December 2026, 0 entries":
          - button "13, December 2026, 0 entries": "13"
      - row "14, December 2026, 0 entries 15, December 2026, 0 entries 16, December 2026, 1 entries 17, December 2026, 0 entries 18, December 2026, 0 entries 19, December 2026, 0 entries 20, December 2026, 0 entries":
        - gridcell "14, December 2026, 0 entries":
          - button "14, December 2026, 0 entries": "14"
        - gridcell "15, December 2026, 0 entries":
          - button "15, December 2026, 0 entries": "15"
        - gridcell "16, December 2026, 1 entries":
          - button "16, December 2026, 1 entries": 16 E2E deadline mxqmfzpt-b7g4nlum
        - gridcell "17, December 2026, 0 entries":
          - button "17, December 2026, 0 entries": "17"
        - gridcell "18, December 2026, 0 entries":
          - button "18, December 2026, 0 entries": "18"
        - gridcell "19, December 2026, 0 entries":
          - button "19, December 2026, 0 entries": "19"
        - gridcell "20, December 2026, 0 entries":
          - button "20, December 2026, 0 entries": "20"
      - row "21, December 2026, 0 entries 22, December 2026, 0 entries 23, December 2026, 0 entries 24, December 2026, 0 entries 25, December 2026, 0 entries 26, December 2026, 0 entries 27, December 2026, 0 entries":
        - gridcell "21, December 2026, 0 entries":
          - button "21, December 2026, 0 entries": "21"
        - gridcell "22, December 2026, 0 entries":
          - button "22, December 2026, 0 entries": "22"
        - gridcell "23, December 2026, 0 entries":
          - button "23, December 2026, 0 entries": "23"
        - gridcell "24, December 2026, 0 entries":
          - button "24, December 2026, 0 entries": "24"
        - gridcell "25, December 2026, 0 entries":
          - button "25, December 2026, 0 entries": "25"
        - gridcell "26, December 2026, 0 entries":
          - button "26, December 2026, 0 entries": "26"
        - gridcell "27, December 2026, 0 entries":
          - button "27, December 2026, 0 entries": "27"
      - row "28, December 2026, 0 entries 29, December 2026, 0 entries 30, December 2026, 0 entries 31, December 2026, 0 entries":
        - gridcell "28, December 2026, 0 entries":
          - button "28, December 2026, 0 entries": "28"
        - gridcell "29, December 2026, 0 entries":
          - button "29, December 2026, 0 entries": "29"
        - gridcell "30, December 2026, 0 entries":
          - button "30, December 2026, 0 entries": "30"
        - gridcell "31, December 2026, 0 entries":
          - button "31, December 2026, 0 entries": "31"
        - gridcell
        - gridcell
        - gridcell
    - heading "Agenda for 2026-12-17" [level=4]
    - paragraph: No entries for this date.
  - paragraph: Updated 2026-12-17 00:07 · Africa/Nairobi
```

# Test source

```ts
  351 |   const created = await page.request.post('/api/pilot/planning-items', {
  352 |     headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
  353 |     data: {
  354 |       request_id: `e2e-plan-${uniqueId()}`,
  355 |       title,
  356 |       due_date: new Date().toISOString().slice(0, 10),
  357 |     },
  358 |   })
  359 |   expect(created.ok(), `planning create must be real: ${created.status()}`).toBeTruthy()
  360 | 
  361 |   await page.setViewportSize({ width: 1440, height: 900 })
  362 |   const before = await fetchTasks(page)
  363 |   const executionWrites: string[] = []
  364 |   page.on('request', (request) => {
  365 |     if (request.method() === 'POST' && /\/api\/pilot\/tasks(?:\?|$)/.test(request.url())) {
  366 |       executionWrites.push(request.postData() ?? '')
  367 |     }
  368 |   })
  369 | 
  370 |   await signIn(page, 'Calendar', /\/calendar/)
  371 |   await page.locator(T.calendarEvent).filter({ hasText: title }).first().click()
  372 |   await page.getByRole('link', { name: 'Open planning item' }).click()
  373 |   await expect(page).toHaveURL(/scope=planning/)
  374 |   await page.locator(T.taskDetail).getByRole('button', { name: /close/i }).first().click()
  375 |   await expect(page.locator(T.taskDetail)).toBeHidden()
  376 |   const card = page.locator(T.taskCard).filter({ hasText: title }).first()
  377 |   await expect(card).toBeVisible()
  378 |   await expect(card).toContainText(/backlog/i)
  379 |   await card.click()
  380 |   await expect(page.locator(T.taskDetail)).toBeVisible()
  381 |   await page.locator(T.taskDetail).locator(T.taskMoveTo).selectOption('ready')
  382 | 
  383 |   await expect(page.locator(T.tasksBoard).getByText('Ready', { exact: true }).first()).toBeVisible()
  384 |   await expect(page.locator(T.taskCard).filter({ hasText: title }).first()).toContainText(/ready/i)
  385 |   expect(executionWrites).toEqual([])
  386 |   expect(await fetchTasks(page)).toEqual(before)
  387 | })
  388 | 
  389 | test('a task opens in the URL and focus returns to its card on close', async ({ page }) => {
  390 |   await signIn(page, 'Tasks', /\/tasks/)
  391 |   const card = page.locator(T.taskCard).first()
  392 |   await expect(card).toBeVisible()
  393 |   const cardTitle = (await card.locator('span').first().innerText()).trim()
  394 |   await card.click()
  395 |   await expect(page.locator(T.taskDetail)).toBeVisible()
  396 |   expect(new URL(page.url()).searchParams.has('task')).toBe(true)
  397 | 
  398 |   const close = page.locator(T.taskDetail).getByRole('button', { name: /close/i }).first()
  399 |   if (await close.count()) await close.click()
  400 |   else await page.keyboard.press('Escape')
  401 |   await expect(page.locator(T.taskDetail)).toBeHidden()
  402 |   await expect(page.locator(T.taskCard).filter({ hasText: cardTitle }).first()).toBeFocused()
  403 | })
  404 | 
  405 | test('calendar owner events support create, edit and confirmed delete', async ({ page }) => {
  406 |   await signIn(page, 'Calendar', /\/calendar/)
  407 |   const title = `E2E event ${uniqueId()}`
  408 |   const edited = `${title} edited`
  409 | 
  410 |   await page.locator(T.calendarNewEvent).click()
  411 |   const createDialog = page.getByRole('dialog')
  412 |   await createDialog.getByLabel(/title/i).fill(title)
  413 |   const allDay = createDialog
  414 |     .getByRole('checkbox', { name: /all.day/i })
  415 |     .or(createDialog.getByRole('switch', { name: /all.day/i }))
  416 |   if (await allDay.count()) await allDay.first().check()
  417 |   await createDialog.getByRole('button', { name: /create|save/i }).first().click()
  418 |   await expect(page.locator(T.calendarEvent).filter({ hasText: title })).toBeVisible()
  419 | 
  420 |   await page.locator(T.calendarEvent).filter({ hasText: title }).first().click()
  421 |   await page.getByRole('button', { name: 'Edit event' }).click()
  422 |   const editDialog = page.getByRole('dialog')
  423 |   await editDialog.getByLabel(/title/i).fill(edited)
  424 |   await editDialog.getByRole('button', { name: /save|apply/i }).first().click()
  425 |   await expect(page.locator(T.calendarEvent).filter({ hasText: edited })).toBeVisible()
  426 | 
  427 |   await page.locator(T.calendarEvent).filter({ hasText: edited }).first().click()
  428 |   await page.getByRole('button', { name: /delete/i }).first().click()
  429 |   const confirmDialog = page.getByRole('dialog')
  430 |   await expect(confirmDialog).toContainText(/confirm|delete/i)
  431 |   await expect(confirmDialog.getByRole('button', { name: 'Cancel', exact: true })).toBeFocused()
  432 |   const confirm = confirmDialog.getByRole('button', { name: 'Delete event', exact: true })
  433 |   await page.keyboard.press('Tab')
  434 |   await expect(confirm).toBeFocused()
  435 |   await page.keyboard.press('Enter')
  436 |   await expect(page.locator(T.calendarEvent).filter({ hasText: edited })).toHaveCount(0)
  437 | })
  438 | 
  439 | test('a task deadline is linked from Calendar and keeps its date across a display-zone change', async ({ page }) => {
  440 |   const title = `E2E deadline ${uniqueId()}`
  441 |   const date = new Date().toISOString().slice(0, 10)
  442 |   const response = await page.request.post('/api/pilot/planning-items', {
  443 |     headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
  444 |     data: { request_id: `e2e-deadline-${uniqueId()}`, title, due_date: date },
  445 |   })
  446 |   expect(response.ok(), `planning endpoint must be real: ${response.status()}`).toBeTruthy()
  447 |   const itemId = ((await response.json()) as { item: { id: string } }).item.id
  448 |   await signIn(page, 'Calendar', /\/calendar/)
  449 | 
  450 |   const deadline = page.locator(T.calendarEvent).filter({ hasText: title })
> 451 |   await expect(deadline).toBeVisible()
      |                          ^ Error: expect(locator).toBeVisible() failed
  452 |   await expect(deadline).toContainText(/due date/i)
  453 |   // Preserve the selected date when returning from the planning item.
  454 |   const day = page.locator(`[data-cal-day="${date}"]`)
  455 |   if (await day.count()) await day.click()
  456 |   const textBefore = await deadline.innerText()
  457 |   await deadline.first().click()
  458 |   await page.getByRole('link', { name: 'Open planning item' }).click()
  459 |   await expect(page).toHaveURL(new RegExp(`scope=planning.*task=${itemId}`))
  460 |   await page.goBack()
  461 | 
  462 |   const zone = page.getByLabel(/time zone/i).first()
  463 |   await zone.selectOption('Asia/Dhaka')
  464 |   // innerText inserts line breaks between the title and the source badge;
  465 |   // the DOM text is one string. Compare with whitespace normalized so the
  466 |   // date-only deadline must stay identical across display-zone changes.
  467 |   const after = await page.locator(T.calendarEvent).filter({ hasText: title }).innerText()
  468 |   expect(after.replace(/\s+/g, '')).toBe(textBefore.replace(/\s+/g, ''))
  469 | })
  470 | 
  471 | test('generated schedule artifacts never appear as confirmed booked runs', async ({ page }) => {
  472 |   await signIn(page, 'Calendar', /\/calendar/)
  473 |   const artifacts = /cron|systemd|timer unit|schedule artifact|generated schedule/i
  474 |   const scheduled = page.locator(T.calendarEvent).filter({ hasText: /scheduled run/i })
  475 |   await expect(scheduled.filter({ hasText: artifacts })).toHaveCount(0)
  476 |   // Mobile defaults to Agenda, so the month grid legitimately does not exist;
  477 |   // waiting on its locator would consume the whole test timeout.
  478 |   const monthText = (await page.locator(T.calendarMonth).count())
  479 |     ? await page.locator(T.calendarMonth).innerText()
  480 |     : ''
  481 |   if (monthText) expect(monthText).not.toMatch(artifacts)
  482 |   if (await page.getByText(/run scheduling unavailable/i).count()) {
  483 |     await expect(scheduled).toHaveCount(0)
  484 |     await openNavIfNeeded(page)
  485 |     const schedulingStatus = page
  486 |       .getByRole('status')
  487 |       .filter({ hasText: /run scheduling unavailable/i })
  488 |     await expect(schedulingStatus.getByRole('link', { name: /settings/i })).toBeVisible()
  489 |   }
  490 | })
  491 | 
  492 | test('agents table reports lifecycle and activity states and only offers Message when eligible', async ({ page }) => {
  493 |   await signIn(page, 'Agents', /\/agents/)
  494 |   const [observedResponse, rosterResponse] = await Promise.all([
  495 |     page.request.get('/api/pilot/observe/agents', { headers: authHeaders() }),
  496 |     page.request.get('/api/agents', { headers: authHeaders() }),
  497 |   ])
  498 |   expect(observedResponse.ok()).toBeTruthy()
  499 |   expect(rosterResponse.ok()).toBeTruthy()
  500 |   const observed = (await observedResponse.json()) as {
  501 |     agents: {
  502 |       id: string
  503 |       name: string
  504 |       revoked: boolean
  505 |       runtime_status: string | null
  506 |       available: boolean
  507 |       can_message?: boolean
  508 |       message_unavailable_reason?: string
  509 |     }[]
  510 |   }
  511 |   const roster = ((await rosterResponse.json()) as { agents: { id: string; name: string }[] }).agents
  512 |   const byId = new Map(observed.agents.map((agent) => [agent.id, agent]))
  513 | 
  514 |   const table = page.locator(T.agentsTable)
  515 |   await expect(table).toBeVisible()
  516 |   await expect(table).toContainText(/lifecycle/i)
  517 |   await expect(table).toContainText(/activity/i)
  518 | 
  519 |   for (const agent of roster) {
  520 |     const view = byId.get(agent.id)
  521 |     const row = table.getByRole('row').filter({ has: page.getByRole('cell', { name: agent.id, exact: true }) })
  522 |     await expect(row, `${agent.name}: lifecycle`).toContainText(
  523 |       view ? (view.revoked ? /revoked/i : /registered/i) : /unknown/i,
  524 |     )
  525 |     const activity = !view?.runtime_status
  526 |       ? /unknown/i
  527 |       : view.runtime_status === 'busy'
  528 |         ? /working/i
  529 |         : view.runtime_status === 'idle'
  530 |           ? view.available
  531 |             ? /available/i
  532 |             : /idle/i
  533 |           : new RegExp(view.runtime_status, 'i')
  534 |     await expect(row, `${agent.name}: activity`).toContainText(activity)
  535 | 
  536 |     const eligible = view?.can_message === true && !view.revoked
  537 |     await row.getByRole('button').click()
  538 |     const messageCount = await page.getByTestId('agent-detail').locator(T.agentMessage).count()
  539 |     if (eligible) expect(messageCount, `${agent.name}: eligible for Message`).toBeGreaterThan(0)
  540 |     else expect(messageCount, `${agent.name}: not eligible for Message`).toBe(0)
  541 |   }
  542 | 
  543 |   for (const agent of observed.agents.filter(
  544 |     (entry) => entry.revoked && !roster.some((candidate) => candidate.id === entry.id),
  545 |   )) {
  546 |     const row = table.getByRole('row').filter({ has: page.getByRole('cell', { name: agent.id, exact: true }) })
  547 |     await expect(row, `${agent.name}: revoked lifecycle`).toContainText(/revoked/i)
  548 |     await row.getByRole('button').click()
  549 |     await expect(page.getByTestId('agent-detail').locator(T.agentMessage), `${agent.name}: revoked Message`).toHaveCount(0)
  550 |   }
  551 | })
```
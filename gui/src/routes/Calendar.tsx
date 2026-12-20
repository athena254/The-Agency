import { useMemo, useState, type KeyboardEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { CalendarDays, ChevronLeft, ChevronRight, Plus, RefreshCw } from 'lucide-react'
import {
  createCalendarEvent,
  deleteCalendarEvent,
  failureLabel,
  fetchCalendar,
  formatOffset,
  formatZoned,
  isDateKey,
  isNonexistentLocal,
  isValidIanaZone,
  monthBounds,
  shiftDate,
  timeChoiceFrom,
  todayInZone,
  updateCalendarEvent,
  utcNaive,
  type CalendarEntry,
  type CalendarSource,
  type TimeChoiceError,
} from '../api/calendar'
import { useCsrf } from '../api/pilot'
import { useAuth } from '../stores/auth'
import { scopeKey, useScope } from '../components/Butler/queries'
import { Badge, ConfirmDialog, EmptyState, ErrorBlock, FieldError, LoadingBlock, Notice, PageHeader, Row, ToggleGroup, fieldErrorProps, focusFirstInvalid, parseFieldErrors, type FieldErrors } from '../components/ui'
import { RecordPicker } from '../components/calendar/RecordPicker'
import { formatDateTime } from '../lib/format'

/*
  Calendar reads one authoritative window for both layouts. The server returns
  only confirmed durable occurrences for scheduled runs and filters generated
  schedule artifacts; this page never manufactures entries.
*/

const SOURCE_LABELS: Record<CalendarSource, string> = {
  due_date: 'Due date',
  planned_event: 'Planned event',
  scheduled_run: 'Scheduled run',
}

const monthYear = new Intl.DateTimeFormat('en-US', {
  month: 'long',
  year: 'numeric',
  timeZone: 'UTC',
})

interface EventForm {
  title: string
  allDay: boolean
  eventDate: string
  endDate: string
  startTime: string
  endTime: string
  zone: string
  relatedKind: string
  relatedId: string
}

export function CalendarPage() {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const browserZone = useMemo(() => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', [])
  const [zoneOverride, setZoneOverride] = useState('')
  const zone = zoneOverride || browserZone
  const dateParam = params.get('date')
  const date = dateParam && isDateKey(dateParam) ? dateParam : todayInZone(zone)
  const mobileDefault =
    typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches
  const viewParam = params.get('view')
  const view: 'month' | 'agenda' =
    viewParam === 'month' || viewParam === 'agenda' ? viewParam : mobileDefault ? 'agenda' : 'month'

  const [focusOverride, setFocusOverride] = useState<string | null>(null)
  const [form, setForm] = useState<EventForm | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [formVersion, setFormVersion] = useState<number | null>(null)
  const [requestId, setRequestId] = useState<string>(() => crypto.randomUUID())
  const [formError, setFormError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})
  const [timeChoice, setTimeChoice] = useState<TimeChoiceError | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<CalendarEntry | null>(null)
  const [busy, setBusy] = useState(false)

  const range = useMemo(() => monthBounds(date), [date])
  const calendar = useQuery({
    queryKey: [...scopeKey(scope, 'calendar'), range.start, range.end, zone],
    queryFn: () => fetchCalendar(csrf, { start: range.start, end: range.end, timeZone: zone }),
    enabled: Boolean(token && csrf),
    staleTime: 30_000,
  })

  const focusedDate =
    focusOverride && focusOverride >= range.start && focusOverride <= range.end
      ? focusOverride
      : date

  const setParam = (key: string, value: string | null) => {
    if (key === 'date' && value) setFocusOverride(null)
    const next = new URLSearchParams(params)
    if (!value) next.delete(key)
    else next.set(key, value)
    setParams(next)
  }

  const byDate = useMemo(() => {
    const map = new Map<string, CalendarEntry[]>()
    for (const entry of calendar.data?.entries ?? []) {
      const key =
        entry.local_date ??
        (entry.all_day
          ? entry.date ?? ''
          : entry.start_at
            ? formatZoned(entry.start_at, zone).slice(0, 10)
            : '')
      if (!key) continue
      const list = map.get(key) ?? []
      list.push(entry)
      map.set(key, list)
    }
    for (const list of map.values()) {
      list.sort((a, b) => {
        const left = a.all_day ? `${a.date}T00:00` : a.start_at ?? ''
        const right = b.all_day ? `${b.date}T00:00` : b.start_at ?? ''
        return left.localeCompare(right)
      })
    }
    return map
  }, [calendar.data, zone])

  const scheduledSource = calendar.data?.sources?.scheduled_run
  const scheduledAvailable = scheduledSource?.available === true
  const limited = Boolean(calendar.data?.limited || calendar.data?.next_cursor)

  // The selected entry is addressed by stable ID in the URL (`source:id`),
  // so Back, reload and a shared link reopen the same record. An ID outside
  // the loaded window selects nothing and is explained, never substituted.
  const eventKey = params.get('event')
  const selectedEntry = useMemo(() => {
    if (!eventKey) return null
    return (
      (calendar.data?.entries ?? []).find(
        (entry) => `${entry.source}:${entry.id}` === eventKey,
      ) ?? null
    )
  }, [eventKey, calendar.data])

  const locked = !token

  const dayAccessibleName = (day: string): string => {
    const entries = byDate.get(day) ?? []
    const visible = [
      `${Number(day.slice(-2))}`,
      ...entries.slice(0, 3).map((entry) => entry.title),
    ]
    if (entries.length > 3) visible.push(`More (${entries.length - 3})`)
    return `${visible.join(' ')}. ${monthYear.format(new Date(`${day}T00:00:00Z`))}, ${entries.length} entries`
  }

  const clearField = (key: string) =>
    setFieldErrors((prev) => {
      const next = { ...prev }
      delete next[key]
      return next
    })
  // Per-field error plus the role=alert summary backup, then focus the
  // first invalid field once the error text has rendered.
  const failFields = (message: string, errors: FieldErrors) => {
    setFormError(message)
    setFieldErrors(errors)
    window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('calendar-event-form')))
  }

  const openNew = (day: string) => {
    if (locked) return
    setForm({
      title: '',
      allDay: true,
      eventDate: day,
      endDate: shiftDate(day, 1),
      startTime: '09:00',
      endTime: '10:00',
      zone,
      relatedKind: '',
      relatedId: '',
    })
    setEditingId(null)
    setFormVersion(null)
    setFormError(null)
    setFieldErrors({})
    setTimeChoice(null)
    setRequestId(crypto.randomUUID())
  }

  const openEdit = (entry: CalendarEntry) => {
    if (locked) return
    const entryZone = entry.time_zone ?? zone
    setForm({
      title: entry.title,
      allDay: Boolean(entry.all_day),
      eventDate: entry.date ?? (entry.start_at ? formatZoned(entry.start_at, zone).slice(0, 10) : date),
      endDate: entry.end_date ?? shiftDate(entry.date ?? date, 1),
      startTime: entry.start_at ? formatZoned(entry.start_at, entryZone).slice(11) : '09:00',
      endTime: entry.end_at ? formatZoned(entry.end_at, entryZone).slice(11) : '10:00',
      zone: entryZone,
      relatedKind: entry.related_resource?.kind ?? '',
      relatedId: entry.related_resource?.id ?? '',
    })
    setEditingId(entry.id)
    setFormVersion(entry.version ?? 0)
    setParam('event', null)
    setFormError(null)
    setFieldErrors({})
    setTimeChoice(null)
  }

  const localParts = (day: string, time: string) => {
    const [year, month, dayOfMonth] = day.split('-').map(Number)
    const [hour, minute] = time.split(':').map(Number)
    return { year, month, day: dayOfMonth, hour, minute }
  }

  const relatedResource = (current: EventForm) => {
    if (!current.relatedKind || !current.relatedId.trim()) return null
    return { kind: current.relatedKind, id: current.relatedId.trim() }
  }

  const commitEvent = async (current: EventForm, activeRequestId: string) => {
    setBusy(true)
    setFormError(null)
    try {
      const related = relatedResource(current)
      const isAllDay = current.allDay
      if (isAllDay && (!isDateKey(current.eventDate) || !isDateKey(current.endDate) || current.endDate <= current.eventDate)) {
        failFields('Enter a valid start date and an exclusive end date after it.', {
          eventDate: 'Enter a valid start date.',
          endDate: 'Enter an exclusive end date after the start date.',
        })
        return
      }
      if (isAllDay) {
        const patch = {
          version: formVersion ?? 1,
          title: current.title.trim(),
          all_day: true,
          date: current.eventDate,
          end_date: current.endDate,
          time_zone: null,
          start: null,
          end: null,
          related_resource: related,
        }
        if (editingId && formVersion !== null) await updateCalendarEvent(csrf, editingId, patch)
        else await createCalendarEvent(csrf, {
          request_id: activeRequestId,
          title: current.title.trim(),
          all_day: true,
          date: current.eventDate,
          end_date: current.endDate,
          time_zone: null,
          related_resource: related,
        })
      } else {
        const patch = {
          version: formVersion ?? 1,
          title: current.title.trim(),
          all_day: false,
          date: null,
          end_date: null,
          start: `${current.eventDate}T${current.startTime}:00`,
          end: `${current.endDate || current.eventDate}T${current.endTime}:00`,
          time_zone: current.zone,
          related_resource: related,
        }
        if (editingId && formVersion !== null) await updateCalendarEvent(csrf, editingId, patch)
        else await createCalendarEvent(csrf, {
          request_id: activeRequestId,
          title: current.title.trim(),
          all_day: false,
          start: patch.start,
          end: patch.end,
          time_zone: current.zone,
          related_resource: related,
        })
      }
      setForm(null)
      setEditingId(null)
      setTimeChoice(null)
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'calendar') })
    } catch (error) {
      const choice = timeChoiceFrom(error)
      if (choice) {
        setTimeChoice(choice)
        setFormError(null)
      } else {
        setFormError(failureLabel(error))
        const parsed = parseFieldErrors(error)
        const aliases: Record<string, string> = {
          title: 'title',
          date: 'eventDate',
          event_date: 'eventDate',
          end_date: 'endDate',
          time_zone: 'zone',
          zone: 'zone',
          start: 'startTime',
          end: 'endTime',
        }
        const mapped: FieldErrors = {}
        for (const [field, message] of Object.entries(parsed)) mapped[aliases[field] ?? field] = message
        if (Object.keys(mapped).length) {
          setFieldErrors(mapped)
          window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('calendar-event-form')))
        }
      }
    } finally {
      setBusy(false)
    }
  }

  const submitForm = () => {
    if (!form || locked) return
    if (!form.title.trim()) {
      failFields('A title is required.', { title: 'A title is required.' })
      return
    }
    setFormError(null)
    setFieldErrors({})
    setTimeChoice(null)
    if (form.allDay) {
      void commitEvent(form, requestId)
      return
    }
    if (!isValidIanaZone(form.zone)) {
      const message = `Enter a valid IANA time zone; “${form.zone}” is not recognized.`
      failFields(message, { zone: message })
      return
    }
    const endDay = form.endDate || form.eventDate
    if (
      isNonexistentLocal(localParts(form.eventDate, form.startTime), form.zone) ||
      isNonexistentLocal(localParts(endDay, form.endTime), form.zone)
    ) {
      failFields('That local time does not exist in the selected zone on this date.', {
        startTime: 'That local time does not exist in the selected zone on this date.',
      })
      return
    }
    void commitEvent(form, requestId)
  }

  /**
   * The server reports ambiguity as 422 with two candidate instants. Choosing
   * one rewrites both times as UTC instants so the selected offset is exact;
   * a fresh request ID avoids the create-idempotency conflict.
   */
  const chooseOffset = (candidate: string) => {
    if (!form) return
    const originalStart = Date.parse(`${form.eventDate}T${form.startTime}:00Z`)
    const offsetMs = Date.parse(candidate) - originalStart
    const endDay = form.endDate || form.eventDate
    const startUtc = new Date(originalStart - offsetMs)
    const endUtc = new Date(Date.parse(`${endDay}T${form.endTime}:00Z`) - offsetMs)
    const startText = utcNaive(startUtc.toISOString())
    const endText = utcNaive(endUtc.toISOString())
    const next: EventForm = {
      ...form,
      zone: 'UTC',
      eventDate: startText.slice(0, 10),
      endDate: endText.slice(0, 10),
      startTime: startText.slice(11),
      endTime: endText.slice(11),
    }
    const nextRequestId = crypto.randomUUID()
    setForm(next)
    setRequestId(nextRequestId)
    setTimeChoice(null)
    void commitEvent(next, nextRequestId)
  }

  const removeEvent = async () => {
    if (!deleteTarget) return
    setBusy(true)
    try {
      await deleteCalendarEvent(csrf, deleteTarget.id, deleteTarget.version ?? 1)
      setDeleteTarget(null)
      setParam('event', null)
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'calendar') })
    } catch (error) {
      setFormError(failureLabel(error))
    } finally {
      setBusy(false)
    }
  }

  const moveMonth = (delta: number) => {
    const [year, month, dayOfMonth] = date.split('-').map(Number)
    const next = new Date(Date.UTC(year, month - 1 + delta, 1))
    const lastDay = new Date(Date.UTC(next.getUTCFullYear(), next.getUTCMonth() + 1, 0)).getUTCDate()
    next.setUTCDate(Math.min(dayOfMonth, lastDay))
    setParam(
      'date',
      `${next.getUTCFullYear()}-${String(next.getUTCMonth() + 1).padStart(2, '0')}-${String(next.getUTCDate()).padStart(2, '0')}`,
    )
  }

  const gridKeyDown = (event: KeyboardEvent<HTMLButtonElement>, day: string) => {
    const deltas: Record<string, number> = {
      ArrowLeft: -1,
      ArrowRight: 1,
      ArrowUp: -7,
      ArrowDown: 7,
    }
    if (event.key in deltas) {
      event.preventDefault()
      const next = shiftDate(day, deltas[event.key])
      if (next >= range.start && next <= range.end) {
        setFocusOverride(next)
        window.requestAnimationFrame(() => {
          document.querySelector<HTMLButtonElement>(`[data-cal-day="${next}"]`)?.focus()
        })
      }
      return
    }
    if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault()
      const [year, month, dayOfMonth] = day.split('-').map(Number)
      const weekday = new Date(Date.UTC(year, month - 1, dayOfMonth)).getUTCDay()
      const mondayOffset = weekday === 0 ? -6 : 1 - weekday
      const next = shiftDate(day, event.key === 'Home' ? mondayOffset : mondayOffset + 6)
      setFocusOverride(next)
      window.requestAnimationFrame(() => {
        document.querySelector<HTMLButtonElement>(`[data-cal-day="${next}"]`)?.focus()
      })
      return
    }
    if (event.key === 'PageUp' || event.key === 'PageDown') {
      event.preventDefault()
      moveMonth(event.key === 'PageUp' ? -1 : 1)
      return
    }
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      setParam('date', day)
      return
    }
    if (event.key === 'Escape') setParam('event', null)
  }

  const monthLabel = monthYear.format(new Date(`${date}T00:00:00Z`))
  const agendaDays = [...byDate.entries()].sort(([a], [b]) => a.localeCompare(b))
  const entriesUnavailable = Boolean(token) && !calendar.data && calendar.isError
  const entriesNotRead = !token || (!calendar.data && !calendar.isError)

  const gridDays: (string | null)[] = []
  const [startYear, startMonth] = range.start.split('-').map(Number)
  const firstWeekday = (new Date(Date.UTC(startYear, startMonth - 1, 1)).getUTCDay() + 6) % 7
  for (let i = 0; i < firstWeekday; i += 1) gridDays.push(null)
  for (let day = range.start; day <= range.end; day = shiftDate(day, 1)) gridDays.push(day)
  while (gridDays.length % 7 !== 0) gridDays.push(null)

  const editAllowed = (entry: CalendarEntry) =>
    entry.source === 'planned_event' && entry.editable !== false

  const nonEditableReason = (entry: CalendarEntry) =>
    entry.non_editable_reason ??
    (entry.source === 'due_date'
      ? 'Task deadlines are edited on Tasks, not in Calendar.'
      : entry.source === 'scheduled_run'
        ? 'Confirmed occurrences are owned by the scheduler surface.'
        : 'This event is not editable from Calendar.')

  const entryView = (entry: CalendarEntry) => (
    <button
      key={`${entry.source}-${entry.id}`}
      type="button"
      data-testid="calendar-event"
      className="flex w-full items-center gap-2 rounded-control px-2 py-1 text-left hover:bg-ink-1"
      onClick={() => setParam('event', `${entry.source}:${entry.id}`)}
    >
      <span
        className={`mc-status-dot ${entry.source === 'due_date' ? 'bg-amber' : entry.source === 'scheduled_run' ? 'bg-purple' : 'bg-signal'}`}
        aria-hidden="true"
      />
      <span className="min-w-0 flex-1 truncate text-xs text-text-1">
        {entry.all_day
          ? `${entry.title} · ${entry.date}${entry.end_date && entry.end_date !== entry.date ? ` → ${entry.end_date}` : ''}`
          : entry.start_at
            ? `${entry.title} · ${formatZoned(entry.start_at, zone)}`
            : entry.title}
      </span>
      <Badge tone={entry.source === 'scheduled_run' ? 'signal' : entry.source === 'due_date' ? 'amber' : 'muted'}>
        {SOURCE_LABELS[entry.source]}
        {entry.source === 'scheduled_run' ? ' · confirmed' : ''}
      </Badge>
    </button>
  )

  return (
    <div className="space-y-4">
      <PageHeader
        title="Calendar"
        detail="Due dates, owner-created planned events, and confirmed scheduled occurrences — all from authoritative server records."
      />

      {!token ? (
        <Notice tone="info">Add an owner token in Settings to read owner-scoped calendar records. Creating and editing events is disabled until then.</Notice>
      ) : null}

      <section className="mc-panel p-4">
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="mc-btn mc-btn-primary" onClick={() => setParam('date', todayInZone(zone))}>
            Today
          </button>
          <button type="button" className="mc-icon-btn" aria-label="Previous month" onClick={() => moveMonth(-1)}>
            <ChevronLeft size={14} />
          </button>
          <button type="button" className="mc-icon-btn" aria-label="Next month" onClick={() => moveMonth(1)}>
            <ChevronRight size={14} />
          </button>
          <h3 className="mc-section-title mx-2">{monthLabel}</h3>
          <ToggleGroup
            ariaLabel="Calendar layout"
            items={[{ key: 'month', label: 'Month' }, { key: 'agenda', label: 'Agenda' }]}
            value={view}
            onChange={(next) => setParam('view', next)}
          />
          <button type="button" className="mc-icon-btn" aria-label="Refresh calendar" onClick={() => void calendar.refetch()} disabled={calendar.isFetching}>
            <RefreshCw size={13} className={calendar.isFetching ? 'animate-spin' : ''} />
          </button>
          <button
            type="button"
            data-testid="calendar-new-event"
            className="mc-btn mc-btn-primary ml-auto"
            disabled={locked}
            onClick={() => openNew(date)}
          >
            <Plus size={13} /> New event
          </button>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3 border-t border-line pt-3">
          <label htmlFor="calendar-zone" className="mc-label">Display time zone</label>
          <select id="calendar-zone" className="mc-select w-auto" value={zoneOverride} onChange={(event) => setZoneOverride(event.target.value)}>
            <option value="">Browser · {browserZone}</option>
            <option value="UTC">UTC</option>
            <option value="America/New_York">America/New_York</option>
            <option value="Europe/London">Europe/London</option>
            <option value="Asia/Dhaka">Asia/Dhaka</option>
          </select>
          <input
            className="mc-input w-auto"
            aria-label="Custom IANA time zone"
            placeholder="IANA zone"
            value={zoneOverride}
            onChange={(event) => setZoneOverride(event.target.value)}
          />
          <span className="mc-caption">Showing {range.start} → {range.end} · {zone}</span>
        </div>
      </section>

      {calendar.error ? (
        <ErrorBlock title="Calendar unavailable" detail={failureLabel(calendar.error)} onRetry={() => void calendar.refetch()} />
      ) : null}
      {!scheduledAvailable ? (
        <Notice tone="warning">
          <span>
            Run scheduling unavailable —{' '}
            {scheduledSource?.reason ?? 'No authoritative confirmed occurrence source is reported.'}{' '}
          </span>
          <Link className="mc-link" to="/settings">Open Settings</Link>
        </Notice>
      ) : null}
      <p className="mc-caption">
        All-day dates do not shift when the display zone changes. Timed events are stored as UTC
        instants with the entered zone and an exclusive end. Calendar entries never notify or
        execute work by themselves.
      </p>

      {form ? (
        <section
          id="calendar-event-form"
          className="mc-panel p-5"
          role="dialog"
          aria-modal="false"
          aria-label={editingId ? 'Edit event' : 'New event'}
        >
          <div className="mb-3 flex items-center justify-between gap-2">
            <h3 className="mc-card-title">{editingId ? 'Edit planned event' : 'New planned event'}</h3>
            <button type="button" className="mc-btn" onClick={() => { setForm(null); setTimeChoice(null) }}>Close</button>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="sm:col-span-2">
              <label htmlFor="event-title" className="mc-label mb-1 block">Title</label>
              <input id="event-title" aria-label="Title" className="mc-input" value={form.title} disabled={locked} {...fieldErrorProps('event-title-error', fieldErrors.title)} onChange={(e) => { setForm({ ...form, title: e.target.value }); clearField('title') }} />
              <FieldError id="event-title-error" message={fieldErrors.title} />
            </div>
            <div className="sm:col-span-2">
              <label className="flex items-center gap-2 text-xs text-text-2">
                <input type="checkbox" checked={form.allDay} disabled={locked} onChange={(e) => setForm({ ...form, allDay: e.target.checked })} />
                All day (date only)
              </label>
            </div>
            <div>
              <label htmlFor="event-start-date" className="mc-label mb-1 block">Start date</label>
              <input id="event-start-date" type="date" className="mc-input" value={form.eventDate} disabled={locked} {...fieldErrorProps('event-start-date-error', fieldErrors.eventDate)} onChange={(e) => { setForm({ ...form, eventDate: e.target.value }); clearField('eventDate') }} />
              <FieldError id="event-start-date-error" message={fieldErrors.eventDate} />
            </div>
            <div>
              <label htmlFor="event-end-date" className="mc-label mb-1 block">End date (exclusive)</label>
              <input id="event-end-date" type="date" className="mc-input" value={form.endDate} disabled={locked} {...fieldErrorProps('event-end-date-error', fieldErrors.endDate)} onChange={(e) => { setForm({ ...form, endDate: e.target.value }); clearField('endDate') }} />
              <FieldError id="event-end-date-error" message={fieldErrors.endDate} />
            </div>
            {!form.allDay ? (
              <>
                <div>
                  <label htmlFor="event-start-time" className="mc-label mb-1 block">Start time</label>
                  <input id="event-start-time" type="time" className="mc-input" value={form.startTime} disabled={locked} {...fieldErrorProps('event-start-time-error', fieldErrors.startTime)} onChange={(e) => { setForm({ ...form, startTime: e.target.value }); clearField('startTime') }} />
                  <FieldError id="event-start-time-error" message={fieldErrors.startTime} />
                </div>
                <div>
                  <label htmlFor="event-end-time" className="mc-label mb-1 block">End time</label>
                  <input id="event-end-time" type="time" className="mc-input" value={form.endTime} disabled={locked} {...fieldErrorProps('event-end-time-error', fieldErrors.endTime)} onChange={(e) => { setForm({ ...form, endTime: e.target.value }); clearField('endTime') }} />
                  <FieldError id="event-end-time-error" message={fieldErrors.endTime} />
                </div>
                <div className="sm:col-span-2">
                  <label htmlFor="event-zone" className="mc-label mb-1 block">IANA time zone for entry</label>
                  <input id="event-zone" className="mc-input" value={form.zone} disabled={locked} {...fieldErrorProps('event-zone-error', fieldErrors.zone)} onChange={(e) => { setForm({ ...form, zone: e.target.value }); clearField('zone') }} />
                  <FieldError id="event-zone-error" message={fieldErrors.zone} />
                </div>
              </>
            ) : null}
            <div>
              <label htmlFor="event-related-kind" className="mc-label mb-1 block">Optional link</label>
              <select id="event-related-kind" className="mc-select" value={form.relatedKind} disabled={locked} onChange={(e) => setForm({ ...form, relatedKind: e.target.value })}>
                <option value="">None</option>
                <option value="task">Task</option>
                <option value="forge_job">Forge job</option>
                <option value="thread">Thread</option>
                <option value="planning_item">Planning item</option>
              </select>
            </div>
            <div>
              <label htmlFor="event-related-id" className="mc-label mb-1 block">Linked record ID</label>
              <input id="event-related-id" className="mc-input" value={form.relatedId} disabled={locked} onChange={(e) => setForm({ ...form, relatedId: e.target.value })} />
            </div>
            <RecordPicker
              kind={form.relatedKind}
              selectedId={form.relatedId}
              onSelect={(id) => setForm((current) => (current ? { ...current, relatedId: id } : current))}
              csrf={csrf}
              token={token}
            />
          </div>
          {timeChoice ? (
            <div className="mc-notice mc-notice-warning mt-3" role="status">
              <div className="min-w-0 flex-1">
                <div className="text-xs font-medium">Ambiguous local time in {form.zone} ({timeChoice.field}). Choose an offset.</div>
                <div className="mt-2 flex flex-wrap gap-2">
                  {timeChoice.offsets.map((candidate) => (
                    <button key={candidate} type="button" className="mc-btn" disabled={locked} onClick={() => chooseOffset(candidate)}>
                      {formatOffset(candidate, form.zone)} · {formatZoned(candidate, 'UTC')} UTC
                    </button>
                  ))}
                </div>
                <p className="mc-caption mt-2">Choosing an offset saves the exact instant in UTC and uses a fresh request ID.</p>
              </div>
            </div>
          ) : null}
          {formError ? <div className="mt-3"><ErrorBlock detail={formError} /></div> : null}
          <div className="mt-4 flex gap-2">
            <button type="button" className="mc-btn mc-btn-primary" disabled={busy || locked} onClick={submitForm}>
              <CalendarDays size={13} /> {editingId ? 'Save changes' : 'Create event'}
            </button>
            <button type="button" className="mc-btn" onClick={() => { setForm(null); setTimeChoice(null) }}>Cancel</button>
          </div>
        </section>
      ) : null}

      {calendar.isPending && token ? (
        view === 'month' ? (
          <div className="mc-panel grid grid-cols-7 gap-1 p-3" role="status" aria-label="Loading calendar">
            {Array.from({ length: 35 }, (_, index) => <div key={index} className="mc-skeleton h-20" />)}
          </div>
        ) : (
          <LoadingBlock label="Loading calendar…" />
        )
      ) : view === 'month' ? (
        <section data-testid="calendar-month" className="mc-panel p-3" aria-label={`Month of ${monthLabel}`}>
          <div role="grid" aria-label={`Calendar month ${monthLabel}`}>
            <div role="row" className="grid grid-cols-7">
              {['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((label) => (
                <div key={label} role="columnheader" className="mc-label px-2 py-1">{label}</div>
              ))}
            </div>
            {Array.from({ length: Math.ceil(gridDays.length / 7) }, (_, week) => (
              <div key={week} role="row" className="grid grid-cols-7">
                {gridDays.slice(week * 7, week * 7 + 7).map((day, index) =>
                  day === null ? (
                    <div key={`empty-${week}-${index}`} role="gridcell" className="min-h-[84px] border-t border-line" />
                  ) : (
                    <div key={day} role="gridcell" className="min-h-[84px] border-t border-line p-1">
                      <button
                        type="button"
                        data-cal-day={day}
                        tabIndex={focusedDate === day ? 0 : -1}
                        aria-label={dayAccessibleName(day)}
                        aria-current={day === date ? 'date' : undefined}
                        className={`flex h-full w-full flex-col items-start gap-1 rounded-control px-1 py-1 text-left hover:bg-ink-1${day === date ? ' bg-signal-dim' : ''}`}
                        onClick={() => setParam('date', day)}
                        onKeyDown={(event) => gridKeyDown(event, day)}
                        onFocus={() => setFocusOverride(day)}
                      >
                        <span className="mc-value mc-text-xs text-text-2">{Number(day.slice(-2))}{' '}</span>
                        {(byDate.get(day) ?? []).slice(0, 3).map((entry) => (
                          <span key={`${entry.source}-${entry.id}`} className="w-full truncate mc-text-2xs text-text-1">{entry.title}{' '}</span>
                        ))}
                        {(byDate.get(day) ?? []).length > 3 ? (
                          <span className="mc-caption">More ({(byDate.get(day) ?? []).length - 3})</span>
                        ) : null}
                      </button>
                    </div>
                  ),
                )}
              </div>
            ))}
          </div>
          <div className="mt-3 border-t border-line pt-3">
            <h4 className="mc-card-title mb-2">Agenda for {date}</h4>
            {!calendar.data ? (
              <p className="mc-caption">
                {entriesUnavailable
                  ? 'Entries for this date are unavailable.'
                  : entriesNotRead
                    ? 'Add an owner token in Settings to read entries for this date.'
                    : 'Entries have not loaded.'}
              </p>
            ) : (byDate.get(date) ?? []).length === 0 ? (
              <p className="mc-caption">No entries for this date.</p>
            ) : (
              <ul className="space-y-1">{(byDate.get(date) ?? []).map((entry) => <li key={`${entry.source}-${entry.id}`}>{entryView(entry)}</li>)}</ul>
            )}
          </div>
        </section>
      ) : (
        <section data-testid="calendar-agenda" className="mc-panel overflow-hidden" aria-label="Agenda">
          {!calendar.data ? (
            entriesUnavailable ? (
              <EmptyState
                title="Calendar unavailable"
                detail={calendar.error ? failureLabel(calendar.error) : 'No calendar read has succeeded.'}
              />
            ) : (
              <EmptyState
                title="Owner token required"
                detail="Add an owner token in Settings to read owner-scoped calendar records."
              />
            )
          ) : agendaDays.length === 0 ? (
            <EmptyState title="No entries in this window" detail="Create a planned event, or check that the server exposes deadlines and confirmed occurrences." />
          ) : (
            agendaDays.map(([day, dayEntries]) => (
              <div key={day} className="border-b border-line last:border-b-0">
                <h4 className="mc-card-title px-4 py-2">{day}</h4>
                <ul className="divide-y divide-line px-2 pb-2">
                  {dayEntries.map((entry) => <li key={`${entry.source}-${entry.id}`}>{entryView(entry)}</li>)}
                </ul>
              </div>
            ))
          )}
        </section>
      )}

      {eventKey && !selectedEntry && !calendar.isPending && !calendar.error ? (
        <Notice tone="info">
          <span className="min-w-0">
            Calendar entry <span className="mc-value">{eventKey}</span> is not in this month's
            loaded window. It may belong to another month, be outside the loaded page, or no
            longer exist. Nothing was selected.
          </span>
          <button type="button" className="mc-btn ml-2" onClick={() => setParam('event', null)}>
            Clear selection
          </button>
        </Notice>
      ) : null}
      {limited ? (
        <p className="mc-caption">Loaded window only — {calendar.data?.entries.length ?? 0} entries in this month. Pagination is not reported.</p>
      ) : null}
      {calendar.isError && calendar.data ? (
        <p className="mc-caption text-amber">Showing the last successful read; the latest refresh failed.</p>
      ) : null}
      {calendar.dataUpdatedAt ? (
        <p className="mc-caption">Updated {formatDateTime(new Date(calendar.dataUpdatedAt).toISOString(), true)} · {zone}</p>
      ) : null}

      {selectedEntry ? (
        <aside className="mc-panel p-5" aria-label={`Calendar entry ${selectedEntry.title}`}>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 className="mc-card-title">{selectedEntry.title}</h3>
              <p className="mc-caption mt-1">
                {SOURCE_LABELS[selectedEntry.source]} ·{' '}
                {selectedEntry.all_day
                  ? `${selectedEntry.date} → ${selectedEntry.end_date ?? '—'}`
                  : selectedEntry.start_at
                    ? `${formatZoned(selectedEntry.start_at, zone)} → ${selectedEntry.end_at ? formatZoned(selectedEntry.end_at, zone) : '—'}`
                    : 'No date reported'}
              </p>
            </div>
            <button type="button" className="mc-btn" onClick={() => setParam('event', null)}>Close</button>
          </div>
          <dl className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-2">
            <Row label="Source" value={SOURCE_LABELS[selectedEntry.source]} />
            <Row label="Time zone" value={selectedEntry.time_zone ?? (selectedEntry.all_day ? 'date only' : zone)} />
            <Row
              label="State"
              value={
                selectedEntry.source === 'scheduled_run'
                  ? 'Confirmed booking (scheduler)'
                  : selectedEntry.source === 'planned_event'
                    ? 'Planned event (not a booking)'
                    : 'Task deadline (not a booking)'
              }
            />
            <Row label="Record ID" value={selectedEntry.id} />
          </dl>
          {selectedEntry.related_resource ? (
            <p className="mt-3">
              {selectedEntry.related_resource.kind === 'task' ? (
                <Link className="mc-link text-xs" to={`/tasks?task=${encodeURIComponent(selectedEntry.related_resource.id)}`}>Open linked task</Link>
              ) : selectedEntry.related_resource.kind === 'forge_job' ? (
                <Link className="mc-link text-xs" to={`/forge?job=${encodeURIComponent(selectedEntry.related_resource.id)}`}>Open linked Forge job</Link>
              ) : selectedEntry.related_resource.kind === 'thread' ? (
                <Link className="mc-link text-xs" to={`/threads?thread=${encodeURIComponent(selectedEntry.related_resource.id)}`}>Open linked thread</Link>
              ) : selectedEntry.related_resource.kind === 'planning_item' ? (
                <Link className="mc-link text-xs" to={`/tasks?scope=planning&task=${encodeURIComponent(selectedEntry.related_resource.id)}`}>Open planning item</Link>
              ) : (
                <span className="mc-caption">Linked record: {selectedEntry.related_resource.kind} {selectedEntry.related_resource.id}</span>
              )}
            </p>
          ) : null}
          {selectedEntry.source === 'scheduled_run' ? (
            <p className="mc-caption mt-3">Confirmed occurrences link to their owning scheduler surface in Settings.</p>
          ) : null}
          <div className="mt-4 flex flex-wrap gap-2 border-t border-line pt-4">
            {editAllowed(selectedEntry) ? (
              <>
                <button type="button" className="mc-btn mc-btn-primary" onClick={() => openEdit(selectedEntry)}>Edit event</button>
                <button type="button" className="mc-btn mc-btn-danger" onClick={() => setDeleteTarget(selectedEntry)}>Delete event</button>
              </>
            ) : (
              <p className="mc-caption">Cannot edit here — {nonEditableReason(selectedEntry)}</p>
            )}
          </div>
        </aside>
      ) : null}

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete this planned event?"
        body={`Delete “${deleteTarget?.title ?? ''}”? This removes the owner-created calendar event only; no task, job or run is affected.`}
        confirmLabel="Delete event"
        busy={busy}
        onConfirm={() => void removeEvent()}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  )
}

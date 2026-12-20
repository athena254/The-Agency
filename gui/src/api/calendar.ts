/*
  Owner-scoped calendar contract (/api/pilot/calendar).

  The server owns time resolution: the client sends the entered local wall
  time plus its IANA zone, and reads UTC instants plus `local_date` back. A
  422 with `field`/`offsets` means the wall time is ambiguous; a nonexistent
  time is also rejected by the server. Generated cron/systemd artifacts are
  filtered server-side and are never constructed here.
*/

import { pilotRequest } from '../stores/auth'
import { failureLabel } from './planning'

export type CalendarSource = 'due_date' | 'planned_event' | 'scheduled_run'

export interface CalendarRelatedResource {
  kind: 'task' | 'thread' | 'forge_job' | 'planning_item' | string
  id: string
}

export interface CalendarEntry {
  id: string
  title: string
  source: CalendarSource
  all_day: boolean
  /** All-day start date (date-only values never shift with display zone). */
  date?: string | null
  end_date?: string | null
  /** UTC instants for timed entries. */
  start_at?: string | null
  end_at?: string | null
  time_zone?: string | null
  related_resource?: CalendarRelatedResource | null
  version?: number
  /** Server-resolved display date for the requested time zone. */
  local_date?: string | null
  editable?: boolean
  non_editable_reason?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface CalendarSourceAvailability {
  available: boolean
  reason?: string | null
  limited?: boolean
}

export interface CalendarResponse {
  start: string
  end: string
  entries: CalendarEntry[]
  time_zone?: string | null
  sources?: Partial<Record<CalendarSource, CalendarSourceAvailability>>
  next_cursor?: string | null
  limited?: boolean
}

export interface CalendarEventInput {
  request_id: string
  title: string
  all_day: boolean
  /** All-day: date-only. Timed: null. */
  date?: string | null
  end_date?: string | null
  /** Timed: naive local `YYYY-MM-DDTHH:mm[:ss]`, interpreted in `time_zone`. */
  start?: string | null
  end?: string | null
  time_zone?: string | null
  related_resource?: CalendarRelatedResource | null
}

export interface CalendarEventPatch {
  version: number
  title?: string
  all_day?: boolean
  date?: string | null
  end_date?: string | null
  start?: string | null
  end?: string | null
  time_zone?: string | null
  related_resource?: CalendarRelatedResource | null
}

export interface TimeChoiceError {
  field: string
  offsets: string[]
}

export function timeChoiceFrom(error: unknown): TimeChoiceError | null {
  if (!error || typeof error !== 'object' || !('status' in error) || error.status !== 422) {
    return null
  }
  const raw = 'body' in error && typeof error.body === 'string' ? error.body : ''
  try {
    const body = JSON.parse(raw) as { field?: string; offsets?: string[] }
    if (!body.field || !Array.isArray(body.offsets)) return null
    return { field: body.field, offsets: body.offsets.filter((value) => typeof value === 'string') }
  } catch {
    return null
  }
}

export function fetchCalendar(
  csrf: string | null,
  options: { start: string; end: string; timeZone: string },
): Promise<CalendarResponse> {
  const params = new URLSearchParams({
    start: options.start,
    end: options.end,
    time_zone: options.timeZone,
  })
  return pilotRequest<CalendarResponse>(`/api/pilot/calendar?${params.toString()}`, { csrf })
}

export function createCalendarEvent(
  csrf: string | null,
  body: CalendarEventInput,
): Promise<{ event: CalendarEntry; replayed: boolean }> {
  return pilotRequest<{ event: CalendarEntry; replayed: boolean }>('/api/pilot/calendar/events', {
    method: 'POST',
    body,
    csrf,
  })
}

/** PATCH returns the bare event; 409 carries the fresh event in its body. */
export function updateCalendarEvent(
  csrf: string | null,
  id: string,
  patch: CalendarEventPatch,
): Promise<CalendarEntry> {
  return pilotRequest<CalendarEntry>(`/api/pilot/calendar/events/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: patch,
    csrf,
  })
}

/** DELETE requires the last observed version for compare-and-set. */
export function deleteCalendarEvent(
  csrf: string | null,
  id: string,
  version: number,
): Promise<{ deleted: boolean; id: string }> {
  return pilotRequest<{ deleted: boolean; id: string }>(
    `/api/pilot/calendar/events/${encodeURIComponent(id)}`,
    { method: 'DELETE', body: { version }, csrf },
  )
}

export { failureLabel }

/* ------------------------------------------------------------------ */
/* Local wall-time helpers                                             */
/* ------------------------------------------------------------------ */

const pad2 = (n: number) => String(n).padStart(2, '0')

interface WallParts {
  year: number
  month: number
  day: number
  hour: number
  minute: number
}

function partsInZone(instant: Date, zone: string): WallParts {
  const formatter = new Intl.DateTimeFormat('en-US', {
    timeZone: zone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  })
  const parts = formatter.formatToParts(instant)
  const pick = (type: Intl.DateTimeFormatPartTypes) =>
    Number(parts.find((part) => part.type === type)?.value ?? '0')
  return {
    year: pick('year'),
    month: pick('month'),
    day: pick('day'),
    hour: pick('hour'),
    minute: pick('minute'),
  }
}

function offsetMinutesAt(utcMs: number, zone: string): number {
  const wall = partsInZone(new Date(utcMs), zone)
  const wallAsUtc = Date.UTC(wall.year, wall.month - 1, wall.day, wall.hour, wall.minute)
  return Math.round((wallAsUtc - Math.floor(utcMs / 60_000) * 60_000) / 60_000)
}

/** Reject a local wall time that does not exist in the chosen IANA zone. */
export function isNonexistentLocal(local: WallParts, zone: string): boolean {
  const wallMs = Date.UTC(local.year, local.month - 1, local.day, local.hour, local.minute)
  const offsets = new Set([
    offsetMinutesAt(wallMs - 12 * 3_600_000, zone),
    offsetMinutesAt(wallMs + 12 * 3_600_000, zone),
  ])
  return ![...offsets].some((offset) => {
    const wall = partsInZone(new Date(wallMs - offset * 60_000), zone)
    return (
      wall.year === local.year &&
      wall.month === local.month &&
      wall.day === local.day &&
      wall.hour === local.hour &&
      wall.minute === local.minute
    )
  })
}

/** Display an instant in an explicit zone; date-only values bypass this. */
export function formatZoned(iso: string, zone: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  const parts = partsInZone(date, zone)
  return `${parts.year}-${pad2(parts.month)}-${pad2(parts.day)} ${pad2(parts.hour)}:${pad2(parts.minute)}`
}

/** UTC offset label for an instant in an explicit zone, e.g. `UTC+02:00`. */
export function formatOffset(iso: string, zone: string): string {
  const minutes = offsetMinutesAt(new Date(iso).getTime(), zone)
  const sign = minutes < 0 ? '-' : '+'
  const absolute = Math.abs(minutes)
  return `UTC${sign}${pad2(Math.floor(absolute / 60))}:${pad2(absolute % 60)}`
}

export function isValidIanaZone(zone: string): boolean {
  if (!zone.trim()) return false
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: zone })
    return true
  } catch {
    return false
  }
}

export function todayInZone(zone: string): string {
  const parts = partsInZone(new Date(), zone)
  return `${parts.year}-${pad2(parts.month)}-${pad2(parts.day)}`
}

export function shiftDate(date: string, days: number): string {
  const [year, month, day] = date.split('-').map(Number)
  const value = new Date(Date.UTC(year, month - 1, day + days))
  return `${value.getUTCFullYear()}-${pad2(value.getUTCMonth() + 1)}-${pad2(value.getUTCDate())}`
}

/**
 * The month around `date` as the server's inclusive date range. The calendar
 * API treats `end` as the last included day (`start <= value <= end`), so
 * returning the first of the next month would leak the next month's first day
 * into this one.
 */
export function monthBounds(date: string): { start: string; end: string } {
  const [year, month] = date.split('-').map(Number)
  const first = new Date(Date.UTC(year, month - 1, 1))
  const last = new Date(Date.UTC(year, month, 0))
  const fmt = (value: Date) =>
    `${value.getUTCFullYear()}-${pad2(value.getUTCMonth() + 1)}-${pad2(value.getUTCDate())}`
  return { start: fmt(first), end: fmt(last) }
}

export function isDateKey(value: unknown): value is string {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const [y, m, d] = value.split('-').map(Number)
  const check = new Date(Date.UTC(y, m - 1, d))
  return check.getUTCFullYear() === y && check.getUTCMonth() === m - 1 && check.getUTCDate() === d
}

/** Naive UTC string for a chosen instant, for explicit-offset disambiguation. */
export function utcNaive(iso: string): string {
  return new Date(iso).toISOString().slice(0, 19)
}

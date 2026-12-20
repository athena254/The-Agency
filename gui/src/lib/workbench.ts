/*
  Bounded, terminal-safe text for the IDE workbench.

  Server text (thread titles, states, reasons) can carry ANSI/VT control
  sequences. The workbench renders it as plain text: escape sequences are
  removed, remaining control characters are dropped, and the result is bounded
  by lines and characters so one record cannot flood a pane or hide content
  behind terminal formatting.
*/

export interface WorkbenchTextLimits {
  /** Maximum rendered characters, including the truncation mark. */
  maxChars?: number
  /** Maximum rendered lines. */
  maxLines?: number
}

export interface WorkbenchText {
  text: string
  truncated: boolean
}

/** Shared pane budgets. Every server string rendered in the IDE uses one. */
export const WORKBENCH_LIMITS = {
  sessionTitle: 60,
  recordTitle: 120,
  field: 80,
  outputLines: 40,
  outputChars: 4000,
} as const

// Order matters: multi-character escape strings are removed before the
// two-character ESC fallback can eat their introducer and leave the payload.
// Matching control characters is the point of this module: they are removed
// before any server text reaches the DOM.
/* eslint-disable no-control-regex */
const ESC_STRING = /\u001b[P^_X][\s\S]*?(?:\u001b\\|$)/g // DCS / SOS / PM / APC
const OSC = /\u001b\][\s\S]*?(?:\u0007|\u001b\\|$)/g // window title, hyperlinks
const CSI = /\u001b\[[0-?]*[ -/]*[@-~]/g // colours, cursor movement, erase
const ESCAPE = /\u001b[@-_]?/g // remaining two-character sequences / lone ESC
const C0 = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g // keep \n and \t here
const C1 = /[\u0080-\u009f]/g
/* eslint-enable no-control-regex */

/**
 * Remove terminal control sequences and control characters.
 * Newlines survive; carriage returns become newlines; tabs become spaces.
 */
export function stripTerminalSequences(value: string): string {
  return value
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .replace(ESC_STRING, '')
    .replace(OSC, '')
    .replace(CSI, '')
    .replace(ESCAPE, '')
    .replace(C0, '')
    .replace(C1, '')
    .replace(/\t/g, '  ')
}

/**
 * Terminal-safe, bounded rendering of an arbitrary server value.
 *
 * A truncated result always ends with `…` and never exceeds `maxChars`
 * characters or `maxLines` lines (the mark is included in the budget).
 */
export function sanitizeWorkbenchText(
  value: unknown,
  { maxChars = WORKBENCH_LIMITS.outputChars, maxLines = WORKBENCH_LIMITS.outputLines }: WorkbenchTextLimits = {},
): WorkbenchText {
  const raw = typeof value === 'string' ? value : value == null ? '' : String(value)
  const clean = stripTerminalSequences(raw)
  const lines = clean.split('\n')
  const lineLimit = Math.max(0, maxLines)
  const charLimit = Math.max(1, maxChars)

  let truncated = lines.length > lineLimit
  let text = truncated ? lines.slice(0, lineLimit).join('\n') : clean

  if (text.length > charLimit) {
    text = text.slice(0, charLimit - 1)
    truncated = true
  }
  text = text.trimEnd()
  if (truncated) text = `${text}…`
  return { text, truncated }
}

/** One-line, bounded form for list rows and labels. */
export function workbenchLabel(value: unknown, maxChars: number): string {
  return sanitizeWorkbenchText(value, { maxChars, maxLines: 1 }).text
}

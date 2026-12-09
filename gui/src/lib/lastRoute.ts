/*
  Remembers the last Mission Control route (path + query only) in
  sessionStorage so a reload/deep-link can return the owner to the page they
  were on after re-unlocking. The owner bearer is NEVER stored here — it stays
  memory-only in stores/auth.ts; this module only ever sees a route string.
*/

const KEY = 'mc:last-route'

function isRestorableRoute(path: string): boolean {
  return (
    path.startsWith('/') &&
    !path.startsWith('//') &&
    !path.startsWith('/settings')
  )
}

/** Remember a route unless it is Settings itself (the unlock landing page). */
export function rememberMcRoute(path: string): void {
  if (!isRestorableRoute(path)) return
  try {
    window.sessionStorage.setItem(KEY, path)
  } catch {
    // Storage unavailable (private mode / quota): route restore is a nicety.
  }
}

/** Read and clear the remembered route; null when absent or not a local path. */
export function takeMcRoute(): string | null {
  try {
    const path = window.sessionStorage.getItem(KEY)
    window.sessionStorage.removeItem(KEY)
    return path && isRestorableRoute(path) ? path : null
  } catch {
    return null
  }
}

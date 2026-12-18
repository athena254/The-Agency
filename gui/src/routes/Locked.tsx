import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { Eye, EyeOff, Lock } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { fetchCapabilities, useCsrf } from '../api/pilot'
import { useAuth } from '../stores/auth'
import { takeMcRoute } from '../lib/lastRoute'
import { FieldError, fieldErrorProps, focusFirstInvalid, parseFieldErrors } from '../components/ui'

export function LockedPanel({
  icon: Icon,
  title,
  detail,
  gates,
}: {
  icon: LucideIcon
  title: string
  detail: string
  gates: string[]
}) {
  return (
    <div className="mc-panel flex flex-col items-center px-6 py-12 text-center" role="status">
      <div
        aria-hidden="true"
        className="flex h-12 w-12 items-center justify-center rounded-panel border border-amber/30 bg-amber/10 text-amber"
      >
        <Icon size={20} />
      </div>
      <h2 className="mt-4 text-sm font-semibold text-text-1">{title}</h2>
      <p className="mt-2 max-w-lg text-xs leading-relaxed text-text-3">{detail}</p>
      <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
        {gates.map((gate) => (
          <span
            key={gate}
            className="flex items-center gap-1.5 rounded-control border border-line bg-ink-1 px-2 py-1 font-mono mc-text-2xs text-text-2"
          >
            <Lock size={10} className="text-amber" aria-hidden="true" />
            {gate}
          </span>
        ))}
      </div>
    </div>
  )
}

/**
 * The one verified owner unlock (U05).
 *
 * The pasted bearer is never "connected" by the act of pasting: a successful
 * authenticated read of the owner capabilities surface is required first. A
 * lock or newer unlock while that read is in flight wins over its result, so
 * a late success can never re-verify a token that is no longer installed and
 * a late failure can never restore one that was locked away.
 *
 * Rendered by Settings today; the workspace shell mounts the same component
 * when U04 wires it in, so there is only ever one unlock implementation.
 */
export function UnlockPanel() {
  const { ownerToken, tokenVerified, setTokenVerified, setOwnerToken, setAuthNotice } = useAuth()
  const csrf = useCsrf()
  const navigate = useNavigate()
  const [draft, setDraft] = useState(ownerToken ?? '')
  // Token presence alone is not verification (MC-P1a): start verified only
  // when the shared auth state says a capabilities fetch already succeeded.
  const [verifyState, setVerifyState] = useState<'idle' | 'verifying' | 'verified' | 'rejected'>(
    ownerToken && tokenVerified ? 'verified' : 'idle',
  )
  const [visible, setVisible] = useState(false)
  const [tokenError, setTokenError] = useState<string | null>(null)

  const verifyToken = async (event: FormEvent) => {
    event.preventDefault()
    if (verifyState === 'verifying') return
    const candidate = draft.trim()
    if (!candidate) {
      setOwnerToken(null)
      setDraft('')
      setAuthNotice(null)
      setVerifyState('idle')
      return
    }
    const previousToken = ownerToken
    const previousVerified = tokenVerified
    setAuthNotice(null)
    setVerifyState('verifying')
    // fetchCapabilities reads the in-memory bearer from the auth store, so the
    // candidate is installed for the read; a rejection restores the previous
    // token and never leaves an unverified value connected.
    setOwnerToken(candidate)
    try {
      await fetchCapabilities(csrf)
      // A lock or a newer unlock while the read was in flight wins: never
      // re-verify a token that is no longer the installed one.
      if (useAuth.getState().ownerToken !== candidate) return
      setTokenVerified(true)
      setVerifyState('verified')
      // Fresh unlock after a reload: return to the route the owner was on
      // (path only, kept in sessionStorage). Re-verifying an existing token
      // stays here so Settings work is not interrupted.
      if (!previousToken) {
        const destination = takeMcRoute()
        if (destination) navigate(destination)
      }
    } catch (error) {
      // Same rule on failure: never restore a token over a newer lock/unlock.
      if (useAuth.getState().ownerToken !== candidate) return
      setOwnerToken(previousToken)
      // Restore-on-failure: the previous token keeps its verified state.
      setTokenVerified(Boolean(previousToken) && previousVerified)
      setVerifyState('rejected')
      const parsed = parseFieldErrors(error)
      setTokenError(
        parsed.token ?? parsed.bearer ?? parsed.owner_token ??
          'Token rejected — check the pasted value and try again.',
      )
      window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('owner-token-form')))
    }
  }

  return (
    <>
      <form id="owner-token-form" className="flex flex-wrap items-start gap-2" onSubmit={(event) => void verifyToken(event)}>
        <div className="relative min-w-0 flex-1 basis-52">
          <label htmlFor="mc-owner-token" className="sr-only">Owner pilot bearer token</label>
          <input
            id="mc-owner-token"
            className="mc-input pr-14"
            type={visible ? 'text' : 'password'}
            value={draft}
            {...fieldErrorProps('mc-owner-token-error', tokenError)}
            onChange={(e) => {
              setDraft(e.target.value)
              setTokenError(null)
            }}
            placeholder="paste owner token"
            autoComplete="off"
            spellCheck={false}
          />
          <FieldError id="mc-owner-token-error" message={tokenError} />
          <button
            type="button"
            className="absolute right-1 top-1/2 flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded-control text-text-3 hover:text-text-1"
            onClick={() => setVisible((value) => !value)}
            aria-label={visible ? 'Hide token' : 'Show token'}
          >
            {visible ? <EyeOff size={14} /> : <Eye size={14} />}
          </button>
        </div>
        <button type="submit" className="mc-btn mc-btn-primary flex-none" disabled={verifyState === 'verifying'}>
          Save
        </button>
        {ownerToken ? (
          <button type="button" className="mc-btn mc-btn-danger flex-none" onClick={() => {
            setOwnerToken(null)
            setTokenVerified(false)
            setDraft('')
            setAuthNotice(null)
            setVerifyState('idle')
          }}>
            Clear
          </button>
        ) : null}
      </form>
      <div className="mt-2 flex items-center gap-2 text-xs" aria-live="polite">
        <span className={`mc-status-dot ${verifyState === 'verified' ? 'bg-green' : 'bg-amber'}`} />
        <span className="text-text-3">
          {verifyState === 'verified'
            ? 'Token set for this session'
            : verifyState === 'verifying'
              ? 'Verifying…'
              : verifyState === 'rejected'
                ? 'Token rejected'
                : ownerToken
                  ? 'Token set — not verified yet'
                  : 'No token set'}
        </span>
      </div>
      <details className="mt-2 text-xs text-text-3">
        <summary className="cursor-pointer">How verification works</summary>
        <p className="mt-1 leading-relaxed">
          The token is checked with an authenticated read of the owner capabilities surface before
          the connected badge appears. It stays in memory for this session only.
        </p>
      </details>
    </>
  )
}

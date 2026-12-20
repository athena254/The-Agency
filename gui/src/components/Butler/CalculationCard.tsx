/* Typed presentation of a calculator verification receipt (never message text). */

import type { CalculatorReceipt } from '../../api/pilot'
import type { Tone } from '../tones'
import { Badge } from '../ui'

const VERDICT: Record<string, { label: string; detail: string }> = {
  passed: {
    label: 'Passed',
    detail: 'The checker recomputed the expression and the answer matches.',
  },
  failed: {
    label: 'Failed',
    detail: "The answer does not match the checker's result.",
  },
  unable_to_verify: {
    label: 'Could not verify',
    detail: 'The answer was not a plain integer, so the checker could not verify it.',
  },
}

function verdictTone(status: string): Tone {
  if (status === 'passed') return 'green'
  if (status === 'failed') return 'red'
  return 'amber'
}

/**
 * Renders only what the typed receipt reports. `executionState` is the task
 * view's execution state; `rawContent` is the stored owner message, kept
 * behind a disclosure for debugging instead of being shown as the prompt.
 */
export function CalculationCard({
  receipt,
  executionState,
  rawContent,
}: {
  receipt: CalculatorReceipt
  executionState: string
  rawContent: string
}) {
  const verdict = VERDICT[receipt.status] ?? {
    label: receipt.status,
    detail: 'The checker reported this verdict.',
  }
  return (
    <section
      className="mt-1 rounded-control border border-line bg-ink-2 px-3 py-2"
      aria-label="Calculation result"
      data-testid="calculation-card"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="mc-meta">Calculation</span>
        <Badge tone={verdictTone(receipt.status)}>{verdict.label}</Badge>
        <code className="mc-value text-xs">{receipt.expression}</code>
      </div>
      <p className="mt-1 text-xs text-text-2">{verdict.detail}</p>
      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs">
        <dt className="mc-caption">Execution</dt>
        <dd className="mc-value text-text-2">{executionState || 'Not reported'}</dd>
        <dt className="mc-caption">Expected</dt>
        <dd className="mc-value text-text-1">{receipt.expected}</dd>
        <dt className="mc-caption">Observed</dt>
        <dd className="mc-value text-text-1">{receipt.observed ?? 'No integer answer'}</dd>
        <dt className="mc-caption">Method</dt>
        <dd className="mc-value text-text-2">{receipt.method}</dd>
      </dl>
      <details className="mt-1" data-testid="receipt-details">
        <summary className="mc-caption cursor-pointer">Receipt details</summary>
        <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs">
          <dt className="mc-caption">Task binding</dt>
          <dd className="mc-value break-all text-text-2">{receipt.task_id}</dd>
          <dt className="mc-caption">Request</dt>
          <dd className="mc-value break-all text-text-2">{receipt.request_id}</dd>
          <dt className="mc-caption">Schema</dt>
          <dd className="mc-value text-text-2">{receipt.schema_version}</dd>
          <dt className="mc-caption">Reason</dt>
          <dd className="mc-value text-text-2">{receipt.reason}</dd>
          <dt className="mc-caption">Criteria sha256</dt>
          <dd className="mc-value break-all text-text-3">{receipt.criteria_sha256}</dd>
          <dt className="mc-caption">Output sha256</dt>
          <dd className="mc-value break-all text-text-3">{receipt.output_sha256}</dd>
        </dl>
      </details>
      <details className="mt-1">
        <summary className="mc-caption cursor-pointer">Raw message</summary>
        <pre className="mt-1 whitespace-pre-wrap break-words text-xs text-text-3">
          {rawContent}
        </pre>
      </details>
    </section>
  )
}

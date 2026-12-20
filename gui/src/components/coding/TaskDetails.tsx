/*
  Coding task detail sections (R08, middle receipt + right change column).

  Presentational only: the route owns the polled task view and the receipt,
  these sections render exactly what the server supplied. A hash is shown
  abbreviated with the full value kept for assistive technology, and a digest
  is never expanded into diff text. Absent projections say so instead of
  rendering an empty success.
*/

import { AlertTriangle, FileText, ShieldCheck, TestTube2 } from 'lucide-react'
import type { CodingReceiptView, OwnerTaskView } from '../../api/pilot'
import { shortValue } from '../../lib/coding'
import { Badge, EmptyState, Notice, Row, StateBadge } from '../ui'

/** Abbreviated visible value; the full value stays available to AT. */
export function HashValue({ value, label }: { value: string | null; label: string }) {
  if (!value) return <span className="mc-value">not reported</span>
  return (
    <span className="mc-value break-all">
      <span title={value}>{shortValue(value, 12)}</span>
      <span className="sr-only"> (full {label}: {value})</span>
    </span>
  )
}

function YesNo({ value, yes, no }: { value: boolean | null; yes: string; no: string }) {
  if (value === null) return <span className="mc-value">not reported</span>
  return (
    <span className="mc-value">
      {value ? yes : no}
    </span>
  )
}

/** One reported task: phase, identities, receipt and its binding. */
export function ReceiptSection({
  view,
  receipt,
  error,
}: {
  view: OwnerTaskView | null
  receipt: CodingReceiptView | null
  error: string | null
}) {
  if (!view) {
    return (
      <EmptyState
        title="No task selected"
        detail="Open a task link (?task=…) or submit a request to read its receipt."
      />
    )
  }
  const body = receipt?.receipt ?? null
  const outcome = receipt?.objective_status ?? body?.objective_status ?? null

  return (
    <div className="space-y-4">
      {error ? (
        <div role="alert">
          <Notice tone="warning">{error}</Notice>
        </div>
      ) : null}

      <div className="border-t border-line pt-4">
        <div className="mb-2 flex items-center gap-2">
          <FileText size={13} aria-hidden="true" className="text-text-3" />
          <h3 className="mc-card-title">Receipt</h3>
          {receipt ? (
            <span className="mc-badge border-line bg-ink-1 text-text-2">{receipt.reason}</span>
          ) : null}
        </div>

        {!receipt ? (
          <p role="status" className="mc-caption">
            Waiting for the receipt read…
          </p>
        ) : body ? (
          <div className="space-y-4">
            {outcome ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="mc-label">Objective</span>
                <Badge
                  tone={
                    outcome === 'passed' ? 'green' : outcome === 'failed' ? 'red' : 'amber'
                  }
                >
                  {outcome}
                </Badge>
                {outcome === 'passed' ? null : (
                  <span className="mc-caption">
                    {outcome === 'failed'
                      ? 'The objective did not pass; this is not a success.'
                      : 'The objective could not be verified; this is not a success.'}
                  </span>
                )}
              </div>
            ) : null}
            <dl className="space-y-1.5">
              <Row label="Reason">{body.reason}</Row>
              <Row label="Tests run">
                <YesNo value={body.tests_run} yes="yes" no="no" />
              </Row>
              <Row label="Release authorized">
                <YesNo value={body.release_authorized} yes="yes" no="no" />
              </Row>
              <Row label="Plan sha256">
                <HashValue value={body.plan_sha256} label="plan sha256" />
              </Row>
              <Row label="Patch sha256">
                <HashValue value={body.patch_sha256} label="patch sha256" />
              </Row>
              <Row label="Artifact sha256">
                <HashValue value={body.artifact_sha256} label="artifact sha256" />
              </Row>
              <Row label="Forge report">{body.forge_report_id}</Row>
              <Row label="Forge sha256">
                <HashValue value={body.forge_report_sha256} label="forge report sha256" />
              </Row>
            </dl>

            <div>
              <div className="mc-meta mb-2">Binding</div>
              <dl className="space-y-1.5">
                <Row label="Profile">{body.binding.profile_id}</Row>
                <Row label="Blueprint">
                  {`${body.binding.blueprint_id}@${body.binding.blueprint_version}`}
                </Row>
                <Row label="Runtime agent">
                  <HashValue value={body.binding.runtime_agent_id} label="runtime agent ID" />
                </Row>
                <Row label="Base commit">
                  <HashValue value={body.binding.base_commit} label="base commit" />
                </Row>
                <Row label="Checker">
                  <HashValue value={body.binding.checker_sha256} label="checker sha256" />
                </Row>
                <Row label="Criteria">
                  <HashValue value={body.binding.criteria_sha256} label="criteria sha256" />
                </Row>
              </dl>
            </div>
          </div>
        ) : (
          <div role="status" className="mc-caption space-y-1">
            {receipt.reason === 'not_completed' ? (
              <p>
                No receipt yet: the task has not reached a completed state. Nothing here is a
                success.
              </p>
            ) : receipt.reason === 'not_requested' ? (
              <p>
                No coding receipt exists for this task. It may be an ordinary Butler turn rather
                than a coding task.
              </p>
            ) : receipt.reason === 'available' ? (
              <p className="text-amber">
                The server reported a receipt as available but supplied none. This is not a
                success.
              </p>
            ) : (
              <p>The server reported no receipt ({receipt.reason}).</p>
            )}
            {receipt.objective_status ? (
              <p>
                Outcome: {receipt.objective_status}
                {receipt.forge_gate ? ` · forge gate ${receipt.forge_gate}` : ''}
                {receipt.evidence_phase ? ` · evidence ${receipt.evidence_phase}` : ''}
              </p>
            ) : null}
          </div>
        )}
      </div>
    </div>
  )
}

/** Changed files, diff and checks - each rendered only when supplied. */
export function ChangeSection({
  view,
  receipt,
}: {
  view: OwnerTaskView | null
  receipt: CodingReceiptView | null
}) {
  const body = receipt?.receipt ?? null
  const response = view?.response ?? null
  return (
    <div className="space-y-4">
      <section aria-labelledby="coding-change-files">
        <div className="mb-2 flex items-center gap-2">
          <FileText size={13} aria-hidden="true" className="text-text-3" />
          <h3 id="coding-change-files" className="mc-card-title">
            Changed files
          </h3>
        </div>
        <p className="mc-caption" data-testid="coding-changed-files">
          No changed-file list is supplied for coding tasks by this server.
        </p>
      </section>

      <section aria-labelledby="coding-change-diff" className="border-t border-line pt-4">
        <div className="mb-2 flex items-center gap-2">
          <FileText size={13} aria-hidden="true" className="text-text-3" />
          <h3 id="coding-change-diff" className="mc-card-title">
            Diff
          </h3>
        </div>
        {response ? (
          <>
            <p className="mc-caption mb-2">Committed response supplied by the server.</p>
            <pre
              data-testid="coding-diff"
              className="whitespace-pre-wrap break-words rounded-control border border-line bg-ink-1 px-3 py-2 mc-value mc-text-115 text-text-1"
            >
              {response}
            </pre>
          </>
        ) : (
          <p className="mc-caption" data-testid="coding-diff">
            No diff text is supplied for this task. A digest is never expanded into a diff.
          </p>
        )}
      </section>

      <section aria-labelledby="coding-change-checks" className="border-t border-line pt-4">
        <div className="mb-2 flex items-center gap-2">
          <TestTube2 size={13} aria-hidden="true" className="text-text-3" />
          <h3 id="coding-change-checks" className="mc-card-title">
            Checks
          </h3>
        </div>
        {body ? (
          <dl className="space-y-1.5">
            <Row label="Objective">
              <StateBadge state={body.objective_status} />
            </Row>
            <Row label="Tests run">
              <YesNo value={body.tests_run} yes="yes" no="no" />
            </Row>
            <Row label="Release authorized">
              <YesNo value={body.release_authorized} yes="yes" no="no" />
            </Row>
            <Row label="Forge gate">
              {receipt?.forge_gate ?? 'not reported'}
            </Row>
            <Row label="Evidence phase">
              {receipt?.evidence_phase ?? 'not reported'}
            </Row>
          </dl>
        ) : (
          <p className="mc-caption" data-testid="coding-checks">
            No check details are supplied yet. Objective and test results appear with the
            receipt.
          </p>
        )}
        <p className="mc-caption mt-2">
          Per-check detail is not supplied by this server; only the recorded objective and the
          tests-run flag are shown.
        </p>
      </section>

      {receipt && !body ? (
        <div className="flex items-start gap-2 border-t border-line pt-4">
          <AlertTriangle size={13} aria-hidden="true" className="mt-0.5 flex-none text-amber" />
          <p className="mc-caption">
            Execution state {receipt.execution_state} · reason {receipt.reason}. No approved
            patch or artifact is readable from this receipt.
          </p>
        </div>
      ) : null}

      {body ? (
        <p className="mc-caption flex items-start gap-2 border-t border-line pt-4">
          <ShieldCheck size={13} aria-hidden="true" className="mt-0.5 flex-none text-text-3" />
          A passing check or approval alone does not authorize release.
        </p>
      ) : null}
    </div>
  )
}

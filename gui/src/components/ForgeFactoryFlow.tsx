/*
  Forge factory line (R07).

  A selectable line of stations, a text/list view that is always available, and
  the selected station's own detail. The line is presentation of one selected
  job: station choice lives in the URL next to `job`, `attempt`, `tab`, `view`
  and `node`, so it is the same selection model the shared inspector explains -
  never a second record selection.
*/

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Row, StatusDot, ToggleGroup, type Tone } from './ui'
import type {
  CheckCategory,
  Station,
  StationId,
  StationTone,
} from '../lib/forgeStations'

const STATION_TONE: Record<StationTone, Tone> = {
  positive: 'green',
  negative: 'red',
  attention: 'amber',
  neutral: 'signal',
  muted: 'muted',
}

const CHECK_TONE: Record<CheckCategory, Tone> = {
  passed: 'green',
  failed: 'red',
  not_run: 'muted',
  unknown: 'muted',
  unavailable: 'muted',
  stale: 'amber',
}

const CHECK_LABEL: Record<CheckCategory, string> = {
  passed: 'Passed',
  failed: 'Failed',
  not_run: 'Not run',
  unknown: 'Unknown',
  unavailable: 'Unavailable',
  stale: 'Stale',
}

/**
 * Evidence links always carry both IDs: the job scope is mandatory on the
 * server, so an evidence ID alone would open an unrelated fallback.
 */
export function ForgeEvidenceLink({ id, jobId }: { id: string; jobId: string | null }) {
  if (!jobId) {
    return <span className="mc-caption">Evidence {id.slice(0, 12)} (no job scope)</span>
  }
  const params = new URLSearchParams({ evidence: id, job: jobId })
  return (
    <Link to={`/evidence?${params.toString()}`} className="mc-link text-xs" title={id}>
      Evidence {id.slice(0, 12)}
    </Link>
  )
}

function StationButton({
  station,
  selected,
  onSelect,
  compact = false,
}: {
  station: Station
  selected: boolean
  onSelect: (id: StationId) => void
  compact?: boolean
}) {
  return (
    <button
      type="button"
      data-station={station.id}
      data-state={station.state}
      data-current={station.current ? 'true' : undefined}
      aria-pressed={selected}
      aria-current={station.current ? 'step' : undefined}
      className={`flex w-full min-w-0 items-start gap-2 rounded-control px-2 py-2 text-left ${
        selected ? 'mc-toggle-selected' : ''
      }`}
      onClick={() => onSelect(station.id)}
    >
      <StatusDot tone={STATION_TONE[station.tone]} label={station.state} />
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-xs text-text-1">{station.label}</span>
          {station.current ? <span className="mc-caption">Current</span> : null}
        </span>
        <span className="mc-caption block">{station.state}</span>
        {!compact && station.at ? (
          <span className="mc-value mc-text-2xs block text-text-3">{station.at}</span>
        ) : null}
        {compact ? <span className="mc-caption mt-0.5 block">{station.summary}</span> : null}
      </span>
    </button>
  )
}

function ChecksTable({ station, jobId }: { station: Station; jobId: string | null }) {
  const checks = station.checks
  if (!checks) return null
  const { tally, rows } = checks
  return (
    <div className="mt-3">
      <div className="flex flex-wrap gap-1" aria-label="Check tally">
        <Badge tone={tally.passed ? 'green' : 'muted'}>Passed {tally.passed}</Badge>
        <Badge tone={tally.failed ? 'red' : 'muted'}>Failed {tally.failed}</Badge>
        <Badge tone="muted">Not run {tally.notRun}</Badge>
        <Badge tone="muted">Unknown {tally.unknown}</Badge>
        <Badge tone="muted">Unavailable {tally.unavailable}</Badge>
        {tally.stale ? <Badge tone="amber">Stale {tally.stale}</Badge> : null}
      </div>
      <div
        className="mc-table-wrap mt-2"
        tabIndex={0}
        role="region"
        aria-label="Verify checks table"
      >
        <table className="w-full text-left">
          <caption className="sr-only">
            Check rows for the selected attempt, each classified separately
          </caption>
          <thead>
            <tr className="border-b border-line">
              <th scope="col" className="mc-meta px-2 py-2 font-normal">Check</th>
              <th scope="col" className="mc-meta px-2 py-2 font-normal">Result</th>
              <th scope="col" className="mc-meta px-2 py-2 font-normal">Candidate SHA</th>
              <th scope="col" className="mc-meta px-2 py-2 font-normal">Time</th>
              <th scope="col" className="mc-meta px-2 py-2 font-normal">Evidence</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {rows.map((row, index) => (
              <tr key={`${row.name}-${index}`}>
                <td className="px-2 py-2 text-xs text-text-1">{row.name}</td>
                <td className="px-2 py-2 text-xs">
                  <Badge tone={CHECK_TONE[row.category]}>{CHECK_LABEL[row.category]}</Badge>
                  {row.result && row.category !== 'passed' && row.category !== 'failed' ? (
                    <span className="mc-caption mt-0.5 block">reported {row.result}</span>
                  ) : null}
                </td>
                <td className="mc-value mc-text-xs px-2 py-2 text-text-2">
                  {row.candidate_sha ?? 'Unknown'}
                </td>
                <td className="mc-value mc-text-xs px-2 py-2 text-text-3">
                  {row.at ?? 'Not reported'}
                </td>
                <td className="px-2 py-2">
                  {row.evidence_id ? (
                    <ForgeEvidenceLink id={row.evidence_id} jobId={jobId} />
                  ) : (
                    <span className="mc-caption">No evidence available</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function StationDetail({ station, jobId }: { station: Station; jobId: string | null }) {
  return (
    <section
      className="mt-4 border-t border-line pt-3"
      data-testid="forge-station-detail"
      aria-label={`${station.label} station detail`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="mc-card-title">{station.label} station</h4>
        <Badge tone={STATION_TONE[station.tone]}>{station.state}</Badge>
      </div>
      <p className="mc-caption mt-1">{station.summary}</p>
      {station.facts.length ? (
        <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
          {station.facts.map((fact) => (
            <Row key={fact.label} label={fact.label} value={fact.value} />
          ))}
        </dl>
      ) : null}
      {station.evidenceId ? (
        <div className="mt-2">
          <ForgeEvidenceLink id={station.evidenceId} jobId={jobId} />
        </div>
      ) : null}
      <ChecksTable station={station} jobId={jobId} />
    </section>
  )
}

export function ForgeFactoryFlow({
  stations,
  selected,
  onSelect,
  jobId,
}: {
  stations: Station[]
  selected: StationId
  onSelect: (id: StationId) => void
  jobId: string | null
}) {
  // Presentation only, like the Repository Map List/Graph switch: never a
  // record selection, so it stays local instead of entering the URL.
  const [view, setView] = useState<'timeline' | 'list'>('timeline')
  const selectedStation = stations.find((station) => station.id === selected) ?? stations[0]
  return (
    <section className="mc-panel p-4" aria-label="Forge factory line" data-testid="forge-factory">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="mc-card-title">Software factory</h3>
          <p className="mc-caption mt-1">
            Each station shows only what the selected job's own record reports. A passing check, an
            approval and a delivery are three separate records.
          </p>
        </div>
        <ToggleGroup
          ariaLabel="Factory line view"
          items={[
            { key: 'timeline', label: 'Timeline' },
            { key: 'list', label: 'List' },
          ]}
          value={view}
          onChange={setView}
        />
      </div>

      {view === 'timeline' ? (
        <ol
          className="mt-4 flex flex-col border-line max-sm:border-l max-sm:pl-3 sm:flex-row sm:flex-wrap sm:border-l-0 sm:pl-0"
          aria-label="Forge factory stations"
          data-testid="forge-stations"
        >
          {stations.map((station, index) => (
            <li key={station.id} className="relative min-w-0 sm:flex-1">
              {index ? (
                <span aria-hidden="true" className="mc-caption hidden sm:inline">
                  →
                </span>
              ) : null}
              <StationButton
                station={station}
                selected={selected === station.id}
                onSelect={onSelect}
              />
            </li>
          ))}
        </ol>
      ) : (
        <ul
          className="mt-4 divide-y divide-line"
          aria-label="Forge factory stations"
          data-testid="forge-stations-list"
        >
          {stations.map((station) => (
            <li key={station.id}>
              <StationButton
                station={station}
                selected={selected === station.id}
                onSelect={onSelect}
                compact
              />
            </li>
          ))}
        </ul>
      )}

      {selectedStation ? <StationDetail station={selectedStation} jobId={jobId} /> : null}
    </section>
  )
}

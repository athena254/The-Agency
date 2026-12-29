import { useSearchParams } from 'react-router-dom'
import { ForgePage } from './Forge'
import { IdePage } from './Ide'

export type BuildTab = 'ide' | 'forge'

export function BuildPage({ initialTab }: { initialTab?: BuildTab } = {}) {
  const [params, setParams] = useSearchParams()
  const rawTab = params.get('tab')
  const activeTab: BuildTab =
    rawTab === 'forge' || rawTab === 'ide'
      ? rawTab
      : initialTab ?? (params.has('job') ? 'forge' : 'ide')

  const selectTab = (tab: BuildTab) => {
    const next = new URLSearchParams(params)
    next.set('tab', tab)
    setParams(next)
  }

  return (
    <div className="flex min-h-0 flex-col gap-4" data-testid="build-workspace">
      <div
        role="tablist"
        aria-label="Build modes"
        className="flex flex-wrap items-center gap-2 border-b border-line pb-2"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'ide'}
          className={`mc-btn ${activeTab === 'ide' ? 'mc-btn-primary' : ''}`}
          onClick={() => selectTab('ide')}
        >
          IDE (Interactive)
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'forge'}
          className={`mc-btn ${activeTab === 'forge' ? 'mc-btn-primary' : ''}`}
          onClick={() => selectTab('forge')}
        >
          Forge (Pipeline)
        </button>
      </div>

      <div role="tabpanel" className="min-h-0 flex-1">
        {activeTab === 'forge' ? <ForgePage /> : <IdePage />}
      </div>
    </div>
  )
}

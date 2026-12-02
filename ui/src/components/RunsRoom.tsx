import { useEffect, useState } from 'react'
import { skillsLabel } from '../lib/skillpick'
import { cost, elapsed, runsApi, sessionMeta, STATUS_WORDS, type Run, type RunnerInfo, type RunSession } from '../lib/runs'
import { NewRunForm } from './NewRunForm'
import { ProjectsPanel } from './ProjectsPanel'
import { RunDetail } from './RunDetail'
import { SchedulesPanel } from './SchedulesPanel'

type Props = {
  runs: Run[]
  runner: RunnerInfo | null
  ollamaModels: string[]
  openId: string | null
  onOpen(id: string | null): void
  onChanged(): void
  /** Open the new-run form with this prompt (from Backlog), once. */
  draft?: string | null
  onDraftTaken?(): void
}

export function RunsRoom({ runs, runner, ollamaModels, openId, onOpen, onChanged, draft = null, onDraftTaken }: Props) {
  const [creating, setCreating] = useState(draft !== null)
  const [draftPrompt] = useState(draft ?? '')
  // on a phone there is room for one pane: the list, or the run / form in front of it
  const [front, setFront] = useState(draft !== null)

  useEffect(() => {
    if (draft !== null) onDraftTaken?.()
    // taken once, when the room opens with it
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const [tab, setTab] = useState<'runs' | 'schedules' | 'projects'>('runs')
  const [, tick] = useState(0)
  const [query, setQuery] = useState('')
  const [found, setFound] = useState<RunSession[] | null>(null)
  const [searchError, setSearchError] = useState<string | null>(null)

  useEffect(() => {
    const q = query.trim()
    if (!q) {
      setFound(null)
      setSearchError(null)
      return
    }
    let gone = false
    setFound(null)
    const timer = window.setTimeout(() => {
      runsApi
        .sessions(q)
        .then((list) => {
          if (!gone) {
            setFound(list)
            setSearchError(null)
          }
        })
        .catch((err: unknown) => {
          if (!gone) setSearchError(err instanceof Error ? err.message : 'Search failed')
        })
    }, 250)
    return () => {
      gone = true
      window.clearTimeout(timer)
    }
  }, [query])

  const open = (id: string) => {
    setCreating(false)
    setFront(true)
    onOpen(id)
  }

  useEffect(() => {
    if (!runs.some((r) => r.status === 'running')) return
    const timer = window.setInterval(() => tick((n) => n + 1), 1000)
    return () => window.clearInterval(timer)
  }, [runs])

  useEffect(() => {
    if (!openId && !creating && runs[0]) onOpen(runs[0].id)
  }, [openId, creating, runs, onOpen])

  const tabs = (
    <div className="runs-tabs" role="tablist" aria-label="Runs, schedules or projects">
      {(['runs', 'schedules', 'projects'] as const).map((id) => (
        <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>
          {id === 'runs' ? 'Runs' : id === 'schedules' ? 'Schedules' : 'Projects'}
        </button>
      ))}
    </div>
  )

  if (tab === 'projects') return <ProjectsPanel tabs={tabs} />

  if (tab === 'schedules') {
    return (
      <SchedulesPanel
        runner={runner}
        tabs={tabs}
        onOpenRun={(id) => {
          setTab('runs')
          setCreating(false)
          onChanged()
          onOpen(id)
        }}
      />
    )
  }

  return (
    <div className="runs" data-front={front || undefined}>
      <div className="runs-list">
        <div className="runs-list-head">
          {tabs}
          <button
            type="button"
            className="composer-send"
            onClick={() => {
              setCreating(true)
              setFront(true)
              onOpen(null)
            }}
          >
            New run
          </button>
        </div>
        <p className={runner?.alive ? 'runs-runner' : 'runs-runner runs-runner-down'}>
          {runner == null
            ? 'Checking the runner'
            : runner.alive
              ? `Runner: ${runner.slots_in_use} of ${runner.max_parallel} slots in use${runner.draining ? ', finishing up before it stops' : ''}`
              : 'Runner not running. Start it with: uv run nova runner'}
        </p>
        <label className="visually-hidden" htmlFor="runs-find">Find a past session</label>
        <input
          id="runs-find"
          className="runs-find"
          type="search"
          value={query}
          placeholder="Find a past session"
          onChange={(e) => setQuery(e.target.value)}
        />
        <p className="visually-hidden" role="status">
          {query.trim() && found !== null ? `${found.length} sessions found` : ''}
        </p>
        {query.trim() ? (
          searchError ? (
            <p className="rail-empty">{searchError}</p>
          ) : found === null ? (
            <p className="rail-empty">Searching…</p>
          ) : found.length === 0 ? (
            <p className="rail-empty">No session mentions that.</p>
          ) : (
            <ul aria-label="Sessions found">
              {found.map((s) => (
                <li key={s.session}>
                  <button
                    type="button"
                    aria-current={openId === s.latest.id ? 'true' : undefined}
                    title="Open the newest run of this session: reply there to continue it"
                    onClick={() => open(s.latest.id)}
                  >
                    <span className="run-status" data-status={s.latest.status}>{STATUS_WORDS[s.latest.status]}</span>
                    <span className="runs-title">{s.skill ? `${skillsLabel(s.skill)}: ${s.title}` : s.title}</span>
                    <span className="runs-meta">{sessionMeta(s)}</span>
                    {s.snippet && <span className="runs-snippet">{s.snippet}</span>}
                  </button>
                </li>
              ))}
            </ul>
          )
        ) : runs.length === 0 ? (
          <p className="rail-empty">No runs yet. Start one here, or with the Run button in the Brain room.</p>
        ) : (
          <ul>
            {runs.map((run) => (
              <li key={run.id}>
                <button
                  type="button"
                  aria-current={openId === run.id ? 'true' : undefined}
                  onClick={() => open(run.id)}
                >
                  <span className="run-status" data-status={run.status}>{STATUS_WORDS[run.status]}</span>
                  <span className="runs-title">{run.skill ? `${skillsLabel(run.skill)}: ${run.prompt}` : run.prompt}</span>
                  <span className="runs-meta">
                    {[run.backend ?? run.backend_choice, run.started_at ? elapsed(run.started_at, run.finished_at) : '', cost(run.cost_usd)]
                      .filter(Boolean)
                      .join(', ')}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="runs-pane">
        <button type="button" className="runs-back quiet" onClick={() => setFront(false)}>All runs</button>
        {creating ? (
          <NewRunForm
            initialPrompt={draftPrompt}
            runner={runner}
            ollamaModels={ollamaModels}
            onStarted={(id) => {
              setCreating(false)
              onChanged()
              onOpen(id)
            }}
            onCancel={() => {
              setCreating(false)
              setFront(false)
            }}
          />
        ) : openId ? (
          <RunDetail
            key={openId}
            runId={openId}
            onStatus={onChanged}
            onOpenRun={(id) => {
              onChanged()
              onOpen(id)
            }}
          />
        ) : (
          <div className="run-detail" />
        )}
      </div>
    </div>
  )
}

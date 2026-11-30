import { useEffect, useState } from 'react'
import { skillsLabel } from '../lib/skillpick'
import { cost, elapsed, STATUS_WORDS, type Run, type RunnerInfo } from '../lib/runs'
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
        {runs.length === 0 ? (
          <p className="rail-empty">No runs yet. Start one here, or with the Run button in the Brain room.</p>
        ) : (
          <ul>
            {runs.map((run) => (
              <li key={run.id}>
                <button
                  type="button"
                  aria-current={openId === run.id ? 'true' : undefined}
                  onClick={() => {
                    setCreating(false)
                    setFront(true)
                    onOpen(run.id)
                  }}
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

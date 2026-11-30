import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { backendOptions, modelsFor, runsApi, STATUS_WORDS, type RunnerInfo } from '../lib/runs'
import { describeCron, relative, schedulesApi, type Schedule } from '../lib/schedules'

type Props = {
  runner: RunnerInfo | null
  onOpenRun(id: string): void
  tabs: ReactNode
}

const PRESETS: [string, string][] = [
  ['0 */6 * * *', 'every 6 hours'],
  ['0 9 * * *', 'every day at 09:00'],
  ['0 9 * * 1-5', 'weekdays at 09:00'],
  ['0 9 * * mon', 'Mondays at 09:00'],
  ['0 9 1 * *', 'the 1st of each month at 09:00'],
]

function when(schedule: Schedule): string {
  if (schedule.cron) return describeCron(schedule.cron)
  if (!schedule.run_at) return 'once'
  const date = new Date(schedule.run_at)
  return `once, ${date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}`
}

function NewScheduleForm({ runner, onAdded }: { runner: RunnerInfo | null; onAdded(): void }) {
  const [prompt, setPrompt] = useState('')
  const [skill, setSkill] = useState('')
  const [skills, setSkills] = useState<{ name: string; description: string }[]>([])
  const [repeat, setRepeat] = useState(true)
  const [cron, setCron] = useState(PRESETS[1][0])
  const [runAt, setRunAt] = useState('')
  const [backend, setBackend] = useState('auto')
  const [model, setModel] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    runsApi.skills().then(setSkills, () => setSkills([]))
  }, [])

  const submit = async () => {
    setBusy(true)
    setError(null)
    try {
      await schedulesApi.add({
        prompt: prompt.trim() || undefined,
        skill: skill || null,
        cron: repeat ? cron.trim() : null,
        run_at: repeat ? null : runAt,
        backend: runner?.pin ?? backend,
        model: model.trim() || null,
      })
      setPrompt('')
      setSkill('')
      onAdded()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      className="new-run sched-form"
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
    >
      <h2>New schedule</h2>
      <label>
        <span>What should the agent do?</span>
        <textarea value={prompt} rows={3} maxLength={20000} placeholder="Leave empty to just run the skill"
          onChange={(e) => setPrompt(e.target.value)} />
      </label>
      <label>
        <span>Skill (optional)</span>
        <input list="sched-skill-names" value={skill} placeholder="none" onChange={(e) => setSkill(e.target.value)} />
        <datalist id="sched-skill-names">
          {skills.map((s) => (
            <option key={s.name} value={s.name}>{s.description}</option>
          ))}
        </datalist>
      </label>
      <fieldset className="new-run-mode">
        <legend>When</legend>
        <label><input type="radio" checked={repeat} onChange={() => setRepeat(true)} /> Repeat</label>
        <label><input type="radio" checked={!repeat} onChange={() => setRepeat(false)} /> Once</label>
      </fieldset>
      {repeat ? (
        <div className="new-run-row">
          <label>
            <span>Often used</span>
            <select value={PRESETS.some(([c]) => c === cron) ? cron : ''} onChange={(e) => e.target.value && setCron(e.target.value)}>
              <option value="">your own</option>
              {PRESETS.map(([c, words]) => (
                <option key={c} value={c}>{words}</option>
              ))}
            </select>
          </label>
          <label>
            <span>Cron, local time ({describeCron(cron)})</span>
            <input className="data" value={cron} onChange={(e) => setCron(e.target.value)} />
          </label>
        </div>
      ) : (
        <label>
          <span>Date and time</span>
          <input type="datetime-local" value={runAt} onChange={(e) => setRunAt(e.target.value)} />
        </label>
      )}
      <div className="new-run-row">
        <label>
          <span>Backend</span>
          <select value={runner?.pin ?? backend} disabled={!!runner?.pin} onChange={(e) => setBackend(e.target.value)}>
            {backendOptions(runner).map((b) => (
              <option key={b.id} value={b.id}>
                {b.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Model (optional)</span>
          <input list="sched-models" value={model} placeholder="the default" onChange={(e) => setModel(e.target.value)} />
          <datalist id="sched-models">
            {modelsFor(runner, backend).map((m) => (
              <option key={m} value={m} />
            ))}
          </datalist>
        </label>
      </div>
      {error && <p className="answer-error">{error}</p>}
      <div className="run-actions">
        <button type="submit" className="composer-send" disabled={busy || (!prompt.trim() && !skill) || (!repeat && !runAt)}>
          Add schedule
        </button>
      </div>
    </form>
  )
}

/** Every schedule: when it runs next, how the last run went, and the controls. */
export function SchedulesPanel({ runner, onOpenRun, tabs }: Props) {
  const [list, setList] = useState<Schedule[]>([])
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    schedulesApi.list().then(
      (data) => {
        setList(data.schedules)
        setError(null)
      },
      (e: Error) => setError(e.message),
    )
  }, [])

  useEffect(() => {
    load()
    const timer = window.setInterval(load, 15_000)
    return () => window.clearInterval(timer)
  }, [load])

  const act = (work: Promise<unknown>) => work.then(load, (e: Error) => setError(e.message))

  return (
    <div className="sched">
      <div className="sched-head">
        {tabs}
        <p className="sched-mode">NOVA runs these schedules.</p>
      </div>
      {error && <p className="answer-error">{error}</p>}
      <ul className="sched-list">
        {list.map((s) => (
          <li key={s.id} data-enabled={s.enabled === 1}>
            <div className="sched-what">
              <b>{s.label}</b>
              <span>
                {when(s)}
                {s.source === 'chore' ? ' · built-in chore' : ''}
                {s.model ? ` · ${s.model}` : ''}
              </span>
            </div>
            <div className="sched-next">
              <span>Next</span>
              <b className="data">{s.enabled ? relative(s.next_run_at) : 'paused'}</b>
            </div>
            <div className="sched-last">
              <span>Last</span>
              {s.last_run_id ? (
                <button type="button" className="link" onClick={() => onOpenRun(s.last_run_id!)}>
                  <span className="run-status" data-status={s.last_status ?? ''}>
                    {STATUS_WORDS[s.last_status as 'finished'] ?? s.last_status ?? 'gone'}
                  </span>{' '}
                  {relative(s.last_run_at)}
                </button>
              ) : (
                <b>never here</b>
              )}
            </div>
            <div className="sched-actions">
              <button type="button" className="quiet" disabled={!runner?.alive} title={runner?.alive ? undefined : 'The runner is not running'}
                onClick={() => act(schedulesApi.run(s.id).then((run) => onOpenRun(run.id)))}>
                Run now
              </button>
              <button type="button" className="quiet" onClick={() => act(s.enabled ? schedulesApi.pause(s.id) : schedulesApi.resume(s.id))}>
                {s.enabled ? 'Pause' : 'Resume'}
              </button>
              {s.source === 'custom' && (
                <button type="button" className="quiet" onClick={() => {
                  if (window.confirm(`Delete the schedule "${s.label}"?`)) act(schedulesApi.remove(s.id))
                }}>
                  Delete
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
      <NewScheduleForm runner={runner} onAdded={load} />
    </div>
  )
}

import { useEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from 'react'
import { skillsLabel } from '../lib/skillpick'
import {
  clampListWidth,
  cost,
  elapsed,
  isAutomated,
  isFinal,
  LIST_DEFAULT,
  LIST_MIN,
  loadListWidth,
  runsApi,
  saveListWidth,
  sessionMeta,
  SOURCE_LABEL,
  STATUS_WORDS,
  type Run,
  type RunnerInfo,
  type RunSession,
} from '../lib/runs'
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

  // the list's width: dragged on the line between it and the run, or with the arrow keys there
  const room = useRef<HTMLDivElement>(null)
  const [listWidth, setListWidth] = useState<number | null>(() => loadListWidth())
  const roomWidth = () => room.current?.getBoundingClientRect().width ?? window.innerWidth
  const resizeTo = (px: number | null) => {
    const next = px === null ? null : clampListWidth(px, roomWidth())
    setListWidth(next)
    saveListWidth(next)
  }
  const startDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const left = room.current?.getBoundingClientRect().left ?? 0
    const handle = event.currentTarget
    handle.setPointerCapture(event.pointerId)
    const move = (e: PointerEvent) => setListWidth(clampListWidth(e.clientX - left, roomWidth()))
    const stop = (e: PointerEvent) => {
      handle.removeEventListener('pointermove', move)
      handle.removeEventListener('pointerup', stop)
      handle.removeEventListener('pointercancel', stop)
      resizeTo(e.clientX - left)
    }
    handle.addEventListener('pointermove', move)
    handle.addEventListener('pointerup', stop)
    handle.addEventListener('pointercancel', stop)
  }
  // the room's and the list's real widths: a saved width is clamped to the room it is shown in, and the
  // separator reports the list's real width (the default is set by CSS per screen size)
  const listEl = useRef<HTMLDivElement>(null)
  const [sizes, setSizes] = useState({ room: 0, list: LIST_DEFAULT })
  useEffect(() => {
    const el = room.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const watch = new ResizeObserver(() =>
      setSizes({ room: el.getBoundingClientRect().width, list: listEl.current?.getBoundingClientRect().width ?? LIST_DEFAULT }),
    )
    watch.observe(el)
    return () => watch.disconnect()
  }, [tab]) // the room exists only on the Runs tab
  const fitted = listWidth === null ? null : sizes.room ? clampListWidth(listWidth, sizes.room) : listWidth
  const width = Math.round(fitted ?? sizes.list)

  // cleaning up: pick runs, or delete every automated / finished one at once (the server keeps live ones)
  const [cleaning, setCleaning] = useState(false)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [cleanNote, setCleanNote] = useState<string | null>(null)
  const [cleanBusy, setCleanBusy] = useState(false)
  // runs deleted here: hidden at once, before the list is fetched again
  const [gone, setGone] = useState<Set<string>>(new Set())
  const shown = gone.size ? runs.filter((r) => !gone.has(r.id)) : runs
  const togglePick = (id: string) =>
    setPicked((now) => {
      const next = new Set(now)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  const clean = async (body: { scope: 'automated' | 'all' } | { ids: string[] }, what: string) => {
    setCleanBusy(true)
    setCleanNote(null)
    try {
      const dry = await runsApi.cleanup(body, true)
      const count = dry.would_delete ?? 0
      if (count === 0) {
        setCleanNote(dry.kept.length ? `Nothing to delete: ${dry.kept.length} still running or in an open project change.` : 'Nothing to delete.')
        return
      }
      if (!window.confirm(`Delete ${count} ${what}${count === 1 ? '' : 's'} and their steps? This cannot be undone.`)) return
      const done = await runsApi.cleanup(body)
      setPicked(new Set())
      setGone((now) => new Set([...now, ...done.ids]))
      if (openId && done.ids.includes(openId)) onOpen(null)
      setCleanNote(
        `Deleted ${done.deleted}.` + (done.kept.length ? ` Kept ${done.kept.length}: still running or in an open project change.` : ''),
      )
      onChanged()
    } catch (err) {
      setCleanNote(err instanceof Error ? err.message : 'Could not delete')
    } finally {
      setCleanBusy(false)
    }
  }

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
    if (!openId && !creating && shown[0]) onOpen(shown[0].id)
  }, [openId, creating, shown, onOpen])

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
    <div
      className="runs"
      ref={room}
      data-front={front || undefined}
      data-wide={(fitted ?? 0) >= 420 || undefined}
      style={fitted === null ? undefined : ({ '--runs-list-w': `${fitted}px` } as CSSProperties)}
    >
      <div className="runs-list" ref={listEl}>
        <div className="runs-list-head">
          {tabs}
          <span className="runs-head-actions">
            <button
              type="button"
              className="quiet"
              aria-pressed={cleaning}
              onClick={() => {
                setCleaning((on) => !on)
                setPicked(new Set())
                setCleanNote(null)
              }}
            >
              {cleaning ? 'Done' : 'Clean up'}
            </button>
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
          </span>
        </div>
        {cleaning && (
          <div className="runs-clean" role="group" aria-label="Clean up runs">
            <button type="button" className="quiet" disabled={cleanBusy} onClick={() => void clean({ scope: 'automated' }, 'automated run')}>
              Delete all automated
            </button>
            <button type="button" className="quiet" disabled={cleanBusy} onClick={() => void clean({ scope: 'all' }, 'finished run')}>
              Delete all finished
            </button>
            <button
              type="button"
              className="quiet"
              disabled={cleanBusy}
              onClick={() => setPicked(new Set(shown.filter((r) => isAutomated(r) && isFinal(r)).map((r) => r.id)))}
            >
              Pick automated
            </button>
            <button
              type="button"
              className="composer-send"
              disabled={cleanBusy || picked.size === 0}
              onClick={() => void clean({ ids: [...picked] }, 'run')}
            >
              Delete picked ({picked.size})
            </button>
            <p className="runs-clean-note" role="status">
              {cleanNote ?? 'Automated: scheduled chores, reviews, scripts and preflight checks. Running runs are never deleted.'}
            </p>
          </div>
        )}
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
              {found.filter((s) => !gone.has(s.latest.id)).map((s) => (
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
        ) : shown.length === 0 ? (
          <p className="rail-empty">No runs yet. Start one here, or with the Run button in the Brain room.</p>
        ) : (
          <ul>
            {shown.map((run) => (
              <li key={run.id}>
                {cleaning ? (
                  <label className="runs-pick" data-off={!isFinal(run) || undefined}>
                    <input
                      type="checkbox"
                      checked={picked.has(run.id)}
                      disabled={!isFinal(run)}
                      onChange={() => togglePick(run.id)}
                    />
                    <RunRow run={run} />
                  </label>
                ) : (
                  <button type="button" aria-current={openId === run.id ? 'true' : undefined} onClick={() => open(run.id)}>
                    <RunRow run={run} />
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div
        className="runs-resize"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the run list"
        aria-valuemin={LIST_MIN}
        aria-valuenow={width}
        aria-valuemax={sizes.room ? clampListWidth(Infinity, sizes.room) : undefined}
        tabIndex={0}
        title="Drag to resize; double-click to reset"
        onPointerDown={startDrag}
        onDoubleClick={() => resizeTo(null)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault()
            resizeTo(width + (e.key === 'ArrowRight' ? 32 : -32))
          } else if (e.key === 'Home') {
            e.preventDefault()
            resizeTo(null)
          }
        }}
      />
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

/** One line in the list: status, what it was asked, and the agent, steps, time and cost; a tag when NOVA started it. */
function RunRow({ run }: { run: Run }) {
  const steps = run.tool_count ? `${run.tool_count} step${run.tool_count === 1 ? '' : 's'}` : ''
  return (
    <>
      <span className="run-status" data-status={run.status}>{STATUS_WORDS[run.status]}</span>
      <span className="runs-title">{run.skill ? `${skillsLabel(run.skill)}: ${run.prompt}` : run.prompt}</span>
      <span className="runs-meta">
        {run.source && isAutomated(run) && <span className="runs-source">{SOURCE_LABEL[run.source]}</span>}
        {[run.backend ?? run.backend_choice, steps, run.started_at ? elapsed(run.started_at, run.finished_at) : '', cost(run.cost_usd)]
          .filter(Boolean)
          .join(', ')}
      </span>
    </>
  )
}

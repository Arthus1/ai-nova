import { useEffect, useMemo, useRef, useState } from 'react'
import { skillsLabel } from '../lib/skillpick'
import { isFinal, runsApi, sessionMeta, STATUS_WORDS, type Run, type RunnerInfo, type RunSession, type Workspace } from '../lib/runs'
import { useListResize } from './ListResizer'
import { NewRunForm } from './NewRunForm'
import { ProjectsPanel } from './ProjectsPanel'
import { addMark, closeTab, forgetMarks, hideSession, isOpenTab, loadHidden, loadPinned, loadSeen, loadTabs, nextSeen, removeMark, saveHidden, savePinned, saveSeen, saveTabs, syncTabs, unreadSessions, type Convo, type Seen, type Tab } from '../lib/runtabs'
import { RunThread } from './RunThread'
import { SchedulesPanel } from './SchedulesPanel'
import { WorkspaceTree } from './WorkspaceTree'

type Props = {
  runs: Run[]
  runner: RunnerInfo | null
  ollamaModels: string[]
  llamacppModels?: string[]
  openId: string | null
  onOpen(id: string | null): void
  onChanged(): void
  /** Open the new-run form with this prompt (from Backlog), once. */
  draft?: string | null
  onDraftTaken?(): void
  /** Show the Context panel beside an open conversation. */
  contextPanel?: boolean
  /** Diffs file by file with line comments, and what each message changed. */
  diffReview?: boolean
  /** Open conversations as tabs above the thread, and a dot on the ones that finished since the owner looked. */
  tabs?: boolean
}

export function RunsRoom({ runs, runner, ollamaModels, llamacppModels, openId, onOpen, onChanged, draft = null, onDraftTaken, contextPanel = false, diffReview = false, tabs: tabsOn = false }: Props) {
  const [creating, setCreating] = useState(draft !== null)
  // a new chat from a workspace's "+" starts in that folder or project
  const [newIn, setNewIn] = useState<{ n: number; workspace?: string; projectId?: string }>({ n: 0 })
  const [draftPrompt] = useState(draft ?? '')
  // on a phone there is room for one pane: the list, or the run / form in front of it
  const [front, setFront] = useState(draft !== null)

  useEffect(() => {
    if (draft !== null) onDraftTaken?.()
    // taken once, when the room opens with it
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const [tab, setTab] = useState<'runs' | 'schedules' | 'projects'>('runs')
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

  // the workspaces and their conversations: loaded on opening and whenever App's poll brings new runs
  const [spaces, setSpaces] = useState<Workspace[] | null>(null)
  const [spacesError, setSpacesError] = useState<string | null>(null)
  const runsKey = runs.map((r) => r.id + r.status).join()
  useEffect(() => {
    let gone = false
    runsApi.workspaces().then(
      (r) => {
        if (gone) return
        setSpaces(r.workspaces)
        setSpacesError(null)
      },
      (e: Error) => {
        if (!gone) setSpacesError(e.message)
      },
    )
    return () => {
      gone = true
    }
    // App polls the runs every few seconds: fetch again only when a run appeared, went or changed status,
    // or on coming back from the Projects tab (a project added there is a workspace here)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runsKey, tab])

  const resize = useListResize('nova.runsListWidth', 'Resize the run list', tab) // the room exists only on the Runs tab

  // cleaning up: pick conversations, or delete every automated / finished one at once (the server keeps live ones)
  const [cleaning, setCleaning] = useState(false)
  const [picked, setPicked] = useState<Set<string>>(new Set()) // conversations (their first run id)
  const [cleanNote, setCleanNote] = useState<string | null>(null)
  const [cleanBusy, setCleanBusy] = useState(false)
  // runs deleted here: hidden at once, before the list is fetched again
  const [gone, setGone] = useState<Set<string>>(new Set())
  const shown = gone.size ? runs.filter((r) => !gone.has(r.id)) : runs
  const shownSpaces = (spaces ?? []).map((w) =>
    gone.size ? { ...w, sessions: w.sessions.filter((s) => !s.ids.some((id) => gone.has(id))) } : w,
  )
  const pickedIds = shownSpaces.flatMap((w) => w.sessions.filter((s) => picked.has(s.session)).flatMap((s) => s.ids))
  const pickedCount = shownSpaces.reduce((n, w) => n + w.sessions.filter((s) => picked.has(s.session)).length, 0)
  const togglePick = (id: string) =>
    setPicked((now) => {
      const next = new Set(now)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  // "1 kept: its project change has work in it (Merge all or Discard it first)." — the server's reasons, once each
  const keptNote = (kept: { why: string }[]) => `${kept.length} kept: ${[...new Set(kept.map((k) => k.why))].join('; ')}.`
  const clean = async (body: { scope: 'automated' | 'all' } | { ids: string[] }, what: string) => {
    setCleanBusy(true)
    setCleanNote(null)
    try {
      const dry = await runsApi.cleanup(body, true)
      const count = dry.would_delete ?? 0
      if (count === 0) {
        setCleanNote(dry.kept.length ? `Nothing to delete: ${keptNote(dry.kept)}` : 'Nothing to delete.')
        return
      }
      if (!window.confirm(`Delete ${count} ${what}${count === 1 ? '' : 's'} and their steps? This cannot be undone.`)) return
      const done = await runsApi.cleanup(body)
      setPicked(new Set())
      setGone((now) => new Set([...now, ...done.ids]))
      if (tabsOn) {
        // pins and hides of the conversations just deleted (only those on screen can be matched)
        const deleted = new Set(shownSpaces.flatMap((w) => w.sessions).filter((s) => s.ids.some((id) => done.ids.includes(id))).map((s) => s.session))
        setMarks((m) => ({ pinned: forgetMarks(m.pinned, deleted), hidden: forgetMarks(m.hidden, deleted) }))
      }
      if (openId && done.ids.includes(openId)) onOpen(null)
      setCleanNote(
        `Deleted ${done.deleted}.` + (done.kept.length ? ` ${keptNote(done.kept)}` : ''),
      )
      onChanged()
    } catch (err) {
      setCleanNote(err instanceof Error ? err.message : 'Could not delete')
    } finally {
      setCleanBusy(false)
    }
  }

  const startNew = (where: { workspace?: string; projectId?: string }) => {
    setNewIn((now) => ({ n: now.n + 1, ...where }))
    setCreating(true)
    setFront(true)
    onOpen(null)
  }

  // tabs: the open ones, what was seen, and the conversations the owner closed (no tab again until opened on purpose)
  const [openTabs, setOpenTabs] = useState<Tab[]>(() => (tabsOn ? loadTabs() : []))
  const [seen, setSeen] = useState<Seen | null>(() => (tabsOn ? loadSeen() : null))
  const [closed, setClosed] = useState<Set<string>>(new Set())
  const [pinned, setPinned] = useState<string[]>(() => (tabsOn ? loadPinned() : []))
  const [hidden, setHidden] = useState<string[]>(() => (tabsOn ? loadHidden() : []))
  // the ref holds the newest lists: a handler that ran before an await must not write back older ones
  const marked = useRef({ pinned, hidden })
  const setMarks = (change: (now: { pinned: string[]; hidden: string[] }) => { pinned: string[]; hidden: string[] }) => {
    const now = marked.current
    const next = change(now)
    marked.current = next
    if (next.pinned !== now.pinned) {
      setPinned(next.pinned)
      savePinned(next.pinned)
    }
    if (next.hidden !== now.hidden) {
      setHidden(next.hidden)
      saveHidden(next.hidden)
    }
  }
  const convos: Convo[] = (spaces ?? []).flatMap((w) => w.sessions).filter((s) => !s.ids.some((id) => gone.has(id)))
  const known: Convo[] = [...convos, ...(found ?? []).filter((s) => !gone.has(s.latest.id)).map((s) => ({ ...s, ids: [s.latest.id] }))]
  const convoOf = (id: string) => known.find((c) => c.ids.includes(id))

  useEffect(() => {
    if (!tabsOn) return
    const next = syncTabs(openTabs, known, openId, gone, closed)
    if (next !== openTabs) {
      setOpenTabs(next)
      saveTabs(next)
    }
    // known is rebuilt every render: it changes with spaces and found
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabsOn, spaces, found, gone, openId, closed, openTabs])

  useEffect(() => {
    if (!tabsOn || spaces === null) return
    const next = nextSeen(seen, convos, openTabs, openId)
    if (next !== seen) {
      setSeen(next)
      saveSeen(next)
    }
    // convos is rebuilt every render: it changes with spaces and gone
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabsOn, spaces, gone, openId, openTabs, seen])

  const unread = useMemo(
    () => (tabsOn ? unreadSessions(seen, convos, openId, new Set((spaces ?? []).filter((w) => w.kind === 'automated').flatMap((w) => w.sessions.map((s) => s.session)))) : undefined),
    // convos is rebuilt every render: it changes with spaces and gone
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [tabsOn, seen, spaces, gone, openId],
  )

  // the open conversation's tab stays in view when the strip is longer than the pane
  const stripRef = useRef<HTMLElement>(null)
  useEffect(() => {
    stripRef.current?.querySelector('.run-tab[data-selected]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [openId, openTabs, creating])

  const open = (id: string) => {
    const c = convoOf(id)
    if (c && closed.has(c.session)) setClosed((now) => new Set([...now].filter((s) => s !== c.session)))
    setCreating(false)
    setFront(true)
    onOpen(id)
  }

  useEffect(() => {
    if (openId || creating || !shown[0]) return
    // opening it for the owner does not make a tab, which would bring back one they just closed
    const c = tabsOn ? convoOf(shown[0].id) : undefined
    if (c) setClosed((now) => new Set(now).add(c.session))
    onOpen(shown[0].id)
    // convoOf reads known, rebuilt every render
    // eslint-disable-next-line react-hooks/exhaustive-deps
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
      ref={resize.room}
      data-front={front || undefined}
      data-wide={resize.wide || undefined}
      style={resize.style}
    >
      <div className="runs-list" ref={resize.list}>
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
              onClick={() => startNew({})}
            >
              New chat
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
              onClick={() =>
                setPicked(new Set(shownSpaces.filter((w) => w.kind === 'automated').flatMap((w) => w.sessions.filter((s) => isFinal(s.latest)).map((s) => s.session))))
              }
            >
              Pick automated
            </button>
            <button
              type="button"
              className="composer-send"
              disabled={cleanBusy || pickedCount === 0}
              onClick={() => void clean({ ids: pickedIds }, 'run')}
            >
              Delete picked ({pickedCount})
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
        ) : spaces === null ? (
          <p className="rail-empty">{spacesError ?? 'Loading…'}</p>
        ) : (
          <>
            {spacesError && <p className="rail-empty">{spacesError}</p>}
            {shownSpaces.length === 0 && <p className="rail-empty">No runs yet. Start one here, or with the Run button in the Brain room.</p>}
            <WorkspaceTree
              workspaces={shownSpaces}
              unread={unread}
              marks={
                tabsOn
                  ? {
                      pinned,
                      hidden,
                      onPin: (session) => setMarks((m) => ({ ...m, pinned: addMark(m.pinned, session) })),
                      onUnpin: (session) => setMarks((m) => ({ ...m, pinned: removeMark(m.pinned, session) })),
                      onHide: (session) => setMarks((m) => hideSession(m.pinned, m.hidden, session)),
                      onShow: (session) => setMarks((m) => ({ ...m, hidden: removeMark(m.hidden, session) })),
                    }
                  : undefined
              }
              openId={openId}
              picking={cleaning}
              picked={picked}
              onTogglePick={togglePick}
              onOpen={open}
              onNew={(space) =>
                startNew(space.kind === 'project' ? { projectId: space.project_id ?? undefined } : { workspace: space.path ?? undefined })
              }
              onAdd={async (path) => setSpaces((await runsApi.addWorkspace(path)).workspaces)}
              onRemove={(path) =>
                runsApi.removeWorkspace(path).then(
                  (r) => {
                    setSpaces(r.workspaces)
                    setSpacesError(null)
                  },
                  (e: Error) => setSpacesError(e.message),
                )
              }
            />
          </>
        )}
      </div>
      {resize.separator}
      <div className="runs-pane">
        <button type="button" className="runs-back quiet" onClick={() => setFront(false)}>All runs</button>
        {tabsOn && openTabs.length > 0 && (
          <nav className="run-tabs" aria-label="Open conversations" ref={stripRef}>
            {openTabs.map((t) => {
              const c = known.find((x) => x.session === t.session)
              const selected = !creating && isOpenTab(t, openId, known)
              return (
                <span key={t.session} className="run-tab" data-selected={selected || undefined}>
                  <button type="button" aria-current={selected ? 'true' : undefined} title={t.title} onClick={() => open(t.latest)}>
                    {unread?.has(t.session) && <span className="ws-unread" role="img" aria-label="Unread" />}
                    {c && <span className="run-status" data-status={c.latest.status}>{STATUS_WORDS[c.latest.status]}</span>}
                    <span className="run-tab-title">{t.title}</span>
                  </button>
                  <button
                    type="button"
                    className="run-tab-close"
                    aria-label={`Close tab ${t.title}`}
                    onClick={() => {
                      const done = closeTab(openTabs, t.session, selected)
                      setClosed((now) => new Set(now).add(t.session))
                      setOpenTabs(done.tabs)
                      saveTabs(done.tabs)
                      if (done.open) open(done.open)
                    }}
                  >
                    ×
                  </button>
                </span>
              )
            })}
          </nav>
        )}
        {creating ? (
          <NewRunForm
            key={newIn.n}
            initialPrompt={draftPrompt}
            initialWorkspace={newIn.workspace}
            initialProjectId={newIn.projectId}
            runner={runner}
            ollamaModels={ollamaModels}
            llamacppModels={llamacppModels}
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
          <RunThread runId={openId} runner={runner} ollamaModels={ollamaModels} llamacppModels={llamacppModels} workspaces={spaces ?? []} onOpen={open} onChanged={onChanged} contextPanel={contextPanel} diffReview={diffReview} />
        ) : (
          <div className="run-detail" />
        )}
      </div>
    </div>
  )
}

import { useCallback, useEffect, useMemo, useReducer, useRef, useState, type CSSProperties } from 'react'
import { ringState } from './lib/ring'
import { skillsLabel } from './lib/skillpick'
import { AnswerCard } from './components/AnswerCard'
import { BrainGraph, type BrainGraphHandle } from './components/BrainGraph'
import { BacklogRoom } from './components/BacklogRoom'
import { Composer } from './components/Composer'
import { ConversationRoom } from './components/ConversationRoom'
import { Inspector } from './components/Inspector'
import { RunConfirm } from './components/RunConfirm'
import { RunsRoom } from './components/RunsRoom'
import { SettingsRoom } from './components/SettingsRoom'
import { SkillsRoom } from './components/SkillsRoom'
import { HomeRoom } from './components/HomeRoom'
import { KitchenRoom } from './components/KitchenRoom'
import { Sidebar, type Room } from './components/Sidebar'
import { OverviewRoom } from './components/OverviewRoom'
import { LastTurn, Legend, RightRail, Sources, type Only } from './components/RightRail'
import { Listening } from './components/Listening'
import { NowPlaying } from './components/NowPlaying'
import { StateLine } from './components/StateLine'
import { api, type BrainInfo, type ConversationSummary, type Graph, type GraphNode, type NodeDetail } from './lib/api'
import { decideFocus } from './lib/focus'
import { createColorOf } from './lib/palette'
import { elapsed, isActive, needsALook, runsApi, STATUS_WORDS, type Run, type RunnerInfo } from './lib/runs'
import { chat, type ChatMode } from './lib/sse'
import { scopeWarning, type Scope } from './lib/scope'
import { initialTurn, reduce } from './lib/state'
import { skillsApi } from './lib/skills'
import { sentences, voiceApi } from './lib/voice'
import { handsFreeApi, type HandsFreeStatus } from './lib/handsfree'
import { parseKitchenHash } from './lib/kitchen'
import { ALL_MODULES, visibleRoom } from './lib/modules'
import { playerApi, type PlayerAction, type PlayerState } from './lib/player'
import { applyTheme, loadPrefs, savePrefs, themeById, type Prefs } from './lib/themes'

const CATCH_ALL = /^(hot|log|_.*)$/
const FIND_RESULTS = 6
const PLACE: Record<string, string> = { local: 'on this machine', network: 'on your network', cloud: 'in the cloud' }

function examplesFrom(nodes: GraphNode[]): string[] {
  const notes = nodes
    .filter((n) => n.kind === 'note' && !CATCH_ALL.test(n.title))
    .sort((a, b) => b.degree - a.degree)
    .slice(0, 2)
    .map((n) => `What do we know about ${n.title}?`)
  return [...notes, 'Remember that ']
}

export function App() {
  const [wantedRoom, setRoom] = useState<Room>('overview')
  const [graph, setGraph] = useState<Graph | null>(null)
  const [nodes, setNodes] = useState<GraphNode[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [brain, setBrain] = useState<BrainInfo | null>(null)
  const [brainError, setBrainError] = useState<string | null>(null)
  const [turn, dispatch] = useReducer(reduce, initialTurn)
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [selected, setSelected] = useState<NodeDetail | null>(null)
  const [only, setOnly] = useState<Only>(null)
  const [answerShown, setAnswerShown] = useState(true)
  const [railOpen, setRailOpen] = useState(false)
  const [find, setFind] = useState('')
  const [runList, setRunList] = useState<Run[]>([])
  const [runner, setRunner] = useState<RunnerInfo | null>(null)
  const [openRunId, setOpenRunId] = useState<string | null>(null)
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs)
  const [recent, setRecent] = useState<ConversationSummary[]>([])
  const [shownConversation, setShownConversation] = useState<string | null>(null)
  const [online, setOnline] = useState(true)
  const [drafts, setDrafts] = useState(0)
  // starts as the value in nova.toml; the chat switch can use the other choice for this visit
  const [scope, setScope] = useState<Scope>('brain')
  const [savedScope, setSavedScope] = useState<Scope>('brain')
  const [scopeError, setScopeError] = useState<string | null>(null)
  const scopeTouched = useRef(false)
  // Backlog's Start a run: the run form opens with this prompt
  const [runDraft, setRunDraft] = useState<string | null>(null)
  // Kitchen's open recipe; `#kitchen/recipe/<id>` links to it
  const [kitchenRecipe, setKitchenRecipe] = useState<number | null>(null)

  // a room of a module that is off opens the Overview
  const modules = brain?.modules ?? ALL_MODULES
  const modulesRef = useRef(modules)
  modulesRef.current = modules
  const room = visibleRoom(wantedRoom, modules)

  const graphRef = useRef<BrainGraphHandle>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const abortRef = useRef<AbortController | null>(null)

  const activeRuns = useMemo(() => runList.filter(isActive), [runList])
  const needLook = useMemo(() => needsALook(runList), [runList])
  const ollamaModels = useMemo(
    () => (brain?.options ?? []).filter((o) => o.provider === 'ollama').map((o) => o.model),
    [brain],
  )
  const refreshRuns = useCallback(() => {
    runsApi.list().then(
      (list) => {
        setRunList(list)
        setOnline(true)
      },
      () => setOnline(false),
    )
    runsApi.runner().then(setRunner, () => setRunner(null))
  }, [])
  useEffect(() => {
    refreshRuns()
    // runs change on their own: a light poll keeps the badge and the list honest
    const timer = window.setInterval(refreshRuns, 3000)
    return () => window.clearInterval(timer)
  }, [refreshRuns])
  const [player, setPlayer] = useState<PlayerState | null>(null)
  const readPlayer = useCallback(() => {
    playerApi.status().then(setPlayer, () => setPlayer(null))
  }, [])
  const playerActive = player !== null && player.state !== 'idle'
  useEffect(() => {
    readPlayer()
    if (!playerActive) return  // idle: a "play" receipt wakes it, no polling
    const timer = window.setInterval(readPlayer, 5000)  // a track ends on its own
    return () => window.clearInterval(timer)
  }, [playerActive, readPlayer])
  const actOnPlayer = useCallback((action: PlayerAction) => {
    playerApi.act(action).then(setPlayer, readPlayer)
  }, [readPlayer])
  const openRun = useCallback((id: string) => {
    setOpenRunId(id)
    setRoom('runs')
  }, [])

  useEffect(() => {
    const fromHash = () => {
      const link = parseKitchenHash(window.location.hash)
      if (!link || !modulesRef.current.kitchen) return
      setRoom('kitchen')
      setKitchenRecipe(link.recipeId)
    }
    // a reload opens the Overview: a recipe link left in the URL is dropped, not followed
    if (parseKitchenHash(window.location.hash)) {
      history.replaceState(null, '', window.location.pathname + window.location.search)
    }
    window.addEventListener('hashchange', fromHash)
    return () => window.removeEventListener('hashchange', fromHash)
  }, [])
  const openKitchenRecipe = useCallback((id: number | null) => {
    setKitchenRecipe(id)
    if (id === null && window.location.hash.startsWith('#kitchen/')) {
      history.replaceState(null, '', window.location.pathname + window.location.search)
    }
  }, [])

  const busy = turn.phase === 'finding' || turn.phase === 'thinking' || turn.phase === 'answering'
  const byId = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes])
  const examples = useMemo(() => examplesFrom(nodes), [nodes])
  const theme = themeById(prefs.theme)
  useEffect(() => {
    applyTheme(theme)
    savePrefs(prefs)
  }, [theme, prefs])
  const colorOf = useMemo(() => createColorOf(graph?.nodes ?? [], theme.graph), [graph, theme])
  const ink = useMemo(
    () => ({ accent: theme.tokens.gold, label: theme.tokens.starlight, link: theme.graph.link }),
    [theme],
  )
  const counts = useMemo(() => {
    const of = (kind: string) => nodes.filter((n) => n.kind === kind).length
    return { notes: of('note'), facts: of('fact'), skills: of('skill') }
  }, [nodes])
  const found = useMemo(() => {
    const needle = find.trim().toLowerCase()
    if (needle.length < 2) return []
    return nodes
      .filter((n) => n.kind !== 'hub' && n.title.toLowerCase().includes(needle))
      .sort((a, b) => Number(b.kind === 'note') - Number(a.kind === 'note') || b.degree - a.degree)
      .slice(0, FIND_RESULTS)
  }, [find, nodes])

  const refreshBrain = useCallback(() => {
    api.brain().then(
      (info) => {
        setBrain(info)
        setBrainError(null)
      },
      (e: Error) => setBrainError(e.message),
    )
  }, [])

  useEffect(() => {
    // Whole vault draws every note and link; AI Brain only its own notes, facts and skills
    api.graph(scope).then(
      (g) => {
        setGraph(g)
        setNodes(g.nodes)
      },
      (e: Error) => setLoadError(e.message),
    )
  }, [scope])

  useEffect(() => {
    refreshBrain()
  }, [refreshBrain])

  useEffect(() => {
    api.chatScope().then(
      (saved) => {
        setSavedScope(saved.scope)
        if (!scopeTouched.current) setScope(saved.scope)
      },
      () => setScopeError('Could not read the saved search setting.'),
    )
  }, [])

  const chooseScope = (next: Scope) => {
    scopeTouched.current = true
    setScope(next)
    setScopeError(null)
  }

  const saveScope = async (next: Scope) => {
    try {
      const saved = await api.saveChatScope(next)
      scopeTouched.current = true
      setSavedScope(saved.scope)
      setScope(saved.scope)
      setScopeError(null)
    } catch (e) {
      setScopeError(e instanceof Error ? e.message : 'Could not save the search setting.')
    }
  }

  const openNode = useCallback((id: string, fly = true) => {
    api.node(id).then(setSelected, () => setSelected(null))
    if (fly) graphRef.current?.flyTo(id)
  }, [])

  const stop = useCallback(() => abortRef.current?.abort(), [])

  const [voiceReady, setVoiceReady] = useState(false)
  const [handsFree, setHandsFree] = useState<HandsFreeStatus | null>(null)
  const [speaking, setSpeaking] = useState(false)
  const [speakError, setSpeakError] = useState<string | null>(null)
  const speakToken = useRef(0)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const speakNext = useRef(false)

  useEffect(() => {
    const read = () => voiceApi.status().then((s) => setVoiceReady(s.state === 'ready'), () => setVoiceReady(false))
    read()
    const timer = window.setInterval(read, 15_000)
    window.addEventListener('nova-voice', read)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('nova-voice', read)
    }
  }, [])

  // Hands-free works without a page; an open page shows what it is doing (every second while it is on)
  const handsFreeOn = handsFree !== null && handsFree.state !== 'off' && handsFree.state !== 'error'
  useEffect(() => {
    const read = () => handsFreeApi.status().then(setHandsFree, () => setHandsFree(null))
    read()
    const timer = window.setInterval(read, handsFreeOn ? 1000 : 15_000)
    window.addEventListener('nova-voice', read)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('nova-voice', read)
    }
  }, [handsFreeOn])

  const stopSpeaking = useCallback(() => {
    speakToken.current++
    audioRef.current?.pause()
    audioRef.current = null
    setSpeaking(false)
  }, [])

  const speak = useCallback(
    async (text: string) => {
      stopSpeaking()
      const token = speakToken.current
      const chunks = sentences(text)
      if (!chunks.length) return
      setSpeaking(true)
      setSpeakError(null)
      const fetchChunk = (i: number) => {
        const p = voiceApi.speak(chunks[i])
        p.catch(() => {})
        return p
      }
      let next = fetchChunk(0)
      try {
        for (let i = 0; i < chunks.length; i++) {
          const blob = await next
          if (token !== speakToken.current) return
          if (i + 1 < chunks.length) next = fetchChunk(i + 1)
          const url = URL.createObjectURL(blob)
          const audio = new Audio(url)
          audioRef.current = audio
          await new Promise<void>((resolve, reject) => {
            audio.onended = () => resolve()
            audio.onpause = () => resolve()
            audio.onerror = () => reject(new Error('Could not play the audio'))
            audio.play().catch(reject)
          }).finally(() => URL.revokeObjectURL(url))
          if (token !== speakToken.current) return
        }
      } catch (error) {
        if (token === speakToken.current) setSpeakError((error as Error).message)
      } finally {
        if (token === speakToken.current) setSpeaking(false)
      }
    },
    [stopSpeaking],
  )

  const wasBusy = useRef(false)
  useEffect(() => {
    // a question that came by voice is answered by voice, once the answer is complete
    if (wasBusy.current && !busy && speakNext.current) {
      speakNext.current = false
      if (turn.answer && !turn.error && !turn.stopped) speak(turn.answer)
    }
    wasBusy.current = busy
  }, [busy, turn, speak])

  const send = useCallback(
    async (text: string, mode: ChatMode = 'ask', skill: string | null = null) => {
      abortRef.current?.abort()
      stopSpeaking()
      setSpeakError(null)
      const controller = new AbortController()
      abortRef.current = controller
      setAnswerShown(true)
      dispatch({ type: 'send', question: text })
      let route = 'chat'
      try {
        for await (const event of chat(text, conversationId, controller.signal, mode, scope, skill)) {
          if (event.name === 'conversation') setConversationId(event.data.id)
          if (event.name === 'route') route = event.data.route
          if (event.name === 'sources') {
            // sources arrive before the first word, so the graph moves while the answer streams
            // a note from the rest of the vault has no place in the graph to fly to
            const focus = decideFocus(route, event.data.ids.filter((id: string) => byId.has(id)))
            graphRef.current?.focus(focus)
            if (focus.mode === 'fly') openNode(focus.target, false)
            else setSelected(null)
          }
          if (event.name === 'receipt' && event.data.kind === 'run') refreshRuns()
          if (event.name === 'receipt' && event.data.kind === 'play') readPlayer()
          if (event.name === 'receipt' && event.data.kind === 'memory') {
            const { links, ...node } = event.data.node
            graphRef.current?.addNode(node, links ?? [])
            setNodes((all) => (all.some((n) => n.id === node.id) ? all : [...all, node]))
            openNode(node.id, false)
          }
          dispatch({ type: 'event', name: event.name, data: event.data })
        }
      } catch (error) {
        if (controller.signal.aborted) dispatch({ type: 'stopped' })
        else {
          dispatch({
            type: 'event',
            name: 'error',
            data: { message: `The connection to NOVA's core was lost. ${(error as Error).message}` },
          })
        }
      } finally {
        refreshBrain()
      }
    },
    [conversationId, openNode, refreshBrain, refreshRuns, readPlayer, scope, byId, stopSpeaking],
  )

  const wake = useCallback(() => {
    // on demand only: load a local model when the owner is about to ask, never on a timer
    if (!brain || brain.where === 'cloud' || !brain.reachable || !brain.present || brain.loaded) return
    dispatch({ type: 'waking' })
    api
      .loadBrain()
      .then(setBrain, (e: Error) => setBrainError(e.message))
      .finally(() => dispatch({ type: 'awake' }))
  }, [brain])

  const switchBrain = useCallback((id: string) => {
    api.switchBrain(id).then(
      (info) => {
        setBrain(info)
        setBrainError(null)
      },
      (e: Error) => setBrainError(e.message),
    )
  }, [])

  useEffect(() => {
    // drafts waiting for approval show as a badge on the Skills page
    const load = () => skillsApi.drafts().then((d) => setDrafts(d.candidates.length), () => {})
    load()
    const timer = window.setInterval(load, 60_000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    // the menu's recent list follows new conversations and finished answers
    if (!busy) api.conversations().then(setRecent, () => {})
  }, [busy, conversationId])

  const newConversation = useCallback(() => {
    if (busy) stop()
    setConversationId(null)
    setAnswerShown(false)
    setRoom('brain')
    window.setTimeout(() => inputRef.current?.focus(), 0)
  }, [busy, stop])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        newConversation()
        return
      }
      const typing = event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement
      if (event.key === '/' && !typing && room === 'brain') {
        event.preventDefault()
        inputRef.current?.focus()
      }
      if (event.key === 'Escape' && busy) stop()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [busy, room, stop, newConversation])

  const goTo = (id: string) => {
    setFind('')
    openNode(id)
  }

  return (
    <div className="app" data-room={room} data-menu={prefs.menu} data-rail={prefs.rail}
      style={{ '--nav-wide': `${prefs.menuWidth}rem` } as CSSProperties}>
      <Sidebar
        room={room}
        menu={prefs.menu}
        menuWidth={prefs.menuWidth}
        notes={counts.notes}
        activeRuns={activeRuns.length}
        needLook={needLook}
        drafts={drafts}
        recent={recent}
        openConversation={shownConversation}
        online={online}
        modules={modules}
        brainLine={brain ? `${brain.model}, ${PLACE[brain.where] ?? brain.where}` : 'No brain is answering'}
        onRoom={setRoom}
        onNewConversation={newConversation}
        onOpenConversation={(id) => {
          setShownConversation(id)
          setRoom('conversation')
        }}
        onMenu={(menu) => setPrefs((p) => ({ ...p, menu }))}
        onResize={(menu, width) =>
          setPrefs((p) => (p.menu === menu && (width === undefined || p.menuWidth === width) ? p : { ...p, menu, menuWidth: width ?? p.menuWidth }))
        }
      />

      <main className="stage" hidden={room !== 'brain'}>
        {graph && (
          <BrainGraph
            ref={graphRef}
            graph={graph}
            colorOf={colorOf}
            ink={ink}
            only={only}
            hidden={room !== 'brain'}
            onSelect={(id) => (id ? openNode(id, false) : setSelected(null))}
          />
        )}

        <header className="stage-head">
          <div>
            <h1>Brain</h1>
            <p>
              {graph
                ? `${counts.notes} notes, ${counts.facts} facts and ${counts.skills} skills`
                : loadError
                  ? ''
                  : 'Reading your notes'}
            </p>
          </div>
          <div className="stage-tools">
            <div className="find">
              <label className="visually-hidden" htmlFor="find">
                Find a note, fact or skill
              </label>
              <input
                id="find"
                value={find}
                placeholder="Find a note, fact or skill"
                autoComplete="off"
                onChange={(event) => setFind(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && found[0]) goTo(found[0].id)
                  if (event.key === 'Escape') setFind('')
                }}
              />
              {found.length > 0 && (
                <ul>
                  {found.map((n) => (
                    <li key={n.id}>
                      <button type="button" onClick={() => goTo(n.id)}>
                        {n.title}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <button type="button" className="quiet" onClick={() => graphRef.current?.fit()}>
              Show all
            </button>
            <button
              type="button"
              className="quiet rail-toggle"
              aria-expanded={railOpen}
              onClick={() => setRailOpen((v) => !v)}
            >
              Details
            </button>
          </div>
        </header>

        {loadError && (
          <div className="stage-error" role="alert">
            <h2>The brain could not be loaded</h2>
            <p>{loadError}</p>
            <p>Check that the core is running (uv run nova serve), then reload this page.</p>
          </div>
        )}

        {selected && (
          <Inspector node={selected} colorOf={colorOf} onOpen={(id) => openNode(id)} onClose={() => setSelected(null)} />
        )}

        <div className="dock">
          {turn.confirm ? (
            <RunConfirm
              prompt={turn.confirm.prompt}
              skill={turn.confirm.skill}
              note={turn.confirm.note}
              bypass={turn.confirm.bypass}
              kind={turn.confirm.kind}
              text={turn.confirm.text}
              // a command the core read back is carried out by a yes in its conversation, as when spoken
              onStart={() => (turn.confirm?.kind ? send('yes') : send(turn.question, 'run', turn.confirm?.skill ?? null))}
              onAnswer={() => send(turn.question, 'answer')}
              onCancel={() => send('no')}
            />
          ) : (
            answerShown && <AnswerCard turn={turn} onDismiss={() => setAnswerShown(false)} onOpenRun={openRun} />
          )}
          <Composer
            ref={inputRef}
            busy={busy}
            examples={examples}
            runnerAlive={runner ? runner.alive : null}
            onSend={(text, mode) => {
              speakNext.current = false
              send(text, mode)
            }}
            onVoiceQuestion={(text) => {
              send(text)
              speakNext.current = true
            }}
            voiceReady={voiceReady}
            speaking={speaking}
            onStopSpeaking={stopSpeaking}
            speakError={speakError}
            onStop={stop}
            onFocus={wake}
            scope={scope}
            savedScope={savedScope}
            vaultNotes={graph?.vault?.notes ?? 0}
            excluded={graph?.vault?.excluded ?? []}
            warning={scopeWarning(scope, brain?.where)}
            scopeError={scopeError}
            onScope={chooseScope}
            onSaveScope={() => void saveScope(scope)}
          />
          {conversationId && !busy && (
            <button
              type="button"
              className="quiet dock-new"
              onClick={() => {
                setConversationId(null)
                setAnswerShown(false)
              }}
            >
              Start a new conversation
            </button>
          )}
        </div>
      </main>

      {room === 'overview' && (
        <main className="stage-plain">
          <OverviewRoom
            phase={turn.phase}
            activeRuns={activeRuns.length}
            brain={brain}
            runner={runner}
            tokens={theme.tokens}
            onOpenRun={(id) => openRun(id)}
          />
        </main>
      )}

      {room === 'runs' && (
        <main className="stage-plain">
          <RunsRoom
            runs={runList}
            runner={runner}
            ollamaModels={ollamaModels}
            openId={openRunId}
            onOpen={setOpenRunId}
            onChanged={refreshRuns}
            draft={runDraft}
            onDraftTaken={() => setRunDraft(null)}
          />
        </main>
      )}

      {room === 'conversation' && (
        <main className="stage-plain">
          <ConversationRoom
            activeId={conversationId}
            showId={shownConversation}
            onShown={setShownConversation}
            onContinue={(id) => {
              setConversationId(id)
              setRoom('brain')
            }}
            onOpenNode={(id) => {
              setRoom('brain')
              window.setTimeout(() => openNode(id), 50)
            }}
            onDeleted={(ids) => {
              if (conversationId && ids.includes(conversationId)) setConversationId(null)
              if (shownConversation && ids.includes(shownConversation)) setShownConversation(null)
              api.conversations().then(setRecent, () => {})
            }}
          />
        </main>
      )}

      {room === 'backlog' && (
        <main className="stage-plain">
          <BacklogRoom onStartRun={(prompt) => { setRunDraft(prompt); setRoom('runs') }} />
        </main>
      )}

      {room === 'skills' && (
        <main className="stage-plain">
          <SkillsRoom onDraftsChanged={setDrafts} />
        </main>
      )}

      {room === 'home' && (
        <main className="stage-plain">
          <HomeRoom />
        </main>
      )}

      {room === 'kitchen' && (
        <main className="stage-plain">
          <KitchenRoom recipeId={kitchenRecipe} onOpenRecipe={openKitchenRecipe} />
        </main>
      )}

      {room === 'settings' && (
        <main className="stage-plain">
          <SettingsRoom
            theme={theme.id}
            menu={prefs.menu}
            onTheme={(id) => setPrefs((p) => ({ ...p, theme: id }))}
            onMenu={(menu) => setPrefs((p) => ({ ...p, menu }))}
            noteScope={savedScope}
            noteError={scopeError}
            onNoteScope={(next) => void saveScope(next)}
          />
        </main>
      )}

      <RightRail folded={prefs.rail === 'folded'} onFold={(f) => setPrefs((p) => ({ ...p, rail: f ? 'folded' : 'open' }))}
        state={ringState(turn.phase, activeRuns.length)}>
        <div className="rail-inner" data-open={railOpen}>
          <StateLine phase={turn.phase} activeRuns={activeRuns.length} brain={brain} brainError={brainError} onSwitch={switchBrain} />
          <Listening status={handsFree} />
          <NowPlaying player={player} onAct={actOnPlayer} />
          {activeRuns.length > 0 && (
            <section className="rail-section" aria-label="Active runs">
              <h2>Runs</h2>
              <ul className="sources">
                {activeRuns.map((run) => (
                  <li key={run.id}>
                    <button type="button" onClick={() => openRun(run.id)}>
                      <span className="run-status" data-status={run.status}>{STATUS_WORDS[run.status]}</span>
                      <span className="source-title">{run.skill ? skillsLabel(run.skill) : run.prompt}</span>
                      <span className="source-kind">{elapsed(run.started_at, run.finished_at)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <LastTurn timings={turn.timings} />
          <Sources ids={turn.sources} notes={turn.sourceNotes} byId={byId} colorOf={colorOf} onOpen={(id) => { setRoom('brain'); openNode(id) }} />
          <Legend nodes={nodes} colorOf={colorOf} only={only} onOnly={setOnly} />
        </div>
      </RightRail>
    </div>
  )
}

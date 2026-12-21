import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { skillsLabel, type PickSkill } from '../lib/skillpick'
import { backendOptions, cost, followUpChoice, goBackTarget, isFinal, lastChoice, splitIsNarrow, lastRunActions, modelsFor, runsApi, threadCost, type Run, type RunnerInfo, type Thread, type Workspace } from '../lib/runs'
import { AttachButton, AttachList, useAttachments } from './Attachments'
import { ContextPanel } from './ContextPanel'
import { ChangesSection, TurnChanges } from './ChangesSection'
import type { Review } from './DiffView'
import { loadComments, saveComments, withComments, type LineComment } from '../lib/diff'
import type { ChangeStatus } from '../lib/projects'
import { RunTurn } from './RunTurn'
import { ReplyField } from './ReplyField'

type Props = {
  runId: string
  runner: RunnerInfo | null
  ollamaModels: string[]
  llamacppModels?: string[]
  workspaces: Workspace[]
  onOpen(id: string): void
  onChanged(): void
  contextPanel?: boolean
  /** Diffs file by file with line comments, and what each message changed. */
  diffReview?: boolean
}

const FOLLOW_PX = 80

/** One conversation as one thread: every run oldest first, and one bar at the bottom that acts on the last. */
export function RunThread({ runId, runner, ollamaModels, llamacppModels, workspaces, onOpen, onChanged, contextPanel = false, diffReview = false }: Props) {
  const [thread, setThread] = useState<Thread | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [pickedBackend, setPickedBackend] = useState<string | null>(null) // null: the last run's
  const [pickedModel, setPickedModel] = useState<string | null>(null)
  const [pickedMode, setPickedMode] = useState<'agent' | 'ask' | null>(null)
  const [chosen, setChosen] = useState<string[]>([])
  const [skills, setSkills] = useState<PickSkill[]>([])
  const files = useAttachments()
  const [comments, setComments] = useState<LineComment[]>([]) // on lines of the diffs; sent with the next message
  const [change, setChange] = useState<ChangeStatus | null>(null)
  const [copied, setCopied] = useState<string | null>(null)
  const [backTo, setBackTo] = useState<string | null>(null) // the run whose message the next one goes back before
  const scrollRef = useRef<HTMLElement>(null)
  const columnRef = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const lastTop = useRef(0)
  const splitRef = useRef<HTMLDivElement>(null)
  const [narrow, setNarrow] = useState(false) // the Context panel folds when the split has too little width

  // a run of the thread on screen keeps it shown while it is fetched again; another conversation starts empty
  useEffect(() => {
    let gone = false
    follow.current = true
    setError(null)
    setPickedBackend(null)
    setPickedModel(null)
    setPickedMode(null)
    setChosen([])
    setBackTo(null)
    files.clear()
    setThread((now) => (now?.runs.some((r) => r.id === runId) ? now : null))
    runsApi.thread(runId).then(
      (next) => {
        if (!gone) setThread(next)
      },
      (e: Error) => {
        if (!gone) setError(e.message)
      },
    )
    return () => {
      gone = true
    }
  }, [runId])

  // comments belong to one conversation and are kept in this browser until sent or removed
  const firstId = thread?.runs[0]?.id
  const commentsOf = useRef<string | undefined>(undefined) // the conversation `comments` is the state of
  useEffect(() => {
    if (commentsOf.current) saveComments(commentsOf.current, comments)
  }, [comments])
  useEffect(() => {
    // with Diff review off the saved comments stay where they are: not shown, not sent
    const id = diffReview ? firstId : undefined
    commentsOf.current = id
    setComments(id ? loadComments(id) : [])
  }, [firstId, diffReview])

  useEffect(() => {
    runsApi.runSkills().then(setSkills, () => setSkills([]))
  }, [])

  // follow the agent as it works (and open at the latest message), unless the owner scrolled up to read
  useEffect(() => {
    const el = scrollRef.current
    const column = columnRef.current
    if (!el || !column) return
    const observer = new ResizeObserver(() => {
      if (follow.current) el.scrollTop = el.scrollHeight
    })
    observer.observe(column)
    return () => observer.disconnect()
  }, [thread === null]) // attached again when a thread loads

  useEffect(() => {
    const el = splitRef.current
    if (!el) return
    const root = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
    const observer = new ResizeObserver(([entry]) => setNarrow(splitIsNarrow(entry.contentRect.width, root)))
    observer.observe(el)
    return () => observer.disconnect()
  }, [contextPanel])

  const updateRun = useCallback(
    (run: Run) => setThread((now) => now && { ...now, runs: now.runs.map((r) => (r.id === run.id ? { ...run, reverted: r.reverted } : r)) }), // a run fetched on its own does not know the thread's `reverted`
    [],
  )

  // tell the list as soon as the last run's status changes, instead of waiting for its next poll
  const last = thread?.runs.at(-1) ?? null
  const status = last?.status
  useEffect(() => {
    if (status) onChanged()
  }, [status, onChanged])

  // the agent and model the next message starts with: the last run's, until the owner picks others
  const start = last ? lastChoice(last) : { backend: '', model: '', mode: 'agent' as const }
  const picked = { backend: pickedBackend ?? start.backend, model: pickedModel ?? start.model, mode: pickedMode ?? start.mode }
  const agents = useMemo(() => backendOptions(runner), [runner])
  const models = useMemo(() => {
    const offered = modelsFor(runner, picked.backend, ollamaModels, llamacppModels)
    return picked.model && !offered.includes(picked.model) ? [picked.model, ...offered] : offered
  }, [runner, picked.backend, picked.model, ollamaModels, llamacppModels])
  const choice = followUpChoice(start, picked, chosen, files.ids)
  const act = async (action: () => Promise<Run>, sameThread: boolean): Promise<boolean> => {
    setBusy(true)
    setError(null)
    try {
      const next = await action()
      if (next.id === last?.id) updateRun(next)
      else {
        // a reply or a resume joins this thread at once; a restart is a conversation of its own
        if (sameThread) setThread((now) => now && { ...now, runs: [...now.runs, next] })
        onChanged()
        onOpen(next.id)
      }
      return true
    } catch (e) {
      setError((e as Error).message)
      return false
    } finally {
      setBusy(false)
    }
  }

  const first = thread?.runs[0]
  const actions = last ? lastRunActions(last) : null
  // like a sent reply: the compacting run joins the thread and opens (a failure goes to the panel, which asked)
  const compact = async () => {
    if (!last) return
    const next = await runsApi.compact(last.id)
    setThread((now) => now && { ...now, runs: [...now.runs, next] })
    onChanged()
    onOpen(next.id)
  }
  // going back: the next message is a plain reply to the run before the chosen one, even when the last run failed
  const going = thread && backTo ? goBackTarget(thread.runs, backTo, change?.state) : null
  const canReply = !!going || !!actions?.reply
  const canResume = !going && !!actions?.resume
  const writable = canReply || canResume
  const goingFrom = going ? thread!.runs.indexOf(going.turn) : -1
  useEffect(() => {
    if (backTo) document.getElementById('thread-message')?.focus()
  }, [backTo])
  // a choice that stopped being possible (the conversation is busy again, the message was left behind elsewhere) is dropped
  useEffect(() => {
    if (backTo && thread && !going) setBackTo(null)
  }, [backTo, thread, going])
  const total = thread ? threadCost(thread.runs) : null
  const space = thread ? workspaces.find((w) => w.key === thread.workspace) : undefined
  const changed = thread ? [...thread.runs].reverse().find((r) => r.change_id) : undefined
  const review: Review | undefined = diffReview ? {
    comments,
    add: writable ? (c) => setComments((all) => [...all, c]) : undefined,
    remove: (c) => setComments((all) => all.filter((x) => x !== c)),
  } : undefined
  const perMessage = review && thread && thread.runs.length > 1 // one message alone is the whole change, shown below

  const article = (
    <article
      className="run-detail run-thread"
      ref={scrollRef}
      {...(writable ? files.dropTarget : {})}
      aria-busy={!thread && !error ? 'true' : undefined}
      onScroll={(event) => {
        const el = event.currentTarget
        // only scrolling up stops the following: a scroll event that arrives after more of the thread loaded
        // is still far from the bottom, and is not the owner reading
        if (el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_PX) follow.current = true
        else if (el.scrollTop < lastTop.current) follow.current = false
        lastTop.current = el.scrollTop
      }}
    >
      {first && last && actions && (
        <header className="run-head thread-head">
          <h2>{first.skill ? `${skillsLabel(first.skill)}: ${first.prompt}` : first.prompt}</h2>
          <p className="run-meta">
            {space && <span title={space.path ?? undefined}>{space.name}</span>}
            <span>{thread.runs.length} {thread.runs.length === 1 ? 'message' : 'messages'}</span>
            {total != null && <span className="data">{cost(total)}</span>}
            {actions.stop && (
              <button type="button" className="composer-stop run-stop" disabled={busy} onClick={() => act(() => runsApi.stop(last.id), true)}>
                Stop
              </button>
            )}
          </p>
        </header>
      )}

      <div className="thread-turns" ref={columnRef}>
        {thread?.runs.map((run, i) => (
          <RunTurn key={run.id} run={run} last={run.id === last?.id} onRun={updateRun}
            faded={run.reverted || (goingFrom >= 0 && i >= goingFrom)}
            revertedNote={run.reverted && !thread.runs[i - 1]?.reverted}
            onBack={!busy && !(goingFrom >= 0 && i >= goingFrom) && goBackTarget(thread.runs, run.id, change?.state) ? () => setBackTo(run.id) : undefined}
            after={perMessage && run.change_id && change?.id === run.change_id
              ? <TurnChanges changeId={run.change_id} runId={run.id} repos={change.repos} review={review} /> : undefined} />
        ))}
        {changed?.change_id && <ChangesSection key={changed.change_id} changeId={changed.change_id} runActive={!isFinal(changed)} review={review} onStatus={setChange} />}
      </div>

      {error && <p className="answer-error">{error}</p>}

      {last && actions && (canReply || canResume || actions.restart) && (
        <footer className="thread-bar" data-dropping={(writable && files.dropping) || undefined}>
          {writable && (
              <details className="run-model">
                <summary>{`Next message: ${agents.find((a) => a.id === picked.backend)?.label ?? picked.backend} · ${picked.model || 'default model'}${picked.mode === 'ask' ? ' · only plan' : ''}${picked.mode !== start.mode && picked.mode === 'agent' ? ' · do the work' : ''}`}</summary>
                <div className="run-model-pick">
                  <label className="visually-hidden" htmlFor="thread-agent">Agent for the next message</label>
                  <select
                    id="thread-agent"
                    value={picked.backend}
                    disabled={!!runner?.pin}
                    onChange={(e) => {
                      setPickedBackend(e.target.value)
                      setPickedModel('')
                    }}
                  >
                    {agents.some((a) => a.id === picked.backend) ? null : <option value={picked.backend}>{picked.backend}</option>}
                    {agents.map((a) => (
                      <option key={a.id} value={a.id}>{a.label}</option>
                    ))}
                  </select>
                  <label className="visually-hidden" htmlFor="thread-model">Model for the next message</label>
                  <select id="thread-model" value={picked.model} onChange={(e) => setPickedModel(e.target.value)}>
                    <option value="">Default</option>
                    {models.map((m) => (
                      <option key={m} value={m}>{m}</option>
                    ))}
                  </select>
                  <label className="visually-hidden" htmlFor="thread-mode">Mode for the next message</label>
                  <select id="thread-mode" value={picked.mode} onChange={(e) => setPickedMode(e.target.value as 'agent' | 'ask')}>
                    <option value="agent">Do the work</option>
                    <option value="ask">Only plan</option>
                  </select>
                </div>
              </details>
          )}
          {writable && <AttachList files={files.files} remove={files.remove} />}
          {writable && comments.length > 0 && (
            <p className="run-note thread-comments">
              {comments.length} {comments.length === 1 ? 'comment' : 'comments'} on the changes {comments.length === 1 ? 'goes' : 'go'} with your next message.{' '}
              <button type="button" className="quiet" onClick={() => setComments([])}>Remove {comments.length === 1 ? 'it' : 'them'}</button>
            </p>
          )}
          {going && (
            <p className="run-note thread-back" role="status">
              <span>Your next message continues from before “{going.turn.prompt.trim().slice(0, 40)}{going.turn.prompt.trim().length > 40 ? '…' : ''}”. The agent forgets the greyed messages; files stay as they are.</span>
              <button type="button" className="quiet" onClick={() => { setBackTo(null); document.getElementById('thread-message')?.focus() }}>Cancel</button>
            </p>
          )}
          <div className="run-actions">
            {writable && (
              <form
                className="run-reply"
                onPaste={files.onPaste}
                onSubmit={(event) => {
                  event.preventDefault()
                  const words = text.trim()
                  if (files.uploading || (canReply && !words && !chosen.length && !files.ids.length && !comments.length)) return
                  const instead = chosen.length > 1 ? 'Do what the skills describe.' : chosen.length ? 'Do what the skill describes.' : 'See the attached files.'
                  const sent = withComments(canReply && !words && !comments.length ? instead : words, comments)
                  act(() => (canReply ? (going ? runsApi.reply(going.before.id, sent, choice, true) : runsApi.reply(last.id, sent, choice)) : runsApi.resume(last.id, sent, choice)), true).then((ok) => {
                    if (ok) {
                      setBackTo(null)
                      setText('')
                      setComments([])
                      setChosen([])
                      files.clear()
                      setPickedMode(null)
                      setPickedBackend(null)
                      setPickedModel(null)
                    }
                  })
                }}
              >
                <label className="visually-hidden" htmlFor="thread-message">Message this conversation</label>
                <ReplyField
                  id="thread-message"
                  text={text}
                  placeholder={actions.stop ? 'Reply now: this stops the run and continues the conversation' : canReply ? 'Message this conversation, / for a skill' : 'Anything to add when it resumes (optional), / for a skill'}
                  skills={skills}
                  chosen={chosen}
                  onText={setText}
                  onChosen={setChosen}
                />
                <button type="submit" className="composer-send" disabled={busy || files.uploading || (canReply && !text.trim() && !chosen.length && !files.ids.length && !comments.length)}>
                  {files.uploading ? 'Uploading…' : canReply ? 'Send' : 'Resume'}
                </button>
              </form>
            )}
            {writable && <AttachButton attach={files.attach} />}
            {choice?.backend && last && choice.backend !== start.backend && (
              <p className="run-note">Another agent: the conversation so far is passed along as text.</p>
            )}
            {last.change_id && start.mode === 'ask' && picked.mode === 'agent' && (
              <p className="run-note">Leaving plan-only in a project: the next message works on its own branch of every repo, and the conversation so far is passed along as text.</p>
            )}
            {actions.restart && !going && (
              <button type="button" className="quiet" disabled={busy} onClick={() => act(() => runsApi.restart(last.id), false)}>
                Restart from scratch
              </button>
            )}
          </div>
          {isFinal(last) && last.terminal_command && (
            <details className="run-terminal">
              <summary>Or continue it in a terminal</summary>
              <code>{last.terminal_command}</code>
              <button
                type="button"
                className="quiet"
                onClick={() => {
                  const done = (ok: boolean) => {
                    setCopied(ok ? 'Copied' : 'Select it and copy')
                    window.setTimeout(() => setCopied(null), 2000)
                  }
                  if (navigator.clipboard) navigator.clipboard.writeText(last.terminal_command ?? '').then(() => done(true), () => done(false))
                  else done(false)
                }}
              >
                {copied ?? 'Copy'}
              </button>
            </details>
          )}
        </footer>
      )}
    </article>
  )
  if (!contextPanel) return article
  return (
    <div className="runs-split" ref={splitRef} data-narrow={narrow || undefined}>
      {article}
      <ContextPanel runId={runId} live={!!last && !isFinal(last)} narrow={narrow} changeState={change?.state} onCompact={compact} />
    </div>
  )
}

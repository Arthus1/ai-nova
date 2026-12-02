import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { skillsLabel } from '../lib/skillpick'
import { cost, elapsed, isFinal, runsApi, STATUS_WORDS, streamRun, timelineFrom, type Run, type RunEvent, type TimelineItem } from '../lib/runs'
import { ChangesSection } from './ChangesSection'
import { Markdown } from './Markdown'

type Props = { runId: string; onOpenRun(id: string): void; onStatus(): void }

const STEP_MARK: Record<string, string> = { running: '◌', ok: '✓', failed: '✗', stopped: '–' }
const FOLLOW_PX = 80

function ToolRow({ item }: { item: Extract<TimelineItem, { kind: 'tool' }> }) {
  const [open, setOpen] = useState(false)
  const details = item.input || item.result
  return (
    <li className="tl-tool" data-state={item.state}>
      <button type="button" aria-expanded={details ? open : undefined} disabled={!details} onClick={() => setOpen((o) => !o)}>
        <span className="run-step-mark" aria-label={item.state}>{STEP_MARK[item.state]}</span>
        <span className="run-step-tool">{item.tool}</span>
        <span className="run-step-arg data">{item.arg}</span>
        {details && <span className="tl-more" aria-hidden="true">{open ? '▾' : '▸'}</span>}
      </button>
      {open && (
        <div className="tl-details">
          {item.input && (<><h4>Input</h4><pre className="data">{item.input}</pre></>)}
          {item.result && (<><h4>Result</h4><pre className="data">{item.result}</pre></>)}
        </div>
      )}
    </li>
  )
}

function why(run: Run): string | null {
  if (run.status === 'error') {
    return run.session_id
      ? 'Resume continues in the same agent session, with this error passed on.'
      : 'This run never got an agent session, so it can only be restarted.'
  }
  if (run.status === 'cancelled') return run.session_id ? 'You stopped it. Resume picks up from where it was.' : null
  return null
}

/** One run: what it did step by step, what it said, and what can be done with it now. */
export function RunDetail({ runId, onOpenRun, onStatus }: Props) {
  const [run, setRun] = useState<Run | null>(null)
  const [events, setEvents] = useState<RunEvent[]>([])
  const [error, setError] = useState<string | null>(null)
  const [reply, setReply] = useState('')
  const [copied, setCopied] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [, tick] = useState(0)
  const scrollRef = useRef<HTMLElement>(null)
  const follow = useRef(true)

  useEffect(() => {
    const controller = new AbortController()
    let after = 0
    setRun(null)
    setEvents([])
    setError(null)
    ;(async () => {
      try {
        const first = await runsApi.get(runId)
        setRun(first.run)
        setEvents(first.events)
        after = first.events.at(-1)?.seq ?? 0
        if (isFinal(first.run)) return
        for await (const event of streamRun(runId, after, controller.signal)) {
          if (event.name === 'run') setRun(event.data)
          if (event.name === 'step') setEvents((all) => (all.some((e) => e.seq === event.data.seq) ? all : [...all, event.data]))
        }
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message)
      }
    })()
    return () => controller.abort()
  }, [runId])

  // the elapsed clock ticks while the run is going
  useEffect(() => {
    if (!run || isFinal(run)) return
    const timer = window.setInterval(() => tick((n) => n + 1), 1000)
    return () => window.clearInterval(timer)
  }, [run])

  // tell the list as soon as the status changes, instead of waiting for its next poll
  const status = run?.status
  useEffect(() => {
    if (status) onStatus()
  }, [status, onStatus])

  // follow the agent as it works, unless the owner scrolled up to read
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (el && follow.current) el.scrollTop = el.scrollHeight
  }, [events.length, run?.status])
  useEffect(() => {
    follow.current = true
  }, [runId])

  if (error) return <div className="run-detail"><p className="answer-error">{error}</p></div>
  if (!run) return <div className="run-detail" aria-busy="true" />

  const timeline = timelineFrom(events, isFinal(run))
  // Jev's alerts arrive as notes while the run works; they matter only while it still runs
  const alerts = isFinal(run) ? [] : events.filter((e) => e.kind === 'note' && e.data?.alert)
  const toolCount = timeline.filter((i) => i.kind === 'tool').length
  const live = run.status === 'running' || run.status === 'cancelling'
  const act = async (action: () => Promise<Run>) => {
    setBusy(true)
    setError(null)
    try {
      const next = await action()
      if (next.id !== run.id) onOpenRun(next.id)
      else setRun(next)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const explanation = why(run)
  // Stop sits in the header, which stays pinned while the run is active: a long run never hides it
  const stoppable = run.status === 'queued' || run.status === 'running'

  return (
    <article
      className="run-detail"
      ref={scrollRef}
      onScroll={(event) => {
        const el = event.currentTarget
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_PX
      }}
    >
      <header className="run-head" data-active={stoppable || undefined}>
        <h2>{run.skill ? `${skillsLabel(run.skill)}: ${run.prompt}` : run.prompt}</h2>
        <p className="run-meta">
          <span className="run-status" data-status={run.status}>{STATUS_WORDS[run.status]}</span>
          {stoppable && (
            <button type="button" className="composer-stop run-stop" disabled={busy} onClick={() => act(() => runsApi.stop(run.id))}>
              Stop
            </button>
          )}
          {run.started_at && <span>{elapsed(run.started_at, run.finished_at)}</span>}
          <span>{toolCount} {toolCount === 1 ? 'step' : 'steps'}</span>
          {run.backend && <span className="data">{run.backend} · {run.model}</span>}
          {run.cost_usd != null && <span className="data">{cost(run.cost_usd)}</span>}
          {run.input_tokens > 0 && <span className="data">{(run.input_tokens + run.output_tokens).toLocaleString()} tokens</span>}
          {run.mode === 'ask' && <span>plan only</span>}
          <span className="data">{run.id}</span>
        </p>
        {run.parent_run_id && (
          <p className="run-meta">
            Continues <button type="button" className="link" onClick={() => onOpenRun(run.parent_run_id!)}>{run.parent_run_id}</button>
          </p>
        )}
      </header>

      {run.error && (
        <div className="run-error" role="alert">
          <p>{run.error}</p>
          {explanation && <p className="run-why">{explanation}</p>}
        </div>
      )}
      {!run.error && explanation && <p className="run-note">{explanation}</p>}
      {alerts.length > 0 && (
        <div className="run-alert" role="status">
          {alerts.map((e) => <p key={e.seq}>{e.data.text}</p>)}
          <p className="run-why">Jev only advises: the run keeps going until you stop it or reply.</p>
        </div>
      )}

      <section className="timeline" aria-label="What the agent did" aria-live="polite">
        <div className="tl-you">
          <h3>You</h3>
          <p>{run.prompt}</p>
          {run.attachments?.length > 0 && (
            <ul className="tl-files" aria-label="Attached files">
              {run.attachments.map((a) => (
                <li key={a.id}>
                  <a href={`/api/uploads/${a.id}`} target="_blank" rel="noreferrer">{a.name}</a>
                  <span>{a.kind === 'pdf' && a.pages ? `PDF, ${a.pages} ${a.pages === 1 ? 'page' : 'pages'}` : a.kind === 'pdf' ? 'PDF' : a.kind}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <ol>
          {timeline.map((item) =>
            item.kind === 'tool' ? (
              <ToolRow key={item.key} item={item} />
            ) : item.kind === 'note' ? (
              <li key={item.key} className="tl-note">{item.text}</li>
            ) : (
              <li key={item.key} className="tl-text"><h3>Agent</h3><Markdown text={item.text} /></li>
            ),
          )}
          {timeline.length === 0 && run.output && (
            <li className="tl-text"><h3>Agent</h3><Markdown text={run.output} /></li>
          )}
        </ol>
        {live && <p className="tl-live"><i aria-hidden="true" /> Working…</p>}
        {run.status === 'queued' && <p className="run-note">Waiting for a free slot in the runner.</p>}
      </section>

      {run.change_id && <ChangesSection changeId={run.change_id} runActive={!isFinal(run)} />}

      <footer className="run-actions">
        {(run.status === 'error' || run.status === 'cancelled') && run.session_id && (
          <button type="button" className="composer-send" disabled={busy} onClick={() => act(() => runsApi.resume(run.id, reply))}>
            Resume
          </button>
        )}
        {isFinal(run) && (
          <button type="button" className="quiet" disabled={busy} onClick={() => act(() => runsApi.restart(run.id))}>
            Restart from scratch
          </button>
        )}
        {run.status === 'finished' && run.session_id && (
          <form
            className="run-reply"
            onSubmit={(event) => {
              event.preventDefault()
              if (reply.trim()) act(() => runsApi.reply(run.id, reply.trim())).then(() => setReply(''))
            }}
          >
            <label className="visually-hidden" htmlFor="reply">Reply to this run</label>
            <input id="reply" value={reply} placeholder="Reply in the same session" onChange={(e) => setReply(e.target.value)} />
            <button type="submit" className="composer-send" disabled={busy || !reply.trim()}>Send</button>
          </form>
        )}
      </footer>
      {isFinal(run) && run.terminal_command && (
        <p className="run-terminal">
          <span>Or continue it in a terminal:</span>
          <code>{run.terminal_command}</code>
          <button
            type="button"
            className="quiet"
            onClick={() => {
              const done = (ok: boolean) => {
                setCopied(ok ? 'Copied' : 'Select it and copy')
                window.setTimeout(() => setCopied(null), 2000)
              }
              if (navigator.clipboard) navigator.clipboard.writeText(run.terminal_command ?? '').then(() => done(true), () => done(false))
              else done(false)
            }}
          >
            {copied ?? 'Copy'}
          </button>
        </p>
      )}
    </article>
  )
}

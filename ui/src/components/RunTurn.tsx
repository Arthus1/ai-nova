import { useEffect, useRef, useState, type ReactNode } from 'react'
import { COMPACT_PROMPT, cost, elapsed, isFinal, runsApi, STATUS_WORDS, streamRun, timelineFrom, type Run, type RunEvent, type TimelineItem } from '../lib/runs'
import { skillsLabel } from '../lib/skillpick'
import { Markdown } from './Markdown'

const STEP_MARK: Record<string, string> = { running: '◌', ok: '✓', failed: '✗', stopped: '–' }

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

/** A subagent: its steps while it works (folded once it is done), and its report. */
function AgentRow({ item }: { item: Extract<TimelineItem, { kind: 'tool' }> }) {
  const [picked, setPicked] = useState<boolean | null>(null) // null: open while it works
  const open = picked ?? item.state === 'running'
  const last = item.children.at(-1)
  const report = item.state === 'running' ? null : item.result
  // a background subagent's report is also the last thing it said
  const inner = report && last?.kind === 'text' && last.text.trim() === report.trim() ? item.children.slice(0, -1) : item.children
  const steps = inner.filter((i) => i.kind === 'tool').length
  return (
    <li className="tl-tool tl-agent" data-state={item.state}>
      <button type="button" aria-expanded={open} onClick={() => setPicked(!open)}>
        <span className="run-step-mark" aria-label={item.state}>{STEP_MARK[item.state]}</span>
        <span className="run-step-tool">Subagent</span>
        <span className="run-step-arg">{item.arg}</span>
        <span className="tl-more">{steps} {steps === 1 ? 'step' : 'steps'} <span aria-hidden="true">{open ? '▾' : '▸'}</span></span>
      </button>
      {open && (
        <div className="tl-agent-steps">
          {item.input && <details><summary>What it was asked</summary><pre className="data">{item.input}</pre></details>}
          <ol><Items items={inner} who="Subagent" /></ol>
        </div>
      )}
      {report && <div className="tl-text tl-report"><h3>{item.arg || 'Subagent'}: {item.state === 'ok' ? 'report' : 'stopped, last words'}</h3><Markdown text={report} /></div>}
    </li>
  )
}

function Items({ items, who }: { items: TimelineItem[]; who: string }) {
  return items.map((item) =>
    item.kind === 'tool' ? (
      item.tool === 'Agent' || item.tool === 'Task' || item.children.length > 0 ? <AgentRow key={item.key} item={item} /> : <ToolRow key={item.key} item={item} />
    ) : item.kind === 'note' ? (
      <li key={item.key} className="tl-note">{item.text}</li>
    ) : (
      <li key={item.key} className="tl-text"><h3>{who}</h3><Markdown text={item.text} /></li>
    ),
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

/** A run's events: loaded once, then streamed while it is not over; every new state of the run goes to `onRun`. */
function useRunEvents(runId: string, onRun: (run: Run) => void) {
  const [events, setEvents] = useState<RunEvent[]>([])
  const [error, setError] = useState<string | null>(null)
  const report = useRef(onRun)
  report.current = onRun

  useEffect(() => {
    const controller = new AbortController()
    setEvents([])
    setError(null)
    ;(async () => {
      try {
        const first = await runsApi.get(runId)
        report.current(first.run)
        setEvents(first.events)
        if (isFinal(first.run)) return
        for await (const event of streamRun(runId, first.events.at(-1)?.seq ?? 0, controller.signal)) {
          if (event.name === 'run') report.current(event.data)
          if (event.name === 'step') setEvents((all) => (all.some((e) => e.seq === event.data.seq) ? all : [...all, event.data]))
        }
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message)
      }
    })()
    return () => controller.abort()
  }, [runId])

  return { events, error }
}

type Props = {
  run: Run
  /** the conversation's last run: only its error says what Resume or Restart would do */
  last: boolean
  onRun(run: Run): void
  /** shown under the agent's answer: what this message changed */
  after?: ReactNode
  /** greyed: the agent will not (or no longer does) remember this message */
  faded?: boolean
  /** the first greyed message of a group says so */
  revertedNote?: boolean
  /** offers "Go back to before this message" */
  onBack?: () => void
}

/** One message of a conversation: what you asked, what the agent did and said, and a slim line about the run. */
export function RunTurn({ run, last, onRun, after, faded, revertedNote, onBack }: Props) {
  const { events, error } = useRunEvents(run.id, onRun)
  const [, tick] = useState(0)

  // the elapsed clock ticks while the run is going
  const final = isFinal(run)
  useEffect(() => {
    if (final) return
    const timer = window.setInterval(() => tick((n) => n + 1), 1000)
    return () => window.clearInterval(timer)
  }, [final])

  const timeline = timelineFrom(events, final)
  // Alerts arrive as notes while the run works; Jev's matter only while it still runs, but a step a gate
  // blocked was never done, so that one stays
  const alerts = events.filter((e) => e.kind === 'note' && e.data?.alert && (!final || e.data.jev === 'gate_block'))
  const toolCount = timeline.filter((i) => i.kind === 'tool').length
  const live = run.status === 'running' || run.status === 'cancelling'
  const explanation = last ? why(run) : null

  return (
    <div className="turn" data-faded={faded || undefined}>
      {revertedNote && <p className="run-note turn-reverted">The agent no longer remembers the greyed messages: the conversation went back to before this one.</p>}
      <section className="timeline" aria-label="What the agent did" aria-live={final ? undefined : 'polite'}>
        <div className="tl-you" data-back={onBack ? '' : undefined}>
          <h3>You{faded && <span className="visually-hidden">, not remembered by the agent</span>}</h3>
          {onBack && (
            <button type="button" className="tl-back" title="Go back to before this message" aria-label="Go back to before this message" onClick={onBack}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M9 14 4 9l5-5" /><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11" />
              </svg>
            </button>
          )}
          <p>{run.prompt.trim() === COMPACT_PROMPT ? 'Compact the conversation' : run.prompt}</p>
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
          <Items items={timeline} who="Agent" />
          {timeline.length === 0 && run.output && (
            <li className="tl-text"><h3>Agent</h3><Markdown text={run.output} /></li>
          )}
        </ol>
        {live && <p className="tl-live"><i aria-hidden="true" /> Working…</p>}
        {run.status === 'queued' && <p className="run-note">Waiting for a free slot in the runner.</p>}
      </section>

      {error && <p className="answer-error">{error}</p>}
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
          {final
            ? <p className="run-why">The run went on without that step. Do it yourself, or reply below to have the agent try another way.</p>
            : <p className="run-why">Jev only advises: the run keeps going until you stop it or reply. What the agent asks is at the end of its last message, above; a reply below stops this run and continues the conversation.</p>}
        </div>
      )}

      {after}

      <p className="run-meta turn-meta">
        {run.status !== 'finished' && <span className="run-status" data-status={run.status}>{STATUS_WORDS[run.status]}</span>}
        {run.started_at && <span>{elapsed(run.started_at, run.finished_at)}</span>}
        <span>{toolCount} {toolCount === 1 ? 'step' : 'steps'}</span>
        {run.backend && <span className="data">{run.backend} · {run.model}</span>}
        {run.cost_usd != null && <span className="data">{cost(run.cost_usd)}</span>}
        {run.input_tokens > 0 && <span className="data">{(run.input_tokens + run.output_tokens).toLocaleString()} tokens</span>}
        {run.skill && <span>{skillsLabel(run.skill)}</span>}
        {run.mode === 'ask' && <span>plan only</span>}
        <span className="data">{run.id}</span>
      </p>
    </div>
  )
}

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ContextMessages } from './ContextMessages'
import { cost, runsApi, tokenCount, windowPercent, WINDOW_HIGH, type RunContext } from '../lib/runs'

const POLL_MS = 5000
const SHADES = ['--gold', '--sky', '--ok', '--alarm', '--spend', '--starlight']

/** How full the agent's context is, the totals, and an estimate of what filled it. `live`: the conversation's last run is not final. */
export function ContextPanel({ runId, live, narrow }: { runId: string; live: boolean; narrow: boolean }) {
  const [data, setData] = useState<RunContext | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [showing, setShowing] = useState(false)
  const folded = useRef<HTMLDetailsElement>(null)

  useEffect(() => {
    setData(null)
    setError(null)
    setShowing(false)
  }, [runId])

  // fetched when the run changes, every few seconds while it works, and once more when it ends
  useEffect(() => {
    let gone = false
    let busy = false // a slow answer does not start another request
    const load = () => {
      if (busy) return
      busy = true
      runsApi.context(runId).then(
        (next) => {
          busy = false
          if (gone) return
          setData(next)
          setError(null)
        },
        (e: Error) => {
          busy = false
          if (!gone) setError(e.message)
        },
      )
    }
    load()
    const timer = live ? setInterval(load, POLL_MS) : undefined
    return () => {
      gone = true
      if (timer) clearInterval(timer)
    }
  }, [runId, live])

  // folded (narrow): the opened body lies over the thread, so Escape and a tap outside close it. Not while the
  // messages dialog is up: that one has its own Escape and its clicks are not "outside" the panel.
  useEffect(() => {
    const box = folded.current
    if (!narrow || !box || showing) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || !box.open) return
      box.open = false
      box.querySelector('summary')?.focus()
    }
    const onPress = (e: Event) => {
      if (box.open && !box.contains(e.target as Node)) box.open = false
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('pointerdown', onPress)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('pointerdown', onPress)
    }
  }, [narrow, showing])

  const body = (
    <>
      {error && <p className="context-error answer-error" role="status">Could not load the context: {error}</p>}
      {data && <ContextBody data={data} onShow={() => setShowing(true)} />}
    </>
  )
  return (
    <aside className="context-panel" aria-label="Context">
      {narrow ? (
        <details ref={folded}>
          <summary><Glance data={data} /></summary>
          <div className="context-drop">{body}</div>
        </details>
      ) : (
        <>
          <h2>Context</h2>
          {body}
        </>
      )}
      {showing && <ContextMessages runId={runId} onClose={() => setShowing(false)} />}
    </aside>
  )
}

/** The folded panel's title: how full the window is, so opening it is often unnecessary. */
function Glance({ data }: { data: RunContext | null }) {
  if (!data || data.used == null) return <>Context</>
  const pct = windowPercent(data.used, data.limit)
  if (!data.limit || pct == null) return <>Context · {tokenCount(data.used)} tokens</>
  return (
    <>
      Context · {tokenCount(data.used)} of {tokenCount(data.limit)} · <span data-high={pct >= WINDOW_HIGH || undefined}>{pct}%</span>
    </>
  )
}

function ContextBody({ data, onShow }: { data: RunContext; onShow: () => void }) {
  const pct = windowPercent(data.used, data.limit)
  const sum = data.parts.reduce((n, p) => n + p.tokens, 0)
  const share = (tokens: number) => (sum > 0 ? Math.round((tokens / sum) * 100) : 0)
  const rows: [string, ReactNode][] = [
    ['Agent', data.backend ?? 'unknown'],
    ['Model', data.model ?? 'unknown'],
    ['Messages', data.messages],
    ['Model turns', data.turns],
    ['Steps', data.steps],
    ['Tokens in', <>{tokenCount(data.tokens.input)}{data.tokens.cache_read > 0 && <> (of which {tokenCount(data.tokens.cache_read)} from cache)</>}</>],
    ['Tokens out', tokenCount(data.tokens.output)],
  ]
  if (data.cost_usd != null) rows.push(['Cost', cost(data.cost_usd)])
  return (
    <>
      <section className="context-window">
        {data.used == null ? (
          <p>This agent does not report how full its context is.</p>
        ) : data.limit ? (
          <>
            <div className="context-bar" data-high={(pct ?? 0) >= WINDOW_HIGH || undefined} role="meter" aria-label="Context window used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? 0}>
              <i style={{ width: `${pct}%` }} />
            </div>
            <p>{tokenCount(data.used)} of {tokenCount(data.limit)} tokens · {pct}%</p>
            {data.limit_earlier && <p className="context-note">Window size as an earlier run on this model reported it.</p>}
          </>
        ) : (
          <p>{tokenCount(data.used)} tokens in the window</p>
        )}
        {data.compactions > 0 && (
          <p className="context-note">
            The agent summarised the conversation {data.compactions === 1 ? 'once' : `${data.compactions} times`} to free its context; the list below counts what came after.
          </p>
        )}
      </section>
      {(data.backend === 'claude' || data.backend === 'ollama') && (
        <button type="button" className="quiet" onClick={onShow}>Show the messages</button>
      )}
      {data.parts.length > 0 && (
        <section className="context-parts">
          <h3>What filled it</h3>
          <div className="context-stack" aria-hidden="true">
            {data.parts.map((p, i) => (
              <i key={i} title={p.label} style={{ flexGrow: p.tokens, background: `var(${SHADES[i % SHADES.length]})` }} />
            ))}
          </div>
          <ul>
            {data.parts.map((p, i) => (
              <li key={i}>
                <i aria-hidden="true" style={{ background: `var(${SHADES[i % SHADES.length]})` }} />
                <span>{p.label}{p.count > 0 && ` ×${p.count}`}</span>
                <span className="data">~{tokenCount(p.tokens)} · {share(p.tokens)}%</span>
              </li>
            ))}
          </ul>
          <p className="context-note">Estimated from what NOVA recorded, about 4 characters per token.</p>
        </section>
      )}
      <dl className="context-totals">
        {rows.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </>
  )
}

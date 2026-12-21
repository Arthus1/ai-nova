import { useCallback, useEffect, useRef, useState } from 'react'
import { runsApi, tokenCount, type ContextItem, type Transcript } from '../lib/runs'

const tokens = (chars: number) => tokenCount(chars / 4)
const FULL_CHARS = 400_000

function who(item: ContextItem): string {
  if (item.kind === 'summary') return 'Summary of the earlier conversation'
  if (item.kind === 'image') return 'Image'
  if (item.kind === 'tool_use') return `Agent → ${item.tool ?? 'tool'}`
  if (item.kind === 'tool_result') return item.tool ? `${item.tool} → result` : 'Tool result'
  const name = item.role === 'user' ? 'You' : 'Agent'
  return item.kind === 'thinking' ? `${name} · thinking` : name
}

function Message({ runId, compactions, item }: { runId: string; compactions: number; item: ContextItem }) {
  const head = useRef<HTMLElement>(null)
  const [full, setFull] = useState<{ text: string; cut: boolean } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const text = full?.text ?? item.text
  const more = () =>
    runsApi.transcriptItem(runId, item.n, compactions).then(
      (got) => {
        setFull({ text: got.text, cut: got.cut })
        setError(null)
        head.current?.focus() // the button is about to go: keep focus in the row
      },
      (e: Error) => setError(e.message === 'the context changed' ? 'The context changed. Refresh to see it.' : e.message),
    )
  return (
    <details className="context-message" data-role={item.kind === 'tool_use' || item.kind === 'tool_result' ? undefined : item.role} data-kind={item.kind === 'summary' ? 'summary' : undefined}>
      <summary ref={head}>
        <span className="data">~{tokens(item.chars)}</span>
        <b>{who(item)}</b>
        <span className="context-first">{text.split('\n', 1)[0]}</span>
      </summary>
      <pre>{text}</pre>
      {full?.cut && <p className="context-note">Cut at {FULL_CHARS.toLocaleString('en-US')} characters.</p>}
      {item.cut && full === null && <button type="button" className="quiet" onClick={more}>Show all</button>}
      {error && <p className="context-error answer-error" role="status">{error}</p>}
    </details>
  )
}

/** The messages in the agent's context now, read from its session file. Loads once opened; "Refresh" loads again. */
export function ContextMessages({ runId, onClose }: { runId: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const latest = useRef(0) // the newest request: an older answer is dropped
  const [data, setData] = useState<{ load: number; transcript: Transcript } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [largest, setLargest] = useState(false)

  useEffect(() => {
    dialog.current?.showModal()
  }, [])

  const load = useCallback(() => {
    const mine = ++latest.current
    setLoading(true)
    runsApi.transcript(runId).then(
      (next) => {
        if (mine !== latest.current) return
        setData({ load: mine, transcript: next })
        setError(null)
        setLoading(false)
      },
      (e: Error) => {
        if (mine !== latest.current) return
        setError(e.message)
        setLoading(false)
      },
    )
  }, [runId])
  useEffect(() => {
    load()
    return () => { latest.current++ }
  }, [load])

  const t = data?.transcript
  const listed = t?.available ? (largest ? [...t.items].sort((a, b) => b.chars - a.chars) : t.items) : []
  return (
    <dialog ref={dialog} className="context-messages" aria-label="In the context now" onClose={onClose}>
      <header>
        <h2>In the context now</h2>
        <button type="button" className="quiet" disabled={loading} onClick={load}>Refresh</button>
        <button type="button" className="quiet" aria-pressed={largest} onClick={() => setLargest((on) => !on)}>Largest first</button>
        <button type="button" className="quiet" onClick={() => dialog.current?.close()}>Close</button>
      </header>
      <div className="context-messages-body">
        {loading && <p>Loading…</p>}
        {error && <p className="context-error answer-error" role="status">Could not load the messages: {error}</p>}
        {t && !t.available && <p>{t.reason}</p>}
        {t?.available && (
          <>
            <p className="context-note">
              {t.items.length + t.earlier} messages · about {tokens(t.chars)} tokens
              {t.compactions > 0 && " after the agent's last compaction"}
              {t.earlier > 0 && ` · the ${t.earlier} oldest are not listed`}
            </p>
            <div className="context-message-list">
              {listed.map((item) => (
                <Message key={`${data!.load}-${item.n}`} runId={runId} compactions={t.compactions} item={item} />
              ))}
            </div>
          </>
        )}
      </div>
    </dialog>
  )
}

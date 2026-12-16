import { useEffect, useState } from 'react'
import { api, type ConversationDetail, type ConversationSummary } from '../lib/api'
import { useListResize } from './ListResizer'

type Props = {
  activeId: string | null
  /** A conversation picked in the left menu: shown first. */
  showId: string | null
  onShown(id: string): void
  onContinue(id: string): void
  onOpenNode(id: string): void
  /** Conversations deleted here: the menu's list and the Brain room let go of them. */
  onDeleted(ids: string[]): void
}

const STATUS_NOTE: Record<string, string> = {
  error: 'This turn failed.',
  cancelled: 'You stopped this answer.',
}

function when(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

const isCheck = (c: ConversationSummary) => c.source === 'check'

export function ConversationRoom({ activeId, showId, onShown, onContinue, onOpenNode, onDeleted }: Props) {
  const [list, setList] = useState<ConversationSummary[] | null>(null)
  const [open, setOpen] = useState<ConversationDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const resize = useListResize('nova.talksListWidth', 'Resize the conversation list', list !== null && list.length > 0)

  // cleaning up: pick conversations, or delete every preflight / every one at once
  const [cleaning, setCleaning] = useState(false)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api
      .conversations()
      .then((items) => {
        setList(items)
        const wanted = showId ?? activeId
        const first = items.find((c) => c.id === wanted) ?? items[0]
        if (first) return api.conversation(first.id).then(display)
      })
      .catch((e: Error) => setError(e.message))
  }, [activeId, showId])

  function display(detail: ConversationDetail) {
    setOpen(detail)
    onShown(detail.id)
  }

  const show = (id: string) =>
    api.conversation(id).then(display).catch((e: Error) => setError(e.message))

  const togglePick = (id: string) =>
    setPicked((now) => {
      const next = new Set(now)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const clean = async (body: { scope: 'automated' | 'all' } | { ids: string[] }, what: string) => {
    setBusy(true)
    setNote(null)
    try {
      const dry = await api.deleteConversations(body, true)
      const count = dry.would_delete ?? 0
      if (count === 0) {
        setNote(dry.kept.length ? `Nothing to delete: ${dry.kept.length} waiting for your yes.` : 'Nothing to delete.')
        return
      }
      if (!window.confirm(`Delete ${count} ${what}${count === 1 ? '' : 's'}? This cannot be undone.`)) return
      const done = await api.deleteConversations(body)
      const gone = new Set(done.ids)
      setPicked(new Set())
      // fetched again: the page shows the newest 200, and older ones move up once others are gone
      const left = (await api.conversations().catch(() => null)) ?? (list ?? []).filter((c) => !gone.has(c.id))
      setList(left)
      if (open && gone.has(open.id)) {
        setOpen(null)
        if (left[0]) void show(left[0].id)
      }
      setNote(`Deleted ${done.deleted}.` + (done.kept.length ? ` Kept ${done.kept.length}: waiting for your yes.` : ''))
      onDeleted(done.ids)
    } catch (err) {
      setNote(err instanceof Error ? err.message : 'Could not delete')
    } finally {
      setBusy(false)
    }
  }

  if (error) return <div className="talks"><p className="answer-error">{error}</p></div>
  if (list === null) return <div className="talks" aria-busy="true" />
  if (list.length === 0) {
    return (
      <div className="talks talks-empty">
        <h1>Conversations</h1>
        <p>Nothing here yet. Ask something in the Brain room and the conversation is kept here.</p>
        {note && <p role="status">{note}</p>}
      </div>
    )
  }

  return (
    <div className="talks" ref={resize.room} style={resize.style} data-wide={resize.wide || undefined}>
      <div className="talks-list" ref={resize.list}>
        <div className="talks-head">
          <h1>Conversations</h1>
          <button
            type="button"
            className="quiet"
            aria-pressed={cleaning}
            onClick={() => {
              setCleaning((on) => !on)
              setPicked(new Set())
              setNote(null)
            }}
          >
            {cleaning ? 'Done' : 'Clean up'}
          </button>
        </div>
        {cleaning && (
          <div className="runs-clean" role="group" aria-label="Clean up conversations">
            <button type="button" className="quiet" disabled={busy} onClick={() => void clean({ scope: 'automated' }, 'preflight conversation')}>
              Delete all preflight
            </button>
            <button type="button" className="quiet" disabled={busy} onClick={() => void clean({ scope: 'all' }, 'conversation')}>
              Delete all
            </button>
            <button type="button" className="quiet" disabled={busy} onClick={() => setPicked(new Set(list.filter(isCheck).map((c) => c.id)))}>
              Pick preflight
            </button>
            <button type="button" className="composer-send" disabled={busy || picked.size === 0} onClick={() => void clean({ ids: [...picked] }, 'conversation')}>
              Delete picked ({picked.size})
            </button>
            <p className="runs-clean-note" role="status">
              {note ?? 'Preflight: the test questions `nova preflight` asks. A conversation waiting for your yes is kept.'}
            </p>
          </div>
        )}
        {!cleaning && note && <p className="runs-clean-note talks-note" role="status">{note}</p>}
        <ul>
          {list.map((c) => {
            const label = (
              <>
                <span className="talks-title">{c.title}</span>
                <span className="talks-meta">
                  {isCheck(c) && <span className="runs-source">preflight</span>}
                  {when(c.updated_at)}, {c.turns} {c.turns === 1 ? 'turn' : 'turns'}
                </span>
              </>
            )
            return (
              <li key={c.id}>
                {cleaning ? (
                  <label className="talks-pick">
                    <input type="checkbox" checked={picked.has(c.id)} onChange={() => togglePick(c.id)} />
                    <span>{label}</span>
                  </label>
                ) : (
                  <button type="button" aria-current={open?.id === c.id ? 'true' : undefined} onClick={() => show(c.id)}>
                    {label}
                  </button>
                )}
              </li>
            )
          })}
        </ul>
      </div>
      {resize.separator}
      {open && (
        <div className="transcript">
          <header>
            <h2>{open.title}</h2>
            <button type="button" className="composer-send" onClick={() => onContinue(open.id)}>
              Continue in the Brain room
            </button>
          </header>
          {open.turns.map((turn) => (
            <section key={turn.id} className="transcript-turn">
              <p className="answer-question">{turn.question}</p>
              {turn.answer && <p className="answer-text">{turn.answer}</p>}
              {STATUS_NOTE[turn.status] && <p className="answer-note">{STATUS_NOTE[turn.status]}</p>}
              {turn.sources.length > 0 && (
                <p className="transcript-sources">
                  <span>From</span>
                  {turn.sources.map((s) => (
                    <span key={s.id} className="transcript-source">
                      <button type="button" disabled={s.kind === 'gone'} onClick={() => onOpenNode(s.id)}>
                        {s.title}
                      </button>
                      {s.open_url && <a href={s.open_url}>Open in Obsidian</a>}
                    </span>
                  ))}
                </p>
              )}
              {turn.status === 'ok' && turn.model && (
                <p className="transcript-timing">
                  {(turn.timings.first_token_ms / 1000).toFixed(1)} s to the first word,{' '}
                  {(turn.timings.total_ms / 1000).toFixed(1)} s in all, {turn.model}
                </p>
              )}
            </section>
          ))}
        </div>
      )}
    </div>
  )
}

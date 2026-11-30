import { useEffect, useState } from 'react'
import { api, type ConversationDetail, type ConversationSummary } from '../lib/api'

type Props = {
  activeId: string | null
  /** A conversation picked in the left menu: shown first. */
  showId: string | null
  onShown(id: string): void
  onContinue(id: string): void
  onOpenNode(id: string): void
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

export function ConversationRoom({ activeId, showId, onShown, onContinue, onOpenNode }: Props) {
  const [list, setList] = useState<ConversationSummary[] | null>(null)
  const [open, setOpen] = useState<ConversationDetail | null>(null)
  const [error, setError] = useState<string | null>(null)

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

  if (error) return <div className="talks"><p className="answer-error">{error}</p></div>
  if (list === null) return <div className="talks" aria-busy="true" />
  if (list.length === 0) {
    return (
      <div className="talks talks-empty">
        <h1>Conversations</h1>
        <p>Nothing here yet. Ask something in the Brain room and the conversation is kept here.</p>
      </div>
    )
  }

  return (
    <div className="talks">
      <div className="talks-list">
        <h1>Conversations</h1>
        <ul>
          {list.map((c) => (
            <li key={c.id}>
              <button type="button" aria-current={open?.id === c.id ? 'true' : undefined} onClick={() => show(c.id)}>
                <span className="talks-title">{c.title}</span>
                <span className="talks-meta">
                  {when(c.updated_at)}, {c.turns} {c.turns === 1 ? 'turn' : 'turns'}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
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
                    <button key={s.id} type="button" disabled={s.kind === 'gone'} onClick={() => onOpenNode(s.id)}>
                      {s.title}
                    </button>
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

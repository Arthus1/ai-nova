import type { TurnState } from '../lib/state'

type Props = { turn: TurnState; onDismiss(): void; onOpenRun(id: string): void }

/** The current answer. Text only: nothing a model or a note wrote is ever rendered as HTML. */
export function AnswerCard({ turn, onDismiss, onOpenRun }: Props) {
  if (!turn.question) return null
  const waiting = turn.phase === 'finding' || turn.phase === 'thinking'
  return (
    <article className="answer" aria-live="polite">
      <header>
        <p className="answer-question">{turn.question}</p>
        <button type="button" className="quiet" onClick={onDismiss}>
          Dismiss
        </button>
      </header>
      {turn.answer && <p className="answer-text">{turn.answer}</p>}
      {turn.sourceNotes.filter((note) => note.open_url).map((note) => (
        <p key={note.id} className="answer-receipt">
          <a href={note.open_url ?? undefined}>Open {note.title} in Obsidian</a>
        </p>
      ))}
      {waiting && !turn.answer && (
        <p className="answer-wait">{turn.phase === 'finding' ? 'Looking through your notes' : 'Thinking'}</p>
      )}
      {(turn.receipt?.kind === 'run' || (turn.receipt?.kind === 'read' && turn.receipt.id)) && (
        <p className="answer-receipt">
          <button type="button" className="link" onClick={() => onOpenRun(turn.receipt!.id)}>
            {turn.receipt.kind === 'read' ? 'Open run' : 'Watch run'} <span className="data">{turn.receipt.id}</span>
          </button>
        </p>
      )}
      {turn.receipt?.kind === 'memory' && (
        <p className="answer-receipt">
          Saved as memory <span className="data">{turn.receipt.id.slice(0, 8)}</span>
        </p>
      )}
      {turn.stopped && <p className="answer-note">You stopped this answer.</p>}
      {turn.error && <p className="answer-error">{turn.error}</p>}
    </article>
  )
}

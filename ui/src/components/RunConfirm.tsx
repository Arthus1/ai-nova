type Props = {
  prompt: string
  skill: string | null
  note?: string
  bypass?: string
  /** any kind but run (schedule, home, a todo or fact the local model sorted): the core's read-back in `text`,
   *  with Go ahead / Cancel */
  kind?: string
  text?: string
  onStart(): void
  onAnswer(): void
  onCancel(): void
}

/** Typed wording like "start a run …" is easy to trigger by accident, so it asks once.
 *  A schedule or a home change the core read back waits here for the same yes. */
export function RunConfirm({ prompt, skill, note, bypass, kind, text, onStart, onAnswer, onCancel }: Props) {
  const readBack = !!kind && kind !== 'run'
  return (
    <div className="run-confirm" role="dialog" aria-label={readBack ? 'Go ahead?' : 'Start a run?'}>
      {note && <p>{note}</p>}
      {readBack ? (
        <p>{text}</p>
      ) : (
        <p>
          Start a run{skill ? <> with the <strong>{skill}</strong> skill</> : null}: {prompt}
        </p>
      )}
      <div className="run-actions">
        <button type="button" className="composer-send" onClick={onStart} autoFocus>
          {readBack ? 'Go ahead' : 'Start'}
        </button>
        {readBack ? (
          <button type="button" className="quiet" onClick={onCancel}>
            Cancel
          </button>
        ) : (
          <button type="button" className="quiet" onClick={onAnswer}>
            Just answer
          </button>
        )}
      </div>
      {bypass && <p className="run-confirm-fine">{bypass}</p>}
    </div>
  )
}

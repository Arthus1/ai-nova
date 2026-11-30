import { listeningLine, type HandsFreeStatus } from '../lib/handsfree'

/** What Hands-free is doing on NOVA's machine: listening, what it heard, thinking, speaking. Off: nothing shown. */
export function Listening({ status }: { status: HandsFreeStatus | null }) {
  const line = listeningLine(status)
  if (!line) return null
  return (
    <section className="rail-section" aria-label="Hands-free" role="status">
      <h2>{line.heading}</h2>
      {line.text && <p className="playing-title">{line.text}</p>}
      {line.warning && <p className="state-warning">{line.warning}</p>}
    </section>
  )
}

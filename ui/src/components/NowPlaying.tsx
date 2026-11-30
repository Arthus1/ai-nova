import { nowPlaying, type PlayerAction, type PlayerState } from '../lib/player'

/** What is playing on NOVA's machine, with Pause/Resume and Stop. Nothing playing: nothing shown. */
export function NowPlaying({ player, onAct }: { player: PlayerState | null; onAct(action: PlayerAction): void }) {
  const line = nowPlaying(player)
  if (!line) return null
  return (
    <section className="rail-section" aria-label="Now playing">
      <h2>{line.heading}</h2>
      <p className="playing-title">{line.title}</p>
      <div className="playing-actions">
        {line.toggle && (
          <button type="button" className="quiet" onClick={() => onAct(line.toggle!.action)}>{line.toggle.label}</button>
        )}
        <button type="button" className="quiet" onClick={() => onAct('stop')}>Stop</button>
      </div>
    </section>
  )
}

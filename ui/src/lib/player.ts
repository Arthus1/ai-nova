// The player: what mpv is playing on NOVA's machine, and the two buttons of the now-playing line.

export type PlayerState = {
  state: 'idle' | 'loading' | 'playing' | 'paused'
  title: string | null
  volume: number
  video: boolean
  position: number | null
}
export type PlayerAction = 'pause' | 'resume' | 'stop'

async function read(response: Response): Promise<PlayerState> {
  if (!response.ok) throw new Error(`Player request failed (${response.status})`)
  return response.json()
}

export const playerApi = {
  status: async (): Promise<PlayerState> => read(await fetch('/api/player')),
  act: async (action: PlayerAction): Promise<PlayerState> =>
    read(await fetch('/api/player', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ action }),
    })),
}

/** What the now-playing line shows; null while nothing is playing (then there is no line). */
export function nowPlaying(
  player: PlayerState | null,
): { heading: string; title: string; toggle: { action: PlayerAction; label: string } | null } | null {
  if (!player || player.state === 'idle' || !player.title) return null
  if (player.state === 'loading') return { heading: 'Loading', title: player.title, toggle: null }  // Stop only
  const paused = player.state === 'paused'
  return {
    heading: `${paused ? 'Paused' : 'Playing'}${player.video ? ' (video)' : ''}`,
    title: player.title,
    toggle: paused ? { action: 'resume', label: 'Resume' } : { action: 'pause', label: 'Pause' },
  }
}

// Hands-free: "hey NOVA" on the machine's own microphone. The core listens and speaks; this is the line
// that says what it is doing. The switch is Voice's (lib/voice.ts): one switch for both.

export type HandsFreeStatus = {
  enabled: boolean
  state: 'off' | 'starting' | 'listening' | 'error'
  detail: string
  phase: '' | 'listening' | 'heard' | 'thinking' | 'speaking'
  heard: string
  error: string
  /** what the last spoken turn connected to */
  connections?: { host: string; reason: string }[]
}

async function read(response: Response): Promise<HandsFreeStatus> {
  if (!response.ok) throw new Error(`Hands-free request failed (${response.status})`)
  return response.json()
}

export const handsFreeApi = {
  status: async (): Promise<HandsFreeStatus> => read(await fetch('/api/voice/handsfree')),
}

/** What the listening line shows; null while Hands-free is off (then there is no line). */
export function listeningLine(status: HandsFreeStatus | null): { heading: string; text: string; warning: string } | null {
  if (!status || status.state === 'off') return null
  if (status.state === 'error') return { heading: 'Not listening', text: '', warning: status.detail }
  if (status.state === 'starting') return { heading: 'Hands-free is starting', text: '', warning: '' }
  const heard = status.heard ? `“${status.heard}”` : ''
  const heading = { '': 'Listening', listening: 'Listening', heard: 'Heard', thinking: 'Thinking', speaking: 'Speaking' }[status.phase]
  return { heading, text: status.phase === 'listening' ? '' : heard, warning: status.error }
}

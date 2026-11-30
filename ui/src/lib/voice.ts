// Voice: talk to NOVA and hear its answers. The backend does the speech work; this is the fetch side
// and the cutting of an answer into pieces that can be spoken one after another.
import type { HandsFreeStatus } from './handsfree'

export type VoiceStatus = {
  /** the one switch: the speech worker and listening for "hey NOVA" on this machine's microphone */
  enabled: boolean
  /** the speech worker's */
  state: 'off' | 'starting' | 'ready' | 'error'
  detail: string
  model: string
  rss_mb: number
  listening?: HandsFreeStatus
}

/** The one line that says what Voice is doing: off, starting, listening, or an error with its reason. */
export function voiceLine(status: VoiceStatus | null): { text: string; error: boolean } | null {
  if (!status) return null
  if (!status.enabled) return { text: 'Off. Nothing is recorded.', error: false }
  if (status.state === 'error') return { text: `Voice could not start: ${status.detail}`, error: true }
  if (status.state !== 'ready') return { text: 'Starting… (the first time downloads the speech models)', error: false }
  const listening = status.listening
  if (listening?.state === 'error') {
    return { text: `Not listening: ${listening.detail}. The mic button on this page still works.`, error: true }
  }
  if (listening?.state !== 'listening') return { text: 'Starting to listen…', error: false }
  return { text: `Listening for “hey NOVA” · using ${Math.round(status.rss_mb)} MB`, error: false }
}

async function fail(response: Response): Promise<never> {
  let message = `Voice request failed (${response.status})`
  try {
    const body = await response.json()
    if (body?.error) message = body.error
  } catch {
    /* not JSON: keep the generic text */
  }
  throw new Error(message)
}

const post = (path: string, body: unknown) =>
  fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })

function toBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '')
    reader.onerror = () => reject(new Error('Could not read the recording'))
    reader.readAsDataURL(blob)
  })
}

/** The server takes plain media types: `audio/webm;codecs=opus` goes as `audio/webm`. */
export const baseMime = (mime: string): string => mime.split(';')[0].trim()

export type VoiceLang = 'en'  // NOVA speaks and hears English only
export type VoiceOption = { id: string; name: string; gender: 'female' | 'unconfirmed'; note: string }
export type VoiceChoices = {
  catalog: Record<VoiceLang, VoiceOption[]>
  chosen: Record<VoiceLang, string>
  samples: Record<VoiceLang, string>
}

/** "Amy (US) — warm" / "MLS 6892 — lower quality; may not be female, listen first" */
export const voiceLabel = (v: VoiceOption) => (v.note ? `${v.name} — ${v.note}` : v.name)

export const voiceApi = {
  status: async (): Promise<VoiceStatus> => {
    const response = await fetch('/api/voice')
    return response.ok ? response.json() : fail(response)
  },
  set: async (enabled: boolean): Promise<VoiceStatus> => {
    const response = await post('/api/voice', { enabled })
    return response.ok ? response.json() : fail(response)
  },
  hear: async (blob: Blob): Promise<{ text: string; language: string; ms: number }> => {
    const response = await post('/api/voice/hear', { audio: await toBase64(blob), mime: baseMime(blob.type) })
    return response.ok ? response.json() : fail(response)
  },
  voices: async (): Promise<VoiceChoices> => {
    const response = await fetch('/api/voice/voices')
    return response.ok ? response.json() : fail(response)
  },
  choose: async (changes: Partial<Record<VoiceLang, string>>): Promise<{ chosen: Record<VoiceLang, string>; status: VoiceStatus }> => {
    const response = await post('/api/voice/voices', changes)
    return response.ok ? response.json() : fail(response)
  },
  speak: async (text: string): Promise<Blob> => {
    const response = await post('/api/voice/speak', { text })
    return response.ok ? response.blob() : fail(response)
  },
}

const MIN_CHUNK = 25

function plain(line: string): string {
  return line
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s*(?:#+\s+|[-*]\s+|\d+\.\s+)/, '')
    .replace(/[*_`]/g, '')
    .trim()
}

/** An answer cut into speakable chunks: markdown removed, split at sentence ends, short pieces joined to the next. */
export function sentences(text: string): string[] {
  const pieces = text
    .split('\n')
    .map(plain)
    .flatMap((line) => line.split(/(?<=[.!?…])\s+/))
    .map((p) => p.trim())
    .filter(Boolean)
  const chunks: string[] = []
  let carry = ''
  for (const piece of pieces) {
    const joined = carry ? `${carry} ${piece}` : piece
    if (joined.length < MIN_CHUNK) carry = joined
    else {
      chunks.push(joined)
      carry = ''
    }
  }
  if (carry) {
    if (chunks.length) chunks[chunks.length - 1] += ` ${carry}`
    else chunks.push(carry)
  }
  return chunks
}

// The core streams a chat turn as server-sent events over a POST response.
import { chatBody, type Scope } from './scope'

export type NovaEvent = { name: string; data: any }

function parseBlock(block: string): NovaEvent | null {
  let name = ''
  let data = ''
  for (const line of block.split('\n')) {
    if (line.startsWith('event: ')) name = line.slice(7).trim()
    else if (line.startsWith('data: ')) data += line.slice(6)
  }
  if (!name) return null
  try {
    return { name, data: JSON.parse(data) }
  } catch {
    return null
  }
}

export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<NovaEvent> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      // stream: true keeps a character that is split across two chunks intact
      buffer += decoder.decode(value, { stream: true })
      let cut: number
      while ((cut = buffer.indexOf('\n\n')) !== -1) {
        const event = parseBlock(buffer.slice(0, cut))
        buffer = buffer.slice(cut + 2)
        if (event) yield event
      }
    }
  } finally {
    reader.releaseLock()
  }
}

/** `run`: the Run button. `answer`: "Just answer" on a run confirmation. */
export type ChatMode = 'ask' | 'run' | 'answer'

export async function* chat(
  text: string,
  conversationId: string | null,
  signal: AbortSignal,
  mode: ChatMode = 'ask',
  scope: Scope = 'brain',
  skill: string | null = null,
): AsyncGenerator<NovaEvent> {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(chatBody(text, conversationId, mode, scope, skill)),
    signal,
  })
  if (!response.ok || !response.body) {
    let message = `NOVA's core answered ${response.status}.`
    try {
      message = (await response.json()).error ?? message
    } catch {
      /* keep the status message */
    }
    yield { name: 'error', data: { message } }
    return
  }
  yield* readEvents(response.body)
}

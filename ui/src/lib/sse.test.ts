import { describe, expect, it } from 'vitest'
import { readEvents, type NovaEvent } from './sse'

function streamOf(chunks: (string | Uint8Array)[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk)
      }
      controller.close()
    },
  })
}

async function collect(stream: ReadableStream<Uint8Array>): Promise<NovaEvent[]> {
  const events: NovaEvent[] = []
  for await (const event of readEvents(stream)) events.push(event)
  return events
}

describe('readEvents', () => {
  it('joins an event that arrives split in the middle of a line', async () => {
    const events = await collect(
      streamOf(['event: tok', 'en\ndata: {"text":"a"}\n\nevent: done\ndata: {}\n\n']),
    )
    expect(events).toEqual([
      { name: 'token', data: { text: 'a' } },
      { name: 'done', data: {} },
    ])
  })

  it('does not emit a trailing partial event', async () => {
    const events = await collect(streamOf(['event: token\ndata: {"text":"a"}\n\nevent: tok']))
    expect(events).toEqual([{ name: 'token', data: { text: 'a' } }])
  })

  it('decodes a multi-byte character split across chunks', async () => {
    const bytes = new TextEncoder().encode('event: token\ndata: {"text":"żółw"}\n\n')
    const cut = bytes.indexOf(0xc5) + 1 // inside the first two-byte character
    const events = await collect(streamOf([bytes.slice(0, cut), bytes.slice(cut)]))
    expect(events).toEqual([{ name: 'token', data: { text: 'żółw' } }])
  })

  it('skips a block it cannot parse and keeps going', async () => {
    const events = await collect(
      streamOf(['event: token\ndata: {broken\n\n', ': comment\n\n', 'event: done\ndata: {"ok":true}\n\n']),
    )
    expect(events).toEqual([{ name: 'done', data: { ok: true } }])
  })
})

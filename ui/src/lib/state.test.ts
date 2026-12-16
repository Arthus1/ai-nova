import { describe, expect, it } from 'vitest'
import { initialTurn, reduce, type TurnState } from './state'

const run = (actions: Parameters<typeof reduce>[1][], from: TurnState = initialTurn) =>
  actions.reduce(reduce, from)

const done = {
  retrieve_ms: 2, first_token_ms: 900, total_ms: 3000, prompt_tokens: 500,
  output_tokens: 40, model: 'qwen3.5:9b', trimmed: 0,
}

describe('turn state', () => {
  it('walks finding, thinking, answering, idle', () => {
    let s = run([{ type: 'send', question: 'where do backups go?' }])
    expect(s.phase).toBe('finding')
    s = run([{ type: 'event', name: 'route', data: { route: 'chat' } }], s)
    expect([s.phase, s.route]).toEqual(['thinking', 'chat'])
    s = run([{ type: 'event', name: 'sources', data: { ids: ['note:a'], notes: [{ id: 'note:a', title: 'A', open_url: 'obsidian://open?vault=v&file=a.md' }] } }], s)
    expect([s.phase, s.sources, s.sourceNotes[0]?.open_url]).toEqual(['thinking', ['note:a'], 'obsidian://open?vault=v&file=a.md'])
    s = run([
      { type: 'event', name: 'token', data: { text: 'To the ' } },
      { type: 'event', name: 'token', data: { text: 'USB drive.' } },
    ], s)
    expect([s.phase, s.answer]).toEqual(['answering', 'To the USB drive.'])
    s = run([{ type: 'event', name: 'done', data: done }], s)
    expect([s.phase, s.timings?.total_ms]).toEqual(['idle', 3000])
  })

  it('a new question clears the previous answer but keeps the last timings on screen', () => {
    const before = run([
      { type: 'send', question: 'one' },
      { type: 'event', name: 'token', data: { text: 'old' } },
      { type: 'event', name: 'sources', data: { ids: ['note:a'] } },
      { type: 'event', name: 'done', data: done },
    ])
    const s = run([{ type: 'send', question: 'two' }], before)
    expect([s.question, s.answer, s.sources, s.error]).toEqual(['two', '', [], null])
    expect(s.timings).toEqual(done)
  })

  it('shows an error and stops', () => {
    const s = run([
      { type: 'send', question: 'q' },
      { type: 'event', name: 'error', data: { message: 'Ollama is not answering.' } },
    ])
    expect([s.phase, s.error]).toEqual(['error', 'Ollama is not answering.'])
  })

  it('keeps the partial answer when the reader stops it', () => {
    const s = run([
      { type: 'send', question: 'q' },
      { type: 'event', name: 'token', data: { text: 'Half an ans' } },
      { type: 'stopped' },
    ])
    expect([s.phase, s.answer, s.stopped]).toEqual(['idle', 'Half an ans', true])
  })

  it('records a memory receipt', () => {
    const s = run([
      { type: 'send', question: 'remember that x' },
      { type: 'event', name: 'receipt', data: { kind: 'memory', id: 'abc12345-9', node: { id: 'fact:abc12345-9' } } },
    ])
    expect(s.receipt).toEqual({ kind: 'memory', id: 'abc12345-9' })
  })

  it('only shows "waking" while nothing else is going on', () => {
    expect(run([{ type: 'waking' }]).phase).toBe('waking')
    expect(run([{ type: 'waking' }, { type: 'awake' }]).phase).toBe('idle')
    expect(run([{ type: 'send', question: 'q' }, { type: 'waking' }]).phase).toBe('finding')
    expect(run([{ type: 'waking' }, { type: 'send', question: 'q' }, { type: 'awake' }]).phase).toBe('finding')
  })

  it('ignores events it does not know', () => {
    const s = run([{ type: 'send', question: 'q' }])
    expect(run([{ type: 'event', name: 'conversation', data: { id: 'c1' } }], s)).toEqual(s)
  })
})

describe('runs in the turn state', () => {
  it('a run receipt keeps its backend and the last answer timings stay', () => {
    const before = run([{ type: 'send', question: 'q' }, { type: 'event', name: 'done', data: done }])
    const s = run([
      { type: 'send', question: 'tidy my downloads' },
      { type: 'event', name: 'route', data: { route: 'run' } },
      { type: 'event', name: 'receipt', data: { kind: 'run', id: 'r-1a2b3c', backend: 'opencode' } },
      { type: 'event', name: 'token', data: { text: 'Started run r-1a2b3c on opencode.' } },
      { type: 'event', name: 'done', data: { run_id: 'r-1a2b3c' } },
    ], before)
    expect(s.receipt).toEqual({ kind: 'run', id: 'r-1a2b3c', backend: 'opencode' })
    expect([s.phase, s.timings]).toEqual(['idle', done])
  })

  it('typed run wording waits for a confirmation', () => {
    const s = run([
      { type: 'send', question: 'start a run: tidy' },
      { type: 'event', name: 'route', data: { route: 'confirm-run' } },
      { type: 'event', name: 'confirm', data: { prompt: 'tidy', skill: null } },
    ])
    expect([s.phase, s.confirm]).toEqual(['idle', { prompt: 'tidy', skill: null }])
    expect(run([{ type: 'send', question: 'next' }], s).confirm).toBeNull()
  })

  it('a command the core read back keeps its kind and sentence, and ends idle', () => {
    const text = 'Turn off Desk lamp (light.desk_lamp). Go ahead?'
    const s = run([
      { type: 'send', question: 'turn off the desk lamp' },
      { type: 'event', name: 'route', data: { route: 'confirm-home' } },
      { type: 'event', name: 'confirm', data: { kind: 'home', prompt: 'Turn off Desk lamp', skill: null, text } },
      { type: 'event', name: 'token', data: { text } },
      { type: 'event', name: 'done', data: {} },
    ])
    expect([s.phase, s.answer]).toEqual(['idle', text])
    expect(s.confirm).toEqual({ prompt: 'Turn off Desk lamp', skill: null, kind: 'home', text })
  })

  it('a meal request proposal keeps its note and bypass hint', () => {
    const note = 'Meal requests go to a run with the Lidl tools, so suggestions come from real recipes.'
    const bypass = 'Start with chat: to ask the local chat instead.'
    const s = run([
      { type: 'send', question: 'co na obiad?' },
      { type: 'event', name: 'route', data: { route: 'confirm-run' } },
      { type: 'event', name: 'confirm', data: { prompt: 'co na obiad?', skill: 'kitchen-meals', note, bypass } },
    ])
    expect(s.confirm).toEqual({ prompt: 'co na obiad?', skill: 'kitchen-meals', note, bypass })
  })
})

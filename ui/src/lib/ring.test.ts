import { describe, expect, it } from 'vitest'
import { ringState } from './ring'

describe('ringState', () => {
  it('is idle with nothing going on', () => {
    expect(ringState('idle', 0)).toEqual({ state: 'idle', lit: 0, word: 'Idle' })
  })
  it('thinks while finding notes, thinking or waking', () => {
    for (const phase of ['finding', 'thinking', 'waking'] as const) expect(ringState(phase, 0).state).toBe('thinking')
    expect(ringState('thinking', 0).word).toBe('Thinking')
  })
  it('answers', () => {
    expect(ringState('answering', 0)).toEqual({ state: 'answering', lit: 0, word: 'Answering' })
  })
  it('works when runs are active and the chat is idle, one segment per run', () => {
    expect(ringState('idle', 1)).toEqual({ state: 'working', lit: 1, word: 'Working on 1 run' })
    expect(ringState('idle', 3)).toEqual({ state: 'working', lit: 3, word: 'Working on 3 runs' })
  })
  it('caps the lit segments at ten and says the real number', () => {
    expect(ringState('idle', 14)).toEqual({ state: 'working', lit: 10, word: 'Working on 14 runs' })
  })
  it('keeps runs lit while the chat thinks', () => {
    expect(ringState('answering', 2)).toEqual({ state: 'answering', lit: 2, word: 'Answering' })
  })
  it('shows an error first', () => {
    expect(ringState('error', 2)).toEqual({ state: 'error', lit: 2, word: 'Stopped on an error' })
  })
})

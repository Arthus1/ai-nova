import { describe, expect, it } from 'vitest'
import { listeningLine, type HandsFreeStatus } from './handsfree'

const status = (over: Partial<HandsFreeStatus>): HandsFreeStatus => ({
  enabled: true, state: 'listening', detail: '', phase: 'listening', heard: '', error: '', ...over,
})

describe('listeningLine', () => {
  it('shows nothing while Hands-free is off', () => {
    expect(listeningLine(null)).toBeNull()
    expect(listeningLine(status({ enabled: false, state: 'off', phase: '' }))).toBeNull()
  })
  it('says what NOVA is doing with the sentence it heard', () => {
    expect(listeningLine(status({}))).toEqual({ heading: 'Listening', text: '', warning: '' })
    expect(listeningLine(status({ phase: 'heard', heard: 'add buy milk' }))).toEqual({ heading: 'Heard', text: '“add buy milk”', warning: '' })
    expect(listeningLine(status({ phase: 'heard', heard: '' }))).toEqual({ heading: 'Heard', text: '', warning: '' })
    expect(listeningLine(status({ phase: 'thinking', heard: 'what time is it' }))?.heading).toBe('Thinking')
    expect(listeningLine(status({ phase: 'speaking', heard: 'what time is it' }))).toMatchObject({ heading: 'Speaking', text: '“what time is it”' })
  })
  it('shows why a reply was not spoken, and why it is not listening', () => {
    expect(listeningLine(status({ error: 'The reply could not be spoken: pw-play failed (1)' }))?.warning).toContain('pw-play')
    expect(listeningLine(status({ enabled: false, state: 'error', phase: '', detail: 'the microphone recording stopped' }))).toEqual({
      heading: 'Not listening', text: '', warning: 'the microphone recording stopped',
    })
    expect(listeningLine(status({ state: 'starting', phase: '' }))?.heading).toBe('Hands-free is starting')
  })
})

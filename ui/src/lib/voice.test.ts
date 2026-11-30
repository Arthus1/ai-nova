import { describe, expect, it } from 'vitest'
import type { HandsFreeStatus } from './handsfree'
import { baseMime, sentences, voiceLabel, voiceLine, type VoiceStatus } from './voice'

describe('sentences', () => {
  it('splits after sentence ends and merges short chunks into the next', () => {
    const text = 'The vault holds forty notes about the garden. Yes. It was last changed on Monday evening! Is that what you expected to see?'
    expect(sentences(text)).toEqual([
      'The vault holds forty notes about the garden.',
      'Yes. It was last changed on Monday evening!',
      'Is that what you expected to see?',
    ])
  })
  it('does not split inside decimal numbers', () => {
    expect(sentences('The model needs about 0.9 GB of memory while it is on.')).toEqual([
      'The model needs about 0.9 GB of memory while it is on.',
    ])
  })
  it('handles Polish text and newlines', () => {
    expect(sentences('Notatki o ogrodzie są w trzech miejscach.\nZnajdziesz je wszystkie w Brainie… Czy mam je dla ciebie otworzyć?')).toEqual([
      'Notatki o ogrodzie są w trzech miejscach.',
      'Znajdziesz je wszystkie w Brainie…',
      'Czy mam je dla ciebie otworzyć?',
    ])
  })
  it('strips markdown', () => {
    const text = '## Plan\n- **First** read the [guide](https://x.y/z) carefully.\n1. Then run `nova start` in _your_ shell.'
    expect(sentences(text)).toEqual(['Plan First read the guide carefully.', 'Then run nova start in your shell.'])
  })
  it('drops empty chunks', () => {
    expect(sentences('  \n\n ')).toEqual([])
    expect(sentences('')).toEqual([])
  })
  it('keeps a short trailing chunk', () => {
    expect(sentences('This sentence is long enough to stand alone. Ok.')).toEqual([
      'This sentence is long enough to stand alone. Ok.',
    ])
  })
})

describe('baseMime', () => {
  it('drops codec parameters', () => {
    expect(baseMime('audio/webm;codecs=opus')).toBe('audio/webm')
    expect(baseMime('audio/ogg; codecs=opus')).toBe('audio/ogg')
    expect(baseMime('audio/wav')).toBe('audio/wav')
  })
})

describe('voiceLabel', () => {
  it('shows the note after the name when there is one', () => {
    expect(voiceLabel({ id: 'a', name: 'Amy (US)', gender: 'female', note: 'warm' })).toBe('Amy (US) — warm')
    expect(voiceLabel({ id: 'g', name: 'Gosia', gender: 'female', note: '' })).toBe('Gosia')
  })
})

const listening = (over: Partial<HandsFreeStatus>): HandsFreeStatus => ({
  enabled: true, state: 'listening', detail: '', phase: 'listening', heard: '', error: '', ...over,
})
const voice = (over: Partial<VoiceStatus>): VoiceStatus => ({
  enabled: true, state: 'ready', detail: '', model: 'small', rss_mb: 1123.4, listening: listening({}), ...over,
})

describe('voiceLine', () => {
  it('says off, starting and listening in one place', () => {
    expect(voiceLine(null)).toBeNull()
    expect(voiceLine(voice({ enabled: false, state: 'off', listening: listening({ enabled: false, state: 'off' }) })))
      .toEqual({ text: 'Off. Nothing is recorded.', error: false })
    expect(voiceLine(voice({ state: 'starting' }))?.text).toMatch(/^Starting/)
    expect(voiceLine(voice({ listening: listening({ state: 'starting' }) }))?.text).toBe('Starting to listen…')
    expect(voiceLine(voice({}))).toEqual({ text: 'Listening for “hey NOVA” · using 1123 MB', error: false })
  })
  it('keeps the switch on and says why listening failed, and that the mic button still works', () => {
    const line = voiceLine(voice({ listening: listening({ state: 'error', detail: 'no microphone here; retrying in 30 s' }) }))
    expect(line).toEqual({
      text: 'Not listening: no microphone here; retrying in 30 s. The mic button on this page still works.', error: true,
    })
    expect(voiceLine(voice({ state: 'error', detail: 'no models here' }))).toEqual({ text: 'Voice could not start: no models here', error: true })
  })
})

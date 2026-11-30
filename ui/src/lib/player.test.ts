import { describe, expect, it } from 'vitest'
import { nowPlaying, type PlayerState } from './player'

const state = (over: Partial<PlayerState>): PlayerState => ({
  state: 'playing', title: 'Hans Zimmer - Time', volume: 70, video: false, position: 12.5, ...over,
})

describe('nowPlaying', () => {
  it('shows nothing while nothing is playing', () => {
    expect(nowPlaying(null)).toBeNull()
    expect(nowPlaying(state({ state: 'idle', title: null }))).toBeNull()
  })
  it('offers Pause while playing and Resume while paused', () => {
    expect(nowPlaying(state({}))).toEqual({
      heading: 'Playing', title: 'Hans Zimmer - Time', toggle: { action: 'pause', label: 'Pause' },
    })
    expect(nowPlaying(state({ state: 'paused' }))).toMatchObject({ heading: 'Paused', toggle: { action: 'resume', label: 'Resume' } })
  })
  it('offers only Stop while it is loading', () => {
    expect(nowPlaying(state({ state: 'loading', position: null }))).toEqual({ heading: 'Loading', title: 'Hans Zimmer - Time', toggle: null })
  })
  it('says when a window is showing it', () => {
    expect(nowPlaying(state({ video: true }))?.heading).toBe('Playing (video)')
  })
})

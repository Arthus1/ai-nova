import { describe, expect, it } from 'vitest'
import { arrange, loadLayout, move, moveBefore, saveLayout } from './layout'

const DEFAULT = ['tiles', 'host', 'services', 'chart', 'spend']

describe('arrange', () => {
  it('uses the saved order for cards it knows', () => {
    expect(arrange(DEFAULT, ['spend', 'host', 'tiles', 'services', 'chart'])).toEqual(['spend', 'host', 'tiles', 'services', 'chart'])
  })
  it('puts a new card at its default place and drops cards that no longer exist', () => {
    expect(arrange(DEFAULT, ['spend', 'gone', 'host', 'tiles', 'chart'])).toEqual(['spend', 'host', 'services', 'tiles', 'chart'])
    expect(arrange(DEFAULT, [])).toEqual(DEFAULT)
  })
})

describe('move', () => {
  it('one place earlier or later, never past the ends', () => {
    expect(move(DEFAULT, 'host', -1)).toEqual(['host', 'tiles', 'services', 'chart', 'spend'])
    expect(move(DEFAULT, 'host', 1)).toEqual(['tiles', 'services', 'host', 'chart', 'spend'])
    expect(move(DEFAULT, 'tiles', -1)).toEqual(DEFAULT)
    expect(move(DEFAULT, 'spend', 1)).toEqual(DEFAULT)
  })
  it('before another card (drag and drop)', () => {
    expect(moveBefore(DEFAULT, 'spend', 'host')).toEqual(['tiles', 'spend', 'host', 'services', 'chart'])
    expect(moveBefore(DEFAULT, 'tiles', 'chart')).toEqual(['host', 'services', 'tiles', 'chart', 'spend'])
    expect(moveBefore(DEFAULT, 'host', null)).toEqual(['tiles', 'services', 'chart', 'spend', 'host'])
    expect(moveBefore(DEFAULT, 'host', 'host')).toEqual(DEFAULT)
  })
})

describe('saved layout', () => {
  const store = (data: Record<string, string> = {}) => ({
    getItem: (k: string) => data[k] ?? null, setItem: (k: string, v: string) => { data[k] = v }, removeItem: (k: string) => { delete data[k] },
  })
  it('round-trips, and ignores rubbish or a blocked storage', () => {
    const s = store()
    saveLayout(['spend', 'host'], s)
    expect(loadLayout(s)).toEqual(['spend', 'host'])
    expect(loadLayout(store({ 'nova.overviewLayout': '{"x":1}' }))).toEqual([])
    expect(loadLayout(store({ 'nova.overviewLayout': 'not json' }))).toEqual([])
    const broken = { getItem: () => { throw new Error('no') }, setItem: () => { throw new Error('no') }, removeItem: () => undefined }
    expect(loadLayout(broken)).toEqual([])
    expect(() => saveLayout(['x'], broken)).not.toThrow()
    saveLayout(null, s)
    expect(loadLayout(s)).toEqual([])
  })
})

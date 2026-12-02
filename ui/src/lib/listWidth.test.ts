import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { loadListWidth, saveListWidth } from './listWidth'

describe('list width', () => {
  // the tests run without a browser: a small stand-in for its storage
  beforeEach(() => {
    const kept = new Map<string, string>()
    vi.stubGlobal('window', {
      localStorage: {
        getItem: (k: string) => kept.get(k) ?? null,
        setItem: (k: string, v: string) => void kept.set(k, v),
        removeItem: (k: string) => void kept.delete(k),
      },
    })
  })
  afterEach(() => vi.unstubAllGlobals())
  it('keeps each page under its own key', () => {
    saveListWidth('nova.runsListWidth', 500)
    saveListWidth('nova.talksListWidth', 420)
    expect(loadListWidth('nova.runsListWidth')).toBe(500)
    expect(loadListWidth('nova.talksListWidth')).toBe(420)
    saveListWidth('nova.talksListWidth', null)
    expect(loadListWidth('nova.talksListWidth')).toBeNull()
    expect(loadListWidth('nova.runsListWidth')).toBe(500)
  })
  it('ignores a value that is not a width', () => {
    window.localStorage.setItem('nova.talksListWidth', 'wide')
    expect(loadListWidth('nova.talksListWidth')).toBeNull()
  })
})

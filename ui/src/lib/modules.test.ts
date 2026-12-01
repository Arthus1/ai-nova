import { describe, expect, it } from 'vitest'
import { ALL_MODULES, roomOn, visibleRoom } from './modules'

describe('modules', () => {
  it('shows every room while both modules are on', () => {
    expect(roomOn('home', ALL_MODULES) && roomOn('kitchen', ALL_MODULES)).toBe(true)
    expect(visibleRoom('kitchen', ALL_MODULES)).toBe('kitchen')
  })
  it('hides the room of a module that is off, and no other', () => {
    const off = { home: false, kitchen: false }
    expect(roomOn('home', off)).toBe(false)
    expect(roomOn('kitchen', off)).toBe(false)
    expect(roomOn('runs', off)).toBe(true)
  })
  it('opens the Overview instead of a hidden room', () => {
    expect(visibleRoom('home', { home: false, kitchen: true })).toBe('overview')
    expect(visibleRoom('kitchen', { home: false, kitchen: true })).toBe('kitchen')
    expect(visibleRoom('settings', { home: false, kitchen: false })).toBe('settings')
  })
})

import { describe, expect, it } from 'vitest'
import { applyTheme, clampMenuWidth, contrast, loadPrefs, savePrefs, THEMES, themeById, TOKENS } from './themes'

const HEX = /^#[0-9a-f]{6}$/

describe('themes', () => {
  it('have unique ids and NOVA first, as the default', () => {
    expect(new Set(THEMES.map((t) => t.id)).size).toBe(THEMES.length)
    expect(THEMES[0].id).toBe('nova')
    expect(themeById('no-such-theme').id).toBe('nova')
  })

  it('offer at least six sci-fi inspired themes and some free ones', () => {
    expect(THEMES.filter((t) => t.family === 'inspired').length).toBeGreaterThanOrEqual(6)
    expect(THEMES.filter((t) => t.family === 'free').length).toBeGreaterThanOrEqual(3)
  })

  for (const theme of THEMES) {
    describe(theme.name, () => {
      it('defines every token as a hex colour', () => {
        for (const token of TOKENS) expect(theme.tokens[token], token).toMatch(HEX)
      })
      it('defines a full graph palette', () => {
        const g = theme.graph
        expect(g.notes.length).toBeGreaterThanOrEqual(5)
        for (const c of [...g.notes, ...Object.values(g.facts), g.skill, g.hub, g.link]) expect(c).toMatch(HEX)
        for (const kind of ['tool', 'learning', 'environment', 'preference', 'error', 'fact']) expect(g.facts[kind]).toMatch(HEX)
      })
      it('is readable', () => {
        const t = theme.tokens
        expect(contrast(t.starlight, t.void), 'text on background').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t.starlight, t.dusk), 'text on panels').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t.haze, t.dusk), 'muted text on panels').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t.gold, t.dusk), 'accent text').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t['gold-ink'], t.gold), 'ink on accent buttons').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t.alarm, t.dusk), 'warnings').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t.ok, t.dusk), 'finished').toBeGreaterThanOrEqual(4.5)
        expect(contrast(t.sky, t.dusk), 'cloud marker').toBeGreaterThanOrEqual(3)
      })
    })
  }
})

describe('contrast', () => {
  it('is 21 for black on white and 1 for a colour on itself', () => {
    expect(contrast('#000000', '#ffffff')).toBeCloseTo(21, 1)
    expect(contrast('#336699', '#336699')).toBeCloseTo(1, 5)
  })
})

describe('applyTheme', () => {
  it('sets every token, the fonts and the colour scheme on the root', () => {
    const set = new Map<string, string>()
    const root = { style: { setProperty: (k: string, v: string) => set.set(k, v), colorScheme: '' }, dataset: {} as Record<string, string> }
    const theme = themeById('phosphor')
    applyTheme(theme, root as any)
    expect(set.get('--gold')).toBe(theme.tokens.gold)
    expect(set.get('--void')).toBe(theme.tokens.void)
    expect(set.get('--font-text')).toContain('Mono')
    expect(root.style.colorScheme).toBe('dark')
    expect(root.dataset.theme).toBe('phosphor')
  })
  it('puts the default fonts back after a theme that changed them', () => {
    const set = new Map<string, string>()
    const root = { style: { setProperty: (k: string, v: string) => set.set(k, v), colorScheme: '' }, dataset: {} }
    applyTheme(themeById('phosphor'), root as any)
    applyTheme(themeById('nova'), root as any)
    expect(set.get('--font-text')).toContain('Atkinson Hyperlegible Next')
  })
})

describe('prefs', () => {
  const store = (initial: Record<string, string> = {}) => {
    const data = new Map(Object.entries(initial))
    return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), data }
  }
  it('default to NOVA and a wide menu', () => {
    expect(loadPrefs(store())).toEqual({ theme: 'nova', menu: 'wide', menuWidth: 16, rail: 'open', runContext: false, runReview: false, runTabs: false })
  })
  it('come back as saved', () => {
    const s = store()
    savePrefs({ theme: 'neon-rain', menu: 'icons', menuWidth: 22.5, rail: 'folded', runContext: true, runReview: true, runTabs: true }, s)
    expect(loadPrefs(s)).toEqual({ theme: 'neon-rain', menu: 'icons', menuWidth: 22.5, rail: 'folded', runContext: true, runReview: true, runTabs: true })
  })
  it('keep the menu width within its limits', () => {
    expect(loadPrefs(store({ 'nova.menuWidth': '80' })).menuWidth).toBe(30)
    expect(loadPrefs(store({ 'nova.menuWidth': '3' })).menuWidth).toBe(12)
    expect(loadPrefs(store({ 'nova.menuWidth': 'wide' })).menuWidth).toBe(16)
    expect(clampMenuWidth(19.26)).toBe(19.3)
  })
  it('ignore unknown values and a storage that throws', () => {
    expect(loadPrefs(store({ 'nova.theme': 'gone', 'nova.menu': 'huge', 'nova.rail': 'sideways', 'nova.runContext': 'yes' }))).toEqual({ theme: 'nova', menu: 'wide', menuWidth: 16, rail: 'open', runContext: false, runReview: false, runTabs: false })
    const broken = { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') } }
    expect(loadPrefs(broken)).toEqual({ theme: 'nova', menu: 'wide', menuWidth: 16, rail: 'open', runContext: false, runReview: false, runTabs: false })
    expect(() => savePrefs({ theme: 'nova', menu: 'wide', menuWidth: 16, rail: 'open', runContext: false, runReview: false, runTabs: false }, broken)).not.toThrow()
  })
})

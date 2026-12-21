// Themes: one object per look, applied to :root as CSS variables. The 3D graph reads the same
// object, so a theme changes every colour on screen. Names are our own; the hint says what inspired it.

export const TOKENS = [
  'void', 'void-glow', 'dusk', 'dusk-raised', 'rim', 'rim-strong',
  'starlight', 'haze', 'gold', 'gold-ink', 'sky', 'alarm', 'ok', 'spend',
] as const
export type Token = (typeof TOKENS)[number]

export type GraphPalette = {
  notes: string[]
  facts: Record<string, string>
  skill: string
  hub: string
  link: string
}

export type Theme = {
  id: string
  name: string
  hint: string
  family: 'inspired' | 'free'
  scheme: 'dark' | 'light'
  mono?: boolean
  tokens: Record<Token, string>
  graph: GraphPalette
}

type Facts = [tool: string, learning: string, environment: string, preference: string, error: string, fact: string]
const facts = ([tool, learning, environment, preference, error, fact]: Facts) => ({ tool, learning, environment, preference, error, fact })

const t = (
  v: [voidC: string, glow: string, dusk: string, raised: string, rim: string, rimStrong: string],
  ink: [text: string, haze: string],
  accent: [gold: string, goldInk: string, sky: string, alarm: string, ok: string, spend: string],
): Record<Token, string> => ({
  void: v[0], 'void-glow': v[1], dusk: v[2], 'dusk-raised': v[3], rim: v[4], 'rim-strong': v[5],
  starlight: ink[0], haze: ink[1],
  gold: accent[0], 'gold-ink': accent[1], sky: accent[2], alarm: accent[3], ok: accent[4], spend: accent[5],
})

export const THEMES: Theme[] = [
  {
    id: 'nova', name: 'NOVA', family: 'free', scheme: 'dark',
    hint: 'Indigo space and one gold flare. The original.',
    tokens: t(['#0d0b1e', '#1c1742', '#16132b', '#1e1a38', '#2a2647', '#403b6b'], ['#ece8ff', '#a6a1cc'],
      ['#ffc857', '#241900', '#7cc7ff', '#ff9a85', '#8ee07a', '#c9b8ff']),
    graph: {
      notes: ['#f4f0ff', '#c9b8ff', '#ffb3c7', '#b8e2ff', '#ffc2f0', '#aab4ff', '#d6f5b0'],
      facts: facts(['#4fd6c4', '#8ee07a', '#6aa9ff', '#f29be0', '#ff8266', '#93a0c8']),
      skill: '#8d86c9', hub: '#3b3668', link: '#968ce6',
    },
  },
  {
    id: 'twin-suns', name: 'Twin Suns', family: 'inspired', scheme: 'light',
    hint: 'A desert farm planet under two suns: sand, bleached sky, burnt orange.',
    tokens: t(['#ece0c4', '#f8eedb', '#f6ecd6', '#eadbb9', '#d9c49b', '#b89a68'], ['#2b1d10', '#5e4630'],
      ['#a8401a', '#fff8ec', '#2c6a89', '#a3261a', '#3f6a14', '#8a5a2b']),
    graph: {
      notes: ['#8a3b12', '#2c6a89', '#7a5c12', '#9c2f4a', '#3e6b3a', '#5b4a8a', '#a35a00'],
      facts: facts(['#1f7a70', '#4d7a1f', '#2f5f9f', '#9c3b7a', '#b0301e', '#7a6a55']),
      skill: '#8a7356', hub: '#c9b48a', link: '#7a5a30',
    },
  },
  {
    id: 'imperial', name: 'Imperial', family: 'inspired', scheme: 'dark',
    hint: 'Black armour, polished steel and a red blade.',
    tokens: t(['#0a0a0c', '#1f0b0e', '#141417', '#1d1d22', '#2a2a31', '#44444e'], ['#e9e9ee', '#a3a3ae'],
      ['#ff4040', '#1a0000', '#9fb4c8', '#ffb347', '#7fd18b', '#c7c7d1']),
    graph: {
      notes: ['#f2f2f5', '#ff6b6b', '#b9c3cf', '#ffa3a3', '#8c99a8', '#d9d9de', '#e05555'],
      facts: facts(['#9fb4c8', '#7fd18b', '#6f8fb0', '#d78fa0', '#ffb347', '#8a8a96']),
      skill: '#77777f', hub: '#3a3a42', link: '#9a9aa8',
    },
  },
  {
    id: 'hologram', name: 'Hologram', family: 'inspired', scheme: 'dark',
    hint: 'A flickering blue projection of a message from far away.',
    tokens: t(['#020b14', '#06243a', '#061624', '#0a2134', '#12324a', '#1d4d6e'], ['#d8f3ff', '#86b9d1'],
      ['#4fd8ff', '#00151f', '#a3b4ff', '#ff8a7a', '#6ff0b0', '#7fb3cc']),
    graph: {
      notes: ['#e0f7ff', '#8fe3ff', '#5fc4f0', '#b5ecff', '#3fa8d8', '#9fd8ff', '#cdeeff'],
      facts: facts(['#4fd8c8', '#6ff0b0', '#5f9fff', '#a8b8ff', '#ff8a7a', '#6f95ad']),
      skill: '#4a7f9f', hub: '#163a52', link: '#5fc4f0',
    },
  },
  {
    id: 'starfighter', name: 'Starfighter', family: 'inspired', scheme: 'dark',
    hint: 'An orange flight suit in a gunmetal cockpit before the trench run.',
    tokens: t(['#121417', '#22262c', '#1a1d22', '#23272e', '#30353d', '#4a515c'], ['#f1efe9', '#abafb7'],
      ['#ff8a1f', '#2a1300', '#8fc1e8', '#ff7070', '#9fd36b', '#d7d2c4']),
    graph: {
      notes: ['#f6f3ea', '#ffb066', '#c8d6e5', '#ffd8a8', '#9fb5c9', '#e8e0cc', '#ff9e4a'],
      facts: facts(['#6fc7c0', '#9fd36b', '#7fa8d8', '#e3a0c8', '#ff6b6b', '#8f949c']),
      skill: '#7d838c', hub: '#3a3f47', link: '#aab0b8',
    },
  },
  {
    id: 'phosphor', name: 'Phosphor', family: 'inspired', scheme: 'dark', mono: true,
    hint: "A towing ship's computer: green phosphor text, one amber warning light.",
    tokens: t(['#020702', '#0a1a0a', '#061006', '#0b1a0b', '#143014', '#1f4a1f'], ['#9dff8f', '#55b450'],
      ['#ffb000', '#1a1000', '#6fe0d0', '#ff6a4c', '#c8ffb8', '#4fa84a']),
    graph: {
      notes: ['#c8ffc0', '#8fff7f', '#5fdf55', '#b0ff9f', '#3fbf3a', '#dfffd8', '#7fef6f'],
      facts: facts(['#6fe0d0', '#9dff8f', '#5fbf9f', '#cfff7f', '#ff5a3c', '#4f8f4a']),
      skill: '#3f7f3a', hub: '#143014', link: '#3fbf3a',
    },
  },
  {
    id: 'drop-ship', name: 'Drop Ship', family: 'inspired', scheme: 'dark',
    hint: 'Olive drab armour and the ping of a motion tracker in the dark.',
    tokens: t(['#12140d', '#22261a', '#1a1d14', '#23271b', '#323826', '#4b5439'], ['#e8e6d6', '#b0b297'],
      ['#7dffd4', '#002a1f', '#e0b25a', '#ff6a50', '#b5d96b', '#c9c39a']),
    graph: {
      notes: ['#ecead8', '#c9c38f', '#9fb07a', '#e0d6a8', '#b8a878', '#d4e0b0', '#8f9f6a'],
      facts: facts(['#7dffd4', '#b5d96b', '#8fb0c8', '#d9a07a', '#ff5f45', '#8a8c78']),
      skill: '#6f7358', hub: '#323826', link: '#9fa080',
    },
  },
  {
    id: 'neon-rain', name: 'Neon Rain', family: 'inspired', scheme: 'dark',
    hint: 'A rain-soaked city at night, lit by magenta and cyan signs.',
    tokens: t(['#07060f', '#1a0b2a', '#100d1c', '#181428', '#2a2340', '#42375f'], ['#f2ecff', '#ada3cb'],
      ['#ff5cdc', '#24001c', '#38e8ff', '#ff9a66', '#7dffb0', '#b48cff']),
    graph: {
      notes: ['#fde8ff', '#ff8fe6', '#7ff0ff', '#c4a8ff', '#ffb8e8', '#a8f8ff', '#ff6fb8'],
      facts: facts(['#38e8ff', '#7dffb0', '#6f8fff', '#ff9fd8', '#ff8f5a', '#8f86b0']),
      skill: '#7a6fa0', hub: '#2a2340', link: '#a07fff',
    },
  },
  {
    id: 'spice', name: 'Spice', family: 'inspired', scheme: 'dark',
    hint: 'Deep desert at dusk: ochre sand, spice-orange glow, blue-within-blue eyes.',
    tokens: t(['#140c06', '#2e1a0a', '#1c120a', '#26180d', '#3a2614', '#5a3d20'], ['#f6e7cf', '#c4a784'],
      ['#ff9d2e', '#2a1200', '#5fb3ff', '#ff7458', '#b8d46a', '#d8b07a']),
    graph: {
      notes: ['#fbefd8', '#ffc27a', '#e8a76a', '#ffdcae', '#c98b52', '#f3d3a3', '#ffae5c'],
      facts: facts(['#6fc0b0', '#b8d46a', '#5fb3ff', '#e89aa8', '#ff6a4d', '#9a8468']),
      skill: '#806a50', hub: '#3a2614', link: '#b08a60',
    },
  },
  {
    id: 'aurora', name: 'Aurora', family: 'free', scheme: 'dark',
    hint: 'Northern lights over a cold slate sky.',
    tokens: t(['#071016', '#0d2430', '#0c1820', '#12222c', '#1c3340', '#2c4c5c'], ['#e6f6f2', '#97b6b3'],
      ['#5effa8', '#002a14', '#b48cff', '#ff8f8f', '#c8f07a', '#8fd8e8']),
    graph: {
      notes: ['#e8fff6', '#8fffc8', '#c8a8ff', '#7fe0f0', '#b8ffe0', '#e0c8ff', '#5fd8b0'],
      facts: facts(['#5fd8d0', '#c8f07a', '#7fb0ff', '#e0a0ff', '#ff8a8a', '#7f9aa0']),
      skill: '#5f7f88', hub: '#1c3340', link: '#6fc0b8',
    },
  },
  {
    id: 'paper', name: 'Paper', family: 'free', scheme: 'light',
    hint: 'Ink on warm paper, for daylight.',
    tokens: t(['#f1ede4', '#fbf9f4', '#fbf9f4', '#efebe1', '#e0dacb', '#bfb59f'], ['#1f1d1a', '#57524a'],
      ['#1d4ed8', '#ffffff', '#0f766e', '#b42318', '#2a6e2d', '#6d5bd0']),
    graph: {
      notes: ['#1f2a44', '#8a3b12', '#0f5f5a', '#6a2c70', '#3a5a1f', '#7a4f00', '#2f4f8f'],
      facts: facts(['#0f766e', '#2f7d32', '#1d4ed8', '#a3307a', '#b42318', '#6b6457']),
      skill: '#8a8070', hub: '#d6cfbf', link: '#8a8070',
    },
  },
  {
    id: 'abyss', name: 'Abyss', family: 'free', scheme: 'dark',
    hint: 'The deep sea, where the only light is alive.',
    tokens: t(['#01080d', '#032030', '#04121b', '#071c28', '#0d2c3b', '#174559'], ['#dff8ff', '#8ab2c1'],
      ['#ff6fae', '#2a0014', '#3fe0d0', '#ffa04d', '#6ff0a0', '#5fa8c8']),
    graph: {
      notes: ['#e0fbff', '#7ff5e6', '#ff9fcf', '#a8e8ff', '#5fd0ff', '#d0b8ff', '#3fe0b0'],
      facts: facts(['#3fe0d0', '#6ff0a0', '#5f9fff', '#ff9fcf', '#ffa04d', '#6f8f9f']),
      skill: '#4f7f8f', hub: '#0d2c3b', link: '#3fa8c0',
    },
  },
]

export function themeById(id: string): Theme {
  return THEMES.find((theme) => theme.id === id) ?? THEMES[0]
}

function luminance(hex: string): number {
  const n = parseInt(hex.slice(1), 16)
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const s = c / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** WCAG contrast ratio between two hex colours. */
export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

const FONTS = {
  display: "'Bricolage Grotesque Variable', 'Atkinson Hyperlegible Next Variable', system-ui, sans-serif",
  text: "'Atkinson Hyperlegible Next Variable', system-ui, sans-serif",
  mono: "'Atkinson Hyperlegible Mono Variable', ui-monospace, monospace",
}

type Root = { style: { setProperty(name: string, value: string): void; colorScheme: string }; dataset: DOMStringMap }

export function applyTheme(theme: Theme, root: Root = document.documentElement): void {
  for (const token of TOKENS) root.style.setProperty(`--${token}`, theme.tokens[token])
  root.style.setProperty('--font-display', theme.mono ? FONTS.mono : FONTS.display)
  root.style.setProperty('--font-text', theme.mono ? FONTS.mono : FONTS.text)
  root.style.colorScheme = theme.scheme
  root.dataset.theme = theme.id
}

export type Menu = 'wide' | 'icons'
/** rail: the details panel on the right, open or folded to a slim strip (wide windows) */
export type Rail = 'open' | 'folded'
export type Prefs = { theme: string; menu: Menu; menuWidth: number; rail: Rail; runContext: boolean; runReview: boolean; runTabs: boolean }

export const MENU_WIDTH = { min: 12, max: 30, standard: 16 } // rem

/** A width the menu can have, to one decimal. */
export function clampMenuWidth(rem: number): number {
  if (!Number.isFinite(rem)) return MENU_WIDTH.standard
  return Math.round(Math.min(MENU_WIDTH.max, Math.max(MENU_WIDTH.min, rem)) * 10) / 10
}
type Storage = { getItem(key: string): string | null; setItem(key: string, value: string): void }

const defaultStorage = (): Storage | undefined => (typeof localStorage === 'undefined' ? undefined : localStorage)

/** The owner's choices for this browser; anything unreadable falls back to NOVA and a wide menu. */
export function loadPrefs(storage: Storage | undefined = defaultStorage()): Prefs {
  const read = (key: string) => {
    try {
      return storage?.getItem(key) ?? null
    } catch {
      return null
    }
  }
  const theme = read('nova.theme')
  const menu = read('nova.menu')
  const width = Number.parseFloat(read('nova.menuWidth') ?? '')
  return {
    theme: theme && THEMES.some((t) => t.id === theme) ? theme : 'nova',
    menu: menu === 'icons' ? 'icons' : 'wide',
    menuWidth: Number.isNaN(width) ? MENU_WIDTH.standard : clampMenuWidth(width),
    rail: read('nova.rail') === 'folded' ? 'folded' : 'open',
    runContext: read('nova.runContext') === 'true',
    runReview: read('nova.runReview') === 'true',
    runTabs: read('nova.runTabs') === 'true',
  }
}

export function savePrefs(prefs: Prefs, storage: Storage | undefined = defaultStorage()): void {
  try {
    storage?.setItem('nova.theme', prefs.theme)
    storage?.setItem('nova.menu', prefs.menu)
    storage?.setItem('nova.menuWidth', String(prefs.menuWidth))
    storage?.setItem('nova.rail', prefs.rail)
    storage?.setItem('nova.runContext', String(prefs.runContext))
    storage?.setItem('nova.runReview', String(prefs.runReview))
    storage?.setItem('nova.runTabs', String(prefs.runTabs))
  } catch {
    // private window or blocked storage: the choice lasts until reload
  }
}

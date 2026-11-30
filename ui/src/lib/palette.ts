// Colour means something here: a node's hue says what kind of thing it is.
// The accent (gold in NOVA's own theme) is reserved for "this is live" and "this is where the answer came from".

import type { GraphNode } from './api'
import { THEMES, type GraphPalette } from './themes'

type Coloured = Pick<GraphNode, 'kind' | 'group'>
export type ColorOf = (node: Coloured) => string

/** Colours for this brain: the biggest note groups each get their own tone. */
export function createColorOf(nodes: GraphNode[], palette: GraphPalette = THEMES[0].graph): ColorOf {
  const sizes = new Map<string, number>()
  for (const node of nodes) {
    if (node.kind === 'note') sizes.set(node.group, (sizes.get(node.group) ?? 0) + 1)
  }
  const ranked = [...sizes.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([group]) => group)
  return (node) => {
    if (node.kind === 'hub') return palette.hub
    if (node.kind === 'skill') return palette.skill
    if (node.kind === 'fact') return palette.facts[node.group] ?? palette.facts.fact
    const rank = ranked.indexOf(node.group)
    return palette.notes[(rank === -1 ? ranked.length : rank) % palette.notes.length]
  }
}

export function withAlpha(hex: string, alpha: number): string {
  const n = parseInt(hex.slice(1), 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
}

export const KIND_WORDS: Record<string, [string, string]> = {
  note: ['note', 'notes'],
  fact: ['fact', 'facts'],
  skill: ['skill', 'skills'],
}

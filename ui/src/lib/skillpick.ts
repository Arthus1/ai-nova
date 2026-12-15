// The New run skill picker: rank skills for what was typed (names first, then summaries).

export type PickSkill = { id: string; name: string; summary: string; source: string; status: string }

export function rankSkills(query: string, all: PickSkill[], chosen: string[], limit = 8): PickSkill[] {
  const q = query.trim().toLowerCase()
  const open = all.filter((s) => !chosen.includes(s.id))
  if (!q) return open.slice(0, limit)
  // your own skills before plugin ones; a name before a plugin's prefix ("design:") before a summary
  const score = (s: PickSkill) => {
    const name = s.name.toLowerCase()
    if (name.startsWith(q)) return 0
    if (name.includes(q)) return 1
    if (s.id.toLowerCase().includes(q)) return 2
    // in a summary only a word that starts with the text counts, and only from 3 letters ("back" is not "feedback")
    if (q.length >= 3 && s.summary.toLowerCase().split(/[^a-z0-9]+/).some((w) => w.startsWith(q))) return 3
    return -1
  }
  const plugin = (s: PickSkill) => (s.source === 'plugin' ? 1 : 0)
  return open
    .map((s) => ({ s, rank: score(s) }))
    .filter((x) => x.rank >= 0)
    .sort((a, b) => a.rank - b.rank || plugin(a.s) - plugin(b.s) || a.s.name.localeCompare(b.s.name))
    .slice(0, limit)
    .map((x) => x.s)
}

/** "brain,dream" as a person reads it. */
export const skillsLabel = (skill: string | null) => (skill ?? '').split(',').filter(Boolean).join(', ')

/** The "/word" being typed at the caret of a message ("/" opens it at the start or after a space), or null. */
export function slashToken(text: string, caret: number): { start: number; query: string } | null {
  const m = /(?:^|\s)\/(\S*)$/.exec(text.slice(0, caret))
  if (!m) return null
  return { start: caret - m[1].length - 1, query: m[1] }
}

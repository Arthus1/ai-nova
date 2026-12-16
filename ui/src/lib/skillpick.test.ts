import { describe, expect, it } from 'vitest'
import { rankSkills, skillsLabel, slashToken, type PickSkill } from './skillpick'

const s = (id: string, summary = '', source = 'user'): PickSkill => ({ id, name: id.split(':').pop()!, summary, source, status: 'active' })
const all = [s('brain', 'Persistent AI knowledge base'), s('dream', 'Full maintenance pass'), s('backup', 'Back up to a USB drive'),
  s('design:design-critique', 'Design feedback', 'plugin'), s('dev-team', 'Architect, developer, reviewer'), s('debug-it', 'unrelated')]

describe('rankSkills', () => {
  it('puts names that start with the text first, then names containing it, then summaries', () => {
    expect(rankSkills('d', all, []).map((x) => x.id)).toEqual(['debug-it', 'dev-team', 'dream', 'design:design-critique'])
    // a plugin's prefix ("desktop-commander:") counts only after names
    const more = [...all, s('desktop-commander:terminal', 'A shell', 'plugin')]
    expect(rankSkills('desk', more, []).map((x) => x.id)).toEqual(['desktop-commander:terminal'])
    expect(rankSkills('d', more, [])[0].id).toBe('debug-it')
    expect(rankSkills('back', all, []).map((x) => x.id)).toEqual(['backup'])
    expect(rankSkills('maintenance', all, []).map((x) => x.id)).toEqual(['dream'])
  })
  it('leaves out skills already picked, and shows the first ones when nothing is typed', () => {
    expect(rankSkills('d', all, ['dream']).map((x) => x.id)).not.toContain('dream')
    expect(rankSkills('', all, [], 3)).toHaveLength(3)
  })
  it('matches a plugin skill by its short name', () => {
    expect(rankSkills('critique', all, [])[0].id).toBe('design:design-critique')
  })
})

describe('skillsLabel', () => {
  it('shows a run\'s skills readably', () => {
    expect(skillsLabel('brain,dream')).toBe('brain, dream')
    expect(skillsLabel(null)).toBe('')
  })
})

describe('slashToken', () => {
  it('finds the "/word" at the caret, at the start or after a space', () => {
    expect(slashToken('/gra', 4)).toEqual({ start: 0, query: 'gra' })
    expect(slashToken('fix it /', 8)).toEqual({ start: 7, query: '' })
    expect(slashToken('fix /gr now', 7)).toEqual({ start: 4, query: 'gr' })
  })
  it('ignores a slash inside a word or a path, and a finished word', () => {
    expect(slashToken('src/nova', 8)).toBeNull()
    expect(slashToken('/gra ', 5)).toBeNull()
    expect(slashToken('hello', 5)).toBeNull()
  })
})

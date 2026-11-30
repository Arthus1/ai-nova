import { describe, expect, it } from 'vitest'
import { actionsFor, filterSkills, type Skill } from './skills'

const skill = (over: Partial<Skill>): Skill => ({
  id: 'a', name: 'a', description: 'does a', domain: 'general', source: 'user', path: '/x/a/SKILL.md',
  status: 'active', securityVerdict: 'safe', securityFindings: 0, ...over,
})

describe('filterSkills', () => {
  const all = [
    skill({ id: 'brain', name: 'brain', description: 'Knowledge base', domain: 'brain-ops' }),
    skill({ id: 'old', name: 'old', status: 'archived' }),
    skill({ id: 'evil', name: 'evil', quarantined: true, securityVerdict: 'dangerous' }),
    skill({ id: 'tools:lint', name: 'lint', source: 'plugin', plugin: 'tools@m' }),
  ]
  it('keeps everything with no filter', () => {
    expect(filterSkills(all, {}).length).toBe(4)
  })
  it('filters by text in the name, description or domain', () => {
    expect(filterSkills(all, { text: 'knowledge' }).map((s) => s.id)).toEqual(['brain'])
    expect(filterSkills(all, { text: 'BRAIN-OPS' }).map((s) => s.id)).toEqual(['brain'])
  })
  it('filters by status, with quarantined as its own status', () => {
    expect(filterSkills(all, { status: 'archived' }).map((s) => s.id)).toEqual(['old'])
    expect(filterSkills(all, { status: 'quarantined' }).map((s) => s.id)).toEqual(['evil'])
    expect(filterSkills(all, { status: 'active' }).map((s) => s.id)).toEqual(['brain', 'tools:lint'])
  })
  it('filters by source and verdict', () => {
    expect(filterSkills(all, { source: 'plugin' }).map((s) => s.id)).toEqual(['tools:lint'])
    expect(filterSkills(all, { verdict: 'dangerous' }).map((s) => s.id)).toEqual(['evil'])
  })
})

describe('actionsFor', () => {
  it('offers what each state allows', () => {
    expect(actionsFor(skill({}))).toEqual(['inactive', 'archived'])
    expect(actionsFor(skill({ status: 'inactive' }))).toEqual(['active', 'archived'])
    expect(actionsFor(skill({ status: 'draft' }))).toEqual(['approve', 'archived'])
    expect(actionsFor(skill({ status: 'archived' }))).toEqual(['active', 'delete'])
    expect(actionsFor(skill({ quarantined: true }))).toEqual(['trust', 'delete'])
    expect(actionsFor(skill({ source: 'plugin', plugin: 'p@m' }))).toEqual(['archived'])
    expect(actionsFor(skill({ source: 'plugin', plugin: 'p@m', status: 'archived' }))).toEqual(['active'])
    expect(actionsFor(skill({ source: 'plugin', plugin: 'p@m', pluginSynced: true }))).toEqual([])
  })
  it('offers Trust for any dangerous skill not trusted yet', () => {
    const danger = { securityVerdict: 'dangerous' as const }
    expect(actionsFor(skill(danger), { trusted: false })).toEqual(['inactive', 'archived', 'trust'])
    expect(actionsFor(skill(danger), { trusted: true })).toEqual(['inactive', 'archived'])
    expect(actionsFor(skill({ ...danger, source: 'plugin', plugin: 'p@m', pluginSynced: true }), { trusted: false })).toEqual(['trust'])
    expect(actionsFor(skill({ ...danger, quarantined: true }), { trusted: false })).toEqual(['trust', 'delete'])
    expect(actionsFor(skill({ securityVerdict: 'caution' }), { trusted: false })).toEqual(['inactive', 'archived'])
  })
  it('a linked skill only moves its link', () => {
    const nova = { linked: true }
    expect(actionsFor(skill({}), nova)).toEqual(['archived'])
    expect(actionsFor(skill({ status: 'inactive' }), nova)).toEqual(['archived'])
    expect(actionsFor(skill({ status: 'draft' }), nova)).toEqual(['archived'])
    expect(actionsFor(skill({ status: 'archived' }), nova)).toEqual(['active', 'delete'])
  })
})

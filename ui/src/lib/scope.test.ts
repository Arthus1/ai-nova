import { describe, expect, it } from 'vitest'
import { chatBody, scopeWarning, vaultTitle } from './scope'

describe('vaultTitle', () => {
  it('names a note outside the graph by its file name', () => {
    expect(vaultTitle('note:Daily Notes/October 2nd, 2026.md')).toBe('October 2nd, 2026')
    expect(vaultTitle('note:Backlog.md')).toBe('Backlog')
  })
})

describe('scopeWarning', () => {
  it('warns only when the whole vault goes to a cloud brain', () => {
    expect(scopeWarning('vault', 'cloud')).toBe('Whole vault on Claude: passages from any of your notes leave this machine.')
    expect(scopeWarning('vault', 'local')).toBeNull()
    expect(scopeWarning('brain', 'cloud')).toBeNull()
    expect(scopeWarning('vault', undefined)).toBeNull()
  })
})

describe('chatBody', () => {
  it('sends the scope with the question', () => {
    expect(chatBody('hi', null, 'ask', 'vault')).toEqual({
      text: 'hi', conversation_id: null, run: false, answer: false, scope: 'vault',
    })
    expect(chatBody('go', 'c1', 'run', 'brain').run).toBe(true)
    expect(chatBody('go', 'c1', 'run', 'brain')).not.toHaveProperty('skill')
    expect(chatBody('co na obiad', 'c1', 'run', 'brain', 'kitchen-meals')).toMatchObject({
      run: true, skill: 'kitchen-meals',
    })
  })
})

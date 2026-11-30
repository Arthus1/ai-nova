import { describe, expect, it } from 'vitest'
import { ago, firstProblem, grouped, headline, summary, type Connection } from './connections'

const c = (id: string, group: string, state: Connection['state']): Connection => ({
  id, group, name: id, state, detail: '', ms: 1, checked_at: 0,
})

describe('grouped', () => {
  it('keeps the fixed group order and drops empty groups', () => {
    const list = [c('mcp', 'Agent tools', 'ok'), c('ollama', 'Brains', 'ok'), c('x', 'Weird', 'ok'), c('runner', 'Services', 'ok')]
    expect(grouped(list).map(([g, l]) => [g, l.map((x) => x.id)])).toEqual([
      ['Brains', ['ollama']], ['Services', ['runner']], ['Agent tools', ['mcp']], ['Other', ['x']],
    ])
  })
})

describe('summary', () => {
  it('says all answer when nothing is wrong, counting off apart', () => {
    expect(summary([c('a', 'Brains', 'ok'), c('b', 'Brains', 'ok')])).toBe('All 2 answer')
    expect(summary([c('a', 'Brains', 'ok'), c('b', 'Brains', 'off')])).toBe('All 1 answer, 1 off')
  })
  it('puts problems first', () => {
    expect(summary([c('a', 'Brains', 'down'), c('b', 'Brains', 'warn'), c('c', 'Brains', 'ok')]))
      .toBe('1 down · 1 needs a look · 1 OK')
    expect(summary([c('a', 'Brains', 'warn'), c('b', 'Brains', 'warn')])).toBe('2 need a look · 0 OK')
  })
})

describe('ago', () => {
  it('reads like a person', () => {
    expect(ago(100, 102)).toBe('just now')
    expect(ago(100, 140)).toBe('40 s ago')
    expect(ago(100, 280)).toBe('3 min ago')
  })
})

describe('headline', () => {
  it('says plainly what is wrong', () => {
    expect(headline([])).toBe('Checking what NOVA depends on…')
    expect(headline([c('a', 'Brains', 'ok'), c('b', 'Brains', 'off')])).toBe('Everything answers.')
    expect(headline([c('Tuya cloud', 'Integrations', 'down'), c('b', 'Brains', 'ok')])).toBe('Tuya cloud is down.')
    expect(headline([c('Jev', 'Integrations', 'warn')])).toBe('Jev needs a look.')
    expect(headline([c('a', 'Brains', 'down'), c('b', 'Brains', 'warn'), c('d', 'Brains', 'down')])).toBe('3 things need you.')
  })
})

describe('firstProblem', () => {
  it('picks down before needs-a-look, and nothing when all is well', () => {
    expect(firstProblem([c('w', 'Brains', 'warn'), c('d', 'Brains', 'down')])?.id).toBe('d')
    expect(firstProblem([c('w', 'Brains', 'warn'), c('o', 'Brains', 'ok')])?.id).toBe('w')
    expect(firstProblem([c('o', 'Brains', 'ok'), c('f', 'Brains', 'off')])).toBeNull()
  })
})

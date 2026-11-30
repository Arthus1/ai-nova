import { describe, expect, it } from 'vitest'
import { runPrompt, shown, type BacklogItem } from './backlog'

const item = (over: Partial<BacklogItem>): BacklogItem => ({
  index: 1, text: 'task', notes: null, done: false, jira: null, category: 'Other', ...over,
})

describe('shown', () => {
  const items = [item({ index: 1, text: 'a' }), item({ index: 2, text: 'b', done: true }),
    item({ index: 3, text: 'c', category: 'Home' })]
  it('hides done items unless asked, and filters by category', () => {
    expect(shown(items, null, false).map((i) => i.text)).toEqual(['a', 'c'])
    expect(shown(items, null, true).map((i) => i.text)).toEqual(['a', 'b', 'c'])
    expect(shown(items, 'Home', true).map((i) => i.text)).toEqual(['c'])
  })
})

describe('runPrompt', () => {
  it('carries the notes and the Jira key into the run', () => {
    expect(runPrompt(item({ text: 'Fix it' }))).toBe('Fix it')
    expect(runPrompt(item({ text: 'Fix it', notes: 'line one\nline two', jira: 'CDEV-1' })))
      .toBe('Fix it\n\nNotes:\nline one\nline two\n\nRelated Jira: CDEV-1')
  })
})

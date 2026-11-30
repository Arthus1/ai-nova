import { describe, expect, it } from 'vitest'
import { decideFocus } from './focus'

describe('decideFocus', () => {
  it('holds still for small talk', () => {
    expect(decideFocus('smalltalk', [])).toEqual({ mode: 'none' })
    expect(decideFocus('smalltalk', ['note:a'])).toEqual({ mode: 'none' })
  })

  it('holds still for a remembered fact (the birth of the node is its own moment)', () => {
    expect(decideFocus('remember', ['fact:a'])).toEqual({ mode: 'none' })
  })

  it('holds still when a question found nothing', () => {
    expect(decideFocus('chat', [])).toEqual({ mode: 'none' })
  })

  it('flies to a single source', () => {
    expect(decideFocus('chat', ['note:a'])).toEqual({ mode: 'fly', target: 'note:a', lit: ['note:a'] })
  })

  it('flies to the best of up to three sources and lights them all', () => {
    expect(decideFocus('chat', ['note:a', 'fact:b', 'fact:c'])).toEqual({
      mode: 'fly',
      target: 'note:a',
      lit: ['note:a', 'fact:b', 'fact:c'],
    })
  })

  it('lights a cluster instead of flying when four or more notes answered', () => {
    const ids = ['note:a', 'fact:b', 'fact:c', 'fact:d']
    expect(decideFocus('chat', ids)).toEqual({ mode: 'cluster', lit: ids })
  })
})

// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { WorkspaceTree } from './WorkspaceTree'
import type { Workspace } from '../lib/runs'

const session = (name: string) => ({
  session: name, title: `Chat ${name}`, skill: null, source: null, ids: [`${name}-1`],
  latest: { id: `${name}-1`, status: 'finished' },
})
const space = (kind: string, names: string[]) =>
  ({ key: kind, name: kind, kind, path: '/x', shown: '', more: 0, project_id: null, sessions: names.map(session) }) as unknown as Workspace

describe('WorkspaceTree pin and hide', () => {
  let host: HTMLDivElement
  let root: Root
  const marks = () => ({ pinned: [] as string[], hidden: [] as string[], onPin: vi.fn(), onUnpin: vi.fn(), onHide: vi.fn(), onShow: vi.fn() })
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    localStorage.clear()
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove() })

  const render = (spaces: Workspace[], extra: object = {}) =>
    act(() => {
      root.render(createElement(WorkspaceTree, {
        workspaces: spaces, openId: null, picking: false, picked: new Set<string>(), onTogglePick: vi.fn(), onOpen: vi.fn(),
        onNew: vi.fn(), onAdd: vi.fn(), onRemove: vi.fn(), ...extra,
      }))
    })
  const labels = () => [...host.querySelectorAll('.ws-actions button')].map((b) => b.getAttribute('aria-label'))
  const titles = () => [...host.querySelectorAll('.ws-sessions .runs-title')].map((e) => e.textContent)

  it('has no pin or hide buttons with the switch off, in Automated, or while picking', () => {
    render([space('folder', ['a'])])
    expect(host.querySelector('.ws-actions')).toBeNull()
    render([space('automated', ['a'])], { marks: marks() })
    expect(host.querySelector('.ws-actions')).toBeNull()
    render([space('folder', ['a'])], { marks: marks(), picking: true })
    expect(host.querySelector('.ws-actions')).toBeNull()
  })

  it('gives each row real sibling buttons, not nested ones', () => {
    const m = marks()
    render([space('folder', ['a'])], { marks: m })
    expect(labels()).toEqual(['Pin Chat a', 'Hide Chat a'])
    expect(host.querySelector('button button')).toBeNull()
    const pin = host.querySelector<HTMLButtonElement>('[aria-label="Pin Chat a"]')!
    expect(pin.title).toBe('Pin Chat a')
    act(() => pin.click())
    expect(m.onPin).toHaveBeenCalledWith('a')
    act(() => host.querySelector<HTMLButtonElement>('[aria-label="Hide Chat a"]')!.click())
    expect(m.onHide).toHaveBeenCalledWith('a')
  })

  it('puts pinned first with a Pinned mark and offers Unpin', () => {
    const m = { ...marks(), pinned: ['c', 'b'] }
    render([space('folder', ['a', 'b', 'c'])], { marks: m })
    expect(titles()).toEqual(['Chat c', 'Chat b', 'Chat a'])
    expect(host.querySelectorAll('[aria-label="Pinned"]')).toHaveLength(2)
    expect(labels()).toContain('Unpin Chat c')
    expect(labels()).toContain('Pin Chat a')
  })

  it('folds hidden conversations into Hidden (n), unfolds on click, and offers Show again', () => {
    const m = { ...marks(), hidden: ['b'] }
    const unread = new Set<string>(['b'])
    const onOpen = vi.fn()
    render([space('folder', ['a', 'b'])], { marks: m, unread, onOpen })
    expect(titles()).toEqual(['Chat a'])
    expect(host.querySelector('.ws-count')!.textContent).toBe('2')
    const fold = [...host.querySelectorAll('button')].find((b) => b.textContent === 'Hidden (1)')!
    expect(fold.getAttribute('aria-expanded')).toBe('false')
    act(() => fold.click())
    expect(titles()).toEqual(['Chat a', 'Chat b'])
    expect(host.querySelector('[aria-label="Show Chat b again"]')).not.toBeNull()
    expect(labels()).not.toContain('Pin Chat b')
    expect(host.querySelector('[aria-label="Unread"]')).toBeNull() // hidden: no dot
    act(() => host.querySelectorAll<HTMLButtonElement>('.ws-sessions li > button')[1].click())
    expect(onOpen).toHaveBeenCalledWith('b-1')
    act(() => host.querySelector<HTMLButtonElement>('[aria-label="Show Chat b again"]')!.click())
    expect(m.onShow).toHaveBeenCalledWith('b')
  })

  it('still shows an unread dot on a visible row', () => {
    render([space('folder', ['a'])], { marks: marks(), unread: new Set(['a']) })
    expect(host.querySelector('[aria-label="Unread"]')).not.toBeNull()
  })

  it('uses icon-only buttons that keep their names', () => {
    render([space('folder', ['a'])], { marks: marks() })
    for (const b of host.querySelectorAll('.ws-actions button')) {
      expect(b.textContent).toBe('')
      expect(b.querySelector('svg[aria-hidden="true"]')).not.toBeNull()
      expect(b.getAttribute('title')).toBe(b.getAttribute('aria-label'))
    }
  })

  it('shows no unread dot on a hidden conversation while picking either', () => {
    const m = { ...marks(), hidden: ['b'] }
    render([space('folder', ['a', 'b'])], { marks: m, picking: true, unread: new Set<string>(['b']) })
    expect(host.querySelector('[aria-label="Unread"]')).toBeNull()
    render([space('folder', ['a', 'b'])], { marks: m, picking: true, unread: new Set<string>(['a']) })
    expect(host.querySelectorAll('[aria-label="Unread"]')).toHaveLength(1)
  })
})

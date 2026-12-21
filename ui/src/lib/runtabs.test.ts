import { describe, expect, it } from 'vitest'
import { addMark, arrangeSessions, closeTab, forgetMarks, hideSession, isOpenTab, loadHidden, loadPinned, loadSeen, loadTabs, MAX_MARKS, MAX_TABS, nextSeen, saveHidden, savePinned, saveSeen, saveTabs, syncTabs, removeMark, unreadSessions, type Convo, type Tab } from './runtabs'

const convo = (session: string, status = 'finished', extra: Partial<Convo> = {}): Convo => ({
  session,
  title: `Title ${session}`,
  ids: [`${session}-1`, `${session}-2`],
  latest: { id: `${session}-2`, status } as Convo['latest'],
  ...extra,
})
const tab = (session: string, latest = `${session}-2`): Tab => ({ session, title: `Title ${session}`, latest })
const none = new Set<string>()

const store = (initial: Record<string, string> = {}) => {
  const data = new Map(Object.entries(initial))
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), data }
}

describe('syncTabs', () => {
  it('adds the open conversation once, in the order opened', () => {
    const convos = [convo('a'), convo('b')]
    const one = syncTabs([], convos, 'a-1', none, none)
    expect(one).toEqual([tab('a')])
    const two = syncTabs(one, convos, 'b-2', none, none)
    expect(two.map((t) => t.session)).toEqual(['a', 'b'])
    expect(syncTabs(two, convos, 'a-2', none, none)).toBe(two)
  })

  it('refreshes title and latest from the workspaces, and keeps a conversation they do not hold', () => {
    const old = [{ session: 'a', title: 'old', latest: 'a-1' }, tab('z', 'z-9')]
    const next = syncTabs(old, [convo('a')], null, none, none)
    expect(next).toEqual([tab('a'), tab('z', 'z-9')])
  })

  it('drops a tab whose run was deleted', () => {
    const next = syncTabs([tab('a'), tab('b')], [], null, new Set(['a-2']), none)
    expect(next).toEqual([tab('b')])
  })

  it('does not bring back a tab the owner closed', () => {
    expect(syncTabs([], [convo('a')], 'a-2', none, new Set(['a']))).toEqual([])
  })

  it('keeps at most 12, dropping the oldest and never the open one', () => {
    const many = Array.from({ length: MAX_TABS }, (_, i) => convo(`c${i}`))
    const full = many.map((c) => tab(c.session))
    const next = syncTabs(full, [...many, convo('new')], 'new-1', none, none)
    expect(next).toHaveLength(MAX_TABS)
    expect(next[0].session).toBe('c1')
    expect(next.at(-1)?.session).toBe('new')
  })

  it('opens a search result that the workspaces do not hold', () => {
    const found = convo('f', 'finished', { ids: ['f-2'] })
    expect(syncTabs([], [found], 'f-2', none, none)).toEqual([tab('f')])
  })
})

describe('closeTab and isOpenTab', () => {
  const tabs = [tab('a'), tab('b'), tab('c')]
  it('opens the next tab, else the previous, when the open one closes', () => {
    expect(closeTab(tabs, 'b', true)).toEqual({ tabs: [tabs[0], tabs[2]], open: 'c-2' })
    expect(closeTab(tabs, 'c', true).open).toBe('b-2')
    expect(closeTab([tab('a')], 'a', true)).toEqual({ tabs: [], open: null })
  })
  it('opens nothing when another tab closes', () => {
    expect(closeTab(tabs, 'a', false)).toEqual({ tabs: [tabs[1], tabs[2]], open: null })
  })
  it('is open when the open run is in its conversation or is its stored run', () => {
    expect(isOpenTab(tab('a'), 'a-1', [convo('a')])).toBe(true)
    expect(isOpenTab(tab('a'), 'a-2', [])).toBe(true)
    expect(isOpenTab(tab('a'), 'b-1', [convo('a')])).toBe(false)
    expect(isOpenTab(tab('a'), null, [convo('a')])).toBe(false)
  })
})

describe('unread', () => {
  const convos = [convo('a'), convo('b'), convo('c', 'running')]
  it('marks everything seen on first use, so nothing is unread', () => {
    const seen = nextSeen(null, convos, [], null)
    expect(seen).toEqual({ a: 'a-2:finished', b: 'b-2:finished', c: 'c-2:running' })
    expect(unreadSessions(seen, convos, null)).toEqual(new Set())
  })

  it('marks a conversation that finished since, unless it is open or automated', () => {
    const seen = nextSeen(null, convos, [], null)
    const later = [convo('a'), convo('b', 'error'), convo('c', 'finished'), convo('d')]
    expect(unreadSessions(seen, later, null)).toEqual(new Set(['b', 'c', 'd']))
    expect(unreadSessions(seen, later, 'b-1')).toEqual(new Set(['c', 'd']))
    expect(unreadSessions(seen, later, null, new Set(['d']))).toEqual(new Set(['b', 'c']))
  })

  it('has nothing unread before the first use is recorded', () => {
    expect(unreadSessions(null, convos, null)).toEqual(new Set())
  })

  it('sees the open conversation, so a run that finishes while watched is not unread later', () => {
    const seen = nextSeen({ a: 'a-2:running' }, [convo('a')], [], 'a-1')
    expect(seen).toEqual({ a: 'a-2:finished' })
    expect(unreadSessions(seen, [convo('a')], null)).toEqual(new Set())
  })

  it('prunes sessions that are neither loaded nor in a tab, and returns the same map when unchanged', () => {
    const before = { a: 'a-2:finished', gone: 'g-1:finished', kept: 'k-1:finished' }
    const seen = nextSeen(before, [convo('a')], [tab('kept')], null)
    expect(seen).toEqual({ a: 'a-2:finished', kept: 'k-1:finished' })
    expect(nextSeen(seen, [convo('a')], [tab('kept')], null)).toBe(seen)
  })
})

describe('storage', () => {
  it('round-trips tabs and seen, and tolerates broken JSON', () => {
    const s = store()
    saveTabs([tab('a')], s)
    saveSeen({ a: 'x' }, s)
    expect(loadTabs(s)).toEqual([tab('a')])
    expect(loadSeen(s)).toEqual({ a: 'x' })
    const bad = store({ 'nova.runTabs.open': '{oops', 'nova.runTabs.seen': '[1]' })
    expect(loadTabs(bad)).toEqual([])
    expect(loadSeen(bad)).toBeNull()
    expect(loadSeen(store())).toBeNull()
  })
  it('keeps only well-formed tabs, at most 12', () => {
    const raw = JSON.stringify([...Array.from({ length: 15 }, (_, i) => tab(`t${i}`)), { session: 1 }, null])
    expect(loadTabs(store({ 'nova.runTabs.open': raw }))).toHaveLength(MAX_TABS)
  })
  it('does not throw on a storage that throws', () => {
    const broken = { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') } }
    expect(loadTabs(broken)).toEqual([])
    expect(() => saveTabs([], broken)).not.toThrow()
    expect(() => saveSeen({}, broken)).not.toThrow()
  })
})

describe('pinned and hidden', () => {
  const rows = ['a', 'b', 'c', 'd'].map((session) => ({ session }))
  const order = (list: { session: string }[]) => list.map((s) => s.session)

  it('pins in the order pinned and unpins', () => {
    const pinned = addMark(addMark([], 'c'), 'a')
    expect(pinned).toEqual(['c', 'a'])
    expect(addMark(pinned, 'c')).toBe(pinned)
    expect(removeMark(pinned, 'c')).toEqual(['a'])
    expect(removeMark(pinned, 'zzz')).toBe(pinned)
  })
  it('hiding unpins, showing again removes the entry', () => {
    const { pinned, hidden } = hideSession(['a', 'b'], [], 'a')
    expect(pinned).toEqual(['b'])
    expect(hidden).toEqual(['a'])
    expect(removeMark(hidden, 'a')).toEqual([])
  })
  it('puts pinned first in pin order, keeps the rest, and sets hidden apart', () => {
    const arranged = arrangeSessions(rows, ['d', 'b', 'gone'], ['c'])
    expect(order(arranged.pinned)).toEqual(['d', 'b'])
    expect(order(arranged.rest)).toEqual(['a'])
    expect(order(arranged.hidden)).toEqual(['c'])
    // hidden wins when storage holds both
    expect(order(arrangeSessions(rows, ['c'], ['c']).pinned)).toEqual([])
  })
  it('caps each list at 200, dropping the oldest', () => {
    let list: string[] = []
    for (let i = 0; i < MAX_MARKS + 5; i++) list = addMark(list, `s${i}`)
    expect(list).toHaveLength(MAX_MARKS)
    expect(list[0]).toBe('s5')
    const big = JSON.stringify(Array.from({ length: 250 }, (_, i) => `s${i}`))
    expect(loadPinned(store({ 'nova.runTabs.pinned': big }))).toHaveLength(MAX_MARKS)
  })
  it('forgets deleted conversations', () => {
    const list = ['a', 'b']
    expect(forgetMarks(list, new Set(['b']))).toEqual(['a'])
    expect(forgetMarks(list, new Set(['x']))).toBe(list)
  })
  it('round-trips and ignores bad or foreign storage', () => {
    const s = store()
    savePinned(['a', 'b'], s)
    saveHidden(['c'], s)
    expect(loadPinned(s)).toEqual(['a', 'b'])
    expect(loadHidden(s)).toEqual(['c'])
    expect(loadPinned(store())).toEqual([])
    expect(loadPinned(store({ 'nova.runTabs.pinned': '{oops' }))).toEqual([])
    expect(loadHidden(store({ 'nova.runTabs.hidden': '{"a":1}' }))).toEqual([])
    expect(loadHidden(store({ 'nova.runTabs.hidden': JSON.stringify(['a', 1, null, 'a', {}]) }))).toEqual(['a'])
    const broken = { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') } }
    expect(loadPinned(broken)).toEqual([])
    expect(() => saveHidden([], broken)).not.toThrow()
  })
})

// Conversation tabs and unread marks on the Runs page: which conversations are open as tabs, and which
// finished since the owner last looked. Pure functions; RunsRoom keeps the state and the storage.

import { isFinal, type Run } from './runs'

/** A conversation as the tabs need it: a workspace session, or a search result with its latest run as its only id. */
export type Convo = { session: string; title: string; ids: string[]; latest: Pick<Run, 'id' | 'status'> }
/** An open tab; `latest` is the run id to open. */
export type Tab = { session: string; title: string; latest: string }

export const MAX_TABS = 12

type Storage = { getItem(key: string): string | null; setItem(key: string, value: string): void }
const defaultStorage = (): Storage | undefined => (typeof localStorage === 'undefined' ? undefined : localStorage)

const TABS_KEY = 'nova.runTabs.open'
const SEEN_KEY = 'nova.runTabs.seen'

function read(key: string, storage: Storage | undefined): unknown {
  try {
    const raw = storage?.getItem(key)
    return raw == null ? null : JSON.parse(raw)
  } catch {
    return null // broken storage or JSON: as if nothing was saved
  }
}

function write(key: string, value: unknown, storage: Storage | undefined): void {
  try {
    storage?.setItem(key, JSON.stringify(value))
  } catch {
    // blocked storage: the choice lasts until reload
  }
}

export function loadTabs(storage: Storage | undefined = defaultStorage()): Tab[] {
  const saved = read(TABS_KEY, storage)
  if (!Array.isArray(saved)) return []
  return saved
    .filter((t) => t && typeof t.session === 'string' && typeof t.title === 'string' && typeof t.latest === 'string')
    .slice(-MAX_TABS)
    .map((t) => ({ session: t.session, title: t.title, latest: t.latest }))
}

export const saveTabs = (tabs: Tab[], storage: Storage | undefined = defaultStorage()) => write(TABS_KEY, tabs, storage)

/** Whether a tab is the open one: the open run is in its conversation, or is the run it would open. */
export const isOpenTab = (tab: Tab, openId: string | null, convos: Convo[]) =>
  !!openId && (tab.latest === openId || !!convos.find((c) => c.session === tab.session)?.ids.includes(openId))

/**
 * The tabs after the conversations loaded or the owner opened one: titles and latest runs refreshed, deleted
 * conversations dropped, and the open conversation added (unless the owner closed it). Returns `tabs` itself
 * when nothing changed.
 */
export function syncTabs(tabs: Tab[], convos: Convo[], openId: string | null, gone: Set<string>, closed: Set<string>): Tab[] {
  let next = tabs
    .filter((t) => !gone.has(t.latest))
    .map((t) => {
      const c = convos.find((x) => x.session === t.session)
      return c ? { session: t.session, title: c.title, latest: c.latest.id } : t
    })
  const open = openId ? convos.find((c) => c.ids.includes(openId)) : undefined
  if (open && !closed.has(open.session) && !next.some((t) => t.session === open.session)) {
    next = [...next, { session: open.session, title: open.title, latest: open.latest.id }]
    // too many: the oldest goes, but never the one just opened
    if (next.length > MAX_TABS) next = next.slice(1)
  }
  return JSON.stringify(next) === JSON.stringify(tabs) ? tabs : next
}

/** Closing a tab: the tabs left, and the run to open when it was the open one (the next tab, else the previous). */
export function closeTab(tabs: Tab[], session: string, wasOpen: boolean): { tabs: Tab[]; open: string | null } {
  const at = tabs.findIndex((t) => t.session === session)
  const left = tabs.filter((t) => t.session !== session)
  const neighbour = tabs[at + 1] ?? tabs[at - 1]
  return { tabs: left, open: wasOpen && neighbour ? neighbour.latest : null }
}

/** session -> "run id:status" of the latest run the owner has seen */
export type Seen = Record<string, string>

export const seenMark = (c: Pick<Convo, 'latest'>) => `${c.latest.id}:${c.latest.status}`

/** The saved map, or null before it was ever saved (the first use). */
export function loadSeen(storage: Storage | undefined = defaultStorage()): Seen | null {
  const saved = read(SEEN_KEY, storage)
  return saved && typeof saved === 'object' && !Array.isArray(saved) ? (saved as Seen) : null
}

export const saveSeen = (seen: Seen, storage: Storage | undefined = defaultStorage()) => write(SEEN_KEY, seen, storage)

/**
 * What has been seen after the workspaces loaded or the owner opened something: everything on first use,
 * and the open conversation always. Entries for conversations that are neither loaded nor in a tab are
 * pruned. Returns `seen` itself when nothing changed.
 */
export function nextSeen(seen: Seen | null, convos: Convo[], tabs: Tab[], openId: string | null): Seen {
  const next: Seen = {}
  for (const c of convos) {
    const open = !!openId && c.ids.includes(openId)
    if (seen === null || open) next[c.session] = seenMark(c)
    else if (seen[c.session] !== undefined) next[c.session] = seen[c.session]
  }
  for (const t of tabs) if (!(t.session in next) && seen?.[t.session] !== undefined) next[t.session] = seen[t.session]
  return seen && JSON.stringify(next) === JSON.stringify(seen) ? seen : next
}

/** The conversations to mark: finished, not open, and not seen in that state. `skip` holds sessions that never show marks. */
export function unreadSessions(seen: Seen | null, convos: Convo[], openId: string | null, skip: Set<string> = new Set()): Set<string> {
  const out = new Set<string>()
  if (seen === null) return out
  for (const c of convos) {
    if (skip.has(c.session) || !isFinal(c.latest) || (openId && c.ids.includes(openId))) continue
    if (seen[c.session] !== seenMark(c)) out.add(c.session)
  }
  return out
}

// Pinned and hidden conversations in the workspace tree (part of the same switch). Both are lists of session
// ids kept in this browser; pinned ones are in the order they were pinned.

const PINNED_KEY = 'nova.runTabs.pinned'
const HIDDEN_KEY = 'nova.runTabs.hidden'
/** A workspace loads only its newest conversations, so entries outlive what is on screen: the oldest go past this. */
export const MAX_MARKS = 200

const loadList = (key: string, storage: Storage | undefined): string[] => {
  const saved = read(key, storage)
  if (!Array.isArray(saved)) return []
  return [...new Set(saved.filter((s): s is string => typeof s === 'string'))].slice(-MAX_MARKS)
}

export const loadPinned = (storage: Storage | undefined = defaultStorage()) => loadList(PINNED_KEY, storage)
export const loadHidden = (storage: Storage | undefined = defaultStorage()) => loadList(HIDDEN_KEY, storage)
export const savePinned = (list: string[], storage: Storage | undefined = defaultStorage()) => write(PINNED_KEY, list, storage)
export const saveHidden = (list: string[], storage: Storage | undefined = defaultStorage()) => write(HIDDEN_KEY, list, storage)

/** Adds `session` last (the newest pin comes last); the oldest entries go past the cap. A list already holding it is returned as is. */
export const addMark = (list: string[], session: string): string[] =>
  list.includes(session) ? list : [...list, session].slice(-MAX_MARKS)

export const removeMark = (list: string[], session: string): string[] =>
  list.includes(session) ? list.filter((s) => s !== session) : list

/** Hiding a pinned conversation unpins it. */
export const hideSession = (pinned: string[], hidden: string[], session: string) => ({
  pinned: removeMark(pinned, session),
  hidden: addMark(hidden, session),
})

/** Entries for conversations that were deleted (`sessions`). Returns `list` itself when nothing goes. */
export const forgetMarks = (list: string[], sessions: Set<string>): string[] =>
  list.some((s) => sessions.has(s)) ? list.filter((s) => !sessions.has(s)) : list

/** A workspace's conversations: pinned first in pin order, the rest as they came, and the hidden ones apart (hidden wins over pinned). */
export function arrangeSessions<T extends { session: string }>(sessions: T[], pinned: string[], hidden: string[]) {
  const hide = new Set(hidden)
  const shown = sessions.filter((s) => !hide.has(s.session))
  const rank = (s: T) => pinned.indexOf(s.session)
  const pins = shown.filter((s) => rank(s) >= 0).sort((a, b) => rank(a) - rank(b))
  return { pinned: pins, rest: shown.filter((s) => rank(s) < 0), hidden: sessions.filter((s) => hide.has(s.session)) }
}

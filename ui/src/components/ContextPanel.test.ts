// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ context: vi.fn(), transcript: vi.fn(), transcriptItem: vi.fn() }))
const noCompact = async () => {}
vi.mock('../lib/runs', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/runs')>()
  return { ...real, runsApi: { ...real.runsApi, ...api } }
})

import { ContextPanel } from './ContextPanel'

const context = (backend: string) => ({
  backend, model: 'm', used: 100, limit: 1000, limit_earlier: false, used_stale: false, fresh_next: false, went_back: false, compactions: 0,
  tokens: { input: 1, output: 1, cache_read: 0 }, cost_usd: null, messages: 1, turns: 1, steps: 1,
  parts: [{ label: 'Your messages', tokens: 10, count: 1 }],
})
const item = (over: object) => ({ n: 0, role: 'user', kind: 'text', tool: null, text: 'hello', chars: 5, cut: false, ...over })

describe('ContextPanel messages', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    HTMLDialogElement.prototype.showModal = vi.fn()
    HTMLDialogElement.prototype.close = vi.fn()
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove(); vi.clearAllMocks() })

  const render = async (backend: string, over: object = {}) => {
    api.context.mockResolvedValue({ ...context(backend), ...over })
    await act(async () => {
      root.render(createElement(ContextPanel, { runId: 'r-1', live: false, narrow: false, onCompact: noCompact }))
    })
  }
  const button = (name: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === name)
  const open = async () => {
    await act(async () => { button('Show the messages')!.click() })
  }

  it('shows the button only for a Claude conversation', async () => {
    await render('opencode')
    expect(button('Show the messages')).toBeUndefined()
    act(() => root.unmount())
    root = createRoot(host)
    await render('claude')
    const shown = button('Show the messages')!
    expect(shown.compareDocumentPosition(host.querySelector('.context-parts')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(host.querySelector('.context-window')!.nextElementSibling).toBe(shown.parentElement)
    expect(api.transcript).not.toHaveBeenCalled()
  })

  it('says why the size is unknown when the conversation just went back, not that the agent reports none', async () => {
    await render('claude', { used: null, went_back: true })
    expect(host.querySelector('.context-window')!.textContent).toBe('The conversation went back to an earlier message; its size is known once the agent answers.')
    act(() => root.unmount())
    root = createRoot(host)
    await render('claude', { used: null })
    expect(host.querySelector('.context-window')!.textContent).toContain('This agent does not report how full its context is.')
  })

  it('offers no compacting when the next message starts a fresh session', async () => {
    await render('claude', { fresh_next: true })
    expect(button('Compact now')).toBeUndefined()
    expect(button('Show the messages')).toBeDefined()
    expect(host.querySelector('.context-window')!.textContent).toContain(
      'Size of the last agent session. Its change is closed, so the next message starts a fresh session with the conversation handed over as text; there is nothing to compact.',
    )
  })

  it('does not call a closed change\'s window high, nor show the stale note', async () => {
    await render('claude', { fresh_next: true, used: 850, limit: 1000, used_stale: true })
    expect(host.querySelector('.context-bar')!.hasAttribute('data-high')).toBe(false)
    expect(host.textContent).not.toContain('Measured before the last compaction')
    act(() => root.unmount())
    root = createRoot(host)
    await render('claude', { used: 850, limit: 1000 })
    expect(host.querySelector('.context-bar')!.hasAttribute('data-high')).toBe(true)
  })

  it('reads the context again when the change state changes', async () => {
    await render('claude')
    const calls = api.context.mock.calls.length
    await act(async () => {
      root.render(createElement(ContextPanel, { runId: 'r-1', live: false, narrow: false, changeState: 'merged', onCompact: noCompact }))
    })
    expect(api.context.mock.calls.length).toBe(calls + 1)
  })

  it('says how many of the tokens in were read from cache', async () => {
    await render('claude', { tokens: { input: 33600000, output: 1, cache_read: 23900000 } })
    expect(host.textContent).toContain('33.6M, of which 23.9M read from cache')
  })

  it('loads and lists the messages when opened', async () => {
    api.transcript.mockResolvedValue({
      available: true, compactions: 1, chars: 4000, earlier: 0,
      items: [item({}), item({ n: 1, role: 'assistant', kind: 'tool_use', tool: 'Read', text: '{"a":1}', chars: 7 }),
        item({ n: 2, kind: 'tool_result', tool: 'Read', text: 'out', chars: 3 })],
    })
    await render('claude')
    await open()
    expect(HTMLDialogElement.prototype.showModal).toHaveBeenCalled()
    const text = host.querySelector('dialog')!.textContent!
    expect(text).toContain('3 messages · about 1k tokens')
    expect(text).toContain("after the agent's last compaction")
    expect(text).toContain('Agent → Read')
    expect(text).toContain('Read → result')
    expect(text).toContain('You')
  })

  it('says why there is nothing to show', async () => {
    api.transcript.mockResolvedValue({ available: false, reason: 'The session file is no longer on this machine.' })
    await render('claude')
    await open()
    expect(host.querySelector('dialog')!.textContent).toContain('The session file is no longer on this machine.')
  })

  it('replaces a cut message with the whole text', async () => {
    api.transcript.mockResolvedValue({ available: true, compactions: 0, chars: 9000, earlier: 0, items: [item({ text: 'start', chars: 9000, cut: true })] })
    api.transcriptItem.mockResolvedValue({ n: 0, text: 'start and the rest', chars: 9000, cut: false })
    await render('claude')
    await open()
    await act(async () => { button('Show all')!.click() })
    expect(api.transcriptItem).toHaveBeenCalledWith('r-1', 0, 0)
    expect(host.querySelector('pre')!.textContent).toBe('start and the rest')
    expect(button('Show all')).toBeUndefined()
  })

  const cutList = (text: string, extra: object = {}) => ({
    available: true, compactions: 0, chars: 9000, earlier: 0, items: [item({ text, chars: 9000, cut: true })], ...extra,
  })

  it('starts each row fresh after Refresh', async () => {
    api.transcript.mockResolvedValue(cutList('start'))
    api.transcriptItem.mockResolvedValue({ n: 0, text: 'start and the rest', chars: 9000, cut: false })
    await render('claude')
    await open()
    await act(async () => { button('Show all')!.click() })
    expect(host.querySelector('pre')!.textContent).toBe('start and the rest')
    api.transcript.mockResolvedValue(cutList('start'))
    await act(async () => { button('Refresh')!.click() })
    expect(host.querySelector('pre')!.textContent).toBe('start')
    expect(button('Show all')).toBeDefined()
  })

  it('drops an answer that arrives after the conversation changed', async () => {
    let late!: (v: unknown) => void
    api.transcript.mockReturnValueOnce(new Promise((r) => { late = r }))
    await render('claude')
    await open()
    expect(host.textContent).toContain('Loading…')
    await act(async () => {
      root.render(createElement(ContextPanel, { runId: 'r-2', live: false, narrow: false, onCompact: noCompact }))
    })
    await act(async () => { late(cutList('stale')) })
    expect(host.querySelector('dialog')).toBeNull()
    expect(host.textContent).not.toContain('stale')
  })

  it('tells the owner when the context changed under "Show all"', async () => {
    api.transcript.mockResolvedValue(cutList('start'))
    api.transcriptItem.mockRejectedValue(new Error('the context changed'))
    await render('claude')
    await open()
    await act(async () => { button('Show all')!.click() })
    expect(host.querySelector('dialog')!.textContent).toContain('The context changed. Refresh to see it.')
  })

  it('says when the oldest messages are not listed', async () => {
    api.transcript.mockResolvedValue(cutList('start', { earlier: 7 }))
    await render('claude')
    await open()
    expect(host.querySelector('dialog')!.textContent).toContain('8 messages')
    expect(host.querySelector('dialog')!.textContent).toContain('· the 7 oldest are not listed')
  })

  it('lists the largest first on request', async () => {
    api.transcript.mockResolvedValue({
      available: true, compactions: 0, chars: 410, earlier: 0,
      items: [item({ n: 0, text: 'small', chars: 10 }), item({ n: 1, text: 'big', chars: 400 })],
    })
    await render('claude')
    await open()
    const order = () => [...host.querySelectorAll('.context-first')].map((e) => e.textContent)
    expect(order()).toEqual(['small', 'big'])
    const toggle = button('Largest first')!
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    await act(async () => { toggle.click() })
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    expect(order()).toEqual(['big', 'small'])
  })
})

describe('ContextPanel folded (narrow)', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    HTMLDialogElement.prototype.showModal = vi.fn()
    HTMLDialogElement.prototype.close = vi.fn()
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove(); vi.clearAllMocks() })

  const render = async (data: object | null, narrow = true) => {
    if (data) api.context.mockResolvedValue(data)
    else api.context.mockReturnValue(new Promise(() => {}))
    await act(async () => {
      root.render(createElement(ContextPanel, { runId: 'r-1', live: false, narrow, onCompact: noCompact }))
    })
  }
  const summary = () => host.querySelector('summary')!
  const details = () => host.querySelector<HTMLDetailsElement>('.context-panel > details')!

  it('shows the usage in the summary', async () => {
    await render({ ...context('claude'), used: 52000, limit: 200000 })
    expect(summary().textContent).toBe('Context · 52k of 200k · 26%')
    expect(summary().querySelector('[data-high]')).toBeNull()
  })
  it('marks 80% or more with the alarm hook', async () => {
    await render({ ...context('claude'), used: 160000, limit: 200000 })
    expect(summary().textContent).toBe('Context · 160k of 200k · 80%')
    expect(summary().querySelector('[data-high]')!.textContent).toBe('80%')
  })
  it('does not mark a closed change\'s window in the title', async () => {
    await render({ ...context('claude'), used: 850, limit: 1000, fresh_next: true })
    expect(summary().textContent).toBe('Context · 850 of 1k · 85%')
    expect(summary().querySelector('[data-high]')).toBeNull()
  })
  it('says only the tokens without a limit, and only "Context" without a count or data', async () => {
    await render({ ...context('claude'), used: 52000, limit: null })
    expect(summary().textContent).toBe('Context · 52k tokens')
    act(() => root.unmount())
    root = createRoot(host)
    await render({ ...context('claude'), used: null, limit: null })
    expect(summary().textContent).toBe('Context')
    act(() => root.unmount())
    root = createRoot(host)
    await render(null)
    expect(summary().textContent).toBe('Context')
  })
  it('closes on Escape and on a press outside, not on a press inside', async () => {
    await render(context('claude'))
    const open = () => act(() => { details().open = true })
    open()
    act(() => { host.querySelector('.context-drop')!.dispatchEvent(new Event('pointerdown', { bubbles: true })) })
    expect(details().open).toBe(true)
    act(() => { document.body.dispatchEvent(new Event('pointerdown', { bubbles: true })) })
    expect(details().open).toBe(false)
    open()
    act(() => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })) })
    expect(details().open).toBe(false)
    // a control that already handled Escape keeps the panel open
    open()
    const handled = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    handled.preventDefault()
    act(() => { document.dispatchEvent(handled) })
    expect(details().open).toBe(true)
  })
  it('keeps the messages dialog when the panel goes from narrow to wide', async () => {
    api.transcript.mockResolvedValue({ available: true, compactions: 0, chars: 5, earlier: 0, items: [item({})] })
    await render(context('claude'))
    await act(async () => { [...host.querySelectorAll('button')].find((b) => b.textContent === 'Show the messages')!.click() })
    expect(host.querySelector('dialog')).not.toBeNull()
    await act(async () => { root.render(createElement(ContextPanel, { runId: 'r-1', live: false, narrow: false, onCompact: noCompact })) })
    expect(host.querySelector('dialog')).not.toBeNull()
    expect(host.querySelector('.context-panel > details')).toBeNull()
  })
})

describe('ContextPanel compact', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove(); vi.clearAllMocks() })

  const render = async (backend: string, live: boolean, onCompact = noCompact) => {
    api.context.mockResolvedValue(context(backend))
    await act(async () => { root.render(createElement(ContextPanel, { runId: 'r-1', live, narrow: false, onCompact })) })
  }
  const button = (name: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === name)

  it('offers Compact now only for a Claude conversation, and not while it runs', async () => {
    await render('opencode', false)
    expect(button('Compact now')).toBeUndefined()
    act(() => root.unmount())
    root = createRoot(host)
    await render('claude', true)
    expect(button('Compact now')!.disabled).toBe(true)
    act(() => root.unmount())
    root = createRoot(host)
    await render('claude', false)
    expect(button('Compact now')!.disabled).toBe(false)
  })

  it('asks first, and Cancel sends nothing', async () => {
    const onCompact = vi.fn(async () => {})
    await render('claude', false, onCompact)
    await act(async () => { button('Compact now')!.click() })
    expect(host.textContent).toContain('This cannot be undone.')
    expect(onCompact).not.toHaveBeenCalled()
    await act(async () => { button('Cancel')!.click() })
    expect(host.textContent).not.toContain('This cannot be undone.')
    expect(onCompact).not.toHaveBeenCalled()
  })

  it('compacts after Compact and shows a failure', async () => {
    const onCompact = vi.fn().mockRejectedValueOnce(new Error('Only a Claude conversation can be compacted.')).mockResolvedValue(undefined)
    await render('claude', false, onCompact)
    await act(async () => { button('Compact now')!.click() })
    await act(async () => { button('Compact')!.click() })
    expect(host.textContent).toContain('Could not compact: Only a Claude conversation can be compacted.')
    expect(host.textContent).toContain('This cannot be undone.')
    await act(async () => { button('Compact')!.click() })
    expect(onCompact).toHaveBeenCalledTimes(2)
    expect(host.textContent).not.toContain('This cannot be undone.')
  })
})

describe('ContextPanel compact details', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove(); vi.clearAllMocks() })

  const render = async (onCompact = noCompact, data: object = context('claude'), narrow = false) => {
    api.context.mockResolvedValue(data)
    await act(async () => { root.render(createElement(ContextPanel, { runId: 'r-1', live: false, narrow, onCompact })) })
  }
  const button = (name: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === name)!

  it('says the size is old after a compaction, and only then', async () => {
    await render()
    expect(host.textContent).not.toContain('Measured before the last compaction')
    act(() => root.unmount())
    root = createRoot(host)
    await render(noCompact, { ...context('claude'), used_stale: true })
    expect(host.querySelector('.context-window .context-note')!.textContent).toBe(
      'Measured before the last compaction; the new size shows after the next message.')
  })

  it('moves focus to Cancel, then back to Compact now; Compact is the primary button', async () => {
    await render()
    await act(async () => { button('Compact now').click() })
    expect(document.activeElement).toBe(button('Cancel'))
    expect(button('Compact').className).toBe('composer-send')
    expect(button('Cancel').className).toBe('quiet')
    await act(async () => { button('Cancel').click() })
    expect(document.activeElement).toBe(button('Compact now'))
  })

  it('returns focus to Compact now after a successful confirm', async () => {
    await render(vi.fn(async () => {}))
    await act(async () => { button('Compact now').click() })
    await act(async () => { button('Compact').click() })
    expect(document.activeElement).toBe(button('Compact now'))
  })

  it('cancels on Escape without closing the folded panel', async () => {
    await render(noCompact, context('claude'), true)
    const box = host.querySelector('details')!
    act(() => { box.open = true })
    await act(async () => { button('Compact now').click() })
    await act(async () => { button('Cancel').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })) })
    expect(host.textContent).not.toContain('This cannot be undone.')
    expect(box.open).toBe(true)
  })

  it('closes the folded panel after a successful compact, not the wide one', async () => {
    await render(vi.fn(async () => {}), context('claude'), true)
    const box = host.querySelector('details')!
    act(() => { box.open = true })
    await act(async () => { button('Compact now').click() })
    await act(async () => { button('Compact').click() })
    expect(box.open).toBe(false)
  })

  it('sends one request for a double click', async () => {
    let finish!: () => void
    const onCompact = vi.fn(() => new Promise<void>((r) => { finish = r }))
    await render(onCompact)
    await act(async () => { button('Compact now').click() })
    const go = button('Compact')
    await act(async () => { go.click(); go.click() })
    expect(onCompact).toHaveBeenCalledTimes(1)
    await act(async () => { finish() })
  })
})

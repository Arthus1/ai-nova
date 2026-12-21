// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ thread: vi.fn(), runSkills: vi.fn(), reply: vi.fn(), resume: vi.fn(), upload: vi.fn(), removeUpload: vi.fn() }))
vi.mock('../lib/runs', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/runs')>()
  return { ...real, runsApi: { ...real.runsApi, ...api } }
})
vi.mock('./RunTurn', async () => {
  const { createElement } = await import('react')
  // `mock-set` is the run being fetched on its own: it reports the run without the thread's `reverted`
  return { RunTurn: (p: { run: { id: string; status: string }; faded?: boolean; revertedNote?: boolean; onBack?: () => void; onRun(run: object): void }) =>
    createElement('div', { className: 'turn-mock', 'data-id': p.run.id, 'data-faded': p.faded || undefined, 'data-note': p.revertedNote || undefined },
      p.onBack && createElement('button', { className: 'mock-back', onClick: p.onBack }, 'back'),
      createElement('button', { className: 'mock-set', onClick: () => p.onRun({ ...p.run, reverted: undefined }) }, 'fetched'),
      createElement('button', { className: 'mock-status', onClick: () => p.onRun({ ...p.run, status: p.run.status === 'running' ? 'finished' : 'running' }) }, 'status')) }
})
vi.mock('./ChangesSection', () => ({ ChangesSection: () => null }))

import { RunThread } from './RunThread'
import type { Run } from '../lib/runs'

const run = (over: Partial<Run> = {}) => ({
  id: 'r-1', prompt: 'hi', skill: null, mode: 'agent', backend_choice: 'claude', backend: 'claude', model: 'sonnet',
  model_choice: null, status: 'finished', session_id: 's1', change_id: null, ...over,
}) as Run
const SKILLS = ['graft', 'brain', 'dream', 'backup', 'defuddle', 'graphify'].map((id) => ({ id, name: id, summary: `${id} skill`, source: 'user', status: 'active' }))

describe('RunThread follow-ups', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
    api.runSkills.mockResolvedValue(SKILLS)
    api.reply.mockResolvedValue(run({ id: 'r-2' }))
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove(); vi.clearAllMocks(); vi.unstubAllGlobals() })

  const render = async (last: Run) => {
    api.thread.mockResolvedValue({ session: 's', workspace: 'w', runs: [last] })
    await act(async () => {
      root.render(createElement(RunThread, { runId: last.id, runner: null, ollamaModels: [], workspaces: [], onOpen() {}, onChanged() {} }))
    })
  }
  const type = async (el: HTMLInputElement, value: string) => {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
      el.dispatchEvent(new Event('input', { bubbles: true }))
    })
  }
  const send = async () => { await act(async () => { host.querySelector<HTMLFormElement>('form.run-reply')!.requestSubmit() }) }

  it('suggests skills in the message box after "/", and sends the picked one with a default text', async () => {
    await render(run())
    expect(host.querySelector('input[aria-label="Find a skill"]')).toBeNull()
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    await type(box, 'hello')
    expect(host.querySelector('[role="option"]')).toBeNull()
    await type(box, '/gra')
    await act(async () => {
      host.querySelector<HTMLElement>('[role="option"]')!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }))
    })
    expect(host.querySelector('.skill-chips')?.textContent).toContain('graft')
    expect(box.value).toBe('')
    await send()
    expect(api.reply).toHaveBeenCalledWith('r-1', 'Do what the skill describes.', { skills: ['graft'] })
    expect(host.querySelector('.skill-chips')).toBeNull()
  })

  it('Enter on a suggestion picks the skill, keeps the rest of the message and does not send', async () => {
    await render(run())
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    await type(box, 'map the repo /gr')
    await act(async () => { box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })) })
    expect(api.reply).not.toHaveBeenCalled()
    expect(box.value).toBe('map the repo ')
    await send()
    expect(api.reply).toHaveBeenCalledWith('r-1', 'map the repo', { skills: ['graft'] })
  })

  const key = async (el: HTMLInputElement, k: string, init: KeyboardEventInit = {}) => {
    await act(async () => { el.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true, ...init })) })
  }
  const caretTo = async (el: HTMLInputElement, at: number) => {
    // a click in the box: React reads the caret on mouseup in the focused box
    await act(async () => { el.focus() })
    await act(async () => { el.setSelectionRange(at, at); el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true })) })
  }
  const options = () => [...host.querySelectorAll('[role="option"]')].map((o) => o.querySelector('.skill-option-name')!.textContent)
  const chips = () => [...host.querySelectorAll('.skill-chips li')].map((li) => li.textContent!.replace(/^\d+|×$/g, ''))

  it('a pick in the middle of a message leaves the caret where the "/word" was, with one space', async () => {
    await render(run())
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    await type(box, 'fix /gra now')
    expect(options()).toEqual([])
    await caretTo(box, 8)
    expect(options()).toEqual(['graft', 'graphify'])
    await key(box, 'Enter')
    expect(box.value).toBe('fix now')
    expect([box.selectionStart, box.selectionEnd]).toEqual([4, 4])
    expect(chips()).toEqual(['graft'])
  })

  it('arrow keys move through the suggestions and Tab picks the marked one', async () => {
    await render(run())
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    await type(box, '/gra')
    await key(box, 'ArrowUp')
    await key(box, 'ArrowDown')
    await key(box, 'ArrowDown')
    expect(host.querySelector('[role="option"][aria-selected="true"]')?.textContent).toContain('graphify')
    await key(box, 'Tab')
    expect(chips()).toEqual(['graphify'])
  })

  it('Escape closes the list; typing, moving the caret or coming back to the box reopens it', async () => {
    await render(run())
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    await act(async () => { box.focus() })
    await type(box, '/gra')
    await key(box, 'Escape')
    expect(options()).toEqual([])
    await key(box, 'Enter')
    expect(chips()).toEqual([])
    await caretTo(box, 3)
    expect(options()).toEqual(['graft', 'graphify'])
    await key(box, 'Escape')
    await type(box, '/graf')
    expect(options()).toEqual(['graft'])
    await act(async () => { box.blur() })
    expect(options()).toEqual([])
    await act(async () => { box.focus() })
    expect(options()).toEqual(['graft'])
  })

  it('Enter that confirms an input-method composition does not pick a skill', async () => {
    await render(run())
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    await type(box, '/gra')
    await key(box, 'Enter', { isComposing: true })
    await key(box, 'Enter', { keyCode: 229 })
    expect(chips()).toEqual([])
    expect(box.value).toBe('/gra')
  })

  it('takes five skills at most, and Backspace in an empty box removes the last one', async () => {
    await render(run())
    const box = host.querySelector<HTMLInputElement>('#thread-message')!
    for (const name of ['graft', 'brain', 'dream', 'backup', 'defuddle']) {
      await type(box, `/${name}`)
      await key(box, 'Enter')
    }
    expect(chips()).toEqual(['graft', 'brain', 'dream', 'backup', 'defuddle'])
    await type(box, '/graphify')
    expect(options()).toEqual([])
    expect(host.querySelector('.skill-none')?.textContent).toBe('Up to 5 skills per message.')
    await key(box, 'Enter')
    expect(chips()).toHaveLength(5)
    await type(box, '')
    await key(box, 'Backspace')
    expect(chips()).toEqual(['graft', 'brain', 'dream', 'backup'])
    await type(box, 'x')
    await key(box, 'Backspace')
    expect(chips()).toHaveLength(4)
  })

  const give = async (type: 'paste' | 'drop', target: Element, files: File[]) => {
    const event = new Event(type, { bubbles: true, cancelable: true })
    Object.assign(event, { [type === 'paste' ? 'clipboardData' : 'dataTransfer']: { files, types: ['Files'] } })
    await act(async () => { target.dispatchEvent(event) })
  }
  const shot = () => new File(['x'], 'shot.txt', { type: 'text/plain' })

  it('sends a pasted or dropped file with the reply, also without words, and starts the next one empty', async () => {
    api.upload.mockResolvedValueOnce({ id: 'u1', name: 'shot.txt', kind: 'text', size: 1 })
    api.upload.mockResolvedValueOnce({ id: 'u2', name: 'shot.txt', kind: 'text', size: 1 })
    await render(run())
    await give('paste', host.querySelector('#thread-message')!, [shot()])
    await give('drop', host.querySelector('.thread-turns')!, [shot()])
    expect(host.querySelectorAll('.attach-chip[data-state="ready"]')).toHaveLength(2)
    await send()
    expect(api.reply).toHaveBeenCalledWith('r-1', 'See the attached files.', { attachments: ['u1', 'u2'] })
    expect(host.querySelector('.attach-chip')).toBeNull()
    expect(api.removeUpload).not.toHaveBeenCalled()
  })

  it('keeps the files when sending fails, waits for an upload, and sends files with a resume', async () => {
    let done!: (a: unknown) => void
    api.upload.mockReturnValueOnce(new Promise((resolve) => { done = resolve }))
    await render(run({ status: 'error' }))
    await give('paste', host.querySelector('#thread-message')!, [shot()])
    const button = host.querySelector<HTMLButtonElement>('.run-reply button[type="submit"]')!
    expect(button.disabled).toBe(true)
    await send()
    expect(api.resume).not.toHaveBeenCalled()
    await act(async () => done({ id: 'u1', name: 'shot.txt', kind: 'text', size: 1 }))
    expect(button.disabled).toBe(false)
    api.resume.mockRejectedValueOnce(new Error('no runner'))
    await send()
    expect(api.resume).toHaveBeenCalledWith('r-1', '', { attachments: ['u1'] })
    expect(host.querySelectorAll('.attach-chip')).toHaveLength(1)
    await act(async () => { host.querySelector<HTMLButtonElement>('.attach-remove')!.click() })
    expect(api.removeUpload).toHaveBeenCalledWith('u1')
  })

  it('sends no skills and no mode when nothing was picked', async () => {
    await render(run({ mode: 'ask' }))
    await type(host.querySelector<HTMLInputElement>('#thread-message')!, 'more')
    await send()
    expect(api.reply).toHaveBeenCalledWith('r-1', 'more', undefined)
  })

  it('sends the mode when the select is switched, and warns in a project', async () => {
    await render(run({ mode: 'ask', change_id: 'r-1' }))
    const select = host.querySelector<HTMLSelectElement>('#thread-mode')!
    expect(select.value).toBe('ask')
    await act(async () => {
      select.value = 'agent'
      select.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(host.querySelector('.run-note')?.textContent).toContain('Leaving plan-only in a project')
    await type(host.querySelector<HTMLInputElement>('#thread-message')!, 'go')
    await send()
    expect(api.reply).toHaveBeenCalledWith('r-1', 'go', { mode: 'agent' })
  })

  describe('going back to before a message', () => {
    const chain = [run({ id: 'r-1', prompt: 'first' }), run({ id: 'r-2', prompt: 'second', parent_run_id: 'r-1', backend: 'claude' }),
      run({ id: 'r-3', prompt: 'third '.repeat(20), parent_run_id: 'r-2' })]
    const open = async (runs: Run[]) => {
      api.thread.mockResolvedValue({ session: 's', workspace: 'w', runs })
      await act(async () => {
        root.render(createElement(RunThread, { runId: runs.at(-1)!.id, runner: null, ollamaModels: [], workspaces: [], onOpen() {}, onChanged() {} }))
      })
    }
    const backs = () => [...host.querySelectorAll('.turn-mock')].filter((t) => t.querySelector('.mock-back')).map((t) => t.getAttribute('data-id'))
    const click = async (id: string) => { await act(async () => { host.querySelector<HTMLButtonElement>(`.turn-mock[data-id="${id}"] .mock-back`)!.click() }) }

    it('is offered on every message but the first, and greys it and the later ones once chosen', async () => {
      await open(chain)
      expect(backs()).toEqual(['r-2', 'r-3'])
      await click('r-2')
      expect([...host.querySelectorAll('.turn-mock')].map((t) => t.getAttribute('data-faded'))).toEqual([null, 'true', 'true'])
      const notice = host.querySelector('[role="status"]')!
      expect(notice.textContent).toContain('Your next message continues from before “second”. The agent forgets the greyed messages; files stay as they are.')
      expect(document.activeElement?.id).toBe('thread-message')
    })

    it('Cancel clears it, and the notice cuts a long message', async () => {
      await open(chain)
      await click('r-3')
      expect(host.querySelector('[role="status"]')!.textContent).toContain('“' + 'third '.repeat(20).trim().slice(0, 40) + '…”')
      await act(async () => { [...host.querySelectorAll<HTMLButtonElement>('.thread-back button')].find((b) => b.textContent === 'Cancel')!.click() })
      expect(host.querySelector('[role="status"]')).toBeNull()
      expect(host.querySelector('.turn-mock[data-faded]')).toBeNull()
      expect(document.activeElement?.id).toBe('thread-message')
    })

    it('offers no go-back on the greyed messages while choosing, but keeps it on the earlier ones', async () => {
      await open([...chain, run({ id: 'r-4', parent_run_id: 'r-3' })])
      await click('r-3')
      expect(backs()).toEqual(['r-2'])
    })

    it('drops the choice when it stops being possible, so it does not come back by itself', async () => {
      await open(chain)
      await click('r-2')
      const toggle = () => act(async () => { host.querySelector<HTMLButtonElement>('.turn-mock[data-id="r-3"] .mock-status')!.click() })
      await toggle() // the conversation works again
      expect(host.querySelector('[role="status"]')).toBeNull()
      await toggle()
      expect(host.querySelector('[role="status"]')).toBeNull()
      expect(host.querySelector('.turn-mock[data-faded]')).toBeNull()
    })

    it('keeps what the thread says is left behind when a turn reports its own run', async () => {
      await open([chain[0], { ...chain[1], reverted: true }, run({ id: 'r-4', parent_run_id: 'r-1' })])
      await act(async () => { host.querySelector<HTMLButtonElement>('.turn-mock[data-id="r-2"] .mock-set')!.click() })
      expect(host.querySelector('.turn-mock[data-id="r-2"]')!.getAttribute('data-faded')).toBe('true')
    })

    it('sends the next message as a reply to the run before it, even when the last run failed', async () => {
      await open([chain[0], chain[1], run({ id: 'r-3', status: 'error', parent_run_id: 'r-2', error: 'boom' })])
      await click('r-3')
      expect(host.textContent).not.toContain('Restart from scratch') // not while choosing
      await type(host.querySelector<HTMLInputElement>('#thread-message')!, 'another way')
      await send()
      expect(api.reply).toHaveBeenCalledWith('r-2', 'another way', undefined, true)
      expect(api.resume).not.toHaveBeenCalled()
      expect(host.querySelector('[role="status"]')).toBeNull()
    })

    it('stays pending when the send is refused, and an empty message is not sent', async () => {
      api.reply.mockRejectedValueOnce(new Error('Wait for the conversation to finish, or stop it first.'))
      await open(chain)
      await click('r-2')
      await send()
      expect(api.reply).not.toHaveBeenCalled()
      await type(host.querySelector<HTMLInputElement>('#thread-message')!, 'x')
      await send()
      expect(host.querySelector('.answer-error')?.textContent).toContain('Wait for the conversation')
      expect(host.querySelector('[role="status"]')).not.toBeNull()
    })

    it('labels the first message of a left-behind group and offers nothing on it', async () => {
      await open([chain[0], { ...chain[1], reverted: true }, { ...chain[2], reverted: true }, run({ id: 'r-4', parent_run_id: 'r-1' })])
      expect([...host.querySelectorAll('.turn-mock')].map((t) => [t.getAttribute('data-faded'), t.getAttribute('data-note')]))
        .toEqual([[null, null], ['true', 'true'], ['true', null], [null, null]])
      expect(backs()).toEqual(['r-4'])
    })
  })
})

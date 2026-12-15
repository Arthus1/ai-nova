// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ thread: vi.fn(), runSkills: vi.fn(), reply: vi.fn(), resume: vi.fn() }))
vi.mock('../lib/runs', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/runs')>()
  return { ...real, runsApi: { ...real.runsApi, ...api } }
})
vi.mock('./RunTurn', () => ({ RunTurn: () => null }))
vi.mock('./ChangesSection', () => ({ ChangesSection: () => null }))

import { RunThread } from './RunThread'
import type { Run } from '../lib/runs'

const run = (over: Partial<Run> = {}) => ({
  id: 'r-1', prompt: 'hi', skill: null, mode: 'agent', backend_choice: 'claude', backend: 'claude', model: 'sonnet',
  model_choice: null, status: 'finished', session_id: 's1', change_id: null, ...over,
}) as Run
const SKILLS = [{ id: 'graft', name: 'graft', summary: 'code graph', source: 'user', status: 'active' }]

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
})

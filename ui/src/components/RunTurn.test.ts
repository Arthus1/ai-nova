// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('../lib/runs', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/runs')>()
  return { ...real, runsApi: { ...real.runsApi, ...api }, streamRun: async function* () {} }
})

import { RunTurn } from './RunTurn'
import type { Run } from '../lib/runs'

const run = (status: string) => ({ id: 'r-1', prompt: 'hi', skill: null, mode: 'agent', backend: 'claude', model: 'sonnet',
  status, output: '', error: null, attachments: [], input_tokens: 0, output_tokens: 0, cost_usd: null }) as unknown as Run
const ev = (seq: number, kind: string, data: object) => ({ seq, at: '', kind, data })
const WORKING = [
  ev(1, 'tool_start', { id: 'a1', tool: 'Agent', arg: 'Developer' }),
  ev(2, 'tool_start', { id: 't1', tool: 'Bash', arg: 'make build', parent: 'a1' }),
  ev(3, 'tool_end', { id: 't1', ok: true, result: 'built', parent: 'a1' }),
]
const DONE = [...WORKING, ev(4, 'text', { text: 'All **built**.', parent: 'a1' }), ev(5, 'tool_end', { id: 'a1', ok: true, result: 'All **built**.' })]

describe('RunTurn subagents', () => {
  let host: HTMLDivElement
  let root: Root
  const show = async (status: string, events: object[]) => {
    api.get.mockResolvedValue({ run: run(status), events })
    await act(async () => root.render(createElement(RunTurn, { run: run(status), last: true, onRun: () => {} })))
  }
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    host = document.body.appendChild(document.createElement('div'))
    root = createRoot(host)
  })
  afterEach(() => {
    act(() => root.unmount())
    host.remove()
  })

  it('shows its steps while it works', async () => {
    await show('running', WORKING)
    expect(host.querySelector('.tl-agent')?.textContent).toContain('1 step')
    expect(host.querySelector('.tl-agent-steps')?.textContent).toContain('make build')
  })

  it('shows its report once when it is done, with the steps a click away', async () => {
    await show('finished', DONE)
    expect(host.querySelector('.tl-agent-steps')).toBeNull()
    expect(host.querySelector('.tl-report strong')?.textContent).toBe('built')
    act(() => host.querySelector<HTMLButtonElement>('.tl-agent > button')?.click())
    expect(host.querySelector('.tl-agent-steps')?.textContent).toContain('make build')
    expect(host.textContent?.match(/All built/g)).toHaveLength(1)
  })
})

describe('RunTurn prompt', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    host = document.body.appendChild(document.createElement('div'))
    root = createRoot(host)
  })
  afterEach(() => {
    act(() => root.unmount())
    host.remove()
  })
  const you = async (prompt: string) => {
    const r = { ...run('finished'), prompt }
    api.get.mockResolvedValue({ run: r, events: [] })
    await act(async () => root.render(createElement(RunTurn, { run: r, last: true, onRun: () => {} })))
    return host.querySelector('.tl-you p')?.textContent
  }

  it('shows a compact run as "Compact the conversation"', async () => {
    expect(await you('/compact')).toBe('Compact the conversation')
  })

  it('shows any other prompt as written', async () => {
    expect(await you('/compact the logs please')).toBe('/compact the logs please')
  })
})

// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ status: vi.fn(), set: vi.fn(), voices: vi.fn() }))
vi.mock('../lib/voice', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/voice')>()
  return { ...real, voiceApi: { ...real.voiceApi, ...api } }
})

import { VoiceGroup } from './SettingsRoom'
import type { VoiceStatus } from '../lib/voice'

const OFF: VoiceStatus = {
  enabled: false, state: 'off', detail: '', model: 'small', rss_mb: 0,
  listening: { enabled: false, state: 'off', detail: '', phase: '', heard: '', error: '' },
}
const ON: VoiceStatus = {
  ...OFF, enabled: true, state: 'ready', rss_mb: 1100,
  listening: { enabled: true, state: 'listening', detail: '', phase: 'listening', heard: '', error: '' },
}

describe('VoiceGroup', () => {
  let host: HTMLDivElement
  let root: Root
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    api.voices.mockReturnValue(new Promise(() => {}))
    host = document.createElement('div')
    document.body.append(host)
    root = createRoot(host)
  })
  afterEach(() => { act(() => root.unmount()); host.remove(); vi.clearAllMocks() })

  const render = async () => {
    await act(async () => { root.render(createElement(VoiceGroup)) })
  }

  it('is one switch called Voice that says what on means', async () => {
    api.status.mockResolvedValue(OFF)
    await render()
    const switches = host.querySelectorAll('[role="switch"]')
    expect(switches).toHaveLength(1)
    expect(switches[0].textContent).toBe('Voice off')
    expect(switches[0].getAttribute('aria-checked')).toBe('false')
    expect(host.textContent).not.toContain('Hands-free')
    expect(host.textContent).toContain('microphone is recorded all the time')
    expect(host.textContent).toContain('discarded')
    expect(host.textContent).toContain('1.1 GB')
    expect(host.textContent).toContain('chime')
    expect(host.querySelector('[role="status"]')?.textContent).toBe('Off. Nothing is recorded.')
  })

  it('switches both on with one click and shows that it listens', async () => {
    api.status.mockResolvedValue(OFF)
    api.set.mockResolvedValue(ON)
    await render()
    await act(async () => { (host.querySelector('[role="switch"]') as HTMLButtonElement).click() })
    expect(api.set).toHaveBeenCalledWith(true)
    const button = host.querySelector('[role="switch"]')!
    expect(button.textContent).toBe('Voice on')
    expect(button.getAttribute('aria-checked')).toBe('true')
    expect(host.querySelector('[role="status"]')?.textContent).toContain('Listening for “hey NOVA”')
  })

  it('stays on and shows the error while listening cannot start', async () => {
    api.status.mockResolvedValue({
      ...ON, listening: { ...ON.listening!, state: 'error', detail: 'no microphone here; retrying in 5 s' },
    })
    await render()
    expect(host.querySelector('[role="switch"]')?.getAttribute('aria-checked')).toBe('true')
    const line = host.querySelector('[role="status"]')!
    expect(line.className).toBe('answer-error')
    expect(line.textContent).toContain('no microphone here; retrying in 5 s')
    expect(line.textContent).toContain('mic button')
  })
})

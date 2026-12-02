import { describe, expect, it } from 'vitest'
import { MAX_ATTACH, MAX_ATTACH_BYTES, attachProblem, backendOptions, modelsFor, elapsed, fileSize, needsALook, timelineFrom, toBase64, sessionMeta, isAutomated, type Run, type RunEvent, type RunnerInfo } from './runs'
import { clampListWidth, LIST_MIN } from './listWidth'

const ev = (seq: number, kind: string, data: any): RunEvent => ({ seq, at: '2026-11-17T10:00:00Z', kind, data })

describe('elapsed', () => {
  const start = '2026-11-17T10:00:00Z'
  const at = (seconds: number) => new Date(Date.parse(start) + seconds * 1000)
  it('formats seconds, minutes and hours', () => {
    expect(elapsed(start, null, at(9))).toBe('9 s')
    expect(elapsed(start, null, at(72))).toBe('1 min 12 s')
    expect(elapsed(start, null, at(120))).toBe('2 min')
    expect(elapsed(start, null, at(3780))).toBe('1 h 3 min')
  })
  it('uses the finish time when there is one, and nothing before a start', () => {
    expect(elapsed(start, '2026-11-17T10:00:05Z', at(999))).toBe('5 s')
    expect(elapsed(null, null, at(5))).toBe('')
  })
})

describe('timelineFrom', () => {
  it('keeps the order, merges text and pairs each tool with its result', () => {
    const items = timelineFrom([
      ev(1, 'text', { text: 'Let me ' }),
      ev(2, 'text', { text: 'look.' }),
      ev(3, 'tool_start', { id: 't1', tool: 'Bash', arg: 'ls', input: '{"command": "ls"}' }),
      ev(4, 'tool_start', { id: 't2', tool: 'Read', arg: 'a.md' }),
      ev(5, 'tool_end', { id: 't1', ok: true, result: 'a.md b.md' }),
      ev(6, 'note', { text: 'opencode failed. Trying again on claude.' }),
      ev(7, 'turn', {}),
      ev(8, 'text', { text: 'Done.' }),
    ])
    expect(items.map((i) => i.kind)).toEqual(['text', 'tool', 'tool', 'note', 'text'])
    expect(items[0]).toMatchObject({ kind: 'text', text: 'Let me look.' })
    expect(items[1]).toMatchObject({ kind: 'tool', tool: 'Bash', input: '{"command": "ls"}', result: 'a.md b.md', state: 'ok' })
    expect(items[2]).toMatchObject({ kind: 'tool', tool: 'Read', state: 'running', input: null, result: null })
  })
  it('marks unfinished tools stopped once the run is over', () => {
    const items = timelineFrom([ev(1, 'tool_start', { id: 't1', tool: 'Bash', arg: 'ls' })], true)
    expect(items[0]).toMatchObject({ state: 'stopped' })
  })
  it('a failed tool says so', () => {
    const items = timelineFrom([
      ev(1, 'tool_start', { id: 't1', tool: 'Bash', arg: 'x' }),
      ev(2, 'tool_end', { id: 't1', ok: false, result: 'boom' }),
    ])
    expect(items[0]).toMatchObject({ state: 'failed', result: 'boom' })
  })
})

describe('attachments', () => {
  it('sizes read like a person', () => {
    expect(fileSize(812)).toBe('812 B')
    expect(fileSize(14_336)).toBe('14 KB')
    expect(fileSize(2_411_724)).toBe('2.3 MB')
  })
  it('turns bytes into base64, even big ones', () => {
    expect(toBase64(new TextEncoder().encode('hello'))).toBe('aGVsbG8=')
    const big = new Uint8Array(200_000).fill(65)
    expect(atob(toBase64(big)).length).toBe(200_000)
  })
  it('refuses before uploading what the core would refuse', () => {
    expect(attachProblem({ name: 'a.png', size: 5 }, 0)).toBeNull()
    expect(attachProblem({ name: 'big.pdf', size: MAX_ATTACH_BYTES + 1 }, 0)).toBe('big.pdf is larger than 10 MB.')
    expect(attachProblem({ name: 'empty.txt', size: 0 }, 0)).toBe('empty.txt is empty.')
    expect(attachProblem({ name: 'eleventh.md', size: 5 }, MAX_ATTACH)).toBe('A run takes at most 10 files.')
  })
})

describe('needsALook', () => {
  it('counts active runs Jev flagged', () => {
    const run = (status: string, alerts: { kind: string; text: string }[]) => ({ status, alerts }) as never
    expect(needsALook([run('running', [{ kind: 'stuck', text: 'x' }]), run('running', []),
      run('finished', [{ kind: 'needs_you', text: 'y' }])])).toBe(1)
  })
})

describe('backend and model choices', () => {
  const info: Pick<RunnerInfo, 'backends' | 'models' | 'pin'> = {
    backends: { claude: true, opencode: true, ollama: false, cursor: true, codex: false },
    models: { claude: ['haiku'], opencode: ['opencode/a', 'anthropic/b'], cursor: ['auto'], codex: [] },
    pin: null,
  }

  it('offers Automatic and the installed backends', () => {
    expect(backendOptions(info).map((b) => b.id)).toEqual(['auto', 'opencode', 'claude', 'cursor'])
  })

  it('offers everything while the runner is unknown', () => {
    expect(backendOptions(null).map((b) => b.id)).toEqual(['auto', 'opencode', 'claude', 'cursor', 'codex', 'ollama'])
  })

  it('offers only the pin when pinned', () => {
    expect(backendOptions({ ...info, pin: 'codex' })).toEqual([{ id: 'codex', label: 'Codex' }])
  })

  it('lists the models of the chosen backend', () => {
    expect(modelsFor(info, 'opencode', ['llama3'])).toEqual(['opencode/a', 'anthropic/b', 'ollama/llama3'])
    expect(modelsFor(info, 'cursor')).toEqual(['auto'])
    expect(modelsFor(info, 'codex')).toEqual([])
    expect(modelsFor(info, 'auto')).toEqual(['haiku', 'opencode/a', 'anthropic/b'])
  })

  it('follows the pin whatever was chosen before', () => {
    expect(modelsFor({ ...info, pin: 'cursor' }, 'opencode')).toEqual(['auto'])
  })
})

describe('sessionMeta', () => {
  const latest = { queued_at: '2026-11-03T10:00:00Z', backend: 'opencode', backend_choice: 'auto' } as Run
  it('counts the runs and names the agent', () => {
    expect(sessionMeta({ runs: 3, latest })).toMatch(/^3 runs, opencode, /)
    expect(sessionMeta({ runs: 1, latest: { ...latest, backend: null } })).toMatch(/^1 run, auto, /)
  })
  it('leaves out a date it cannot read', () => {
    expect(sessionMeta({ runs: 2, latest: { ...latest, queued_at: 'nope' } })).toBe('2 runs, opencode')
  })
})

describe('the run list width', () => {
  it('stays between the minimum and 70% of the room', () => {
    expect(clampListWidth(100, 1400)).toBe(LIST_MIN)
    expect(clampListWidth(500, 1400)).toBe(500)
    expect(clampListWidth(1300, 1400)).toBe(980)
    expect(clampListWidth(900, 300)).toBe(LIST_MIN) // a tiny room never pushes it below the minimum
    expect(clampListWidth(700, 900)).toBe(520) // the open side keeps OPEN_MIN (380) of a 900 px room
  })
})

describe('isAutomated', () => {
  it('is true for runs NOVA started on its own', () => {
    expect(isAutomated({ source: 'schedule' })).toBe(true)
    expect(isAutomated({ source: 'check' })).toBe(true)
    expect(isAutomated({ source: 'you' })).toBe(false)
    expect(isAutomated({})).toBe(false) // an older core sends no source
  })
})

import { afterEach, describe, expect, it, vi } from 'vitest'
import { MAX_ATTACH, MAX_ATTACH_BYTES, attachProblem, backendOptions, modelsFor, elapsed, fileSize, needsALook, timelineFrom, toBase64, sessionMeta, isAutomated, isFolded, loadFolded, saveFolded, lastRunActions, goBackTarget, lastChoice, followUpChoice, runsApi, whenLabel, conversationMeta, threadCost, tokenCount, windowPercent, splitIsNarrow, type Run, type RunEvent, type RunnerInfo } from './runs'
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
  it('puts what a subagent did and said under its Agent step', () => {
    const items = timelineFrom([
      ev(1, 'tool_start', { id: 'a1', tool: 'Agent', arg: 'Developer' }),
      ev(2, 'text', { text: 'Laun' }),
      ev(3, 'tool_start', { id: 't1', tool: 'Bash', arg: 'ls', parent: 'a1' }),
      ev(4, 'text', { text: 'ched.' }),
      ev(5, 'tool_end', { id: 't1', ok: true, result: 'a.md', parent: 'a1' }),
      ev(6, 'text', { text: 'First.', parent: 'a1' }),
      ev(7, 'text', { text: 'Report.', parent: 'a1' }),
      ev(8, 'tool_end', { id: 'a1', ok: true, result: 'Report.' }),
    ])
    expect(items).toHaveLength(2)
    expect(items[1]).toMatchObject({ kind: 'text', text: 'Launched.' })
    expect(items[0]).toMatchObject({ tool: 'Agent', state: 'ok', children: [
      { kind: 'tool', tool: 'Bash', state: 'ok', result: 'a.md' },
      { kind: 'text', text: 'First.' },
      { kind: 'text', text: 'Report.' },
    ] })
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
    expect(modelsFor(info, 'opencode', ['llama3'], ['qwen4'])).toEqual(['opencode/a', 'anthropic/b', 'ollama/llama3', 'llamacpp/qwen4'])
    expect(modelsFor(info, 'ollama', ['llama3'], ['qwen4'])).toEqual(['llama3', 'llamacpp/qwen4'])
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

describe('folded workspaces', () => {
  afterEach(() => vi.unstubAllGlobals())
  it('starts with only Automated folded, then keeps what the owner chose', () => {
    expect(isFolded('automated', {})).toBe(true)
    expect(isFolded('folder:/x', {})).toBe(false)
    expect(isFolded('automated', { automated: false })).toBe(false)
    expect(isFolded('project:p', { 'project:p': true })).toBe(true)
  })
  it('remembers the choices in this browser, and copes with junk or no storage', () => {
    const kept = new Map<string, string>()
    vi.stubGlobal('window', {
      localStorage: { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => void kept.set(k, v) },
    })
    expect(loadFolded()).toEqual({})
    saveFolded({ automated: false, 'folder:/x': true })
    expect(kept.has('nova.runsFolded')).toBe(true)
    expect(loadFolded()).toEqual({ automated: false, 'folder:/x': true })
    kept.set('nova.runsFolded', '[1]')
    expect(loadFolded()).toEqual({})
    kept.set('nova.runsFolded', '{nope')
    expect(loadFolded()).toEqual({})
    vi.stubGlobal('window', {})
    expect(loadFolded()).toEqual({})
    expect(() => saveFolded({})).not.toThrow()
  })
})

describe('lastRunActions', () => {
  it('offers Stop while it waits or runs, and nothing else', () => {
    expect(lastRunActions({ status: 'running', session_id: null })).toEqual({ stop: true, reply: false, resume: false, restart: false })
    expect(lastRunActions({ status: 'queued', session_id: null }).stop).toBe(true)
    expect(lastRunActions({ status: 'cancelling', session_id: 's' })).toEqual({ stop: false, reply: false, resume: false, restart: false })
  })
  it('offers a reply while it runs, once the agent has a session: an agent that asked can still be alive', () => {
    expect(lastRunActions({ status: 'running', session_id: 's' })).toEqual({ stop: true, reply: true, resume: false, restart: false })
  })
  it('offers a reply on a finished run with a session, Resume on a failed or stopped one, Restart on any final', () => {
    expect(lastRunActions({ status: 'finished', session_id: 's' })).toEqual({ stop: false, reply: true, resume: false, restart: true })
    expect(lastRunActions({ status: 'finished', session_id: null })).toEqual({ stop: false, reply: false, resume: false, restart: true })
    expect(lastRunActions({ status: 'error', session_id: 's' })).toEqual({ stop: false, reply: false, resume: true, restart: true })
    expect(lastRunActions({ status: 'cancelled', session_id: null })).toEqual({ stop: false, reply: false, resume: false, restart: true })
  })
})

describe('whenLabel', () => {
  const now = new Date('2026-12-02T12:00:00Z')
  it('says how long ago, then the date', () => {
    expect(whenLabel('2026-12-02T11:59:40Z', now)).toBe('just now')
    expect(whenLabel('2026-12-02T11:55:00Z', now)).toBe('5 min ago')
    expect(whenLabel('2026-12-02T09:00:00Z', now)).toBe('3 h ago')
    expect(whenLabel('2026-11-30T12:00:00Z', now)).toBe('2 d ago')
    expect(whenLabel('2026-11-01T12:00:00Z', now)).toMatch(/1/)
    expect(whenLabel('2025-11-01T12:00:00Z', now)).toMatch(/2025/)
  })
  it('is empty for a time it cannot read', () => {
    expect(whenLabel(null, now)).toBe('')
    expect(whenLabel('nope', now)).toBe('')
  })
})

describe('conversationMeta', () => {
  const now = new Date('2026-12-02T12:00:00Z')
  const latest = { queued_at: '2026-12-02T10:00:00Z', started_at: '2026-12-02T10:00:00Z', finished_at: '2026-12-02T11:50:00Z', backend: 'opencode', backend_choice: 'auto' } as Run
  it('counts messages only when there is more than one, and says when it last ran', () => {
    expect(conversationMeta({ runs: 3, latest }, now)).toBe('3 messages, opencode, 10 min ago')
    expect(conversationMeta({ runs: 1, latest: { ...latest, backend: null, finished_at: null } }, now)).toBe('auto, 2 h ago')
  })
})

describe('threadCost', () => {
  it('adds what is known and is null when nothing is', () => {
    expect(threadCost([{ cost_usd: 0.1 }, { cost_usd: null }, { cost_usd: 0.05 }])).toBeCloseTo(0.15)
    expect(threadCost([{ cost_usd: null }])).toBeNull()
    expect(threadCost([{ cost_usd: 0 }])).toBe(0)
  })
})


describe('picking the model for the next message', () => {
  const run = { backend: 'claude', backend_choice: 'auto', model: 'sonnet', model_choice: null, mode: 'agent' as const }
  it('starts from the last run: what ran, else what was asked for', () => {
    expect(lastChoice(run)).toEqual({ backend: 'claude', model: 'sonnet', mode: 'agent' })
    expect(lastChoice({ backend: null, backend_choice: 'opencode', model: null, model_choice: 'opencode/m', mode: 'ask' })).toEqual({ backend: 'opencode', model: 'opencode/m', mode: 'ask' })
    expect(lastChoice({ backend: 'claude', backend_choice: 'claude', model: null, model_choice: null, mode: 'agent' }).model).toBe('')
  })
  it('sends nothing for the defaults, the model alone when only it changed, both for another agent', () => {
    const start = { backend: 'claude', model: 'sonnet' }
    expect(followUpChoice(start, start)).toBeUndefined()
    expect(followUpChoice(start, { backend: 'claude', model: 'opus' })).toEqual({ model: 'opus' })
    expect(followUpChoice(start, { backend: 'claude', model: '' })).toEqual({ model: null })
    expect(followUpChoice(start, { backend: 'opencode', model: '' })).toEqual({ backend: 'opencode', model: null })
  })
  it('adds the skills, and the mode only when it changed', () => {
    const start = { backend: 'claude', model: 'sonnet', mode: 'ask' as const }
    expect(followUpChoice(start, start, ['graft'])).toEqual({ skills: ['graft'] })
    expect(followUpChoice(start, { ...start, mode: 'agent' })).toEqual({ mode: 'agent' })
    expect(followUpChoice(start, { ...start, model: 'opus', mode: 'ask' }, [])).toEqual({ model: 'opus' })
  })
  it('puts backend and model in the reply and resume bodies only when given', async () => {
    const fetchMock = vi.fn(async () => new Response('{}', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    await runsApi.reply('r-1', 'hi')
    await runsApi.reply('r-1', 'hi', { backend: 'opencode', model: null })
    await runsApi.resume('r-1', '', { model: 'opus' })
    const bodies = fetchMock.mock.calls.map((c) => JSON.parse((c as unknown as [string, RequestInit])[1].body as string))
    expect(bodies).toEqual([{ text: 'hi' }, { text: 'hi', backend: 'opencode', model: null }, { text: '', model: 'opus' }])
  })
})

describe('the context panel numbers', () => {
  it('writes token counts compactly', () => {
    expect([0, 950, 1000, 12345, 123400, 999950, 1000000, 1234567].map(tokenCount)).toEqual(['0', '950', '1k', '12.3k', '123.4k', '1M', '1M', '1.2M'])
  })
  it('gives the share of the window used, or nothing', () => {
    expect(windowPercent(123400, 1000000)).toBe(12)
    expect(windowPercent(2000000, 1000000)).toBe(100)
    expect(windowPercent(5, null)).toBeNull()
    expect(windowPercent(null, 100)).toBeNull()
  })
  it('folds the panel when the split is narrower than 46rem', () => {
    expect(splitIsNarrow(735)).toBe(true)
    expect(splitIsNarrow(736)).toBe(false)
    expect(splitIsNarrow(900, 20)).toBe(true)
  })
  it('leaves usage events out of the timeline', () => {
    expect(timelineFrom([ev(1, 'usage', { input: 5 }), ev(2, 'usage', { limit: 9 })])).toEqual([])
  })
})

describe('goBackTarget', () => {
  const r = (id: string, over: Partial<Run> = {}) => ({ id, prompt: 'hi', skill: null, status: 'finished', backend: 'claude', backend_choice: 'auto', session_id: `s-${id}`, parent_run_id: null, ...over }) as Run
  const thread = [r('a'), r('b', { parent_run_id: 'a' }), r('c', { parent_run_id: 'b' })]
  it('goes back to the run before the message, never for the first one', () => {
    expect(goBackTarget(thread, 'c')?.before.id).toBe('b')
    expect(goBackTarget(thread, 'b')?.before.id).toBe('a')
    expect(goBackTarget(thread, 'a')).toBeNull()
    expect(goBackTarget(thread, 'nope')).toBeNull()
    expect(goBackTarget([r('b', { parent_run_id: 'a' })], 'b')).toBeNull() // the run before it is not loaded
  })
  it('is not offered on a left-behind message or while the conversation works', () => {
    expect(goBackTarget([thread[0], { ...thread[1], reverted: true }, thread[2]], 'b')).toBeNull()
    expect(goBackTarget([...thread.slice(0, 2), r('c', { parent_run_id: 'b', status: 'running' })], 'b')).toBeNull()
  })
  it('is not offered right after a Compact message: the cut would undo the compaction', () => {
    const compacted = [r('a'), r('b', { parent_run_id: 'a', prompt: '/compact' }), r('c', { parent_run_id: 'b' })]
    expect(goBackTarget(compacted, 'c')).toBeNull()
    expect(goBackTarget(compacted, 'b')?.before.id).toBe('a') // before the Compact message itself is fine
    expect(goBackTarget([compacted[0], { ...compacted[1], skill: 'graft' }, compacted[2]], 'c')?.before.id).toBe('b')
  })
  it('needs a Claude session, or a closed change where the next message starts fresh', () => {
    const open = [r('a', { backend: 'opencode', session_id: 'ses_1' }), r('b', { parent_run_id: 'a' })]
    expect(goBackTarget(open, 'b', 'open')).toBeNull()
    expect(goBackTarget(open, 'b')).toBeNull()
    expect(goBackTarget(open, 'b', 'merged')?.before.id).toBe('a')
    expect(goBackTarget([r('a', { session_id: 'ses_1' }), r('b', { parent_run_id: 'a' })], 'b')).toBeNull()
    expect(goBackTarget([r('a', { backend: 'ollama' }), r('b', { parent_run_id: 'a' })], 'b')?.before.id).toBe('a')
    expect(goBackTarget([r('a', { session_id: null }), r('b', { parent_run_id: 'a' })], 'b', 'merged')).toBeNull() // the API needs a session
  })
})

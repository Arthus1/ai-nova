import type { PickSkill } from './skillpick'
// Runs: types, calls, and the logic that turns run events into a checklist.

import { readEvents } from './sse'

export type RunStatus = 'queued' | 'running' | 'cancelling' | 'finished' | 'error' | 'cancelled'
export type Run = {
  id: string
  prompt: string
  skill: string | null
  mode: 'agent' | 'ask'
  backend_choice: string
  model_choice: string | null
  backend: string | null
  model: string | null
  status: RunStatus
  /** Jev's alerts: notes it added while the run worked */
  alerts?: { kind: string; text: string }[]
  session_id: string | null
  parent_run_id: string | null
  conversation_id: string | null
  workspace: string | null
  output: string
  error: string | null
  cost_usd: number | null
  input_tokens: number
  output_tokens: number
  turns: number
  tool_count: number
  fallback_from: string | null
  queued_at: string
  started_at: string | null
  finished_at: string | null
  attachments: Attachment[]
  change_id: string | null
  /** The shell line that continues this session in a terminal (null when there is none) */
  terminal_command?: string | null
  /** Who started it: you, or NOVA on its own (a schedule, the review queue, a script, preflight) */
  source?: RunSource
}

export type RunSource = 'you' | 'schedule' | 'review' | 'script' | 'check'
/** The tag an automated run gets in the list; runs you started get none. */
export const SOURCE_LABEL: Record<RunSource, string> = {
  you: '',
  schedule: 'scheduled',
  review: 'review',
  script: 'script',
  check: 'preflight',
}
export const isAutomated = (run: Pick<Run, 'source'>) => !!run.source && run.source !== 'you'

export type Cleanup = { deleted: number; would_delete?: number; kept: { id: string; why: string }[]; ids: string[] }

// The width of the Runs list, dragged by the owner and kept in this browser.
const LIST_WIDTH_KEY = 'nova.runsListWidth'
export const LIST_MIN = 240
export const LIST_DEFAULT = 352

/** Keep the list between LIST_MIN and 70% of the room (the run beside it keeps the rest). */
export function clampListWidth(px: number, room: number): number {
  const max = Math.max(LIST_MIN, Math.round(room * 0.7))
  return Math.round(Math.min(Math.max(px, LIST_MIN), max))
}

export function loadListWidth(): number | null {
  try {
    const n = Number(window.localStorage.getItem(LIST_WIDTH_KEY))
    return Number.isFinite(n) && n > 0 ? n : null
  } catch {
    return null
  }
}

export function saveListWidth(px: number | null): void {
  try {
    if (px === null) window.localStorage.removeItem(LIST_WIDTH_KEY)
    else window.localStorage.setItem(LIST_WIDTH_KEY, String(px))
  } catch {
    // private window or blocked storage: the width just isn't remembered
  }
}

/** A past session: a run with its replies and resumes. */
export type RunSession = {
  session: string
  title: string
  skill: string | null
  runs: number
  latest: Run
  snippet: string | null
}

/** "3 runs, opencode, 2 Dec": the line under a found session. */
export function sessionMeta(found: Pick<RunSession, 'runs' | 'latest'>): string {
  const when = new Date(found.latest.queued_at)
  return [
    found.runs === 1 ? '1 run' : `${found.runs} runs`,
    found.latest.backend ?? found.latest.backend_choice,
    Number.isNaN(when.getTime()) ? '' : when.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }),
  ]
    .filter(Boolean)
    .join(', ')
}
export type Attachment = { id: string; name: string; kind: 'text' | 'image' | 'pdf'; size: number; pages?: number }
export type RunEvent = { seq: number; at: string; kind: string; data: any }
export type RunStep = { id: string; tool: string; arg: string; state: 'running' | 'ok' | 'failed' | 'stopped' }
export type RunnerInfo = {
  alive: boolean
  slots_in_use: number
  max_parallel: number
  backends: Partial<Record<BackendId, boolean>>
  /** the models each backend offers (Ollama's come from Ollama itself) */
  models: Partial<Record<BackendId, string[]>>
  /** set when this machine runs every agent on one backend */
  pin: BackendId | null
  draining: boolean
}
export type BackendId = 'claude' | 'opencode' | 'ollama' | 'cursor' | 'codex'
const BACKEND_LABELS: Record<BackendId, string> = {
  opencode: 'opencode',
  claude: 'Claude',
  cursor: 'Cursor',
  codex: 'Codex',
  ollama: 'Claude Code on a local Ollama model',
}
const CLAUDE_MODELS = ['haiku', 'sonnet', 'opus']

/** What the backend picker offers: only the pin when pinned, else Automatic and the installed backends. */
export function backendOptions(runner: Pick<RunnerInfo, 'backends' | 'pin'> | null, autoLabel = 'Automatic'): { id: string; label: string }[] {
  if (runner?.pin) return [{ id: runner.pin, label: BACKEND_LABELS[runner.pin] }]
  const ids = (Object.keys(BACKEND_LABELS) as BackendId[]).filter((id) => !runner || runner.backends[id])
  return [{ id: 'auto', label: autoLabel }, ...ids.map((id) => ({ id, label: BACKEND_LABELS[id] }))]
}

/** The models to offer for a backend (`auto`: Claude's and opencode's). */
export function modelsFor(runner: Pick<RunnerInfo, 'models' | 'pin'> | null, backend: string, ollamaModels: string[] = []): string[] {
  const listed = (id: BackendId) => runner?.models?.[id] ?? (id === 'claude' ? CLAUDE_MODELS : [])
  const choice = runner?.pin ?? backend
  if (choice === 'ollama') return ollamaModels
  if (choice === 'opencode') return [...listed('opencode'), ...ollamaModels.map((m) => `ollama/${m}`)]
  if (choice === 'claude' || choice === 'cursor' || choice === 'codex') return listed(choice)
  return [...listed('claude'), ...listed('opencode')]
}
export type NewRun = {
  prompt: string
  skill?: string | null
  /** several skills, in the order the agent should use them */
  skills?: string[]
  mode?: 'agent' | 'ask'
  backend?: string
  model?: string | null
  workspace?: string | null
  conversation_id?: string | null
  attachments?: string[]
  project_id?: string | null
  in_place?: boolean
}

export const FINAL: RunStatus[] = ['finished', 'error', 'cancelled']
export const isFinal = (run: Pick<Run, 'status'>) => FINAL.includes(run.status)
export const isActive = (run: Pick<Run, 'status'>) => !isFinal(run)

/** Active runs Jev says need a look (waiting for you, stuck, out of their depth). */
export const needsALook = (list: Pick<Run, 'status' | 'alerts'>[]) =>
  list.filter((r) => isActive(r) && (r.alerts?.length ?? 0) > 0).length

export const STATUS_WORDS: Record<RunStatus, string> = {
  queued: 'Waiting',
  running: 'Running',
  cancelling: 'Stopping',
  finished: 'Finished',
  error: 'Failed',
  cancelled: 'Stopped',
}

/** Tool calls as a checklist: a start and its end are one step. */
export type TimelineItem =
  | { kind: 'text'; key: string; text: string }
  | { kind: 'note'; key: string; text: string }
  | { kind: 'tool'; key: string; id: string; tool: string; arg: string; input: string | null; result: string | null; state: RunStep['state'] }

/** A run as it happened, in order: the agent's words (merged), each tool with its result, notes. */
export function timelineFrom(events: RunEvent[], over = false): TimelineItem[] {
  const items: TimelineItem[] = []
  const tools = new Map<string, Extract<TimelineItem, { kind: 'tool' }>>()
  for (const event of events) {
    const last = items.at(-1)
    if (event.kind === 'text') {
      if (last?.kind === 'text') last.text += event.data.text
      else items.push({ kind: 'text', key: `x${event.seq}`, text: event.data.text })
    } else if (event.kind === 'note') {
      items.push({ kind: 'note', key: `n${event.seq}`, text: event.data.text })
    } else if (event.kind === 'tool_start') {
      const item = {
        kind: 'tool' as const, key: `t${event.seq}`, id: event.data.id, tool: event.data.tool,
        arg: event.data.arg ?? '', input: event.data.input ?? null, result: null, state: 'running' as RunStep['state'],
      }
      tools.set(item.id, item)
      items.push(item)
    } else if (event.kind === 'tool_end') {
      const item = tools.get(event.data.id)
      if (item) {
        item.state = event.data.ok ? 'ok' : 'failed'
        item.result = event.data.result ?? null
      }
    }
  }
  if (over) for (const item of tools.values()) if (item.state === 'running') item.state = 'stopped'
  return items
}

export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return `${s} s`
  if (s < 3600) return s % 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s / 60} min`
  const minutes = Math.floor((s % 3600) / 60)
  return minutes ? `${Math.floor(s / 3600)} h ${minutes} min` : `${Math.floor(s / 3600)} h`
}

export function elapsed(startedAt: string | null, finishedAt: string | null, now: Date = new Date()): string {
  if (!startedAt) return ''
  const end = finishedAt ? Date.parse(finishedAt) : now.getTime()
  return duration((end - Date.parse(startedAt)) / 1000)
}

export const cost = (usd: number | null) => (usd == null ? '' : usd === 0 ? 'free' : `$${usd.toFixed(usd < 0.1 ? 3 : 2)}`)

// the core's limits (uploads.py), checked here so a refused file never travels
export const MAX_ATTACH = 10
export const MAX_ATTACH_BYTES = 10 * 1024 * 1024

export function fileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function attachProblem(file: { name: string; size: number }, already: number): string | null {
  if (already >= MAX_ATTACH) return `A run takes at most ${MAX_ATTACH} files.`
  if (file.size === 0) return `${file.name} is empty.`
  if (file.size > MAX_ATTACH_BYTES) return `${file.name} is larger than 10 MB.`
  return null
}

/** btoa takes a string of bytes; build it in slices so a 10 MB file does not overflow the stack. */
export function toBase64(bytes: Uint8Array): string {
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(binary)
}

async function call<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.error ?? `NOVA's core answered ${response.status}.`)
  return data as T
}

export const runsApi = {
  list: () => call<Run[]>('/api/runs'),
  cleanup: (body: { scope: 'automated' | 'all' } | { ids: string[] }, dryRun = false) =>
    call<Cleanup>('/api/runs/delete', { ...body, dry_run: dryRun }),
  sessions: (q: string) => call<RunSession[]>(`/api/runs/sessions?q=${encodeURIComponent(q)}`),
  get: (id: string) => call<{ run: Run; events: RunEvent[] }>(`/api/runs/${id}`),
  create: (run: NewRun) => call<Run>('/api/runs', run),
  stop: (id: string) => call<Run>(`/api/runs/${id}/stop`, {}),
  reply: (id: string, text: string) => call<Run>(`/api/runs/${id}/reply`, { text }),
  resume: (id: string, text = '') => call<Run>(`/api/runs/${id}/resume`, { text }),
  restart: (id: string) => call<Run>(`/api/runs/${id}/restart`, {}),
  runner: () => call<RunnerInfo>('/api/runner'),
  skills: () => call<{ name: string; description: string }[]>('/api/skills'),
  runSkills: () => call<PickSkill[]>('/api/runs/skills'),
  upload: async (file: File) =>
    call<Attachment>('/api/uploads', { name: file.name, data: toBase64(new Uint8Array(await file.arrayBuffer())) }),
  /** Best effort: whatever stays behind is swept by the runner a day later. */
  removeUpload: (id: string) => fetch(`/api/uploads/${id}`, { method: 'DELETE' }).catch(() => undefined),
}

/** Live updates for one run: `run` (the row) and `step` (one event) until it is over. */
export async function* streamRun(id: string, after: number, signal: AbortSignal) {
  const response = await fetch(`/api/runs/${id}/events?after=${after}`, { signal })
  if (!response.ok || !response.body) return
  yield* readEvents(response.body)
}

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
  /** The agent no longer remembers this run: the conversation went back to before a later message (thread only) */
  reverted?: boolean
  /** The agent's answer in `session_id` this run continued from, as a new session (going back) */
  resume_at?: string | null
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
/** A workspace in the Runs sidebar: a folder, a NOVA project, or "automated" (runs NOVA started itself). */
export type Workspace = {
  key: string
  kind: 'folder' | 'project' | 'automated'
  name: string
  path: string | null
  /** the folder with ~ for home; null for projects and automated */
  shown: string | null
  project_id: string | null
  /** conversations left out of `sessions` */
  more: number
  sessions: WorkspaceSession[]
}
/** A conversation: a run with its replies and resumes. */
export type WorkspaceSession = {
  session: string
  title: string
  skill: string | null
  runs: number
  source: RunSource
  latest: Run
  /** every run id in it, oldest first */
  ids: string[]
}
/** One conversation as a thread, oldest run first. */
export type Thread = { session: string; workspace: string; runs: Run[] }

const FOLDED_KEY = 'nova.runsFolded'
/** Whether a workspace starts folded: as the owner left it, else only Automated. */
export const isFolded = (key: string, saved: Record<string, boolean>) => saved[key] ?? key === 'automated'

export function loadFolded(): Record<string, boolean> {
  try {
    const saved = JSON.parse(window.localStorage.getItem(FOLDED_KEY) ?? '{}')
    return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {}
  } catch {
    return {}
  }
}

export function saveFolded(saved: Record<string, boolean>): void {
  try {
    window.localStorage.setItem(FOLDED_KEY, JSON.stringify(saved))
  } catch {
    // blocked storage: the folds just aren't remembered
  }
}

/** What the thread's bottom bar offers for the conversation's last run (and Stop, in its header). */
export function lastRunActions(run: Pick<Run, 'status' | 'session_id'>) {
  const final = isFinal(run)
  return {
    stop: run.status === 'queued' || run.status === 'running',
    // also while it runs: an agent that asked its question can stay alive, and a reply stops that run first
    reply: (run.status === 'finished' || run.status === 'running') && !!run.session_id,
    resume: (run.status === 'error' || run.status === 'cancelled') && !!run.session_id,
    restart: final,
  }
}

/**
 * Going back to before `turnId`'s message: the run a reply goes to (`before`, the turn's parent), or null when it
 * is not offered: the first message, one already left behind, a conversation that is still working, or an agent
 * session that cannot be cut there (only Claude's can; with the change closed the next message starts fresh anyway),
 * or a compaction right before it.
 */
export function goBackTarget(runs: Run[], turnId: string, changeState?: string): { turn: Run; before: Run } | null {
  const turn = runs.find((r) => r.id === turnId)
  const before = turn && runs.find((r) => r.id === turn.parent_run_id)
  const newest = runs.at(-1)
  if (!turn || !before || !newest || turn.reverted || !isFinal(newest) || !isFinal(before) || !before.session_id) return null
  if (before.prompt.trim() === COMPACT_PROMPT && !before.skill) return null // the cut would fall before the compaction and undo it
  const claude = ['claude', 'ollama'].includes(before.backend ?? before.backend_choice) && !before.session_id.startsWith('ses_')
  return claude || (!!changeState && changeState !== 'open') ? { turn, before } : null
}

/** "just now", "5 min ago", "3 h ago", "2 d ago", then the date ("2 Dec", with the year when it is not this one). */
export function whenLabel(iso: string | null, now: Date = new Date()): string {
  const at = iso ? new Date(iso) : null
  if (!at || Number.isNaN(at.getTime())) return ''
  const minutes = Math.floor((now.getTime() - at.getTime()) / 60000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)} h ago`
  if (minutes < 7 * 24 * 60) return `${Math.floor(minutes / 60 / 24)} d ago`
  return at.toLocaleDateString(undefined, {
    day: 'numeric', month: 'short', ...(at.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
  })
}

/** "3 messages, opencode, 5 min ago": the line under a conversation in the sidebar. */
export function conversationMeta(s: Pick<WorkspaceSession, 'runs' | 'latest'>, now: Date = new Date()): string {
  const r = s.latest
  return [s.runs > 1 ? `${s.runs} messages` : '', r.backend ?? r.backend_choice, whenLabel(r.finished_at ?? r.started_at ?? r.queued_at, now)]
    .filter(Boolean)
    .join(', ')
}

/** The cost of a whole thread: the sum of what is known, null when nothing is. */
export function threadCost(runs: Pick<Run, 'cost_usd'>[]): number | null {
  const known = runs.flatMap((r) => (r.cost_usd == null ? [] : [r.cost_usd]))
  return known.length ? known.reduce((a, b) => a + b, 0) : null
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
  ollama: 'Claude Code on a local model',
}
const CLAUDE_MODELS = ['haiku', 'sonnet', 'opus', 'fable']

/** What the backend picker offers: only the pin when pinned, else Automatic and the installed backends. */
export function backendOptions(runner: Pick<RunnerInfo, 'backends' | 'pin'> | null, autoLabel = 'Automatic'): { id: string; label: string }[] {
  if (runner?.pin) return [{ id: runner.pin, label: BACKEND_LABELS[runner.pin] }]
  const ids = (Object.keys(BACKEND_LABELS) as BackendId[]).filter((id) => !runner || runner.backends[id])
  return [{ id: 'auto', label: autoLabel }, ...ids.map((id) => ({ id, label: BACKEND_LABELS[id] }))]
}

/** The models to offer for a backend (`auto`: Claude's and opencode's). */
export function modelsFor(runner: Pick<RunnerInfo, 'models' | 'pin'> | null, backend: string, ollamaModels: string[] = [], llamacppModels: string[] = []): string[] {
  const listed = (id: BackendId) => runner?.models?.[id] ?? (id === 'claude' ? CLAUDE_MODELS : [])
  const choice = runner?.pin ?? backend
  if (choice === 'ollama') return [...ollamaModels, ...llamacppModels.map((m) => `llamacpp/${m}`)]
  if (choice === 'opencode') return [...listed('opencode'), ...ollamaModels.map((m) => `ollama/${m}`), ...llamacppModels.map((m) => `llamacpp/${m}`)]
  if (choice === 'claude' || choice === 'cursor' || choice === 'codex') return listed(choice)
  return [...listed('claude'), ...listed('opencode')]
}
/** The prompt of a run that only compacts the agent's session (`COMPACT_PROMPT` in runs.py). */
export const COMPACT_PROMPT = '/compact'

/** What a reply or resume asks for besides its text; each left out when the owner kept the last run's. */
export type FollowUpChoice = { backend?: string; model?: string | null; skills?: string[]; mode?: 'agent' | 'ask'; attachments?: string[] }

/** What the reply bar starts with: the last run's agent, model ('' is the agent's default) and mode. */
export function lastChoice(run: Pick<Run, 'backend' | 'backend_choice' | 'model' | 'model_choice' | 'mode'>): { backend: string; model: string; mode: 'agent' | 'ask' } {
  return { backend: run.backend ?? run.backend_choice, model: run.model ?? run.model_choice ?? '', mode: run.mode }
}

type Picks = { backend: string; model: string; mode?: 'agent' | 'ask' }

/** What to send with a reply: nothing when the picks are the defaults, only the model when just it changed. */
export function followUpChoice(start: Picks, picked: Picks, skills: string[] = [], attachments: string[] = []): FollowUpChoice | undefined {
  const choice: FollowUpChoice = {}
  if (picked.backend !== start.backend) Object.assign(choice, { backend: picked.backend, model: picked.model || null })
  else if (picked.model !== start.model) choice.model = picked.model || null
  if (skills.length) choice.skills = skills
  if (picked.mode && picked.mode !== start.mode) choice.mode = picked.mode
  if (attachments.length) choice.attachments = attachments
  return Object.keys(choice).length ? choice : undefined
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
  | { kind: 'tool'; key: string; id: string; tool: string; arg: string; input: string | null; result: string | null; state: RunStep['state']; children: TimelineItem[] }

/** A run as it happened, in order: the agent's words (merged), each tool with its result, notes. What a subagent
 * did and said sits under the Agent step that started it. */
export function timelineFrom(events: RunEvent[], over = false): TimelineItem[] {
  const items: TimelineItem[] = []
  const tools = new Map<string, Extract<TimelineItem, { kind: 'tool' }>>()
  for (const event of events) {
    const list = tools.get(event.data?.parent)?.children ?? items
    const last = list.at(-1)
    if (event.kind === 'text') {
      if (last?.kind === 'text' && !event.data.parent) last.text += event.data.text
      else list.push({ kind: 'text', key: `x${event.seq}`, text: event.data.text })
    } else if (event.kind === 'note') {
      items.push({ kind: 'note', key: `n${event.seq}`, text: event.data.text })
    } else if (event.kind === 'tool_start') {
      const item = {
        kind: 'tool' as const, key: `t${event.seq}`, id: event.data.id, tool: event.data.tool,
        arg: event.data.arg ?? '', input: event.data.input ?? null, result: null, state: 'running' as RunStep['state'], children: [],
      }
      tools.set(item.id, item)
      list.push(item)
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

/** What the Context panel shows: the agent's context window, the totals and an estimate of what filled it. */
export type RunContext = {
  backend: string | null
  model: string | null
  used: number | null
  limit: number | null
  /** the window size is what an earlier run on this model reported: this run has not named its own yet */
  limit_earlier: boolean
  /** `used` was measured before the conversation's last compaction */
  used_stale: boolean
  /** the conversation's change is closed: the next message starts a fresh agent session */
  fresh_next: boolean
  /** the conversation went back to an earlier message and the agent has not reported its size since */
  went_back: boolean
  /** how often the agent summarised the conversation to free its context */
  compactions: number
  tokens: { input: number; output: number; cache_read: number }
  cost_usd: number | null
  messages: number
  turns: number
  steps: number
  parts: { label: string; tokens: number; count: number }[]
}

/** One message block in the agent's context, its text cut to a few thousand characters when `cut`. */
export type ContextItem = {
  n: number
  role: 'user' | 'assistant'
  kind: 'text' | 'thinking' | 'tool_use' | 'tool_result' | 'summary' | 'image'
  tool: string | null
  text: string
  chars: number
  cut: boolean
}

export type Transcript =
  | { available: true; compactions: number; chars: number; earlier: number; items: ContextItem[] }
  | { available: false; reason: string }

/** A token count in few characters: 950, 12.3k, 1.2M. */
export function tokenCount(n: number): string {
  if (n < 1000) return String(Math.round(n))
  const tenths = Math.round(n / 100) // in hundreds
  if (tenths < 10000) return `${(tenths / 10).toFixed(1).replace(/\.0$/, '')}k`
  return `${(Math.round(n / 100000) / 10).toFixed(1).replace(/\.0$/, '')}M`
}

/** The thread needs about 27rem beside the 19rem panel; narrower than this the panel folds above it. */
export const SPLIT_NARROW_REM = 46
export const splitIsNarrow = (widthPx: number, rootFontPx = 16) => widthPx < SPLIT_NARROW_REM * rootFontPx

/** From this share on the window bar warns: the agent will soon summarise the conversation or run out. */
export const WINDOW_HIGH = 80

/** How much of the window is used, 0 to 100; null without a window or a count. */
export function windowPercent(used: number | null, limit: number | null): number | null {
  if (used == null || !limit || limit <= 0) return null
  return Math.min(100, Math.max(0, Math.round((used / limit) * 100)))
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

async function call<T>(path: string, body?: unknown, method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const response = await fetch(path, {
    method,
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
  workspaces: () => call<{ workspaces: Workspace[] }>('/api/runs/workspaces'),
  addWorkspace: (path: string) => call<{ workspaces: Workspace[] }>('/api/runs/workspaces', { path }),
  removeWorkspace: (path: string) => call<{ workspaces: Workspace[] }>('/api/runs/workspaces', { path }, 'DELETE'),
  thread: (runId: string) => call<Thread>(`/api/runs/sessions/${runId}`),
  context: (id: string) => call<RunContext>(`/api/runs/${id}/context`),
  transcript: (id: string) => call<Transcript>(`/api/runs/${id}/transcript`),
  transcriptItem: (id: string, n: number, compactions: number) =>
    call<{ n: number; text: string; chars: number; cut: boolean }>(`/api/runs/${id}/transcript?item=${n}&compactions=${compactions}`),
  get: (id: string) => call<{ run: Run; events: RunEvent[] }>(`/api/runs/${id}`),
  create: (run: NewRun) => call<Run>('/api/runs', run),
  stop: (id: string) => call<Run>(`/api/runs/${id}/stop`, {}),
  /** `back`: the reply goes back to before the message after run `id` (else it joins the end of the conversation) */
  reply: (id: string, text: string, choice?: FollowUpChoice, back = false) => call<Run>(`/api/runs/${id}/reply`, { text, ...choice, ...(back ? { back } : {}) }),
  compact: (id: string) => call<Run>(`/api/runs/${id}/compact`, {}),
  resume: (id: string, text = '', choice?: FollowUpChoice) => call<Run>(`/api/runs/${id}/resume`, { text, ...choice }),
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
